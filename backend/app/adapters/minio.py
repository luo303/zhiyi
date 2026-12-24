import hashlib
import io
from datetime import timedelta
from typing import Any
from urllib.request import urlopen

from minio import Minio

from app.core.config import Settings


def minio_client(settings: Settings) -> Minio:
    return Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key.get_secret_value(),
        secret_key=settings.minio_secret_key.get_secret_value(),
        secure=False,
    )


def probe_minio(settings: Settings) -> None:
    minio_client(settings).bucket_exists(settings.minio_bucket)


def probe_minio_capabilities(settings: Settings) -> dict[str, Any]:
    client = minio_client(settings)
    if not client.bucket_exists(settings.minio_bucket):
        client.make_bucket(settings.minio_bucket)
    key = "infrastructure-probe/hello.txt"
    content = b"zhiyi infrastructure probe\n"
    client.put_object(settings.minio_bucket, key, io.BytesIO(content), len(content))
    response = client.get_object(settings.minio_bucket, key)
    try:
        received = response.read()
    finally:
        response.close()
        response.release_conn()
    url = client.presigned_get_object(settings.minio_bucket, key, expires=timedelta(minutes=1))
    with urlopen(url, timeout=3) as presigned:
        presigned_content = presigned.read()
    client.remove_object(settings.minio_bucket, key)
    return {
        "bucket": settings.minio_bucket,
        "round_trip_hash": hashlib.sha256(content).digest() == hashlib.sha256(received).digest(),
        "presigned_get": presigned_content == content,
    }
