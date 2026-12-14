import os
from types import MappingProxyType

import boto3
from botocore.config import Config
from django.conf import settings
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils.text import get_valid_filename
from guardian.shortcuts import assign_perm

from grandchallenge.core.guardian import (
    GroupObjectPermissionBase,
    UserObjectPermissionBase,
)
from grandchallenge.core.models import UUIDModel
from grandchallenge.core.storage import copy_s3_object
from grandchallenge.core.validators import mimetype_from_buffer
from grandchallenge.subdomains.utils import reverse
from grandchallenge.verifications.models import Verification


def public_media_filepath(instance, filename):
    # TODO used in migration, can be deleted
    if instance.challenge:
        subfolder = os.path.join("challenge", str(instance.challenge.pk))
    else:
        subfolder = "none"

    return os.path.join(
        "f", subfolder, str(instance.pk), get_valid_filename(filename)
    )


_S3_CLIENT_KWARGS = MappingProxyType(
    {
        "endpoint_url": settings.AWS_S3_ENDPOINT_URL,
        "region_name": settings.AWS_S3_REGION_NAME,
    }
)
_UPLOADS_CLIENT = boto3.client("s3", **_S3_CLIENT_KWARGS)
_ACCELERATED_UPLOADS_CLIENT = boto3.client(
    "s3",
    **_S3_CLIENT_KWARGS,
    config=Config(
        s3={
            "use_accelerate_endpoint": settings.UPLOADS_S3_USE_ACCELERATE_ENDPOINT
        }
    ),
)


