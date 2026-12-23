import re
import zipfile
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from shutil import rmtree
from tempfile import TemporaryDirectory
from uuid import UUID

import boto3
import botocore.exceptions
from botocore.exceptions import ClientError
from django.apps import apps
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.files import File
from django.utils._os import safe_join
from grand_challenge_dicom_de_identifier.exceptions import (
    RejectedDICOMFileError,
)
from lambda_tasks.decorators import lambda_task
from lambda_tasks.logging import task_logger
from lambda_tasks.models import SQSLambdaTask
from lambda_tasks.timeouts import SoftTimeLimitExceeded
from panimg.types import ImageBuilder
from panimg_models import PanImgResult

from config.lambda_tasks import (
    BATCH_LONG_TASK_HARD_TIMEOUT,
    BATCH_LONG_TASK_SOFT_TIMEOUT,
    LONG_TASK_HARD_TIMEOUT,
    LONG_TASK_SOFT_TIMEOUT,
    LambdaTaskQueueChoices,
)
from grandchallenge.cases.models import (
    DICOMImageSetUpload,
    DICOMImageSetUploadStatusChoices,
    Image,
    ImageFile,
    PostProcessImageTask,
    PostProcessImageTaskStatusChoices,
    RawImageUploadSession,
)
from grandchallenge.cases.panimg import convert, post_process
from grandchallenge.components.backends.exceptions import RetryStep
from grandchallenge.components.backends.utils import UUID4_REGEX, safe_extract
from grandchallenge.components.models import ComponentInterface
from grandchallenge.core.error_messages import SystemErrorMessages
from grandchallenge.core.exceptions import LockNotAcquiredException
from grandchallenge.core.utils.query import check_lock_acquired
from grandchallenge.uploads.models import UserUpload


class DuplicateFilesException(ValueError):
    pass


def _populate_tmp_dir(tmp_dir, upload_session):
    session_files = [*upload_session.user_uploads.all()]

    populate_provisioning_directory(session_files, tmp_dir)
    extract_files(source_path=tmp_dir)


def populate_provisioning_directory(
    input_files: Sequence[UserUpload], provisioning_dir: Path
):
    """
    Provisions provisioning_dir with the files associated using the given
    list of uploaded files.
    """
    for input_file in input_files:
        dest = Path(safe_join(provisioning_dir, input_file.filename))

        if dest.exists():
            raise DuplicateFilesException("Duplicate files uploaded")

        with open(dest, "wb") as f:
            input_file.download_fileobj(fileobj=f)


def check_compressed_and_extract(*, src_path: Path, checked_paths: set[Path]):
    """Checks if `src_path` is a zip file and if so, extracts it."""
    if src_path in checked_paths:
        return

    checked_paths.add(src_path)

    extracted_dir = src_path.parent / f"{src_path.name}_extracted"
    extracted_dir.mkdir()

    try:
        safe_extract(src=src_path, dest=extracted_dir)
    except zipfile.BadZipFile, OSError:
        rmtree(extracted_dir)
    else:
        src_path.unlink()
        extracted_dir.rename(src_path)
        extract_files(source_path=src_path, checked_paths=checked_paths)


def extract_files(*, source_path: Path, checked_paths=None):
    if checked_paths is None:
        checked_paths = set()

    for src_path in source_path.rglob("*"):
        check_compressed_and_extract(
            src_path=src_path, checked_paths=checked_paths
        )


