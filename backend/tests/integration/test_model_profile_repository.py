from uuid import uuid4

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.adapters.security.credentials import (
    CredentialCipher,
    CredentialIdentity,
    EncryptedCredential,
)
from app.core.time import utc_now
from app.repositories import model_profiles as repo


def _seal(cipher, owner, profile_id, secret="sk-repository-secret-canary"):
    return cipher.seal(
        owner_id=owner,
        profile_id=profile_id,
        purpose="chat",
        key_version=1,
        secret=secret,
    )


def test_model_tables_and_course_ownership_foreign_key(migrated_engine) -> None:
    with migrated_engine.connect() as connection:
        tables = set(inspect(connection).get_table_names())
        assert {"model_profiles", "model_credentials"} <= tables
        profile_columns = {column["name"] for column in inspect(connection).get_columns("model_profiles")}
        assert {
            "id",
            "owner_id",
            "purpose",
            "display_name",
            "protocol",
            "base_url",
            "model_name",
            "parameters_json",
            "status",
            "is_default",
            "capabilities_json",
            "last_verified_at",
            "last_error_code",
            "version",
            "deleted_at",
        } <= profile_columns
        credential_columns = {
            column["name"] for column in inspect(connection).get_columns("model_credentials")
        }
        assert {
            "wrapped_dek",
            "encrypted_secret",
            "wrap_nonce",
            "secret_nonce",
            "key_version",
        } <= credential_columns
        uniques = {
            item["name"] for item in inspect(connection).get_unique_constraints("model_credentials")
        }
        assert uniques or any(
            index["unique"] and index["column_names"] == ["profile_id"]
            for index in inspect(connection).get_indexes("model_credentials")
        )
        course_fks = inspect(connection).get_foreign_keys("courses")
        assert any(
            key["referred_table"] == "model_profiles"
            and set(key["constrained_columns"]) == {"generation_profile_id", "owner_id"}
            for key in course_fks
        )


def test_credential_ciphertext_is_persisted_without_plaintext_and_rotate_works(
    migrated_engine, job_sessions, job_owner_id
) -> None:
    secret = "sk-repository-secret-canary-0123456789"
    cipher = CredentialCipher("integration-test-master-key-0123456789abcdef")
    profile_id = uuid4()
    record = cipher.seal(
        owner_id=job_owner_id,
        profile_id=profile_id,
        purpose="chat",
        key_version=1,
        secret=secret,
    )
    with job_sessions.begin() as db:
        repo.insert_profile(
            db,
            profile_id=profile_id,
            owner_id=job_owner_id,
            purpose="chat",
            display_name="Saved model",
            protocol="openai_chat_completions",
            base_url="https://models.example/v1",
            model_name="model-a",
            parameters={"temperature": 0.2, "max_tokens": 512},
            is_default=True,
            now=utc_now(),
        )
        repo.upsert_credential(db, profile_id, record, now=utc_now())

    with job_sessions() as db:
        raw = db.execute(
            text("SELECT wrapped_dek, encrypted_secret FROM model_credentials WHERE profile_id=:id"),
            {"id": profile_id},
        ).one()
        assert secret.encode() not in bytes(raw.wrapped_dek)
        assert secret.encode() not in bytes(raw.encrypted_secret)
        pair = repo.get_owned_with_credential(db, job_owner_id, profile_id)
        assert pair is not None
        profile, credential = pair
        assert "api_key" not in profile
        assert "encrypted_secret" not in profile
        assert repo.get_owned(db, uuid4(), profile_id) is None
        opened = cipher.open(
            EncryptedCredential(
                wrapped_dek=bytes(credential["wrapped_dek"]),
                encrypted_secret=bytes(credential["encrypted_secret"]),
                wrap_nonce=bytes(credential["wrap_nonce"]),
                secret_nonce=bytes(credential["secret_nonce"]),
                key_version=credential["key_version"],
            ),
            CredentialIdentity(job_owner_id, profile_id, "chat", 1),
        )
        assert opened.reveal() == secret

    rotated = cipher.seal(
        owner_id=job_owner_id,
        profile_id=profile_id,
        purpose="chat",
        key_version=2,
        secret="sk-rotated-secret-canary",
    )
    with job_sessions.begin() as db:
        updated = repo.upsert_credential(db, profile_id, rotated, now=utc_now())
        assert updated["key_version"] == 2
    with job_sessions() as db:
        assert repo.get_credential(db, profile_id)["key_version"] == 2
        assert repo.get_credential(db, profile_id)["encrypted_secret"] == rotated.encrypted_secret

    with job_sessions.begin() as db:
        deleted = repo.soft_delete_profile(
            db, job_owner_id, profile_id, 1, now=utc_now()
        )
        assert deleted is not None
        assert deleted["deleted_at"] is not None
        assert deleted["is_default"] is False
    with job_sessions() as db:
        assert repo.get_owned(db, job_owner_id, profile_id) is None
        assert repo.get_credential(db, profile_id) is None


