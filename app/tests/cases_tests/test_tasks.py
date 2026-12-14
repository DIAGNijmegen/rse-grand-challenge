import shutil
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from botocore.exceptions import ClientError
from django.db import IntegrityError
from grand_challenge_dicom_de_identifier.exceptions import (
    RejectedDICOMFileError,
)
from lambda_tasks.decorators import lambda_task
from panimg_models import ImageType, PanImgFile, PostProcessorResult

from grandchallenge.cases.models import (
    DICOMImageSetUpload,
    DICOMImageSetUploadStatusChoices,
    Image,
    ImageFile,
    JobSummary,
    PostProcessImageTask,
    PostProcessImageTaskStatusChoices,
    RawImageUploadSession,
    UploadSessionCompleteTask,
)
from grandchallenge.cases.tasks import (
    _check_post_processor_result,
    build_images,
    build_large_images,
    check_size_and_build_images,
    execute_post_process_image_task,
    handle_health_imaging_import_job_event,
    import_dicom_to_health_imaging,
    import_images,
)
from grandchallenge.components.models import (
    ComponentInterfaceValue,
    InterfaceKindChoices,
)
from grandchallenge.core.error_messages import SystemErrorMessages
from grandchallenge.core.storage import protected_s3_storage
from tests.algorithms_tests.factories import AlgorithmJobFactory
from tests.cases_tests import RESOURCE_PATH
from tests.cases_tests.factories import (
    DICOMImageSetUploadFactory,
    RawImageUploadSessionFactory,
)
from tests.components_tests.factories import ComponentInterfaceFactory
from tests.factories import ImageFactory
from tests.utils import create_raw_upload_image_session

LOCAL_LINKED_TASK_CALLED = {}  # noqa: B916


@lambda_task
def local_linked_task(*, upload_session_pk: str | UUID):
    LOCAL_LINKED_TASK_CALLED.update(upload_session_pk=upload_session_pk)


@pytest.mark.django_db
def test_linked_task_called_with_session_pk(
    settings, django_capture_on_commit_callbacks
):
    settings.LAMBDA_TASKS_EAGER = True

    session, uploaded_images = create_raw_upload_image_session(
        image_paths=[RESOURCE_PATH / "image10x10x10.mha"],
    )

    with django_capture_on_commit_callbacks(execute=True):
        session.process_images(
            upload_session_complete_task=UploadSessionCompleteTask(
                task=local_linked_task, kwargs={}
            )
        )

    assert LOCAL_LINKED_TASK_CALLED == {"upload_session_pk": str(session.pk)}


def test_check_post_processor_result():
    image = Image()

    assert (
        _check_post_processor_result(
            post_processor_result=PostProcessorResult(
                new_image_files=set(),
            ),
            image=image,
        )
        is None
    )
    assert (
        _check_post_processor_result(
            post_processor_result=PostProcessorResult(
                new_image_files={
                    PanImgFile(
                        image_id=image.pk,
                        image_type=ImageType.MHD,
                        file=Path("foo"),
                    )
                },
            ),
            image=image,
        )
        is None
    )
    assert (
        _check_post_processor_result(
            post_processor_result=PostProcessorResult(
                new_image_files={
                    PanImgFile(
                        image_id=image.pk,
                        image_type=ImageType.MHD,
                        file=Path("foo"),
                        directory=Path("bar"),
                    )
                },
            ),
            image=image,
        )
        is None
    )

    with pytest.raises(RuntimeError):
        _check_post_processor_result(
            post_processor_result=PostProcessorResult(
                new_image_files={
                    PanImgFile(
                        image_id=uuid4(),
                        image_type=ImageType.MHD,
                        file=Path("foo"),
                    )
                },
            ),
            image=image,
        )


@pytest.mark.django_db
def test_no_post_processing_mha(
    tmp_path,
    django_capture_on_commit_callbacks,
):
    filename = "image10x10x10.mha"

    temp_file = Path(tmp_path / filename)
    shutil.copy(RESOURCE_PATH / filename, temp_file)

    with django_capture_on_commit_callbacks() as callbacks:
        imported_images = import_images(input_directory=tmp_path)

    assert len(callbacks) == 0
    assert imported_images.consumed_files == {temp_file}
    assert len(imported_images.new_images) == 1