@lambda_task(
    retry_on=(LockNotAcquiredException,),
)
def check_size_and_build_images(
    *,
    upload_session_pk: str | UUID,
    linked_app_label: str | None,
    linked_model_name: str | None,
    linked_object_pk: str | UUID | None,
    linked_interface_slug: str | None,
    linked_task: dict | None,
):
    with check_lock_acquired():
        upload_session = (
            RawImageUploadSession.objects.prefetch_related("user_uploads")
            .select_for_update(nowait=True)
            .get(pk=upload_session_pk)
        )

    if upload_session.status != upload_session.REQUEUED:
        task_logger.info(
            "Nothing to do: upload session was not ready for processing"
        )
        return {
            "status": f"Upload session was not ready for processing: {upload_session.status}"
        }

    kwargs = dict(
        upload_session_pk=upload_session_pk,
        linked_app_label=linked_app_label,
        linked_model_name=linked_model_name,
        linked_object_pk=linked_object_pk,
        linked_interface_slug=linked_interface_slug,
        linked_task=linked_task,
    )

    user_uploads_size = upload_session.user_uploads_size

    if user_uploads_size > settings.CASES_LARGE_IMAGE_SIZE_THRESHOLD:
        build_large_images.execute_on_commit(**kwargs)
    else:
        build_images.execute_on_commit(**kwargs)

    return {"status": f"Queued import task, upload size: {user_uploads_size}"}


@lambda_task(
    queue=LambdaTaskQueueChoices.MEM8G,
    retry_on=(LockNotAcquiredException,),
    soft_timeout=LONG_TASK_SOFT_TIMEOUT,
    hard_timeout=LONG_TASK_HARD_TIMEOUT,
)
def build_images(
    *,
    upload_session_pk: str | UUID,
    linked_app_label: str | None,
    linked_model_name: str | None,
    linked_object_pk: str | UUID | None,
    linked_interface_slug: str | None,
    linked_task: dict | None,
):
    # Standard task for building images, keep in sync with build_large_images
    _build_images(
        upload_session_pk=upload_session_pk,
        linked_app_label=linked_app_label,
        linked_model_name=linked_model_name,
        linked_object_pk=linked_object_pk,
        linked_interface_slug=linked_interface_slug,
        linked_task=linked_task,
    )


@lambda_task(
    queue=LambdaTaskQueueChoices.BATCH_MEM8G,
    retry_on=(LockNotAcquiredException,),
    soft_timeout=LONG_TASK_SOFT_TIMEOUT,
    hard_timeout=LONG_TASK_HARD_TIMEOUT,
)
def build_large_images(
    *,
    upload_session_pk: str | UUID,
    linked_app_label: str | None,
    linked_model_name: str | None,
    linked_object_pk: str | UUID | None,
    linked_interface_slug: str | None,
    linked_task: dict | None,
):
    # Task for building images that require high amounts of temporary space
    # Keep this in sync with build_images
    _build_images(
        upload_session_pk=upload_session_pk,
        linked_app_label=linked_app_label,
        linked_model_name=linked_model_name,
        linked_object_pk=linked_object_pk,
        linked_interface_slug=linked_interface_slug,
        linked_task=linked_task,
    )


