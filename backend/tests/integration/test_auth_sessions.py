from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Barrier

import pytest
from sqlalchemy import text

AUTH = "/api/v1/auth/"
BODY = {"email": "User@example.org", "password": "test-only-passphrase"}


def test_session_lifecycle(api, caplog):
    client = api()
    registered = client.post(AUTH + "register", json=BODY)
    assert registered.status_code == 201
    assert registered.json()["email"] == "user@example.org"
    cookies = registered.headers.get_list("set-cookie")
    assert len(cookies) == 2
    for cookie in cookies:
        assert all(flag in cookie.lower() for flag in ("httponly", "samesite=lax", "path=/"))
        assert "domain=" not in cookie.lower()
    session = client.get(AUTH + "session")
    assert session.headers["cache-control"] == "no-store"
    csrf = session.json()["csrf_token"]
    token = client.cookies["zhiyi_session"]
    with client.app.state.sessions() as db:
        row = (
            db.execute(text("SELECT * FROM users JOIN auth_sessions ON users.id=user_id"))
            .mappings()
            .one()
        )
        assert row.password_hash.startswith("$argon2id$")
        assert row.token_hash == sha256(token.encode()).hexdigest()
        assert row.csrf_token_hash == sha256(csrf.encode()).hexdigest()
    for secret in (BODY["password"], token, csrf):
        assert secret not in registered.text + caplog.text
    assert client.post(AUTH + "logout").status_code == 403
    assert client.post(AUTH + "login", json=BODY).status_code == 200
    assert client.cookies["zhiyi_session"] != token
    stale = api()
    stale.cookies.set("zhiyi_session", token)
    stale.cookies.set("zhiyi_csrf", csrf)
    assert stale.get(AUTH + "session").status_code == 401
    client.headers["X-CSRF-Token"] = csrf
    assert client.post(AUTH + "logout").status_code == 403
    client.headers["X-CSRF-Token"] = client.get(AUTH + "session").json()["csrf_token"]
    assert client.post(AUTH + "logout").status_code == 204
    assert not client.cookies
    assert client.get(AUTH + "session").status_code == 401


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE users SET disabled_at=now()",
        "UPDATE auth_sessions SET created_at=now()-interval '2 days', expires_at=now()-interval '1 day'",
        "UPDATE auth_sessions SET revoked_at=now()",
    ],
)
def test_invalid_session(api, statement):
    client = api()
    assert client.post(AUTH + "register", json=BODY).status_code == 201
    with client.app.state.sessions.begin() as db:
        db.execute(text(statement))
    assert client.get(AUTH + "session").status_code == 401
    if "disabled_at" in statement:
        assert client.post(AUTH + "login", json=BODY).status_code == 401


def test_concurrent_registration_and_uniform_login_errors(api):
    barrier = Barrier(2)
    clients = [api(), api()]

    def register(client):
        barrier.wait(timeout=10)
        return client.post(AUTH + "register", json=BODY).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(register, clients)) == [201, 409]
    with clients[0].app.state.sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM users")) == 1
    errors = [
        clients[0].post(AUTH + "login", json=BODY | change)
        for change in ({"email": "unknown@example.org"}, {"password": "wrong-example"})
    ]
    assert all(error.status_code == 401 for error in errors)
    assert errors[0].json()["message"] == errors[1].json()["message"]