@pytest.mark.django_db
def test_post_processing(
    tmp_path,
    settings,
    django_capture_on_commit_callbacks,
):
    settings.LAMBDA_TASKS_EAGER = True

    filename = "valid_tiff.tif"

    temp_file = Path(tmp_path / filename)
    shutil.copy(RESOURCE_PATH / filename, temp_file)

    with django_capture_on_commit_callbacks() as callbacks:
        imported_images = import_images(input_directory=tmp_path)

    assert len(callbacks) == 1
    assert imported_images.consumed_files == {temp_file}
    assert len(imported_images.new_images) == 1
    new_image = imported_images.new_images.pop()

    image_files = ImageFile.objects.filter(image=new_image)

    assert len(image_files) == 1
    image_file = image_files[0]

    assert (
        image_file.image.postprocessimagetask.status
        == PostProcessImageTaskStatusChoices.INITIALIZED
    )

    callbacks[0]()

    all_image_files = ImageFile.objects.filter(image=new_image)

    assert len(all_image_files) == 2

    dzi = all_image_files.get(image_type=ImageType.DZI)
    assert protected_s3_storage.exists(str(dzi.file))
    assert protected_s3_storage.exists(
        str(dzi.file).replace(".dzi", "_files/0/0_0.jpeg")
    )

    image_file.refresh_from_db()
    assert (
        image_file.image.postprocessimagetask.status
        == PostProcessImageTaskStatusChoices.COMPLETED
    )

    # Newly created images should not have a post process task created
    assert PostProcessImageTask.objects.count() == 1

    # Task should be idempotent
    execute_post_process_image_task(
        post_process_image_task_pk=image_file.image.postprocessimagetask.pk
    )

    all_image_files = ImageFile.objects.filter(image=new_image)

    assert len(all_image_files) == 2
    assert ImageFile.objects.count() == 2

    assert (
        sum(file.size_in_storage for file in ImageFile.objects.all()) == 246717
    )


@pytest.mark.django_db
def test_unique_post_processing():
    image = ImageFactory()

    PostProcessImageTask.objects.create(image=image)

    with pytest.raises(IntegrityError):
        PostProcessImageTask.objects.create(image=image)


@pytest.mark.django_db
def test_import_dicom_to_health_imaging_for_not_pending_upload():
    di_upload = DICOMImageSetUploadFactory(
        status=DICOMImageSetUploadStatusChoices.STARTED
    )

    with patch.object(DICOMImageSetUpload, "start_dicom_import_job"):
        with pytest.raises(RuntimeError):
            import_dicom_to_health_imaging(
                dicom_imageset_upload_pk=di_upload.pk
            )


@pytest.mark.django_db
def test_import_dicom_to_health_imaging_updates_status_when_successful():
    di_upload = DICOMImageSetUploadFactory()
    with (
        patch.object(
            DICOMImageSetUpload, "start_dicom_import_job"
        ) as mocked_import_method,
        patch.object(DICOMImageSetUpload, "deidentify_user_uploads"),
    ):
        import_dicom_to_health_imaging(dicom_imageset_upload_pk=di_upload.pk)

        mocked_import_method.assert_called_once()

    di_upload.refresh_from_db()
    assert di_upload.status == DICOMImageSetUploadStatusChoices.STARTED


@pytest.mark.django_db
def test_start_dicom_import_job_does_not_run_when_deid_fails(
    settings,
    django_capture_on_commit_callbacks,
):
    settings.LAMBDA_TASKS_EAGER = True

    di_upload = DICOMImageSetUploadFactory()
    with (
        patch.object(
            DICOMImageSetUpload, "start_dicom_import_job"
        ) as mocked_import_method,
        patch.object(
            DICOMImageSetUpload,
            "deidentify_user_uploads",
            side_effect=Exception(),
        ),
        patch.object(
            DICOMImageSetUpload,
            "delete_input_files",
        ) as mocked_delete_input_files,
    ):
        with django_capture_on_commit_callbacks(execute=True):
            import_dicom_to_health_imaging(
                dicom_imageset_upload_pk=di_upload.pk
            )
        # start_dicom_import_job does not get called
        mocked_import_method.assert_not_called()

    di_upload.refresh_from_db()
    # upload gets marked as failed
    assert di_upload.status == DICOMImageSetUploadStatusChoices.FAILED
    assert di_upload.error_message == SystemErrorMessages.UNEXPECTED_ERROR
    mocked_delete_input_files.assert_called_once()


