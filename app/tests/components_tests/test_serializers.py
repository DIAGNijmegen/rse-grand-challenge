from contextlib import nullcontext
from types import MappingProxyType

import pytest
from guardian.shortcuts import assign_perm
from rest_framework.exceptions import ValidationError

from grandchallenge.cases.models import RawImageUploadSession
from grandchallenge.components.models import (
    ComponentInterfaceValue,
    InterfaceKindChoices,
    InterfaceKinds,
)
from grandchallenge.components.serializers import (
    ComponentInterfaceValuePostSerializer,
    ComponentInterfaceValueSerializer,
    convert_deserialized_civ_data,
)
from grandchallenge.reader_studies.models import (
    ANSWER_TYPE_TO_INTERFACE_KIND_MAP,
    AnswerType,
)
from tests.cases_tests.factories import (
    DICOMImageSetFactory,
    RawImageUploadSessionFactory,
)
from tests.components_tests.factories import (
    ComponentInterfaceFactory,
    ComponentInterfaceValueFactory,
)
from tests.factories import ImageFactory, UploadSessionFactory, UserFactory
from tests.uploads_tests.factories import UserUploadFactory

TEST_DATA = MappingProxyType(
    {
        "STR": "test",
        "INT": 12345,
        "BOOL": True,
        "FLT": 1.2,
        "2DBB": {
            "version": {"major": 1, "minor": 0},
            "type": "2D bounding box",
            "name": "test_name",
            "corners": [[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0]],
            "probability": 0.2,
        },
        "M2DB": {
            "type": "Multiple 2D bounding boxes",
            "boxes": [
                {
                    "name": "foo",
                    "corners": [
                        [0, 0, 0],
                        [10, 0, 0],
                        [10, 10, 0],
                        [0, 10, 0],
                    ],
                },
                {
                    "corners": [
                        [0, 0, 0],
                        [10, 0, 0],
                        [10, 20, 0],
                        [0, 20, 0],
                    ],
                    "probability": 0.2,
                },
            ],
            "version": {"major": 1, "minor": 0},
        },
        "DIST": {
            "version": {"major": 1, "minor": 0},
            "type": "Distance measurement",
            "name": "test_name",
            "start": [0, 0, 0],
            "end": [10, 0, 0],
            "probability": 1.0,
        },
        "MDIS": {
            "version": {"major": 1, "minor": 0},
            "type": "Multiple distance measurements",
            "name": "test_name",
            "lines": [
                {"name": "segment1", "start": [0, 0, 0], "end": [10, 0, 0]},
                {"start": [0, 0, 0], "end": [10, 0, 0], "probability": 0.5},
            ],
        },
        "POIN": {
            "version": {"major": 1, "minor": 0},
            "type": "Point",
            "name": "test_name",
            "point": [0, 0, 0],
            "probability": 0.41,
        },
        "MPOI": {
            "version": {"major": 1, "minor": 0},
            "type": "Multiple points",
            "name": "test_name",
            "points": [
                {"point": [0, 0, 0]},
                {"point": [0, 0, 0], "probability": 0.2},
            ],
        },
        "POLY": {
            "version": {"major": 1, "minor": 0},
            "type": "Polygon",
            "name": "test_name",
            "seed_point": [0, 0, 0],
            "path_points": [[0, 0, 0], [0, 0, 0]],
            "sub_type": "poly",
            "groups": ["a", "b"],
            "probability": 0.3,
        },
        "MPOL": {
            "version": {"major": 1, "minor": 0},
            "type": "Multiple polygons",
            "name": "test_name",
            "polygons": [
                {
                    "name": "test_name",
                    "seed_point": [0, 0, 0],
                    "path_points": [[0, 0, 0], [0, 0, 0]],
                    "sub_type": "poly",
                    "groups": ["a", "b"],
                },
                {
                    "name": "test_name",
                    "seed_point": [0, 0, 0],
                    "path_points": [[0, 0, 0], [0, 0, 0]],
                    "sub_type": "poly",
                    "groups": ["a", "b"],
                    "probability": 0.54,
                },
            ],
        },
        "LINE": {
            "version": {"major": 1, "minor": 0},
            "type": "Line",
            "name": "test_name",
            "seed_points": [[0, 0, 0], [0, 0, 0]],
            "path_point_lists": [
                [[0, 0, 0], [0, 0, 0]],
                [[1, 1, 1], [1, 1, 1]],
            ],
            "probability": 0.3,
        },
        "MLIN": {
            "version": {"major": 1, "minor": 0},
            "type": "Multiple lines",
            "name": "test_name",
            "lines": [
                {
                    "name": "test_name",
                    "seed_points": [[0, 0, 0], [0, 0, 0]],
                    "path_point_lists": [
                        [[0, 0, 0], [0, 0, 0]],
                        [[1, 1, 1], [1, 1, 1]],
                    ],
                    "probability": 0.54,
                },
                {
                    "name": "test_name",
                    "seed_points": [[0, 0, 0], [0, 0, 0]],
                    "path_point_lists": [
                        [[0, 0, 0], [0, 0, 0]],
                        [[1, 1, 1], [1, 1, 1]],
                    ],
                    "probability": 0.54,
                },
            ],
        },
        "ANGL": {
            "version": {"major": 1, "minor": 0},
            "type": "Angle",
            "name": "test_name",
            "lines": [
                [[0, 0, 0], [0, 0, 0]],
                [[1, 1, 1], [1, 1, 1]],
            ],
            "probability": 0.3,
        },
        "MANG": {
            "version": {"major": 1, "minor": 0},
            "type": "Multiple angles",
            "name": "test_name",
            "angles": [
                {
                    "name": "test_name",
                    "lines": [
                        [[0, 0, 0], [0, 0, 0]],
                        [[1, 1, 1], [1, 1, 1]],
                    ],
                    "probability": 0.54,
                },
                {
                    "name": "test_name",
                    "lines": [
                        [[0, 0, 0], [0, 0, 0]],
                        [[1, 1, 1], [1, 1, 1]],
                    ],
                    "probability": 0.54,
                },
            ],
        },
        "ELLI": {
            "version": {"major": 1, "minor": 0},
            "type": "Ellipse",
            "name": "test_name",
            "major_axis": [[0, 0, 0], [0, 0, 0]],
            "minor_axis": [[1, 1, 1], [1, 1, 1]],
            "probability": 0.3,
        },
        "MELL": {
            "version": {"major": 1, "minor": 0},
            "type": "Multiple ellipses",
            "name": "test_name",
            "ellipses": [
                {
                    "name": "test_name",
                    "major_axis": [[0, 0, 0], [0, 0, 0]],
                    "minor_axis": [[1, 1, 1], [1, 1, 1]],
                    "probability": 0.54,
                },
                {
                    "name": "test_name",
                    "major_axis": [[0, 0, 0], [0, 0, 0]],
                    "minor_axis": [[1, 1, 1], [1, 1, 1]],
                    "probability": 0.54,
                },
            ],
        },
        "3ANG": {
            "version": {"major": 1, "minor": 0},
            "name": "Some annotation",
            "type": "Three-point angle",
            "angle": [
                [78.29, -17.14, 76.82],
                [76.801, -57.62, 84.43],
                [77.10, -18.97, 115.48],
            ],
            "probability": 0.92,
        },
        "M3AN": {
            "version": {"major": 1, "minor": 0},
            "name": "Some annotations",
            "type": "Multiple three-point angles",
            "angles": [
                {
                    "name": "Annotation 1",
                    "type": "Three-point angle",
                    "angle": [
                        [78.29, -17.14, 76.82],
                        [76.801, -57.62, 84.43],
                        [77.10, -18.97, 115.48],
                    ],
                    "probability": 0.92,
                },
                {
                    "name": "Annotation 2",
                    "type": "Three-point angle",
                    "angle": [
                        [78.29, -17.14, 76.82],
                        [76.801, -57.62, 84.43],
                        [77.10, -18.97, 115.48],
                    ],
                    "probability": 0.92,
                },
            ],
        },
    }
)


