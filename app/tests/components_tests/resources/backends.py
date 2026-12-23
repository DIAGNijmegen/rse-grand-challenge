import hashlib
import hmac
import io
import json
import logging
import re
from datetime import timedelta

from dateutil.parser import parse
from django.conf import settings
from django.utils.timezone import now

from grandchallenge.components.backends.amazon_sagemaker_training import (
    ModelChoices,
)
from grandchallenge.components.backends.base import (
    Executor,
    InferenceResult,
    JobParams,
    RuntimeSetupResult,
    duration_to_euro_millicents,
)
from grandchallenge.components.backends.utils import UUID4_REGEX
from grandchallenge.components.tasks import handle_event

logger = logging.getLogger(__name__)


class IOCopyExecutor(Executor):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.__start_time = now()

    def execute(self):
        runtime_setup_result = RuntimeSetupResult(
            return_code=0,
            user_safe_error_message="",
            sagemaker_shim_version="0.8.0",
        )
        runtime_setup_result_content = (
            runtime_setup_result.model_dump_json().encode("utf-8")
        )
        signature = hmac.new(
            key=self._signing_key,
            msg=runtime_setup_result_content,
            digestmod=hashlib.sha256,
        ).hexdigest()
        self._s3_client.upload_fileobj(
            Fileobj=io.BytesIO(runtime_setup_result_content),
            Bucket=settings.COMPONENTS_OUTPUT_BUCKET_NAME,
            Key=self.runtime_setup_result_key,
            ExtraArgs={
                "Metadata": {"signature_hmac_sha256": signature},
            },
        )

        with io.BytesIO() as f:
            self._s3_client.download_fileobj(
                Fileobj=f,
                Bucket=settings.COMPONENTS_INPUT_BUCKET_NAME,
                Key=self._invocation_key,
            )
            f.seek(0)
            invocation_json = json.loads(f.read().decode("utf-8"))

        for task in invocation_json:
            # Copy inputs to outputs
            for inpt in task["inputs"]:
                copy_source = {
                    "Bucket": inpt["bucket_name"],
                    "Key": inpt["bucket_key"],
                }
                output_key = f'{task["output_prefix"]}/{inpt["relative_path"]}'

                logger.info(f"Copying {copy_source} to {output_key}")

                self._s3_client.copy(
                    CopySource={
                        "Bucket": inpt["bucket_name"],
                        "Key": inpt["bucket_key"],
                    },
                    Bucket=settings.COMPONENTS_OUTPUT_BUCKET_NAME,
                    Key=output_key,
                )

            # Create results and metrics json files
            for output_filename in ["results", "metrics"]:
                content = json.dumps(
                    {
                        "score": 1,
                        "acc": 0.5,
                        "invocation_json": invocation_json,
                    }
                ).encode("utf-8")
                self._s3_client.upload_fileobj(
                    Fileobj=io.BytesIO(content),
                    Bucket=settings.COMPONENTS_OUTPUT_BUCKET_NAME,
                    Key=f'{task["output_prefix"]}/{output_filename}.json',
                )

            # Create a 2D bounding box annotation file. Unlike results.json,
            # the annotation socket is not reserved, so it can be selected as
            # an algorithm output.
            annotation_content = json.dumps(
                {
                    "version": {"major": 1, "minor": 0},
                    "type": "2D bounding box",
                    "name": "output",
                    "corners": [
                        [0, 0, 0],
                        [10, 0, 0],
                        [10, 10, 0],
                        [0, 10, 0],
                    ],
                    "probability": 0.2,
                }
            ).encode("utf-8")
            self._s3_client.upload_fileobj(
                Fileobj=io.BytesIO(annotation_content),
                Bucket=settings.COMPONENTS_OUTPUT_BUCKET_NAME,
                Key=f'{task["output_prefix"]}/annotation.json',
            )

            # write arbitrary text file; should not be processed
            self._s3_client.upload_fileobj(
                Fileobj=io.BytesIO(b"Some arbitrary text"),
                Bucket=settings.COMPONENTS_OUTPUT_BUCKET_NAME,
                Key=f'{task["output_prefix"]}/some_text.txt',
            )

        # Write an inference result per task
        for task_definition in self._task_definitions:
            task_pk = task_definition.task_pk
            inference_result = InferenceResult(
                pk=self._get_inference_task_pk(task_pk=task_pk),
                return_code=0,
                user_safe_error_message="",
                user_process_last_stderr_lines=[],
                exec_duration=timedelta(seconds=1337),
                invoke_duration=timedelta(seconds=1874),
                outputs=[],
                sagemaker_shim_version="0.5.0",
            )
            inference_result_content = (
                inference_result.model_dump_json().encode("utf-8")
            )

            signature = hmac.new(
                key=self._signing_key,
                msg=inference_result_content,
                digestmod=hashlib.sha256,
            ).hexdigest()

            self._s3_client.upload_fileobj(
                Fileobj=io.BytesIO(inference_result_content),
                Bucket=settings.COMPONENTS_OUTPUT_BUCKET_NAME,
                Key=self._get_inference_result_key(task_pk=task_pk),
                ExtraArgs={
                    "Metadata": {"signature_hmac_sha256": signature},
                },
            )

        handle_event.execute_on_commit(
            event={
                "_job_id": self._job_id,
                "__start_time": self.__start_time.isoformat(),
            },
            backend=f"{self.__class__.__module__}.{self.__class__.__qualname__}",
        )

    def handle_event(self, *, event):
        self.__start_time = parse(event["__start_time"])
        self._handle_completed_job()

    @staticmethod
    def get_job_name(*, event):
        return event["_job_id"]

    @staticmethod
    def get_job_params(*, job_name):
        model_regex = r"|".join(ModelChoices.labels)
        pattern = rf"(?P<job_model>{model_regex})\-(?P<job_pk>{UUID4_REGEX})\-(?P<attempt>\d{{2}})"

        result = re.fullmatch(pattern, job_name)

        if result is None:
            raise ValueError("Invalid job name")
        else:
            job_app_label, job_model_name = result.group("job_model").split(
                "-"
            )
            job_pk = result.group("job_pk")
            attempt = int(result.group("attempt"))
            return JobParams(
                app_label=job_app_label,
                model_name=job_model_name,
                pk=job_pk,
                attempt=attempt,
            )

    @property
    def utilization_duration(self):
        return now() - self.__start_time

    @property
    def compute_cost_euro_millicents(self):
        utilization_duration = self.utilization_duration
        if utilization_duration is None:
            return None
        else:
            return duration_to_euro_millicents(
                duration=utilization_duration,
                usd_cents_per_hour=self.usd_cents_per_hour,
            )

    @property
    def usd_cents_per_hour(self):
        return 121

    @property
    def external_admin_url(self):
        return ""