class UserUpload(UUIDModel):
    class StatusChoices(models.IntegerChoices):
        PENDING = 0, "Pending"
        INITIALIZED = 1, "Initialized"
        COMPLETED = 2, "Completed"
        ABORTED = 3, "Aborted"

    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE
    )
    filename = models.CharField(max_length=128)
    status = models.PositiveSmallIntegerField(
        choices=StatusChoices.choices, default=StatusChoices.PENDING
    )
    s3_upload_id = models.CharField(max_length=192, blank=True)
    mimetype = models.CharField(
        max_length=255, editable=False, default="application/octet-stream"
    )

    class Meta(UUIDModel.Meta):
        pass

    def save(self, *args, **kwargs):
        adding = self._state.adding
        if adding:
            self.create_multipart_upload()

        super().save(*args, **kwargs)

        if adding:
            self.assign_permissions()

    @property
    def title(self):
        return self.filename

    @property
    def _client(self):
        return _UPLOADS_CLIENT

    @property
    def _accelerated_client(self):
        return _ACCELERATED_UPLOADS_CLIENT

    @property
    def bucket(self):
        return settings.UPLOADS_S3_BUCKET_NAME

    @property
    def key(self) -> str:
        # There are several assumptions about the structure of this key
        # elsewhere in the codebase and in clients code
        # First for grouping by the user
        # Second for where the UserUpload pk appears in the key
        # Change with extreme caution
        return f"{self.creators_key_prefix}{self.pk}"

    @property
    def creators_key_prefix(self):
        # Prefix to objects that the user has uploaded
        # Do not change this
        return f"uploads/{self.creator.pk}/"

    @property
    def can_upload_more(self):
        if self.status != self.StatusChoices.INITIALIZED:
            return False

        creator_is_verified = Verification.objects.filter(
            user=self.creator, is_verified=True
        ).exists()

        if creator_is_verified:
            upload_limit = settings.UPLOADS_MAX_SIZE_VERIFIED
        else:
            upload_limit = settings.UPLOADS_MAX_SIZE_UNVERIFIED

        uploaded_size = self.size + self.size_of_creators_completed_uploads

        return uploaded_size < upload_limit

    @property
    def size(self):
        if self.status == self.StatusChoices.INITIALIZED:
            return self.pending_size
        elif self.is_completed:
            return self.completed_size
        else:
            return 0

    @property
    def pending_size(self):
        return sum(p["Size"] for p in self.list_parts())

    @property
    def completed_size(self):
        if not self.is_completed:
            raise RuntimeError("Upload is not completed")

        return self._client.head_object(Bucket=self.bucket, Key=self.key)[
            "ContentLength"
        ]

    @property
    def size_of_creators_completed_uploads(self):
        return sum(u["Size"] for u in self.get_creators_completed_uploads())

    @property
    def is_completed(self):
        return self.status == self.StatusChoices.COMPLETED

    def get_creators_completed_uploads(self):
        paginator = self._client.get_paginator("list_objects_v2")
        objects = []

        for page in paginator.paginate(
            Bucket=self.bucket, Prefix=self.creators_key_prefix
        ):
            objects.extend(page.get("Contents", []))

        return objects

    @property
    def api_url(self) -> str:
        return reverse("api:upload-detail", kwargs={"pk": self.pk})

    def assign_permissions(self):
        assign_perm("view_userupload", self.creator, self)
        assign_perm("change_userupload", self.creator, self)

    @property
    def mimetype_from_file(self):
        if self.status != self.StatusChoices.COMPLETED:
            raise RuntimeError("Cannot get mimetype of incomplete upload")

        response = self._client.head_object(Bucket=self.bucket, Key=self.key)
        object_size = int(response["ContentLength"])

        # 2048 bytes for best results with libmagic
        max_bytes = min(2047, object_size)

        if max_bytes == 0:
            return "application/x-empty"
        else:
            header = self._client.get_object(
                Bucket=self.bucket,
                Key=self.key,
                Range=f"bytes=0-{max_bytes}",
            )["Body"].read()

        return mimetype_from_buffer(buffer=header)

    def create_multipart_upload(self):
        if self.status != self.StatusChoices.PENDING:
            raise RuntimeError("Upload is not pending")

        response = self._client.create_multipart_upload(
            Bucket=settings.UPLOADS_S3_BUCKET_NAME, Key=self.key
        )
        self.s3_upload_id = response["UploadId"]
        self.status = self.StatusChoices.INITIALIZED

    def generate_presigned_urls(self, *, part_numbers):
        return {
            str(part_number): self.generate_presigned_url(
                part_number=part_number
            )
            for part_number in part_numbers
        }

    def generate_presigned_url(self, *, part_number):
        if self.status != self.StatusChoices.INITIALIZED:
            raise RuntimeError("Upload is not initialized")

        return self._accelerated_client.generate_presigned_url(
            "upload_part",
            Params={
                "Bucket": self.bucket,
                "Key": self.key,
                "UploadId": self.s3_upload_id,
                "PartNumber": part_number,
            },
        )

    def list_parts(self):
        if self.status != self.StatusChoices.INITIALIZED:
            raise RuntimeError("Upload is not initialized")

        paginator = self._client.get_paginator("list_parts")
        parts = []

        for page in paginator.paginate(
            Bucket=self.bucket,
            Key=self.key,
            UploadId=self.s3_upload_id,
        ):
            parts.extend(page.get("Parts", []))

        return parts

    def complete_multipart_upload(self, *, parts):
        if self.status != self.StatusChoices.INITIALIZED:
            raise RuntimeError("Upload is not initialized")

        sorted_parts = sorted(
            [
                {
                    "ETag": part["ETag"],
                    "PartNumber": part["PartNumber"],
                }
                for part in parts
            ],
            key=lambda part: part["PartNumber"],
        )

        self._client.complete_multipart_upload(
            Bucket=self.bucket,
            Key=self.key,
            UploadId=self.s3_upload_id,
            MultipartUpload={"Parts": sorted_parts},
        )
        self.status = self.StatusChoices.COMPLETED
        self.mimetype = self.mimetype_from_file

    def abort_multipart_upload(self):
        if self.status != self.StatusChoices.INITIALIZED:
            raise RuntimeError("Upload is not initialized")

        self._client.abort_multipart_upload(
            Bucket=self.bucket, Key=self.key, UploadId=self.s3_upload_id
        )
        self.s3_upload_id = ""
        self.status = self.StatusChoices.ABORTED

    def download_fileobj(self, fileobj):
        if not self.is_completed:
            raise RuntimeError("Upload is not completed")

        return self._client.download_fileobj(
            Bucket=self.bucket, Key=self.key, Fileobj=fileobj
        )

    def copy_object(self, *, to_field, save=True):
        """Copies the object to a Django file field on a model"""
        copy_s3_object(
            to_field=to_field,
            dest_filename=self.filename,
            src_key=self.key,
            src_bucket=self.bucket,
            mimetype=self.mimetype,
            save=save,
        )

    def delete_object(self):
        if not self.is_completed:
            raise RuntimeError("Upload is not completed")

        self._client.delete_object(Bucket=self.bucket, Key=self.key)
        self.status = self.StatusChoices.ABORTED

    def read_object(self):
        obj = self._client.get_object(Bucket=self.bucket, Key=self.key)
        body = obj["Body"]
        return body.read().decode("utf-8")


@receiver(post_delete, sender=UserUpload)
def delete_objects_hook(*_, instance: UserUpload, **__):
    """
    Deletes the objects from storage.

    We use a signal rather than overriding delete() to catch usages of
    bulk_delete.
    """
    if instance.status == UserUpload.StatusChoices.COMPLETED:
        instance.delete_object()
    elif instance.status == UserUpload.StatusChoices.INITIALIZED:
        instance.abort_multipart_upload()


class UserUploadUserObjectPermission(UserObjectPermissionBase):
    allowed_permissions = frozenset({"change_userupload", "view_userupload"})

    content_object = models.ForeignKey(UserUpload, on_delete=models.CASCADE)


class UserUploadGroupObjectPermission(GroupObjectPermissionBase):
    allowed_permissions = frozenset()

    content_object = models.ForeignKey(UserUpload, on_delete=models.CASCADE)