def test_civ_post_validate_provided_fields():
    with pytest.raises(
        ValidationError, match="An interface must be specified"
    ):
        ComponentInterfaceValuePostSerializer._validate_provided_fields(
            attrs={}
        )

    with pytest.raises(
        ValidationError,
        match="You must provide at least one of",
    ):
        ComponentInterfaceValuePostSerializer._validate_provided_fields(
            attrs={"interface": "my-socket"}
        )

    payload_empty = {
        "interface": "my-socket",
        "file": None,
        "image": None,
        "image_name": None,
        "upload_session": None,
        "user_upload": None,
        "user_uploads": None,
        "value": None,
    }

    # All None values is valid
    with nullcontext():
        ComponentInterfaceValuePostSerializer._validate_provided_fields(
            attrs=payload_empty
        )

    values = [
        {"file": "https://some-api-url/"},
        {"image": "https://some-api-url/"},
        {"upload_session": "https://some-api-url/"},
        {"user_upload": "https://some-api-url/"},
        {"image_name": "foobar", "user_uploads": ["https://some-api-url/"]},
        {"value": 42},
    ]

    for value in values:
        payload = {**payload_empty, **value}

        # providing one value is valid
        with nullcontext():
            ComponentInterfaceValuePostSerializer._validate_provided_fields(
                attrs=payload
            )

        # providing multiple values is invalid
        other_values = values.copy()
        other_values.remove(value)
        for other_value in other_values:
            with pytest.raises(
                ValidationError, match="You can only provide one of"
            ):
                ComponentInterfaceValuePostSerializer._validate_provided_fields(
                    attrs={**payload, **other_value}
                )


