"""PostgreSQL persistence for model profiles and encrypted credentials."""

import json
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.adapters.security.credentials import EncryptedCredential

PROFILE_COLUMNS = (
    "id, owner_id, purpose, display_name, protocol, base_url, model_name, "
    "parameters_json, status, is_default, capabilities_json, last_verified_at, "
    "last_error_code, version, deleted_at, created_at, updated_at"
)
CREDENTIAL_COLUMNS = (
    "id, profile_id, wrapped_dek, encrypted_secret, wrap_nonce, secret_nonce, "
    "key_version, created_at, rotated_at"
)

_UPDATE_COLUMNS = {
    "display_name": "display_name",
    "base_url": "base_url",
    "model_name": "model_name",
    "parameters": "parameters_json",
    "is_default": "is_default",
    "status": "status",
    "capabilities": "capabilities_json",
    "last_verified_at": "last_verified_at",
    "last_error_code": "last_error_code",
}


def get_owned(
    db: Session,
    owner_id: UUID,
    profile_id: UUID,
    *,
    include_deleted: bool = False,
    lock: bool = False,
):
    sql = (
        f"SELECT {PROFILE_COLUMNS} FROM model_profiles "
        "WHERE id=:profile_id AND owner_id=:owner_id"
    )
    if not include_deleted:
        sql += " AND deleted_at IS NULL"
    if lock:
        sql += " FOR UPDATE"
    return db.execute(
        text(sql), {"profile_id": profile_id, "owner_id": owner_id}
    ).mappings().one_or_none()


def get_credential(db: Session, profile_id: UUID):
    return db.execute(
        text(f"SELECT {CREDENTIAL_COLUMNS} FROM model_credentials WHERE profile_id=:profile_id"),
        {"profile_id": profile_id},
    ).mappings().one_or_none()


def has_credential(db: Session, profile_id: UUID) -> bool:
    return (
        db.scalar(
            text("SELECT 1 FROM model_credentials WHERE profile_id=:profile_id"),
            {"profile_id": profile_id},
        )
        is not None
    )


def configured_profile_ids(db: Session, profile_ids: list[UUID]) -> set[UUID]:
    if not profile_ids:
        return set()
    params = {f"p{index}": profile_id for index, profile_id in enumerate(profile_ids)}
    placeholders = ", ".join(f":{name}" for name in params)
    rows = db.execute(
        text(f"SELECT profile_id FROM model_credentials WHERE profile_id IN ({placeholders})"),
        params,
    ).scalars()
    return {row for row in rows}


def get_owned_with_credential(db: Session, owner_id: UUID, profile_id: UUID):
    profile = get_owned(db, owner_id, profile_id)
    if profile is None:
        return None
    credential = get_credential(db, profile_id)
    if credential is None:
        return None
    return profile, credential


def list_owned(
    db: Session,
    owner_id: UUID,
    limit: int,
    before: tuple[datetime, UUID] | None,
):
    sql = (
        f"SELECT {PROFILE_COLUMNS} FROM model_profiles "
        "WHERE owner_id=:owner_id AND deleted_at IS NULL AND purpose IN ('chat','learning')"
    )
    params: dict[str, Any] = {"owner_id": owner_id, "limit": limit}
    if before is not None:
        sql += " AND (created_at, id) < (:created, :before_id)"
        params.update(created=before[0], before_id=before[1])
    sql += " ORDER BY created_at DESC, id DESC LIMIT :limit"
    return db.execute(text(sql), params).mappings().all()


def list_active_profiles(db: Session, owner_id: UUID):
    return db.execute(
        text(f"""
            SELECT {PROFILE_COLUMNS} FROM model_profiles
            WHERE owner_id=:owner_id AND deleted_at IS NULL
              AND purpose IN ('chat','learning')
            ORDER BY updated_at DESC, id DESC
        """),
        {"owner_id": owner_id},
    ).mappings().all()


def count_active_chat(db: Session, owner_id: UUID) -> int:
    return int(
        db.scalar(
            text("""
                SELECT count(*) FROM model_profiles
                WHERE owner_id=:owner_id AND purpose='chat' AND deleted_at IS NULL
            """),
            {"owner_id": owner_id},
        )
        or 0
    )


def has_default_chat(db: Session, owner_id: UUID, exclude_id: UUID | None = None) -> bool:
    sql = """
        SELECT 1 FROM model_profiles
        WHERE owner_id=:owner_id AND purpose='chat' AND is_default AND deleted_at IS NULL
    """
    params: dict[str, Any] = {"owner_id": owner_id}
    if exclude_id is not None:
        sql += " AND id <> :exclude_id"
        params["exclude_id"] = exclude_id
    return db.scalar(text(sql), params) is not None