@pytest.mark.django_db
def test_error_in_start_dicom_import_job(
    settings, django_capture_on_commit_callbacks
):
    settings.LAMBDA_TASKS_EAGER = True

    di_upload = DICOMImageSetUploadFactory()

    with (
        patch.object(
            DICOMImageSetUpload,
            "start_dicom_import_job",
            side_effect=ClientError(
                error_response={
                    "Error": {"Code": "ValidationError", "Message": "Foo"}
                },
                operation_name="StartDICOMImportJob",
            ),
        ),
        patch.object(
            DICOMImageSetUpload,
            "deidentify_user_uploads",
        ),
        patch.object(
            DICOMImageSetUpload,
            "delete_input_files",
        ) as mock_delete_input_files,
    ):
        with django_capture_on_commit_callbacks(execute=True):
            import_dicom_to_health_imaging(
                dicom_imageset_upload_pk=di_upload.pk
            )

    di_upload.refresh_from_db()
    assert di_upload.status == DICOMImageSetUploadStatusChoices.FAILED
    assert di_upload.error_message == SystemErrorMessages.UNEXPECTED_ERROR
    mock_delete_input_files.assert_called_once()


@pytest.mark.django_db
def test_start_dicom_import_job_sets_error_message_when_deid_fails(
    settings, django_capture_on_commit_callbacks, mocker
):
    settings.LAMBDA_TASKS_EAGER = True

    di_upload = DICOMImageSetUploadFactory()

    mock_qs = mocker.MagicMock()
    mocker.patch.object(
        type(di_upload.user_uploads), "all", return_value=mock_qs
    )

    with (
        patch.object(
            DICOMImageSetUpload, "start_dicom_import_job"
        ) as mocked_import_method,
        patch.object(
            DICOMImageSetUpload,
            "deidentify_user_uploads",
            side_effect=RejectedDICOMFileError(justification="Foo"),
        ),
        patch.object(
            DICOMImageSetUpload,
            "delete_input_files",
        ) as mocked_delete_input_files,
    ):
        with django_capture_on_commit_callbacks(execute=True):
            import_dicom_to_health_imaging(
                dicom_imageset_upload_pk=di_upload.pk
            )
        # start_dicom_import_job does not get called
        mocked_import_method.assert_not_called()
        mocked_delete_input_files.assert_called_once()
        mock_qs.delete.assert_called_once()

    di_upload.refresh_from_db()
    # upload gets marked as failed
    assert di_upload.status == DICOMImageSetUploadStatusChoices.FAILED
    assert di_upload.error_message == "Foo"


def import_job_summary(*, di_upload, **kwargs):
    job_summary_data = {
        "jobId": "381d850256f30b24358c0a3d9e389670",
        "datastoreId": "bbc4f3cccbae4095a34170fddc19b13d",
        "inputS3Uri": f"s3://healthimaging/inputs/{di_upload.pk}/",
        "outputS3Uri": "s3://healthimaging/logs/bbc4f3cccbae4095a34170fddc19b13d-DicomImport-3d8e036cc21a83e10bbb98c9d29258a5/",
        "successOutputS3Uri": "s3://healthimaging/logs/bbc4f3cccbae4095a34170fddc19b13d-DicomImport-3d8e036cc21a83e10bbb98c9d29258a5/SUCCESS/",
        "failureOutputS3Uri": "s3://healthimaging/logs/bbc4f3cccbae4095a34170fddc19b13d-DicomImport-3d8e036cc21a83e10bbb98c9d29258a5/FAILURE/",
        "numberOfScannedFiles": 1,
        "numberOfImportedFiles": 1,
        "numberOfFilesWithCustomerError": 0,
        "numberOfFilesWithServerError": 0,
        "numberOfGeneratedImageSets": 1,
        "imageSetsSummary": [
            {
                "imageSetId": "e616d1f717da6f80fed6271ad184b7f0",
                "imageSetVersion": 1,
                "isPrimary": True,
                "numberOfMatchedSOPInstances": 1,
            }
        ],
    }
    job_summary_data.update(kwargs)
    return JobSummary(**job_summary_data)