@pytest.mark.django_db
def test_civ_post_objects_do_not_exist():
    payload = {
        "interface": "interface-does-not-exist",
        "value": "dummy",
    }
    error_message = "Object with slug=interface-does-not-exist does not exist."

    serializer = ComponentInterfaceValuePostSerializer(data=payload)

    assert not serializer.is_valid()
    assert error_message in str(serializer.errors)


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.json)
def test_civ_post_value_validation(kind):
    interface = ComponentInterfaceFactory(kind=kind)

    for test in TEST_DATA:
        payload = {
            "interface": interface.slug,
            "file": None,
            "image": None,
            "image_name": None,
            "upload_session": None,
            "user_upload": None,
            "user_uploads": None,
            "value": TEST_DATA[test],
        }

        serializer = ComponentInterfaceValuePostSerializer(data=payload)

        assert serializer.is_valid() == (
            kind == test
            or (
                # Ints are valid for float types
                kind == "FLT"
                and test == "INT"
            )
            or (
                # Strings are valid for multiple choice types
                kind == "CHOI"
                and test == "STR"
            )
            or (
                # All test data are valid for json type
                kind
                == "JSON"
            )
        )
        if not serializer.is_valid():
            assert "JSON does not fulfill schema: " in str(
                serializer.errors["__all__"][0]
            )


