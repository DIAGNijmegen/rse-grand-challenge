import re
import uuid
from functools import cache
from pathlib import Path

import magic
import referencing
import referencing.retrieval
import requests
from botocore.exceptions import ClientError
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.deconstruct import deconstructible
from jsonschema import SchemaError
from jsonschema import ValidationError as JSONValidationError
from jsonschema import validate, validators
from storages.backends.s3boto3 import S3Boto3Storage


@deconstructible
class MimeTypeValidator:
    allowed_types = ()

    def __init__(self, *, allowed_types: tuple[str, ...]):
        self.allowed_types = tuple(x.lower() for x in allowed_types)
        super().__init__()

    def __call__(self, value):
        if isinstance(value, list):
            for v in value:
                self.validate_mimetype(mimetype=get_file_mimetype(v))
        else:
            self.validate_mimetype(mimetype=get_file_mimetype(value))

    def validate_mimetype(self, *, mimetype: str) -> None:
        if mimetype.lower() not in self.allowed_types:
            raise ValidationError(
                f"File of type {mimetype} is not supported. "
                "Allowed types are "
                f'{", ".join(self.allowed_types)}.'
            )

    def __eq__(self, other):
        return isinstance(other, MimeTypeValidator) and set(
            self.allowed_types
        ) == set(other.allowed_types)

    def __ne__(self, other):
        return not (self == other)

    def __hash__(self):
        return hash(MimeTypeValidator) + 7 * hash(self.allowed_types)


@deconstructible
class ExtensionValidator:
    """
    Performs soft validation of the filename. Usage:

        validators=[
            ExtensionValidator(
                allowed_extensions=(
                    '.tar',
                    )
                ),
            ],

    """

    allowed_extensions = ()

    def __init__(self, *, allowed_extensions: tuple[str, ...]):
        self.allowed_extensions = tuple(x.lower() for x in allowed_extensions)
        super().__init__()

    def __call__(self, value):
        if isinstance(value, list):
            for v in value:
                self.validate_filename(filename=v.name)
        else:
            self.validate_filename(filename=value.name)

    def validate_filename(self, *, filename: str) -> None:
        extensions = Path(filename).suffixes
        extension = "".join(extensions).lower()

        if not any(extension.endswith(e) for e in self.allowed_extensions):
            raise ValidationError(
                f"File of type {extension} is not supported."
                " Allowed types are "
                f'{", ".join(self.allowed_extensions)}.'
            )

    def __eq__(self, other):
        return isinstance(other, ExtensionValidator) and set(
            self.allowed_extensions
        ) == set(other.allowed_extensions)

    def __ne__(self, other):
        return not (self == other)

    def __hash__(self):
        return hash(ExtensionValidator) + 7 * hash(self.allowed_extensions)


def mimetype_from_buffer(*, buffer: bytes) -> str:
    mimetype = magic.from_buffer(buffer, mime=True)

    # Zip local file header, empty archive, and spanned archive signatures.
    # libmagic cannot always refine a truncated zip prefix (one without the
    # end-of-central-directory record) to application/zip, so it falls back to
    # application/octet-stream. Detect the signature ourselves in that case.
    zip_signatures = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")

    if mimetype == "application/octet-stream" and buffer[:4] in zip_signatures:
        return "application/zip"

    return mimetype


MIMETYPE_SNIFF_BYTES = 2048


def _read_leading_bytes_s3(*, file) -> bytes:
    # Opening only issues a HEAD request, S3File downloads on first read so
    # use a ranged GET on the underlying object instead
    s3_object = file.storage.open(file.name, "rb").obj

    try:
        response = s3_object.get(Range=f"bytes=0-{MIMETYPE_SNIFF_BYTES - 1}")
    except ClientError as error:
        if error.response["Error"]["Code"] == "InvalidRange":
            # Zero byte object, the range is not satisfiable
            return b""
        else:
            raise

    with response["Body"] as body:
        return body.read()


def _read_leading_bytes(*, file) -> bytes:
    try:
        file.seek(0)
        buffer = file.read(MIMETYPE_SNIFF_BYTES)
        file.seek(0)
    except AttributeError:
        # File not open, so manage that here
        with file.open("rb") as f:
            buffer = f.read(MIMETYPE_SNIFF_BYTES)

    return buffer


def get_file_mimetype(file):
    # Uncommitted files only exist locally, there is nothing in S3 to range read
    is_in_s3 = isinstance(
        getattr(file, "storage", None), S3Boto3Storage
    ) and getattr(file, "_committed", False)

    if is_in_s3:
        buffer = _read_leading_bytes_s3(file=file)
    else:
        buffer = _read_leading_bytes(file=file)

    return mimetype_from_buffer(buffer=buffer)


class JSONSchemaRetrieve:
    """
    A cached retrieve that can be used in referencing.Registry.

    The URIs retrieved are limited to those that match the allowed_regexes.
    """

    def __init__(self, *, allowed_regexes):
        self.allowed_regexes = allowed_regexes

    @staticmethod
    @referencing.retrieval.to_cached_resource()
    def _retrieve_via_requests(uri):
        return requests.get(uri).text

    def __call__(self, uri):
        for regex in self.allowed_regexes:
            if re.fullmatch(regex, uri):
                return self._retrieve_via_requests(uri)
        raise referencing.exceptions.NoSuchResource(uri)


@cache
def get_json_schema_registry():
    retrieve = JSONSchemaRetrieve(
        allowed_regexes=settings.ALLOWED_JSON_SCHEMA_REF_SRC_REGEXES,
    )
    return referencing.Registry(retrieve=retrieve)


@deconstructible
class JSONValidator:
    """Uses jsonschema to validate json fields."""

    schema = None

    def __init__(self, *, schema: dict):
        self.schema = schema
        self.registry = get_json_schema_registry()
        super().__init__()

    def __call__(self, value):
        try:
            validate(value, self.schema, registry=self.registry)
        except JSONValidationError as e:
            raise ValidationError(
                f"JSON does not fulfill schema: instance {e.message.replace(str(e.instance) + ' ', '')}"
            )

    def __eq__(self, other):
        return isinstance(other, JSONValidator) and self.schema == other.schema

    def __ne__(self, other):
        return not (self == other)


@deconstructible
class JSONSchemaValidator:
    """Validates JSON Schema against the latest or defined schema."""

    def __call__(self, value):
        try:
            cls = validators.validator_for(schema=value)
            cls.check_schema(schema=value)
        except SchemaError as e:
            raise ValidationError(f"Invalid schema: {e}")

    def __eq__(self, other):
        return isinstance(other, JSONValidator)

    def __ne__(self, other):
        return not (self == other)


def is_valid_uuid4(value):
    try:
        uuid.UUID(value, version=4)
    except ValueError:
        return False
    return True
