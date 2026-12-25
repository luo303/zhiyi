"""Streaming upload staging and immutable document objects in MinIO."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import BinaryIO

from minio import Minio
from minio.error import S3Error

from app.core.config import Settings

DEFAULT_CHUNK_BYTES = 128 * 1024
MAX_CHUNK_BYTES = 1024 * 1024
_SAFE_EXTENSION = re.compile(r"^[a-z0-9]{1,12}$")


class UploadTooLarge(ValueError):
    """Raised while streaming once a file exceeds the configured byte limit."""


class ObjectStorageError(RuntimeError):
    """Safe object-storage failure; never carries URLs, keys or credentials."""


@dataclass
class StagedUpload:
    path: Path
    sha256: str
    size_bytes: int

    def cleanup(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass

    def __enter__(self) -> "StagedUpload":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.cleanup()


def stage_file(
    reader: BinaryIO,
    *,
    temp_dir: Path,
    max_bytes: int,
    chunk_size: int = DEFAULT_CHUNK_BYTES,
) -> StagedUpload:
    """Stream bytes into a controlled temp file with bounded reads and SHA-256."""
    if (
        not isinstance(chunk_size, int)
        or isinstance(chunk_size, bool)
        or not 1 <= chunk_size <= MAX_CHUNK_BYTES
    ):
        raise ValueError("invalid chunk size")
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes < 1:
        raise ValueError("invalid maximum size")
    directory = Path(temp_dir)
    directory.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="upload-", suffix=".part", dir=directory)
    path = Path(name)
    try:
        handle = os.fdopen(fd, "wb")
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        path.unlink(missing_ok=True)
        raise
    digest = hashlib.sha256()
    total = 0
    try:
        with handle:
            while True:
                chunk = reader.read(chunk_size)
                if not chunk:
                    break
                if not isinstance(chunk, (bytes, bytearray, memoryview)):
                    raise TypeError("upload reader must return bytes")
                total += len(chunk)
                if total > max_bytes:
                    raise UploadTooLarge("upload exceeds configured size limit")
                digest.update(chunk)
                handle.write(chunk)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return StagedUpload(path=path, sha256=digest.hexdigest(), size_bytes=total)


class MinioDocumentObjects:
    """Thin bounded wrapper around the pinned MinIO client for source objects."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.bucket = settings.minio_bucket
        self._client: Minio | None = None

    @property
    def client(self) -> Minio:
        if self._client is None:
            self._client = Minio(
                self.settings.minio_endpoint,
                access_key=self.settings.minio_access_key.get_secret_value(),
                secret_key=self.settings.minio_secret_key.get_secret_value(),
                secure=False,
            )
        return self._client

    def _best_effort_remove(self, key: str) -> None:
        try:
            self.client.remove_object(self.bucket, key)
        except Exception:
            pass

    def put_file(
        self,
        key: str,
        path: Path,
        *,
        sha256: str,
        size_bytes: int,
        media_type: str,
    ) -> None:
        try:
            self.client.fput_object(
                self.bucket,
                key,
                str(path),
                content_type=media_type,
                metadata={"sha256": sha256},
            )
            stat = self.client.stat_object(self.bucket, key)
        except Exception:
            self._best_effort_remove(key)
            raise ObjectStorageError("object storage write failed") from None
        metadata = {
            str(name).lower(): str(value)
            for name, value in dict(getattr(stat, "metadata", None) or {}).items()
        }
        if stat.size != size_bytes or metadata.get("x-amz-meta-sha256") != sha256:
            self._best_effort_remove(key)
            raise ObjectStorageError("object storage verification failed")

    def delete(self, key: str) -> None:
        try:
            self.client.remove_object(self.bucket, key)
        except S3Error as error:
            if error.code in {"NoSuchKey", "NoSuchObject", "NoSuchBucket"}:
                return
            raise ObjectStorageError("object storage delete failed") from None
        except Exception:
            raise ObjectStorageError("object storage delete failed") from None

    def presigned_get(
        self,
        key: str,
        *,
        expires_seconds: int,
        media_type: str,
        extension: str,
    ) -> str:
        safe_extension = extension if _SAFE_EXTENSION.fullmatch(extension) else "bin"
        disposition = f'attachment; filename="source.{safe_extension}"'
        try:
            return self.client.presigned_get_object(
                self.bucket,
                key,
                expires=timedelta(seconds=expires_seconds),
                response_headers={
                    "response-content-type": media_type,
                    "response-content-disposition": disposition,
                },
            )
        except Exception:
            raise ObjectStorageError("object storage signing failed") from None
