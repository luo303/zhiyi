from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

PROFILES = "/api/v1/model-profiles"
COURSES = "/api/v1/courses"
SECRET = "sk-owner-secret-canary-0123456789"
SECRET_2 = "sk-rotated-secret-canary-9876543210"
COURSE_CONTENT = "CANARY COURSE CONTENT MUST NEVER REACH PROBE"


def _payload(**extra):
    return {
        "display_name": "我的模型",
        "purpose": "chat",
        "protocol": "openai_chat_completions",
        "base_url": "https://provider.example/v1",
        "api_key": SECRET,
        "model_name": "user-supplied-model",
        "parameters": {"temperature": 0.2, "max_tokens": 512},
    } | extra


def _create(client, **extra):
    return client.post(PROFILES, json=_payload(**extra))


class SpyProbe:
    def __init__(self, result=None, error=None):
        self.result = result or {"text": True, "streaming": True, "structured": False}
        self.error = error
        self.calls = []

    async def probe(self, request, credential):
        self.calls.append((request, credential))
        if self.error is not None:
            raise self.error
        return self.result


def _owner_id(client) -> UUID:
    return UUID(client.get("/api/v1/auth/session").json()["user_id"])


def _assert_error(response, status: int, code: str, secret: str | None = None):
    assert response.status_code == status
    body = response.json()
    assert body["code"] == code
    assert secret is None or secret not in response.text


def test_create_list_defaults_ownership_and_course_binding(api):
    from app.adapters.security.credentials import (
        CredentialCipher,
        CredentialIdentity,
        EncryptedCredential,
    )
    from app.repositories import model_profiles as repo

    owner = api("owner@example.org")
    other = api("other@example.org")
    created = _create(owner, is_default=True)
    assert created.status_code == 201
    profile = created.json()
    assert "api_key" not in profile
    assert SECRET not in created.text
    assert profile["purpose"] == "chat"
    assert profile["protocol"] == "openai_chat_completions"
    assert profile["status"] == "UNVERIFIED"
    assert profile["is_default"] is True
    assert profile["credential_configured"] is True
    assert len(profile["fingerprint"]) == 64
    assert profile["version"] == 1
    assert profile["last_verified_at"] is None
    assert profile["last_error_code"] is None
    profile_id = UUID(profile["id"])
    detail = f"{PROFILES}/{profile_id}"

    assert owner.get(detail).json() == profile
    assert other.get(detail).status_code == 404
    assert other.get(PROFILES).json()["items"] == []

    service = owner.app.state.model_profiles
    owner_id = _owner_id(owner)
    with service.sessions() as db:
        stored = db.execute(
            text(
                "SELECT wrapped_dek, encrypted_secret, wrap_nonce, secret_nonce, key_version "
                "FROM model_credentials WHERE profile_id=:id"
            ),
            {"id": profile_id},
        ).one()
        assert SECRET.encode() not in bytes(stored.encrypted_secret)
        assert SECRET.encode() not in bytes(stored.wrapped_dek)
        pair = repo.get_owned_with_credential(db, owner_id, profile_id)
        assert pair is not None
        row, credential = pair
        assert row["status"] == "UNVERIFIED"
        cipher = CredentialCipher(service.settings.model_credential_master_key)
        opened = cipher.open(
            EncryptedCredential(
                wrapped_dek=bytes(credential["wrapped_dek"]),
                encrypted_secret=bytes(credential["encrypted_secret"]),
                wrap_nonce=bytes(credential["wrap_nonce"]),
                secret_nonce=bytes(credential["secret_nonce"]),
                key_version=credential["key_version"],
            ),
            CredentialIdentity(owner_id, profile_id, "chat", 1),
        )
        assert opened.reveal() == SECRET
        assert SECRET not in repr(opened)

    second = _create(owner, display_name="Second", model_name="model-b", is_default=True)
    assert second.status_code == 201
    second_data = second.json()
    first_after = owner.get(detail).json()
    assert first_after["is_default"] is False
    assert first_after["version"] == 2
    assert second_data["is_default"] is True

    assert _create(owner, purpose="learning", is_default=True).status_code == 422
    learning = _create(
        owner, purpose="learning", display_name="Learn", model_name="model-l", is_default=False
    )
    assert learning.status_code == 201
    learning_id = UUID(learning.json()["id"])
    assert learning.json()["is_default"] is False

    page = owner.get(PROFILES, params={"limit": 1}).json()
    assert page["has_more"] is True
    assert len(page["items"]) == 1
    params = {"cursor": page["next_cursor"], "limit": 1}
    next_page = owner.get(PROFILES, params=params).json()
    assert len(next_page["items"]) == 1
    assert next_page["items"][0]["id"] != page["items"][0]["id"]
    assert other.get(PROFILES, params={"cursor": page["next_cursor"]}).json()["code"] == (
        "CURSOR_INVALID"
    )
    assert owner.get(PROFILES, params={"cursor": "bad"}).status_code == 422

    assert other.get(detail).status_code == 404
    assert (
        other.patch(
            detail, params={"confirm": "true"}, json={"version": 2, "display_name": "Steal"}
        ).status_code
        == 404
    )
    assert (
        other.delete(detail + "?confirm=true", headers={"If-Match": '"2"'}).status_code == 404
    )
    assert other.post(f"{detail}/test").status_code == 404

    course_created = owner.post(
        COURSES,
        headers={"Idempotency-Key": str(uuid4())},
        json={"title": "Course", "generation_profile_id": str(profile_id)},
    )
    assert course_created.status_code == 201
    assert course_created.json()["generation_profile_id"] == str(profile_id)
    course_id = course_created.json()["id"]
    course_url = f"{COURSES}/{course_id}"
    switched = owner.patch(
        course_url,
        json={"version": 1, "generation_profile_id": str(UUID(second_data["id"]))},
    )
    assert switched.status_code == 200
    assert switched.json()["generation_profile_id"] == second_data["id"]
    assert (
        owner.patch(
            course_url,
            json={"version": 2, "generation_profile_id": str(learning_id)},
        ).status_code
        == 404
    )
    assert (
        other.post(
            COURSES,
            headers={"Idempotency-Key": str(uuid4())},
            json={"title": "Other", "generation_profile_id": str(profile_id)},
        ).status_code
        == 404
    )
    cleared = owner.patch(course_url, json={"version": 2, "generation_profile_id": None})
    assert cleared.status_code == 200
    assert cleared.json()["generation_profile_id"] is None