@pytest.mark.django_db
def test_handle_health_imaging_import_job_event_completed_and_valid(
    django_capture_on_commit_callbacks, mocker
):
    di_upload = DICOMImageSetUploadFactory(
        status=DICOMImageSetUploadStatusChoices.STARTED
    )
    job_event = {
        "jobName": di_upload._import_job_name,
        "jobStatus": "COMPLETED",
    }
    mocker.patch.object(
        DICOMImageSetUpload,
        "get_job_summary",
        return_value=import_job_summary(di_upload=di_upload),
    )
    mock_convert_image_set_to_internal = mocker.patch.object(
        DICOMImageSetUpload, "convert_image_set_to_internal"
    )
    mock_delete_input_files = mocker.patch.object(
        DICOMImageSetUpload, "delete_input_files"
    )

    with django_capture_on_commit_callbacks(execute=True):
        handle_health_imaging_import_job_event(
            event=job_event,
        )
    di_upload.refresh_from_db()

    mock_convert_image_set_to_internal.assert_called_once()
    mock_delete_input_files.assert_called_once()
    assert di_upload.status == DICOMImageSetUploadStatusChoices.COMPLETED


@pytest.mark.django_db
def test_handle_health_imaging_import_job_event_failed_status(
    settings, django_capture_on_commit_callbacks, mocker
):
    settings.LAMBDA_TASKS_EAGER = True

    di_upload = DICOMImageSetUploadFactory(
        status=DICOMImageSetUploadStatusChoices.STARTED
    )
    job_event = {
        "jobName": di_upload._import_job_name,
        "jobStatus": "FAILED",
    }
    mocker.patch.object(
        DICOMImageSetUpload,
        "get_job_summary",
        return_value=import_job_summary(di_upload=di_upload),
    )
    mock_delete_input_files = mocker.patch.object(
        DICOMImageSetUpload, "delete_input_files"
    )

    with django_capture_on_commit_callbacks(execute=True):
        handle_health_imaging_import_job_event(
            event=job_event,
        )
    di_upload.refresh_from_db()

    mock_delete_input_files.assert_called_once()
    assert di_upload.status == DICOMImageSetUploadStatusChoices.FAILED
    assert di_upload.error_message == SystemErrorMessages.UNEXPECTED_ERROR


@pytest.mark.django_db
def test_handle_health_imaging_import_job_event_invalid_status(
    settings, django_capture_on_commit_callbacks, mocker
):
    settings.LAMBDA_TASKS_EAGER = True

    di_upload = DICOMImageSetUploadFactory(
        status=DICOMImageSetUploadStatusChoices.STARTED
    )
    job_event = {
        "jobName": di_upload._import_job_name,
        "jobStatus": "IN_PROGRESS",
    }
    mocker.patch.object(
        DICOMImageSetUpload,
        "get_job_summary",
        return_value=import_job_summary(di_upload=di_upload),
    )
    mock_delete_input_files = mocker.patch.object(
        DICOMImageSetUpload, "delete_input_files"
    )

    with django_capture_on_commit_callbacks(execute=True):
        handle_health_imaging_import_job_event(
            event=job_event,
        )
    di_upload.refresh_from_db()

    mock_delete_input_files.assert_called_once()
    assert di_upload.status == DICOMImageSetUploadStatusChoices.FAILED
    assert di_upload.error_message == SystemErrorMessages.UNEXPECTED_ERROR