ANNOTATION_INTERFACE_KIND_LIST = set(
    sum(
        map(
            ANSWER_TYPE_TO_INTERFACE_KIND_MAP.get,
            AnswerType.get_annotation_types(),
        ),
        start=[],
    )
) & set(InterfaceKinds.json)


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ANNOTATION_INTERFACE_KIND_LIST)
def test_civ_allows_view_plane_value(kind):
    interface = ComponentInterfaceFactory(kind=kind)
    view_plane = [[1.2, 3.4, 5.6], [10.1, 20.1, 30.1]]

    multi_group_names = {
        InterfaceKindChoices.MULTIPLE_TWO_D_BOUNDING_BOXES: "boxes",
        InterfaceKindChoices.MULTIPLE_DISTANCE_MEASUREMENTS: "lines",
        InterfaceKindChoices.MULTIPLE_POINTS: "points",
        InterfaceKindChoices.MULTIPLE_POLYGONS: "polygons",
        InterfaceKindChoices.MULTIPLE_LINES: "lines",
        InterfaceKindChoices.MULTIPLE_ANGLES: "angles",
        InterfaceKindChoices.MULTIPLE_ELLIPSES: "ellipses",
        InterfaceKindChoices.MULTIPLE_THREE_POINT_ANGLES: "angles",
    }

    value_data = dict(TEST_DATA[kind])
    if kind in multi_group_names:
        for item in value_data[multi_group_names[kind]]:
            item["view_plane"] = view_plane
    else:
        value_data["view_plane"] = view_plane

    payload = {
        "interface": interface.slug,
        "file": None,
        "image": None,
        "image_name": None,
        "upload_session": None,
        "user_upload": None,
        "user_uploads": None,
        "value": value_data,
    }

    serializer = ComponentInterfaceValuePostSerializer(data=payload)
    assert serializer.is_valid()


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.json)
def test_civ_post_value_required_validation(kind):
    interface = ComponentInterfaceFactory(
        kind=kind,
        store_in_database=True,
    )

    for kwargs in [
        {"image": ""},
        {"user_upload": ""},
        {"upload_session": ""},
        {"image_name": "foo", "user_uploads": []},
    ]:
        payload = {"interface": interface.slug, **kwargs}

        serializer = ComponentInterfaceValuePostSerializer(data=payload)

        assert not serializer.is_valid()
        assert (
            f"value is required for interface kind {kind}"
            in serializer.errors["non_field_errors"]
        )


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.json)
def test_civ_post_file_or_user_upload_required_validation(kind):
    interface = ComponentInterfaceFactory(
        kind=kind,
        store_in_database=False,
    )

    for kwargs in [
        {"image": ""},
        {"value": "foo"},
        {"upload_session": ""},
        {"image_name": "foo", "user_uploads": []},
    ]:
        payload = {"interface": interface.slug, **kwargs}

        serializer = ComponentInterfaceValuePostSerializer(data=payload)

        assert not serializer.is_valid()
        assert (
            f"user_upload or file is required for interface kind {kind}"
            in serializer.errors["non_field_errors"]
        )


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.json)
def test_civ_post_user_upload_permission_validation(kind, request):
    user = UserFactory()
    interface = ComponentInterfaceFactory(
        kind=kind,
        store_in_database=False,
    )
    upload = UserUploadFactory()
    payload = {
        "interface": interface.slug,
        "user_upload": upload.api_url,
    }
    request.user = user

    serializer = ComponentInterfaceValuePostSerializer(
        data=payload, context={"request": request}
    )

    assert not serializer.is_valid()
    assert (
        "Invalid hyperlink - Object does not exist"
        in serializer.errors["user_upload"][0]
    )


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.json)
def test_civ_post_user_upload_valid(kind, request):
    interface = ComponentInterfaceFactory(
        kind=kind,
        store_in_database=False,
    )
    upload = UserUploadFactory()
    payload = {
        "interface": interface.slug,
        "file": None,
        "image": None,
        "image_name": None,
        "upload_session": None,
        "user_upload": upload.api_url,
        "user_uploads": None,
        "value": None,
    }
    request.user = upload.creator

    serializer = ComponentInterfaceValuePostSerializer(
        data=payload, context={"request": request}
    )

    assert serializer.is_valid()


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.panimg)
def test_civ_post_image_or_upload_required_validation(kind):
    interface = ComponentInterfaceFactory(kind=kind)

    for kwargs in [
        {"value": "foo"},
        {"upload_session": ""},
        {"user_uploads": []},
        {"image_name": "foo", "user_uploads": []},
    ]:
        payload = {"interface": interface.slug, **kwargs}

        serializer = ComponentInterfaceValuePostSerializer(data=payload)

        assert not serializer.is_valid()
        assert (
            f"upload_session, user_uploads or image are required for interface kind {kind}"
            in serializer.errors["non_field_errors"]
        )


