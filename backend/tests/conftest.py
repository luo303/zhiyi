from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def settings_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    values = {
        "APP_ENV": "test",
        "CURSOR_HMAC_SECRET": "test-only-cursor-secret-with-32-bytes",
        "MODEL_CREDENTIAL_MASTER_KEY": "test-only-model-master-key-32-bytes",
        "SILICONFLOW_API_KEY": "test-only-embedding-key",
        "POSTGRES_PASSWORD": "test-only-not-a-real-password",
        "ELASTICSEARCH_PASSWORD": "test-only-not-a-real-password",
        "MINIO_ACCESS_KEY": "test-only-access-key",
        "MINIO_SECRET_KEY": "test-only-not-a-real-password",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("ALLOW_PRIVATE_MODEL_ENDPOINTS", raising=False)
    return values


@pytest.fixture
def client(settings_env: dict[str, str]) -> Iterator[TestClient]:
    from app.main import create_app

    with TestClient(create_app(), raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture
def owner_id():
    return uuid4()