def _build_images(  # noqa:C901
    *,
    upload_session_pk: str | UUID,
    linked_app_label: str | None,
    linked_model_name: str | None,
    linked_object_pk: str | UUID | None,
    linked_interface_slug: str | None,
    linked_task: dict | None,
):
    """
    Task which analyzes an upload session and attempts to extract and store
    detected images assembled from files uploaded in the image session.

    The task updates the state-filed of the associated
    :class:`RawImageUploadSession` to indicate if it is running or has finished
    computing.

    Results are stored in:
    - `RawImageUploadSession.error_message` if a general error occurred during
        processing.
    - The `RawImageUploadSession.import_result` for file-by-file states.

    Parameters
    ----------
    upload_session_uuid: UUID
        The uuid of the upload sessions that should be analyzed.
    linked_object_pk: UUID
        The pk of the object linked to the upload session, if any. This can be a Job,
        ArchiveItem or DisplaySet.
    linked_app_label:
        The app_label of the linked object.
    linked_model_name:
        The model_name of the linked object.
    linked_interface_slug:
        The slug of the linked interface.
    linked_task:
        The signature of the task to run on success
    """

    with check_lock_acquired():
        upload_session = (
            RawImageUploadSession.objects.prefetch_related("user_uploads")
            .select_for_update(nowait=True)
            .get(pk=upload_session_pk)
        )

    if upload_session.status != upload_session.REQUEUED:
        task_logger.info(
            "Nothing to do: upload session was not ready for processing"
        )
        return

    def _handle_error(*, error_message):
        task_logger.info(error_message)
        handle_build_images_error.execute_on_commit(
            upload_session_pk=upload_session_pk,
            error_message=error_message,
            linked_app_label=linked_app_label,
            linked_model_name=linked_model_name,
            linked_object_pk=linked_object_pk,
            linked_interface_slug=linked_interface_slug,
        )

    try:
        with TemporaryDirectory() as tmp_dir:
            tmp_dir = Path(tmp_dir).resolve()
            _populate_tmp_dir(tmp_dir, upload_session)
            importer_result = import_images(
                input_directory=tmp_dir, origin=upload_session
            )
            _handle_raw_files(
                consumed_files=importer_result.consumed_files,
                file_errors=importer_result.file_errors,
                base_directory=tmp_dir,
                upload_session=upload_session,
            )
    except RuntimeError as error:
        task_logger.info(f"Could not import images: {error}")

        too_big_messages = {"std::bad_alloc", "No space left on device"}

        if any(message in str(error) for message in too_big_messages):
            _handle_error(
                error_message=(
                    "The uploaded images were too large to process, "
                    "please try again with smaller images"
                ),
            )
        else:
            _handle_error(error_message=SystemErrorMessages.UNEXPECTED_ERROR)
            task_logger.error(error, exc_info=True)
        return
    except DuplicateFilesException:
        _handle_error(
            error_message=(
                "Duplicate files uploaded, please try again with a unique set of files"
            ),
        )
        return
    except SoftTimeLimitExceeded:
        _handle_error(error_message=SystemErrorMessages.TIME_LIMIT_EXCEEDED)
        return
    except Exception as error:
        _handle_error(error_message=SystemErrorMessages.UNEXPECTED_ERROR)
        task_logger.error(error, exc_info=True)
        return

    if upload_session.image_set.count() > 0:
        upload_session.update_status(status=RawImageUploadSession.SUCCESS)

        if linked_task is not None:
            task_logger.info("Scheduling linked task")
            SQSLambdaTask.model_validate(linked_task).execute_on_commit()
        else:
            task_logger.info("No linked task, task complete")
    else:
        _handle_error(error_message=upload_session.default_error_message)
        # The session may have been modified so needs to be saved
        upload_session.save()
        return

    task_logger.info("Deleting associated uploaded files")
    upload_session.user_uploads.all().delete()


@lambda_task(retry_on=(LockNotAcquiredException,))
def handle_build_images_error(
    *,
    upload_session_pk: str | UUID,
    error_message: str,
    linked_app_label: str | None,
    linked_model_name: str | None,
    linked_object_pk: str | UUID | None,
    linked_interface_slug: str | None,
):
    with check_lock_acquired():
        upload_session = RawImageUploadSession.objects.select_for_update(
            nowait=True
        ).get(pk=upload_session_pk)

    if linked_object_pk:
        try:
            model = apps.get_model(
                app_label=linked_app_label, model_name=linked_model_name
            )
            with check_lock_acquired():
                linked_object = model.objects.select_for_update(
                    nowait=True
                ).get(pk=linked_object_pk)
        except ObjectDoesNotExist:
            # Linked object may have been deleted
            task_logger.info(
                f"Linked object {linked_app_label}.{linked_model_name}({linked_object_pk}) does not exist"
            )
            linked_object = None
    else:
        linked_object = None

    try:
        ci = ComponentInterface.objects.get(slug=linked_interface_slug)
    except ObjectDoesNotExist:
        task_logger.info(
            f"Linked interface {linked_interface_slug} does not exist"
        )
        ci = None

    error_handler = upload_session.get_error_handler(
        linked_object=linked_object
    )

    error_handler.handle_error(
        interface=ci,
        error_message=error_message,
    )


