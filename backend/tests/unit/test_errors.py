from uuid import UUID

import pytest
from fastapi.testclient import TestClient


def assert_error(response, status: int, code: str) -> None:
    assert response.status_code == status
    payload = response.json()
    assert payload["code"] == code
    assert isinstance(payload["message"], str)
    UUID(payload["request_id"])
    assert set(payload) <= {"code", "message", "details", "request_id"}


def test_live_and_t00_readiness_contract(client: TestClient) -> None:
    live = client.get("/health/live")
    ready = client.get("/health/ready")

    assert live.status_code == 200
    assert live.json() == {"status": "ok"}
    assert_error(ready, 503, "DEPENDENCY_UNAVAILABLE")


@pytest.mark.parametrize(
    ("method", "payload", "status", "code"),
    [
        ("invalid-json", b"{", 400, "VALIDATION_ERROR"),
        ("validation", {}, 422, "VALIDATION_ERROR"),
        ("unauthenticated", {}, 401, "UNAUTHENTICATED"),
        ("forbidden", {}, 403, "FORBIDDEN"),
        ("not-found", {}, 404, "RESOURCE_NOT_FOUND"),
        ("conflict", {}, 409, "IDEMPOTENCY_CONFLICT"),
        ("rate-limit", {}, 429, "RATE_LIMITED"),
        ("unavailable", {}, 503, "DEPENDENCY_UNAVAILABLE"),
    ],
)
def test_stable_error_mapping(
    client: TestClient, method: str, payload, status: int, code: str
) -> None:
    if method == "invalid-json":
        response = client.post(
            "/_test/validation", content=payload, headers={"Content-Type": "application/json"}
        )
    else:
        response = client.post(f"/_test/{method}", json=payload)
    assert_error(response, status, code)


def test_unknown_fields_and_malformed_content_type_are_rejected(client: TestClient) -> None:
    assert_error(client.post("/_test/validation", json={"owner_id": "forged"}), 422, "VALIDATION_ERROR")
    assert_error(client.post("/_test/validation", content="x=1", headers={"Content-Type": "text/plain"}), 415, "VALIDATION_ERROR")


def test_internal_error_does_not_expose_exception(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    response = client.post("/_test/internal-error", json={})

    assert_error(response, 500, "INTERNAL_ERROR")
    assert "sensitive upstream response" not in response.text
    assert "Traceback" not in response.text
    assert "sensitive upstream response" not in caplog.text


def test_contract_test_routes_are_absent_outside_test(settings_env: dict[str, str]) -> None:
    from app.core.config import Settings
    from app.main import create_app

    settings = Settings(
        _env_file=None,
        app_env="development",
        cursor_hmac_secret="test-only-local-contract-key-not-a-credential",
        model_credential_master_key="test-only-model-master-key-32-bytes",
    )
    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        assert_error(client.post("/_test/internal-error", json={}), 404, "RESOURCE_NOT_FOUND")


    from app.core.logging import SecretRedactionFilter

    record = __import__("logging").LogRecord(
        name="test", level=20, pathname=__file__, lineno=1,
        msg="request", args=(), exc_info=None,
    )
    record.context = {
        "authorization": "Bearer raw-secret",
        "nested": {"api_key": "another-secret", "safe_id": "course-1"},
        "url": "https://user:password@example.test/path?token=secret",
    }

    assert SecretRedactionFilter().filter(record)
    assert "raw-secret" not in str(record.context)
    assert "another-secret" not in str(record.context)
    assert record.context["nested"]["safe_id"] == "course-1"
    assert "password" not in record.context["url"]
    assert "token=secret" not in record.context["url"]