@pytest.mark.django_db
def test_handle_health_imaging_import_job_event_invalid_import(
    settings, django_capture_on_commit_callbacks, mocker
):
    settings.LAMBDA_TASKS_EAGER = True

    di_upload = DICOMImageSetUploadFactory(
        status=DICOMImageSetUploadStatusChoices.STARTED
    )
    job_event = {
        "jobName": di_upload._import_job_name,
        "jobStatus": "COMPLETED",
    }
    mocker.patch.object(
        DICOMImageSetUpload,
        "get_job_summary",
        return_value=import_job_summary(
            di_upload=di_upload,
            **{
                "numberOfScannedFiles": 1,
                "numberOfImportedFiles": 0,
                "numberOfFilesWithCustomerError": 1,
                "numberOfFilesWithServerError": 0,
                "numberOfGeneratedImageSets": 0,
                "imageSetsSummary": [],
            },
        ),
    )
    mock_delete_input_files = mocker.patch.object(
        DICOMImageSetUpload, "delete_input_files"
    )

    with django_capture_on_commit_callbacks(execute=True):
        handle_health_imaging_import_job_event(
            event=job_event,
        )
    di_upload.refresh_from_db()

    mock_delete_input_files.assert_called_once()
    assert di_upload.status == DICOMImageSetUploadStatusChoices.FAILED
    assert di_upload.error_message == SystemErrorMessages.UNEXPECTED_ERROR


@pytest.mark.django_db
def test_handle_health_imaging_import_job_event_marks_job_as_failed_on_validation_fail(
    settings,
    django_capture_on_commit_callbacks,
    mocker,
):
    settings.LAMBDA_TASKS_EAGER = True

    obj = AlgorithmJobFactory(time_limit=10)
    ci = ComponentInterfaceFactory(kind=InterfaceKindChoices.DICOM_IMAGE_SET)
    di_upload = DICOMImageSetUploadFactory(
        status=DICOMImageSetUploadStatusChoices.STARTED,
        linked_object=obj,
        linked_socket_pk=ci.pk,
    )
    import_job_event = {
        "jobName": di_upload._import_job_name,
        "jobStatus": "FAILED",
    }
    mocker.patch.object(
        DICOMImageSetUpload,
        "get_job_summary",
        return_value=import_job_summary(di_upload=di_upload),
    )
    mock_delete_input_files = mocker.patch.object(
        DICOMImageSetUpload, "delete_input_files"
    )

    with django_capture_on_commit_callbacks(execute=True):
        handle_health_imaging_import_job_event(
            event=import_job_event,
        )
    di_upload.refresh_from_db()
    obj.refresh_from_db()

    mock_delete_input_files.assert_called_once()
    assert di_upload.status == DICOMImageSetUploadStatusChoices.FAILED
    assert (
        di_upload.error_message
        == f"Image validation for socket {ci.title} failed with error: {SystemErrorMessages.UNEXPECTED_ERROR}"
    )
    assert ComponentInterfaceValue.objects.filter(interface=ci).count() == 0
    assert obj.status == obj.CANCELLED
    assert obj.error_message == "One or more of the inputs failed validation."
    assert SystemErrorMessages.UNEXPECTED_ERROR in str(
        obj.detailed_error_message
    )


@pytest.mark.django_db
def test_check_size_and_build_images_standard_below_threshold(
    settings, mocker
):
    settings.CASES_LARGE_IMAGE_SIZE_THRESHOLD = 100

    session = RawImageUploadSessionFactory(
        status=RawImageUploadSession.REQUEUED
    )
    mocker.patch.object(
        RawImageUploadSession,
        "user_uploads_size",
        new_callable=mocker.PropertyMock,
        return_value=100,
    )

    standard_build = mocker.patch(
        "grandchallenge.cases.tasks.build_images.execute_on_commit"
    )
    large_build = mocker.patch(
        "grandchallenge.cases.tasks.build_large_images.execute_on_commit"
    )

    check_size_and_build_images(
        upload_session_pk=session.pk,
        linked_app_label=None,
        linked_model_name=None,
        linked_object_pk=None,
        linked_interface_slug=None,
        linked_task=None,
    )

    standard_build.assert_called_once_with(
        upload_session_pk=session.pk,
        linked_app_label=None,
        linked_model_name=None,
        linked_object_pk=None,
        linked_interface_slug=None,
        linked_task=None,
    )
    large_build.assert_not_called()