@dataclass
class ImporterResult:
    new_images: set[Image]
    consumed_files: set[Path]
    file_errors: dict[Path, list[str]]


def import_images(
    *,
    input_directory: Path,
    origin: RawImageUploadSession | None = None,
    builders: Sequence[ImageBuilder] | None = None,
) -> ImporterResult:
    """
    Creates Image objects from a set of files.

    Parameters
    ----------
    input_directory
        A Set of files that can form one or many Images
    origin
        The RawImageUploadSession (if any) that was the source of these files
    builders
        The Image Builders to use to try and convert these files into Images

    Returns
    -------
        An ImporterResult listing the new images, the consumed files and
        any file errors

    """
    with TemporaryDirectory() as output_directory:
        panimg_output_dir = Path(output_directory) / "output"

        panimg_result = convert(
            input_directory=input_directory,
            output_directory=panimg_output_dir,
            builders=builders,
        )

        _check_all_ids(panimg_result=panimg_result)

        django_result = _convert_panimg_to_internal(
            new_images=panimg_result.new_images,
            new_image_files=panimg_result.new_image_files,
        )

        _store_images(
            origin=origin,
            images=django_result.new_images,
            image_files=django_result.new_image_files,
        )

        post_process_image_ids = {
            f.image.pk
            for f in django_result.new_image_files
            if f.image_type == ImageFile.IMAGE_TYPE_TIFF
        }

        for image_id in post_process_image_ids:
            task = PostProcessImageTask(image_id=image_id)
            task.full_clean()
            task.save()

    return ImporterResult(
        new_images=django_result.new_images,
        consumed_files=panimg_result.consumed_files,
        file_errors=panimg_result.file_errors,
    )


def _check_all_ids(*, panimg_result: PanImgResult):
    """
    Check the integrity of the conversion job.

    All new_ids must be new, this will be found when saving the Django objects.
    Every new image must have at least one file associated with it.
    """
    new_ids = {im.pk for im in panimg_result.new_images}
    new_file_ids = {f.image_id for f in panimg_result.new_image_files}

    if new_ids != new_file_ids:
        raise ValidationError(
            "Each new image should have at least 1 file assigned"
        )


@dataclass
class ConversionResult:
    new_images: set[Image]
    new_image_files: set[ImageFile]


def _convert_panimg_to_internal(
    *, new_images, new_image_files
) -> ConversionResult:
    internal_images = set()
    internal_image_files = set()

    for image in new_images:
        image_internal = Image(**asdict(image))

        if image_internal.segments is not None:
            image_internal.segments = list(image_internal.segments)

        internal_images.add(image_internal)

    for image_file in new_image_files:
        image_file_internal = ImageFile(**asdict(image_file))

        image_file_internal.file = File(
            open(image_file_internal.file, "rb"), image_file_internal.file.name
        )

        internal_image_files.add(image_file_internal)

    return ConversionResult(
        new_images=internal_images,
        new_image_files=internal_image_files,
    )


def _store_images(
    *,
    origin: RawImageUploadSession | None,
    images: set[Image],
    image_files: set[ImageFile],
):
    for image in images:
        image.origin = origin
        image.full_clean()
        image.save()

    for obj in image_files:
        obj.full_clean()
        obj.save()


def _handle_raw_files(
    *,
    consumed_files: set[Path],
    file_errors: dict[Path, list[str]],
    base_directory: Path,
    upload_session: RawImageUploadSession,
):
    upload_session.import_result = {
        "consumed_files": [
            str(f.relative_to(base_directory)) for f in consumed_files
        ],
        "file_errors": {
            str(k.relative_to(base_directory)): v
            for k, v in file_errors.items()
            if k not in consumed_files
        },
    }


