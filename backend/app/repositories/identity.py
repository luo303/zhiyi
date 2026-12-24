from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session


def create_user(db: Session, email: str, password_hash: str) -> UUID | None:
    return db.scalar(
        text("""
        INSERT INTO users (id, email, password_hash) VALUES (:id, :email, :password_hash)
        ON CONFLICT (email) DO NOTHING RETURNING id
    """),
        dict(id=uuid4(), email=email, password_hash=password_hash),
    )


def find_user(db: Session, email: str):
    return (
        db.execute(
            text("""
        SELECT id, password_hash, disabled_at FROM users WHERE email=:email
    """),
            {"email": email},
        )
        .mappings()
        .one_or_none()
    )


def create_session(db: Session, user_id: UUID, token_hash: str, csrf_hash: str, expires: datetime):
    db.execute(
        text("""
        INSERT INTO auth_sessions (id, user_id, token_hash, csrf_token_hash, expires_at)
        VALUES (:id, :user_id, :token_hash, :csrf_hash, :expires)
    """),
        dict(
            id=uuid4(), user_id=user_id, token_hash=token_hash, csrf_hash=csrf_hash, expires=expires
        ),
    )


def find_session(db: Session, token_hash: str):
    return (
        db.execute(
            text("""
        SELECT s.id AS session_id, s.user_id, u.email, s.expires_at, s.csrf_token_hash
        FROM auth_sessions s JOIN users u ON u.id=s.user_id
        WHERE s.token_hash=:token AND s.revoked_at IS NULL
          AND s.expires_at > now() AND u.disabled_at IS NULL
    """),
            {"token": token_hash},
        )
        .mappings()
        .one_or_none()
    )


def revoke(db: Session, token_hash: str):
    db.execute(
        text("""
        UPDATE auth_sessions SET revoked_at=now()
        WHERE token_hash=:token AND revoked_at IS NULL
    """),
        {"token": token_hash},
    )
