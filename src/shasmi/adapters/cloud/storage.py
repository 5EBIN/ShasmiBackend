"""Object storage over the S3 API (StoragePort): AWS S3, or Supabase Storage's S3 endpoint.

Keys always live under org/{org_id}/ (`org_key`). Downloads are short presigned GET links (SigV4,
at most an hour; AWS caps them at 7 days). A custom endpoint (Supabase, local stack) uses path-style
addressing, which Supabase's S3 protocol requires; plain http is allowed only on a loopback host.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.ports.storage_keys import org_key

if TYPE_CHECKING:
    from types_boto3_s3 import S3Client

__all__ = ["MAX_LINK_SECONDS", "S3Storage", "make_s3_client"]

MAX_LINK_SECONDS = 3600
_MISSING = frozenset({"NoSuchKey", "404", "NotFound"})


def make_s3_client(
    *, region: str, endpoint: str | None = None, access_key_id: str | None = None,
    secret_access_key: str | None = None,
) -> S3Client:  # fmt: skip
    """A boto3 S3 client. No keys means boto3's default chain (the ECS task role on AWS)."""
    cfg = Config(
        signature_version="s3v4",
        s3={"addressing_style": "path" if endpoint else "auto"},
        retries={"mode": "standard", "max_attempts": 3},
        connect_timeout=5,
        read_timeout=30,
    )
    client: S3Client = boto3.client(
        "s3",
        region_name=region,
        endpoint_url=endpoint or None,
        aws_access_key_id=access_key_id or None,
        aws_secret_access_key=secret_access_key or None,
        config=cfg,
    )
    return client


class S3Storage:
    """StoragePort on one private bucket."""

    def __init__(self, client: S3Client, bucket: str) -> None:
        if not bucket:
            raise ValueError("storage bucket is required")
        self._s3, self._bucket = client, bucket

    def put(self, org_id: UUID, key: str, data: bytes, content_type: str) -> str:
        """Store bytes under the org and return the full key."""
        full = org_key(org_id, key)
        self._s3.put_object(Bucket=self._bucket, Key=full, Body=data, ContentType=content_type)
        return full

    def get(self, org_id: UUID, key: str) -> bytes:
        """Read bytes stored under the org; a missing object is 404."""
        full = org_key(org_id, key)
        try:
            body = self._s3.get_object(Bucket=self._bucket, Key=full)["Body"]
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code")) in _MISSING:
                raise ShasmiError(ProblemType.NOT_FOUND, "Not found") from exc
            raise
        data: bytes = body.read()
        return data

    def signed_url(self, org_id: UUID, key: str, seconds: int) -> str:
        """A presigned GET link that lasts 1 to 3600 seconds."""
        full = org_key(org_id, key)
        ttl = max(1, min(int(seconds), MAX_LINK_SECONDS))
        return self._s3.generate_presigned_url(
            "get_object", Params={"Bucket": self._bucket, "Key": full}, ExpiresIn=ttl
        )