def insert_profile(
    db: Session,
    *,
    profile_id: UUID,
    owner_id: UUID,
    purpose: str,
    display_name: str,
    protocol: str,
    base_url: str,
    model_name: str,
    parameters: dict[str, Any],
    is_default: bool,
    now: datetime,
):
    return db.execute(
        text(f"""
            INSERT INTO model_profiles
                (id, owner_id, purpose, display_name, protocol, base_url,
                 model_name, parameters_json, status, is_default, capabilities_json,
                 version, created_at, updated_at)
            VALUES
                (:id, :owner_id, :purpose, :display_name, :protocol, :base_url,
                 :model_name, CAST(:parameters AS jsonb), 'UNVERIFIED', :is_default,
                 CAST('{{}}' AS jsonb), 1, :now, :now)
            RETURNING {PROFILE_COLUMNS}
        """),
        {
            "id": profile_id,
            "owner_id": owner_id,
            "purpose": purpose,
            "display_name": display_name,
            "protocol": protocol,
            "base_url": base_url,
            "model_name": model_name,
            "parameters": json.dumps(parameters, ensure_ascii=False, sort_keys=True),
            "is_default": is_default,
            "now": now,
        },
    ).mappings().one()


def clear_default_chat(
    db: Session, owner_id: UUID, *, now: datetime, exclude_id: UUID | None = None
) -> int:
    sql = """
        UPDATE model_profiles
        SET is_default=FALSE, version=version+1, updated_at=:now
        WHERE owner_id=:owner_id AND purpose='chat' AND is_default AND deleted_at IS NULL
    """
    params: dict[str, Any] = {"owner_id": owner_id, "now": now}
    if exclude_id is not None:
        sql += " AND id <> :exclude_id"
        params["exclude_id"] = exclude_id
    return db.execute(text(sql), params).rowcount


def update_profile(
    db: Session,
    owner_id: UUID,
    profile_id: UUID,
    expected_version: int,
    changes: dict[str, Any],
    *,
    now: datetime,
):
    if not changes or changes.keys() - _UPDATE_COLUMNS.keys():
        raise ValueError("unsupported profile changes")
    assignments = []
    params: dict[str, Any] = {
        "owner_id": owner_id,
        "profile_id": profile_id,
        "expected_version": expected_version,
        "now": now,
    }
    for key, value in changes.items():
        column = _UPDATE_COLUMNS[key]
        if key == "parameters":
            assignments.append(f"{column}=CAST(:{key} AS jsonb)")
            params[key] = json.dumps(value, ensure_ascii=False, sort_keys=True)
        elif key == "capabilities":
            assignments.append(f"{column}=CAST(:{key} AS jsonb)")
            params[key] = json.dumps(value, ensure_ascii=False, sort_keys=True)
        else:
            assignments.append(f"{column}=:{key}")
            params[key] = value
    assignments.extend(["version=version+1", "updated_at=:now"])
    return db.execute(
        text(
            f"UPDATE model_profiles SET {', '.join(assignments)} "
            "WHERE id=:profile_id AND owner_id=:owner_id AND deleted_at IS NULL "
            f"AND version=:expected_version RETURNING {PROFILE_COLUMNS}"
        ),
        params,
    ).mappings().one_or_none()


def upsert_credential(
    db: Session,
    profile_id: UUID,
    record: EncryptedCredential,
    *,
    now: datetime,
):
    return db.execute(
        text(f"""
            INSERT INTO model_credentials
                (id, profile_id, wrapped_dek, encrypted_secret, wrap_nonce,
                 secret_nonce, key_version, created_at, rotated_at)
            VALUES
                (:id, :profile_id, :wrapped_dek, :encrypted_secret, :wrap_nonce,
                 :secret_nonce, :key_version, :now, :now)
            ON CONFLICT (profile_id) DO UPDATE SET
                wrapped_dek=EXCLUDED.wrapped_dek,
                encrypted_secret=EXCLUDED.encrypted_secret,
                wrap_nonce=EXCLUDED.wrap_nonce,
                secret_nonce=EXCLUDED.secret_nonce,
                key_version=EXCLUDED.key_version,
                rotated_at=EXCLUDED.rotated_at
            RETURNING {CREDENTIAL_COLUMNS}
        """),
        {
            "id": uuid4(),
            "profile_id": profile_id,
            "wrapped_dek": record.wrapped_dek,
            "encrypted_secret": record.encrypted_secret,
            "wrap_nonce": record.wrap_nonce,
            "secret_nonce": record.secret_nonce,
            "key_version": record.key_version,
            "now": now,
        },
    ).mappings().one()


def delete_credential(db: Session, profile_id: UUID) -> bool:
    deleted = db.scalar(
        text("DELETE FROM model_credentials WHERE profile_id=:profile_id RETURNING id"),
        {"profile_id": profile_id},
    )
    return deleted is not None


def soft_delete_profile(
    db: Session,
    owner_id: UUID,
    profile_id: UUID,
    expected_version: int,
    *,
    now: datetime,
):
    deleted = db.execute(
        text(f"""
            UPDATE model_profiles
            SET deleted_at=:now, is_default=FALSE, version=version+1, updated_at=:now
            WHERE id=:profile_id AND owner_id=:owner_id AND deleted_at IS NULL
              AND version=:expected_version
            RETURNING {PROFILE_COLUMNS}
        """),
        {
            "profile_id": profile_id,
            "owner_id": owner_id,
            "expected_version": expected_version,
            "now": now,
        },
    ).mappings().one_or_none()
    if deleted is not None:
        delete_credential(db, profile_id)
    return deleted
