import pytest

LOGIN = "/api/v1/auth/login"
ORIGIN = "http://localhost:5173"


@pytest.mark.parametrize("path", [LOGIN, "/api/v1/auth/register"])
def test_credentials_guard(client, path):
    body = {"email": "member@example.org", "password": "test-only-sample"}
    for headers in [{}, {"Origin": "null"}, {"Origin": ORIGIN + ".evil", "Referer": ORIGIN}]:
        result = client.post(path, headers=headers, json=body)
        assert result.status_code == 403
        assert body["password"] not in result.text
    client.headers["Origin"] = ORIGIN
    for extra in [{"email": "bad"}, {"password": "short"}, {"owner_id": "abc"}]:
        response = client.post(path, json=body | extra)
        assert response.status_code == 422
        assert body["password"] not in response.text
    assert client.post(path, content=b"x" * 32769).status_code == 413
    assert (
        client.post(path, content="not json", headers={"Content-Type": "text/plain"}).status_code
        == 415
    )
    assert (
        client.post(path, content=b"{", headers={"Content-Type": "application/json"}).status_code
        == 400
    )


def test_session_required(client):
    assert client.get("/api/v1/auth/session").status_code == 401
    assert client.post("/api/v1/auth/logout", headers={"Origin": ORIGIN}).status_code == 401


def test_secure_cookie_and_referer_fallback(settings_env, monkeypatch):
    from datetime import UTC, datetime
    from uuid import uuid4

    from app.core.config import Settings
    from app.main import create_app
    from app.schemas.identity import SessionInfo
    from app.services.identity import IssuedSession
    from fastapi.testclient import TestClient

    origin = "https://course.example.org"
    settings = Settings(_env_file=None, app_env="production", auth_origins=(origin,))
    app = create_app(settings)
    info = SessionInfo(user_id=uuid4(), email="user@example.org", expires_at=datetime.now(UTC))
    issued = IssuedSession(info, "sample-session", "sample-csrf")
    monkeypatch.setattr(app.state.identity, "login", lambda *_: issued)
    body = {"email": info.email, "password": "test-only-sample"}
    with TestClient(app, base_url=origin) as client:
        client.headers["Referer"] = origin + "/login"
        result = client.post(LOGIN, json=body)
        assert result.status_code == 200
        assert issued.token not in result.text and issued.csrf not in result.text
        cookies = result.headers.get_list("set-cookie")
        assert len(cookies) == 2
        for cookie in cookies:
            assert "Secure" in cookie and "Max-Age=604800" in cookie
        assert client.post(LOGIN, headers={"Origin": "null"}, json=body).status_code == 403
        for _ in range(9):
            assert client.post(LOGIN, json=body).status_code == 200
        assert client.post(LOGIN, json=body | {"email": "USER@example.org"}).status_code == 429


def test_ip_limit_expires(monkeypatch):
    from app.core.errors import ApiError
    from app.services import identity

    limits = identity.LoginLimits()
    monkeypatch.setattr(identity, "monotonic", lambda: 100)
    for index in range(60):
        limits.check("ip", f"user{index}@example.org")
    with pytest.raises(ApiError) as exc:
        limits.check("ip", "new@example.org")
    assert exc.value.status == 429
    monkeypatch.setattr(identity, "monotonic", lambda: 160)
    limits.check("ip", "new@example.org")


@pytest.mark.parametrize(
    "origin", ["*", "http://localhost:5173", "https://*.example.org", "https://example.org/login"]
)
def test_production_origin_configuration(settings_env, origin):
    from app.core.config import ConfigurationError, Settings

    with pytest.raises(ConfigurationError, match="AUTH_ORIGINS"):
        Settings(_env_file=None, app_env="production", auth_origins=(origin,))
