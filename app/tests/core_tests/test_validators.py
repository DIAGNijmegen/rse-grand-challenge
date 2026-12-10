import uuid

import pytest
from django.core.files.base import ContentFile
from django.db.models.fields.files import FieldFile
from storages.backends.s3boto3 import S3Boto3StorageFile

from grandchallenge.core.storage import private_s3_storage
from grandchallenge.core.validators import get_file_mimetype


@pytest.fixture
def s3_field_file(*, monkeypatch):
    names = []

    def _create(*, content: bytes) -> FieldFile:
        name = private_s3_storage.save(
            f"test_validators/{uuid.uuid4()}.bin", ContentFile(content)
        )
        names.append(name)

        class Field:
            storage = private_s3_storage

        return FieldFile(instance=None, field=Field(), name=name)

    def _forbid_download(*args, **kwargs):
        raise AssertionError("The whole object must not be downloaded")

    # S3File downloads the object lazily when its file property is accessed
    monkeypatch.setattr(S3Boto3StorageFile, "file", property(_forbid_download))

    yield _create

    for name in names:
        private_s3_storage.delete(name)


@pytest.mark.parametrize(
    "content,expected",
    (
        (b"a short string\n", "text/plain"),
        (b"a,b\n1,2\n" * 1_000_000, "text/plain"),
        (b"PK\x03\x04" + b"\x00" * 10_000_000, "application/zip"),
        (b"", "application/x-empty"),
    ),
)
def test_get_file_mimetype_s3_does_not_download(
    *, s3_field_file, content, expected
):
    field_file = s3_field_file(content=content)

    mimetype = get_file_mimetype(field_file)

    assert mimetype == expected