@pytest.mark.django_db
def test_check_size_and_build_images_large_above_threshold(settings, mocker):
    settings.CASES_LARGE_IMAGE_SIZE_THRESHOLD = 100

    session = RawImageUploadSessionFactory(
        status=RawImageUploadSession.REQUEUED
    )
    mocker.patch.object(
        RawImageUploadSession,
        "user_uploads_size",
        new_callable=mocker.PropertyMock,
        return_value=101,
    )

    standard_build = mocker.patch(
        "grandchallenge.cases.tasks.build_images.execute_on_commit"
    )
    large_build = mocker.patch(
        "grandchallenge.cases.tasks.build_large_images.execute_on_commit"
    )

    check_size_and_build_images(
        upload_session_pk=session.pk,
        linked_app_label=None,
        linked_model_name=None,
        linked_object_pk=None,
        linked_interface_slug=None,
        linked_task=None,
    )

    large_build.assert_called_once_with(
        upload_session_pk=session.pk,
        linked_app_label=None,
        linked_model_name=None,
        linked_object_pk=None,
        linked_interface_slug=None,
        linked_task=None,
    )
    standard_build.assert_not_called()


@pytest.mark.django_db
def test_check_size_and_build_images_noop_when_not_requeued(settings, mocker):
    settings.CASES_LARGE_IMAGE_SIZE_THRESHOLD = 100

    session = RawImageUploadSessionFactory(
        status=RawImageUploadSession.PENDING
    )
    mocker.patch.object(
        RawImageUploadSession,
        "user_uploads_size",
        new_callable=mocker.PropertyMock,
        return_value=101,
    )

    standard_build = mocker.patch(
        "grandchallenge.cases.tasks.build_images.execute_on_commit"
    )
    large_build = mocker.patch(
        "grandchallenge.cases.tasks.build_large_images.execute_on_commit"
    )

    check_size_and_build_images(
        upload_session_pk=session.pk,
        linked_app_label=None,
        linked_model_name=None,
        linked_object_pk=None,
        linked_interface_slug=None,
        linked_task=None,
    )

    standard_build.assert_not_called()
    large_build.assert_not_called()


@pytest.mark.django_db
def test_build_images_delegates_to_build(mocker):
    session = RawImageUploadSessionFactory()

    inner_build = mocker.patch("grandchallenge.cases.tasks._build_images")

    build_images(
        upload_session_pk=session.pk,
        linked_app_label=None,
        linked_model_name=None,
        linked_object_pk=None,
        linked_interface_slug=None,
        linked_task=None,
    )

    inner_build.assert_called_once_with(
        upload_session_pk=session.pk,
        linked_app_label=None,
        linked_model_name=None,
        linked_object_pk=None,
        linked_interface_slug=None,
        linked_task=None,
    )


@pytest.mark.django_db
def test_build_large_images_delegates_to_build(mocker):
    session = RawImageUploadSessionFactory()

    inner_build = mocker.patch("grandchallenge.cases.tasks._build_images")

    build_large_images(
        upload_session_pk=session.pk,
        linked_app_label=None,
        linked_model_name=None,
        linked_object_pk=None,
        linked_interface_slug=None,
        linked_task=None,
    )

    inner_build.assert_called_once_with(
        upload_session_pk=session.pk,
        linked_app_label=None,
        linked_model_name=None,
        linked_object_pk=None,
        linked_interface_slug=None,
        linked_task=None,
    )


@pytest.mark.django_db
def test_process_images_enqueues_router_task(mocker):
    session = RawImageUploadSessionFactory(
        status=RawImageUploadSession.PENDING
    )

    router = mocker.patch(
        "grandchallenge.cases.tasks.check_size_and_build_images.execute_on_commit"
    )

    session.process_images()

    router.assert_called_once_with(
        upload_session_pk=session.pk,
        linked_app_label=None,
        linked_model_name=None,
        linked_object_pk=None,
        linked_interface_slug=None,
        linked_task=None,
    )