def test_default_chat_is_partial_unique_and_learning_cannot_be_default(
    job_sessions, job_owner_id
) -> None:
    now = utc_now()

    def add(purpose: str, is_default: bool):
        profile_id = uuid4()
        with job_sessions.begin() as db:
            return repo.insert_profile(
                db,
                profile_id=profile_id,
                owner_id=job_owner_id,
                purpose=purpose,
                display_name="profile",
                protocol="openai_chat_completions",
                base_url="https://models.example/v1",
                model_name="model-a",
                parameters={},
                is_default=is_default,
                now=now,
            )

    first = add("chat", True)
    with pytest.raises(IntegrityError):
        add("chat", True)
    with pytest.raises(IntegrityError):
        add("learning", True)

    with job_sessions.begin() as db:
        repo.soft_delete_profile(db, job_owner_id, first["id"], 1, now=now)
    second = add("chat", True)
    learning = add("learning", False)
    assert second["is_default"] is True
    assert learning["is_default"] is False
    with job_sessions() as db:
        assert len(repo.list_owned(db, job_owner_id, 20, None)) == 2
        assert repo.count_active_chat(db, job_owner_id) == 1
        assert repo.has_default_chat(db, job_owner_id) is True


def test_update_profile_version_is_conditional_and_parameters_json_is_object(
    job_sessions, job_owner_id
) -> None:
    profile_id = uuid4()
    with job_sessions.begin() as db:
        repo.insert_profile(
            db,
            profile_id=profile_id,
            owner_id=job_owner_id,
            purpose="chat",
            display_name="Old",
            protocol="openai_chat_completions",
            base_url="https://models.example/v1",
            model_name="model-a",
            parameters={"temperature": 0.2},
            is_default=True,
            now=utc_now(),
        )
    with job_sessions.begin() as db:
        updated = repo.update_profile(
            db,
            job_owner_id,
            profile_id,
            1,
            {"display_name": "New", "parameters": {"temperature": 0.3}},
            now=utc_now(),
        )
        assert updated["version"] == 2
        assert updated["display_name"] == "New"
    with job_sessions.begin() as db:
        assert (
            repo.update_profile(
                db, job_owner_id, profile_id, 1, {"display_name": "Stale"}, now=utc_now()
            )
            is None
        )
    with pytest.raises(IntegrityError):
        with job_sessions.begin() as db:
            db.execute(
                text("UPDATE model_profiles SET parameters_json = '[]'::jsonb WHERE id=:id"),
                {"id": profile_id},
            )


def test_course_profile_fk_rejects_cross_owner_reference(job_sessions, job_owner_id) -> None:
    profile_id = uuid4()
    other_owner = uuid4()
    course_id = uuid4()
    with job_sessions.begin() as db:
        db.execute(
            text("INSERT INTO users (id, email, password_hash) VALUES (:id, :email, :hash)"),
            {"id": other_owner, "email": f"{other_owner.hex}@example.test", "hash": "x"},
        )
        repo.insert_profile(
            db,
            profile_id=profile_id,
            owner_id=job_owner_id,
            purpose="chat",
            display_name="Owner profile",
            protocol="openai_chat_completions",
            base_url="https://models.example/v1",
            model_name="model-a",
            parameters={},
            is_default=True,
            now=utc_now(),
        )
    with pytest.raises(IntegrityError):
        with job_sessions.begin() as db:
            db.execute(
                text("""
                    INSERT INTO courses
                        (id, owner_id, title, active_index_alias, embedding_profile,
                         generation_profile_id)
                    VALUES (:id, :owner, 'x', :alias, 'p', :profile)
                """),
                {
                    "id": course_id,
                    "owner": other_owner,
                    "alias": f"zhiyi-course-{course_id.hex}",
                    "profile": profile_id,
                },
            )
    with job_sessions.begin() as db:
        db.execute(
            text("""
                INSERT INTO courses
                    (id, owner_id, title, active_index_alias, embedding_profile,
                     generation_profile_id)
                VALUES (:id, :owner, 'x', :alias, 'p', :profile)
            """),
            {
                "id": course_id,
                "owner": job_owner_id,
                "alias": f"zhiyi-course-{course_id.hex}",
                "profile": profile_id,
            },
        )