@pytest.mark.django_db
def test_civ_post_dicom_image_or_upload_required_validation(request):
    interface = ComponentInterfaceFactory(
        kind=InterfaceKindChoices.DICOM_IMAGE_SET
    )

    for kwargs in [
        {"value": "foo"},
        {"user_upload": ""},
        {"upload_session": ""},
    ]:
        payload = {"interface": interface.slug, **kwargs}

        serializer = ComponentInterfaceValuePostSerializer(data=payload)

        assert not serializer.is_valid()
        assert (
            f"either user_uploads with image_name, or image are required for interface kind {interface.kind}"
            in serializer.errors["non_field_errors"]
        )

    payload = {"interface": interface.slug, "image_name": "foobar"}

    serializer = ComponentInterfaceValuePostSerializer(data=payload)

    assert not serializer.is_valid()
    assert (
        f"either user_uploads with image_name, or image are required for interface kind {interface.kind}"
        in serializer.errors["non_field_errors"]
    )

    upload = UserUploadFactory()
    payload = {"interface": interface.slug, "user_uploads": [upload.api_url]}
    request.user = upload.creator

    serializer = ComponentInterfaceValuePostSerializer(
        data=payload, context={"request": request}
    )

    assert not serializer.is_valid()
    assert (
        f"either user_uploads with image_name, or image are required for interface kind {interface.kind}"
        in serializer.errors["non_field_errors"]
    )


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.image)
def test_civ_post_image_permission_validation(kind, request):
    user = UserFactory()
    image = ImageFactory()
    interface = ComponentInterfaceFactory(kind=kind)
    payload = {"interface": interface.slug, "image": image.api_url}
    request.user = user

    serializer = ComponentInterfaceValuePostSerializer(
        data=payload, context={"request": request}
    )

    assert not serializer.is_valid()
    assert (
        "Invalid hyperlink - Object does not exist"
        in serializer.errors["image"][0]
    )


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.panimg)
def test_civ_post_upload_session_permission_validation(kind, request):
    user = UserFactory()
    upload = UploadSessionFactory()
    interface = ComponentInterfaceFactory(kind=kind)
    payload = {"interface": interface.slug, "upload_session": upload.api_url}
    request.user = user

    serializer = ComponentInterfaceValuePostSerializer(
        data=payload, context={"request": request}
    )

    assert not serializer.is_valid()
    assert (
        "Invalid hyperlink - Object does not exist"
        in serializer.errors["upload_session"][0]
    )


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.image)
def test_civ_post_user_uploads_permission_validation(request, kind):
    user = UserFactory()
    uploads = UserUploadFactory.create_batch(2)
    interface = ComponentInterfaceFactory(kind=kind)
    payload = {
        "interface": interface.slug,
        "user_uploads": [upload.api_url for upload in uploads],
    }
    request.user = user

    serializer = ComponentInterfaceValuePostSerializer(
        data=payload, context={"request": request}
    )

    assert not serializer.is_valid()
    assert (
        "Invalid hyperlink - Object does not exist"
        in serializer.errors["user_uploads"][0]
    )


@pytest.mark.django_db
def test_civ_post_dicom_image_name_empty_value_invalid():
    interface = ComponentInterfaceFactory(
        kind=InterfaceKindChoices.DICOM_IMAGE_SET
    )

    payload = {
        "interface": interface.slug,
        "image_name": "",
    }

    serializer = ComponentInterfaceValuePostSerializer(data=payload)

    assert not serializer.is_valid()
    assert "This field may not be blank." in serializer.errors["image_name"]


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.image)
def test_civ_post_user_uploads_empty_value_invalid(kind):
    interface = ComponentInterfaceFactory(kind=kind)

    payload = {
        "interface": interface.slug,
        "user_uploads": [""],
    }

    serializer = ComponentInterfaceValuePostSerializer(data=payload)

    assert not serializer.is_valid()
    assert (
        "Invalid hyperlink - No URL match."
        in serializer.errors["user_uploads"]
    )

    payload = {
        "interface": interface.slug,
        "image_name": "",
        "user_uploads": [None],
    }

    serializer = ComponentInterfaceValuePostSerializer(data=payload)

    assert not serializer.is_valid()
    assert (
        "Incorrect type. Expected URL string, received NoneType."
        in serializer.errors["user_uploads"]
    )


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.image)
def test_civ_post_image_not_ready_validation(kind, request):
    user = UserFactory()
    upload = UploadSessionFactory(
        status=RawImageUploadSession.REQUEUED, creator=user
    )
    interface = ComponentInterfaceFactory(kind=kind)
    payload = {"interface": interface.slug, "upload_session": upload.api_url}
    request.user = user

    serializer = ComponentInterfaceValuePostSerializer(
        data=payload, context={"request": request}
    )

    assert not serializer.is_valid()
    assert (
        "Invalid hyperlink - Object does not exist"
        in serializer.errors["upload_session"][0]
    )


