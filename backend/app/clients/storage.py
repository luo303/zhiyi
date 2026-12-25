from io import BytesIO

from minio import Minio
from minio.error import S3Error

from app.core.config import get_settings


class StorageError(RuntimeError):
    """Safe storage error."""


def _client() -> Minio:
    settings = get_settings()
    return Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key.get_secret_value(),
        secret_key=settings.minio_secret_key.get_secret_value(),
        secure=False,
    )


def ensure_bucket() -> None:
    settings = get_settings()
    client = _client()
    try:
        if client.bucket_exists(settings.minio_bucket):
            return
        client.make_bucket(settings.minio_bucket)
    except S3Error as exc:
        if exc.code in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
            return
        raise StorageError("初始化文档存储 bucket 失败") from exc


def put_document(object_key: str, data: bytes, content_type: str) -> None:
    ensure_bucket()
    settings = get_settings()
    try:
        _client().put_object(
            settings.minio_bucket,
            object_key,
            BytesIO(data),
            length=len(data),
            content_type=content_type,
        )
    except S3Error as exc:
        raise StorageError("保存文档原文失败") from exc


def get_document(object_key: str) -> bytes:
    settings = get_settings()
    try:
        response = _client().get_object(settings.minio_bucket, object_key)
        try:
            return response.read()
        finally:
            response.close()
            response.release_conn()
    except S3Error as exc:
        raise StorageError("读取文档原文失败") from exc


def remove_document(object_key: str) -> None:
    settings = get_settings()
    try:
        _client().remove_object(settings.minio_bucket, object_key)
    except S3Error as exc:
        raise StorageError("删除文档原文失败") from exc