@lambda_task(
    # This task should be kept in batch to ensure a fresh environment
    # each time. This is due to memory leaks in the VIPS library.
    # See https://github.com/DIAGNijmegen/rse-cloud-infrastructure/issues/212
    queue=LambdaTaskQueueChoices.BATCH_MEM8G,
    retry_on=(LockNotAcquiredException,),
    soft_timeout=BATCH_LONG_TASK_SOFT_TIMEOUT,
    hard_timeout=BATCH_LONG_TASK_HARD_TIMEOUT,
)
def execute_post_process_image_task(*, post_process_image_task_pk: str | UUID):
    with check_lock_acquired():
        task = PostProcessImageTask.objects.select_for_update(nowait=True).get(
            pk=post_process_image_task_pk
        )

    if task.status != PostProcessImageTaskStatusChoices.INITIALIZED:
        task_logger.info(f"Task status is {task.status}, nothing to do")
        return

    try:
        with TemporaryDirectory() as output_directory:
            # There should only be one image, something went wrong
            # with importing or scheduling if there are more
            image_file = ImageFile.objects.get(image=task.image)

            post_processor_result = post_process(
                image_file=image_file,
                output_directory=output_directory,
            )

            _check_post_processor_result(
                post_processor_result=post_processor_result, image=task.image
            )

            django_result = _convert_panimg_to_internal(
                new_images=[],
                new_image_files=post_processor_result.new_image_files,
            )

            for obj in django_result.new_image_files:
                obj.full_clean()
                obj.save()

            task.status = PostProcessImageTaskStatusChoices.COMPLETED
            task.save()

    except Exception as error:
        task.status = PostProcessImageTaskStatusChoices.FAILED
        task.save()
        task_logger.error(error, exc_info=True)
        return


def _check_post_processor_result(*, post_processor_result, image):
    """Ensure all post processed results belong to the given image"""
    created_ids = {
        str(f.image_id) for f in post_processor_result.new_image_files
    }

    if created_ids not in [{str(image.pk)}, set()]:
        raise RuntimeError("Created image IDs do not match")


@lambda_task(
    queue=LambdaTaskQueueChoices.MEM8G,
    retry_on=(LockNotAcquiredException, RetryStep),
)
def import_dicom_to_health_imaging(*, dicom_imageset_upload_pk: str | UUID):
    with check_lock_acquired():
        upload = DICOMImageSetUpload.objects.select_for_update(
            nowait=True
        ).get(pk=dicom_imageset_upload_pk)

    health_imaging_client = boto3.client(
        "medical-imaging",
        region_name=settings.AWS_DEFAULT_REGION,
    )

    if not upload.status == DICOMImageSetUploadStatusChoices.INITIALIZED:
        raise RuntimeError(
            "Upload is not ready for de-identification and importing into Health Imaging."
        )

    try:
        upload.deidentify_user_uploads()
        upload.start_dicom_import_job()
    except (
        botocore.exceptions.EndpointConnectionError,
        health_imaging_client.exceptions.ThrottlingException,
        health_imaging_client.exceptions.ServiceQuotaExceededException,
    ) as error:
        raise RetryStep from error
    except RejectedDICOMFileError as error:
        upload.handle_error(error_message=error.justification)
    except Exception as error:
        task_logger.error(error, exc_info=True)
        upload.handle_error(error_message=SystemErrorMessages.UNEXPECTED_ERROR)
    else:
        upload.status = DICOMImageSetUploadStatusChoices.STARTED
        upload.save()


@lambda_task(retry_on=(LockNotAcquiredException,))
def handle_dicom_import_error(
    *,
    dicom_imageset_upload_pk: str | UUID,
    error_message: str,
):
    with check_lock_acquired():
        upload = DICOMImageSetUpload.objects.select_for_update(
            nowait=True
        ).get(pk=dicom_imageset_upload_pk)

    error_handler = upload.get_error_handler()

    try:
        ci = ComponentInterface.objects.get(pk=upload.linked_socket_pk)
    except ObjectDoesNotExist:
        task_logger.info(
            f"Linked socket {upload.linked_socket_pk} does not exist"
        )
        ci = None

    error_handler.handle_error(
        interface=ci,
        error_message=error_message,
    )