@pytest.mark.django_db
def test_civ_post_dicom_image_valid(request):
    user = UserFactory()
    dicom_image_set = DICOMImageSetFactory()
    image = ImageFactory(dicom_image_set=dicom_image_set)
    assign_perm("view_image", user, image)
    interface = ComponentInterfaceFactory(
        kind=InterfaceKindChoices.DICOM_IMAGE_SET
    )
    payload = {
        "interface": interface.slug,
        "file": None,
        "image": image.api_url,
        "image_name": None,
        "upload_session": None,
        "user_upload": None,
        "user_uploads": None,
        "value": None,
    }
    request.user = user

    serializer = ComponentInterfaceValuePostSerializer(
        data=payload, context={"request": request}
    )

    assert serializer.is_valid()


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.panimg)
def test_civ_post_panimg_image_valid(kind, request):
    user = UserFactory()
    image = ImageFactory(
        name="foobar", color_space="GRAY", depth=1, timepoints=3
    )
    assign_perm("view_image", user, image)
    interface = ComponentInterfaceFactory(kind=kind)
    payload = {
        "interface": interface.slug,
        "file": None,
        "image": image.api_url,
        "image_name": None,
        "upload_session": None,
        "user_upload": None,
        "user_uploads": None,
        "value": None,
    }
    request.user = user

    serializer = ComponentInterfaceValuePostSerializer(
        data=payload, context={"request": request}
    )

    assert serializer.is_valid(), f"{serializer.errors}"


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.panimg)
def test_civ_post_image_upload_session_valid(kind, request):
    user = UserFactory()
    upload = UploadSessionFactory(
        status=RawImageUploadSession.PENDING, creator=user
    )
    interface = ComponentInterfaceFactory(kind=kind)
    payload = {
        "interface": interface.slug,
        "file": None,
        "image": None,
        "image_name": None,
        "upload_session": upload.api_url,
        "user_upload": None,
        "user_uploads": None,
        "value": None,
    }
    request.user = user

    serializer = ComponentInterfaceValuePostSerializer(
        data=payload, context={"request": request}
    )

    assert serializer.is_valid(), f"{serializer.errors}"


@pytest.mark.django_db
@pytest.mark.parametrize("kind", InterfaceKinds.panimg)
def test_civ_post_panimg_image_upload_valid(request, kind):
    user = UserFactory()
    uploads = UserUploadFactory.create_batch(2, creator=user)
    uploads[1].filename += "a"
    uploads[1].save()
    interface = ComponentInterfaceFactory(kind=kind)
    payload = {
        "interface": interface.slug,
        "file": None,
        "image": None,
        "image_name": None,
        "upload_session": None,
        "user_upload": None,
        "user_uploads": [upload.api_url for upload in uploads],
        "value": None,
    }
    request.user = user

    serializer = ComponentInterfaceValuePostSerializer(
        data=payload, context={"request": request}
    )

    assert serializer.is_valid(), f"{serializer.errors}"


@pytest.mark.django_db
def test_civ_post_dicom_image_upload_valid(request):
    user = UserFactory()
    uploads = UserUploadFactory.create_batch(2, creator=user)
    uploads[1].filename += "a"
    uploads[1].save()
    interface = ComponentInterfaceFactory(
        kind=InterfaceKindChoices.DICOM_IMAGE_SET
    )
    payload = {
        "interface": interface.slug,
        "file": None,
        "image": None,
        "image_name": "foo",
        "upload_session": None,
        "user_upload": None,
        "user_uploads": [upload.api_url for upload in uploads],
        "value": None,
    }
    request.user = user

    serializer = ComponentInterfaceValuePostSerializer(
        data=payload, context={"request": request}
    )

    assert serializer.is_valid(), f"{serializer.errors}"