def test_replacement_test_connection_failure_and_delete(api):
    from app.domain.models import ModelProfileUnavailable, ModelProviderError
    from app.services.models import PROBE_PROMPT

    owner = api("owner@example.org")
    other = api("other@example.org")
    probe = SpyProbe()
    owner.app.state.model_profiles.probe = probe
    owner_id = _owner_id(owner)

    created = _create(owner, is_default=True)
    assert created.status_code == 201
    profile = created.json()
    profile_id = UUID(profile["id"])
    detail = f"{PROFILES}/{profile_id}"
    service = owner.app.state.model_profiles

    with pytest.raises(ModelProfileUnavailable):
        service.load_active_credential(owner_id, profile_id)

    course = owner.post(
        COURSES,
        headers={"Idempotency-Key": str(uuid4())},
        json={"title": COURSE_CONTENT, "description": COURSE_CONTENT},
    ).json()
    assert course["title"] == COURSE_CONTENT

    tested = owner.post(f"{detail}/test")
    assert tested.status_code == 200
    result = tested.json()
    assert result["status"] == "AVAILABLE"
    assert result["capabilities"] == {"text": True, "streaming": True, "structured": False}
    assert result["last_verified_at"] is not None
    assert result["last_error_code"] is None
    assert result["fingerprint"] == profile["fingerprint"]
    assert SECRET not in tested.text
    assert COURSE_CONTENT not in tested.text
    assert len(probe.calls) == 1
    request, credential = probe.calls[0]
    assert request.prompt == PROBE_PROMPT
    assert request.base_url == "https://provider.example/v1"
    assert request.model_name == "user-supplied-model"
    assert request.parameters == {"temperature": 0.2, "max_tokens": 512}
    assert request.protocol == "openai_chat_completions"
    assert request.purpose == "chat"
    assert COURSE_CONTENT not in repr(request)
    assert credential.reveal() == SECRET
    assert SECRET not in repr(credential)

    active = service.load_active_credential(owner_id, profile_id, expected_version=2)
    assert active.credential.reveal() == SECRET
    assert active.profile.id == profile_id
    assert active.profile.status == "AVAILABLE"
    assert active.profile.version == 2
    assert active.profile.parameters == {"temperature": 0.2, "max_tokens": 512}
    assert active.fingerprint == profile["fingerprint"]
    assert SECRET not in repr(active)
    assert SECRET not in str(active)

    detail_after_test = owner.get(detail).json()
    assert detail_after_test["status"] == "AVAILABLE"
    assert detail_after_test["capabilities"] == result["capabilities"]
    assert detail_after_test["version"] == 2

    probe.error = ModelProviderError("MODEL_AUTH_FAILED")
    failed = owner.post(f"{detail}/test")
    assert failed.status_code == 200
    failed_body = failed.json()
    assert failed_body["status"] == "FAILED"
    assert failed_body["last_error_code"] == "MODEL_AUTH_FAILED"
    assert failed_body["capabilities"] == {
        "text": False,
        "streaming": False,
        "structured": False,
    }
    assert SECRET not in failed.text
    after_fail = owner.get(detail).json()
    assert after_fail["status"] == "FAILED"
    assert after_fail["last_error_code"] == "MODEL_AUTH_FAILED"
    assert after_fail["version"] == 3
    with pytest.raises(ModelProfileUnavailable):
        service.load_active_credential(owner_id, profile_id)

    probe.error = RuntimeError("raw upstream body https://provider.example/v1 sk-leak")
    unknown = owner.post(f"{detail}/test")
    assert unknown.status_code == 200
    assert unknown.json()["last_error_code"] == "MODEL_UNAVAILABLE"
    assert "sk-leak" not in unknown.text
    assert "provider.example" not in unknown.text

    probe.error = None
    retested = owner.post(f"{detail}/test")
    assert retested.status_code == 200
    assert retested.json()["status"] == "AVAILABLE"
    assert owner.get(detail).json()["version"] == 5
    retested_verified_at = retested.json()["last_verified_at"]

    assert owner.patch(detail, json={"version": 5, "display_name": "x"}).status_code == 422
    assert (
        owner.patch(
            detail, params={"confirm": "false"}, json={"version": 5, "display_name": "x"}
        ).status_code
        == 422
    )
    renamed = owner.patch(
        detail, params={"confirm": "true"}, json={"version": 5, "display_name": "Renamed"}
    )
    assert renamed.status_code == 200
    renamed_body = renamed.json()
    assert renamed_body["version"] == 6
    assert renamed_body["display_name"] == "Renamed"
    assert renamed_body["status"] == "AVAILABLE"
    assert renamed_body["capabilities"] == {"text": True, "streaming": True, "structured": False}
    assert renamed_body["last_verified_at"] == retested_verified_at

    url_changed = owner.patch(
        detail,
        params={"confirm": "true"},
        json={"version": 6, "base_url": "https://other-provider.example/v1/"},
    )
    assert url_changed.status_code == 200
    url_body = url_changed.json()
    assert url_body["version"] == 7
    assert url_body["base_url"] == "https://other-provider.example/v1"
    assert url_body["status"] == "UNVERIFIED"
    assert url_body["capabilities"] == {
        "text": False,
        "streaming": False,
        "structured": False,
    }
    assert url_body["last_verified_at"] is None
    assert url_body["last_error_code"] is None
    assert url_body["fingerprint"] != profile["fingerprint"]

    key_changed = owner.patch(
        detail,
        params={"confirm": "true"},
        json={"version": 7, "api_key": SECRET_2},
    )
    assert key_changed.status_code == 200
    assert key_changed.json()["version"] == 8
    assert key_changed.json()["status"] == "UNVERIFIED"
    assert SECRET_2 not in key_changed.text
    assert owner.get(detail).json() == key_changed.json()
    stale = owner.patch(
        detail,
        params={"confirm": "true"},
        json={"version": 7, "display_name": "Stale"},
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "RESOURCE_VERSION_CONFLICT"

    with pytest.raises(ModelProfileUnavailable):
        service.load_active_credential(owner_id, profile_id, expected_version=8)
    probe.calls.clear()
    key_tested = owner.post(f"{detail}/test")
    assert key_tested.status_code == 200
    assert key_tested.json()["status"] == "AVAILABLE"
    assert probe.calls[0][1].reveal() == SECRET_2
    active = service.load_active_credential(owner_id, profile_id, expected_version=9)
    assert active.credential.reveal() == SECRET_2
    with owner.app.state.sessions() as db:
        stored = db.execute(
            text("SELECT encrypted_secret FROM model_credentials WHERE profile_id=:id"),
            {"id": profile_id},
        ).scalar_one()
        assert SECRET.encode() not in bytes(stored)
        assert SECRET_2.encode() not in bytes(stored)

    unsaved = owner.post(
        f"{PROFILES}/test",
        json=_payload(api_key=SECRET_2, display_name="Unsaved", model_name="unsaved-model"),
    )
    assert unsaved.status_code == 200
    unsaved_body = unsaved.json()
    assert unsaved_body["status"] == "AVAILABLE"
    assert len(unsaved_body["fingerprint"]) == 64
    assert SECRET_2 not in unsaved.text
    assert probe.calls[-1][1].reveal() == SECRET_2

    probe.error = ModelProviderError("MODEL_TIMEOUT")
    failed_unsaved = owner.post(f"{PROFILES}/test", json=_payload())
    assert failed_unsaved.status_code == 200
    assert failed_unsaved.json()["status"] == "FAILED"
    assert failed_unsaved.json()["last_error_code"] == "MODEL_TIMEOUT"
    probe.error = None

    bad_url = owner.post(f"{PROFILES}/test", json=_payload(base_url="http://127.0.0.1/v1"))
    assert bad_url.status_code == 422
    assert bad_url.json()["code"] == "VALIDATION_ERROR"
    assert SECRET not in bad_url.text

    assert owner.delete(detail, headers={"If-Match": '"9"'}).status_code == 422
    assert (
        owner.delete(detail + "?confirm=true", headers={"If-Match": '"8"'}).status_code == 409
    )
    assert (
        other.delete(detail + "?confirm=true", headers={"If-Match": '"9"'}).status_code == 404
    )
    deleted = owner.delete(detail + "?confirm=true", headers={"If-Match": '"9"'})
    assert deleted.status_code == 204
    assert owner.get(detail).status_code == 404
    assert owner.get(PROFILES).json()["items"] == []
    assert owner.delete(detail + "?confirm=true", headers={"If-Match": '"10"'}).status_code == 404
    assert (
        owner.patch(
            detail, params={"confirm": "true"}, json={"version": 10, "display_name": "x"}
        ).status_code
        == 404
    )
    with owner.app.state.sessions() as db:
        row = db.execute(
            text("SELECT deleted_at FROM model_profiles WHERE id=:id"),
            {"id": profile_id},
        ).one()
        assert row.deleted_at is not None
        assert db.execute(
            text("SELECT count(*) FROM model_credentials WHERE profile_id=:id"),
            {"id": profile_id},
        ).scalar_one() == 0
    with pytest.raises(ModelProfileUnavailable):
        service.load_active_credential(owner_id, profile_id)
    bind_after_delete = owner.post(
        COURSES,
        headers={"Idempotency-Key": str(uuid4())},
        json={"title": "Late", "generation_profile_id": str(profile_id)},
    )
    assert bind_after_delete.status_code == 404


def test_profile_writes_require_origin_and_session_csrf(api):
    client = api("user@example.org")
    foreign = api("foreign@example.org")
    client.headers["Origin"] = "https://invalid.example"
    assert _create(client).status_code == 403
    client.headers["Origin"] = "https://testserver"
    client.headers["X-CSRF-Token"] = foreign.headers["X-CSRF-Token"]
    response = _create(client)
    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"
    assert SECRET not in response.text
    assert client.get(PROFILES).json()["items"] == []