@lambda_task(retry_on=(LockNotAcquiredException, RetryStep))
def handle_health_imaging_import_job_event(*, event: dict):
    job_name = event["jobName"]
    prefix_regex = re.escape(settings.COMPONENTS_REGISTRY_PREFIX)
    pattern = rf"^{prefix_regex}\-(?P<pk>{UUID4_REGEX})$"
    result = re.search(pattern, job_name)
    pk = result.group("pk")

    with check_lock_acquired():
        upload = DICOMImageSetUpload.objects.select_for_update(
            nowait=True
        ).get(pk=pk)

    if upload.status != DICOMImageSetUploadStatusChoices.STARTED:
        return

    health_imaging_client = boto3.client(
        "medical-imaging",
        region_name=settings.AWS_DEFAULT_REGION,
    )

    try:
        job_status = event["jobStatus"]
        job_summary = upload.get_job_summary(event=event)

        if job_status == "COMPLETED":
            upload.validate_image_set(job_summary=job_summary)
            upload.handle_completed_job(job_summary=job_summary)
        elif job_status == "FAILED":
            upload.handle_failed_job(job_summary=job_summary)
            task_logger.error(
                f"Import job {job_summary.job_id} failed for DICOMImageSetUpload {upload.pk}"
            )
        else:
            raise ValueError("Invalid job status")

        upload.delete_input_files()
    except (
        botocore.exceptions.EndpointConnectionError,
        health_imaging_client.exceptions.ThrottlingException,
        health_imaging_client.exceptions.ServiceQuotaExceededException,
    ) as error:
        raise RetryStep from error
    except health_imaging_client.exceptions.ConflictException as error:
        if (
            "Requested ImageSet metadata is not consistent yet. "
            "Please retry after a few seconds."
            in error.response["Error"]["Message"]
        ):
            raise RetryStep from error
        else:
            task_logger.error(error, exc_info=True)
            upload.handle_error(
                error_message=SystemErrorMessages.UNEXPECTED_ERROR
            )
    except Exception as error:
        task_logger.error(error, exc_info=True)
        upload.handle_error(error_message=SystemErrorMessages.UNEXPECTED_ERROR)


@lambda_task(retry_on=(RetryStep,), retry_delay=60)
def delete_health_imaging_image_set(*, image_set_id: str):
    health_imaging_client = boto3.client(
        "medical-imaging",
        region_name=settings.AWS_DEFAULT_REGION,
    )

    try:
        health_imaging_client.delete_image_set(
            imageSetId=image_set_id,
            datastoreId=settings.AWS_HEALTH_IMAGING_DATASTORE_ID,
        )
    except health_imaging_client.exceptions.ResourceNotFoundException:
        pass  # image set already deleted
    except health_imaging_client.exceptions.ThrottlingException as error:
        raise RetryStep("Request throttled") from error


@lambda_task
def revert_image_set_to_initial_version(*, image_set_id: str, version_id: int):
    health_imaging_client = boto3.client(
        "medical-imaging",
        region_name=settings.AWS_DEFAULT_REGION,
    )

    try:
        health_imaging_client.update_image_set_metadata(
            imageSetId=image_set_id,
            datastoreId=settings.AWS_HEALTH_IMAGING_DATASTORE_ID,
            latestVersionId=str(version_id),
            updateImageSetMetadataUpdates={"revertToVersionId": "1"},
            force=False,
        )
    except ClientError as error:
        if (
            error.response["Error"]["Code"] == "ResourceNotFoundException"
            and error.response["Error"]["Message"]
            == "Requested version(s) of ImageSet(s) is not the latest."
        ):
            pass  # already updated
        else:
            raise