@pytest.mark.django_db
def test_civ_serializer_list_ordering():

    civs = [
        ComponentInterfaceValueFactory(
            interface=ComponentInterfaceFactory(
                kind=InterfaceKindChoices.PANIMG_IMAGE,
                title="B Image Interface",
                store_in_database=False,
            )
        ),
        ComponentInterfaceValueFactory(
            interface=ComponentInterfaceFactory(
                kind=InterfaceKindChoices.PANIMG_IMAGE,
                title="A Image Interface",
                store_in_database=False,
            )
        ),
        ComponentInterfaceValueFactory(
            interface=ComponentInterfaceFactory(
                kind=InterfaceKindChoices.THUMBNAIL_PNG,
                store_in_database=False,
            )
        ),
        ComponentInterfaceValueFactory(
            interface=ComponentInterfaceFactory(
                kind=InterfaceKindChoices.ZIP,
                store_in_database=False,
            )
        ),
        ComponentInterfaceValueFactory(
            interface=ComponentInterfaceFactory(
                kind=InterfaceKindChoices.STRING
            ),
            value="bar",
        ),
        ComponentInterfaceValueFactory(
            interface=ComponentInterfaceFactory(
                kind=InterfaceKindChoices.CHART
            ),
            value="foo",
        ),
    ]

    serializer = ComponentInterfaceValueSerializer(many=True)

    produced_order = serializer.to_representation(
        data=ComponentInterfaceValue.objects.filter(
            pk__in=[civ.pk for civ in civs]
        )
    )

    expected_order = [
        civs[4],
        civs[2],
        civs[5],
        civs[3],
        civs[1],
        civs[0],
    ]

    assert [civ["interface"]["slug"] for civ in produced_order] == [
        civ.interface.slug for civ in expected_order
    ]


def test_civ_serializer_interface_and_socket_key():
    civ = ComponentInterfaceValueFactory.build(
        interface=ComponentInterfaceFactory.build(
            kind=InterfaceKindChoices.PANIMG_IMAGE,
            title="B Image Interface",
            store_in_database=False,
        )
    )
    serializer = ComponentInterfaceValueSerializer(many=True)

    serialized_data = serializer.to_representation(data=[civ])[0]

    assert (
        serialized_data["socket"] == serialized_data["interface"]
    ), "The `socket` alias is required in inputs.json for new algorithms/evaluations while `interface` is still required for algorithms/evaluations based on older templates."


@pytest.mark.django_db
def test_convert_deserialized_civ_data():
    ci_str = ComponentInterfaceFactory(kind=InterfaceKindChoices.STRING)
    ci_img = ComponentInterfaceFactory(kind=InterfaceKindChoices.PANIMG_IMAGE)
    ci_img2 = ComponentInterfaceFactory(kind=InterfaceKindChoices.PANIMG_IMAGE)
    ci_dcm = ComponentInterfaceFactory(
        kind=InterfaceKindChoices.DICOM_IMAGE_SET
    )
    ci_file = ComponentInterfaceFactory(
        kind=InterfaceKindChoices.ANY, store_in_database=False
    )
    us = RawImageUploadSessionFactory()
    uploads = UserUploadFactory.create_batch(2)
    im = ImageFactory()
    data = [
        {"interface": ci_str, "value": "foo"},
        {"interface": ci_img, "image": im},
        {"interface": ci_img2, "upload_session": us},
        {"interface": ci_dcm, "image_name": "a dcm", "user_uploads": uploads},
        {"interface": ci_file, "user_upload": uploads[0]},
    ]

    civ_data_objects = convert_deserialized_civ_data(
        deserialized_civ_data=data
    )

    assert civ_data_objects[0].value == "foo"
    assert civ_data_objects[1].image == im
    assert civ_data_objects[2].upload_session == us
    assert civ_data_objects[3].dicom_upload_with_name.name == "a dcm"
    assert civ_data_objects[3].dicom_upload_with_name.user_uploads == uploads
    assert civ_data_objects[4].user_upload == uploads[0]
