from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import text

PROFILES = "/api/v1/model-profiles"
SECRET = "sk-revocation-secret-canary-0123456789"
SECRET_2 = "sk-revocation-rotated-canary-9876543210"


def _payload(**extra):
    return {
        "display_name": "Worker model",
        "purpose": "chat",
        "protocol": "openai_chat_completions",
        "base_url": "https://provider.example/v1",
        "api_key": SECRET,
        "model_name": "worker-model",
        "parameters": {"temperature": 0.1},
    } | extra


class Probe:
    def __init__(self):
        self.fail = None

    async def probe(self, request, credential):
        if self.fail is not None:
            raise self.fail
        return {"text": True, "streaming": False, "structured": False}


def _owner_id(client) -> UUID:
    return UUID(client.get("/api/v1/auth/session").json()["user_id"])


def test_worker_reloads_rejects_stale_replaced_and_deleted_profiles(api):
    from app.domain.models import ModelProfileUnavailable, ModelProviderError
    from app.services.models import load_active_credential, verify_active_profile

    owner = api("worker-owner@example.org")
    other = api("worker-other@example.org")
    service = owner.app.state.model_profiles
    probe = Probe()
    service.probe = probe
    owner_id = _owner_id(owner)
    other_id = _owner_id(other)

    created = owner.post(PROFILES, json=_payload())
    assert created.status_code == 201
    profile_id = UUID(created.json()["id"])
    detail = f"{PROFILES}/{profile_id}"
    fingerprint = created.json()["fingerprint"]

    assert owner.post(f"{detail}/test").json()["status"] == "AVAILABLE"
    active = load_active_credential(service, owner_id, profile_id, expected_version=2)
    assert active.profile.id == profile_id
    assert active.profile.version == 2
    assert active.profile.status == "AVAILABLE"
    assert active.fingerprint == fingerprint
    assert active.credential.reveal() == SECRET

    with pytest.raises(ModelProfileUnavailable) as error:
        load_active_credential(service, owner_id, profile_id, expected_version=1)
    assert error.value.code == "GENERATION_PROFILE_REQUIRED"
    with pytest.raises(ModelProfileUnavailable):
        load_active_credential(service, other_id, profile_id, expected_version=2)
    with pytest.raises(ModelProfileUnavailable):
        load_active_credential(service, owner_id, uuid4(), expected_version=2)

    replaced = owner.patch(
        detail, params={"confirm": "true"}, json={"version": 2, "api_key": SECRET_2}
    )
    assert replaced.status_code == 200
    assert replaced.json()["version"] == 3
    assert replaced.json()["status"] == "UNVERIFIED"
    assert replaced.json()["fingerprint"] == fingerprint
    for expected in (None, 2, 3):
        with pytest.raises(ModelProfileUnavailable):
            load_active_credential(service, owner_id, profile_id, expected_version=expected)
    with owner.app.state.sessions.begin() as db:
        with pytest.raises(ModelProfileUnavailable):
            verify_active_profile(db, owner_id, profile_id, 2)

    probe.fail = ModelProviderError("MODEL_RATE_LIMITED")
    assert owner.post(f"{detail}/test").json()["status"] == "FAILED"
    with pytest.raises(ModelProfileUnavailable):
        load_active_credential(service, owner_id, profile_id, expected_version=4)
    probe.fail = None
    assert owner.post(f"{detail}/test").json()["status"] == "AVAILABLE"
    current_version = owner.get(detail).json()["version"]
    assert current_version == 5
    active = load_active_credential(service, owner_id, profile_id, expected_version=5)
    assert active.credential.reveal() == SECRET_2
    assert active.fingerprint == fingerprint

    task_payload = {
        "profile_id": str(profile_id),
        "profile_version": active.profile.version,
        "profile_fingerprint": active.fingerprint,
    }
    from app.schemas.jobs import NewJobTask

    task = NewJobTask(
        owner_id=owner_id,
        task_type="generate",
        aggregate_type="course",
        aggregate_id=uuid4(),
        idempotency_key=str(uuid4()),
        payload=task_payload,
    )
    assert task.payload == task_payload
    serialized = str(task.payload)
    assert SECRET_2 not in serialized
    assert SECRET not in serialized
    with pytest.raises(ValidationError):
        NewJobTask(
            owner_id=owner_id,
            task_type="generate",
            aggregate_type="course",
            aggregate_id=uuid4(),
            idempotency_key=str(uuid4()),
            payload=task_payload | {"api_key": SECRET_2},
        )

    with owner.app.state.sessions.begin() as db:
        verify_active_profile(db, owner_id, profile_id, 5)
    with owner.app.state.sessions.begin() as db:
        db.execute(
            text("UPDATE model_profiles SET version=version+1 WHERE id=:id"),
            {"id": profile_id},
        )
    with owner.app.state.sessions.begin() as db:
        with pytest.raises(ModelProfileUnavailable):
            verify_active_profile(db, owner_id, profile_id, 5)

    # Restore a consistent version before the delete race check.
    with owner.app.state.sessions.begin() as db:
        db.execute(
            text("UPDATE model_profiles SET version=5 WHERE id=:id"),
            {"id": profile_id},
        )
    fresh = load_active_credential(service, owner_id, profile_id, expected_version=5)
    assert fresh.credential.reveal() == SECRET_2
    assert (
        owner.delete(detail + "?confirm=true", headers={"If-Match": '"5"'}).status_code == 204
    )
    with pytest.raises(ModelProfileUnavailable):
        load_active_credential(service, owner_id, profile_id, expected_version=5)
    with owner.app.state.sessions.begin() as db:
        with pytest.raises(ModelProfileUnavailable):
            verify_active_profile(db, owner_id, profile_id, 5)
    with owner.app.state.sessions() as db:
        assert (
            db.execute(
                text("SELECT count(*) FROM model_credentials WHERE profile_id=:id"),
                {"id": profile_id},
            ).scalar_one()
            == 0
        )


def test_verify_active_profile_is_usable_after_successful_reverification(api):
    from app.services.models import load_active_credential, verify_active_profile

    owner = api("verified@example.org")
    owner_id = _owner_id(owner)
    service = owner.app.state.model_profiles
    service.probe = Probe()
    created = owner.post(PROFILES, json=_payload(purpose="learning"))
    profile_id = UUID(created.json()["id"])
    detail = f"{PROFILES}/{profile_id}"
    assert owner.post(f"{detail}/test").status_code == 200
    active = load_active_credential(service, owner_id, profile_id)
    assert active.profile.purpose == "learning"
    with owner.app.state.sessions.begin() as db:
        verify_active_profile(db, owner_id, profile_id, active.profile.version)
    assert active.credential.reveal() == SECRET
