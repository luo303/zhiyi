"""Create identity and private course ownership baseline.

Revision ID: 0001_identity_courses
Revises:
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_identity_courses"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

utc_now = sa.text("CURRENT_TIMESTAMP")


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=utc_now, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=utc_now, nullable=False),
        sa.Column("disabled_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("length(email) BETWEEN 3 AND 320", name="ck_users_email_length"),
    )
    op.create_index("uq_users_normalized_email", "users", ["email"], unique=True)

    op.create_table(
        "auth_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("csrf_token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=utc_now, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), server_default=utc_now, nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("expires_at > created_at", name="ck_auth_sessions_expiry"),
        sa.UniqueConstraint("token_hash", name="uq_auth_sessions_token_hash"),
    )
    op.create_index("ix_auth_sessions_user_active", "auth_sessions", ["user_id", "expires_at"])

    op.create_table(
        "courses",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("active_index_alias", sa.String(255), nullable=False),
        sa.Column("embedding_profile", sa.String(128), nullable=False),
        sa.Column("generation_profile_id", postgresql.UUID(as_uuid=True)),
        sa.Column("answer_mode", sa.String(40), server_default="COURSE_ONLY", nullable=False),
        sa.Column("memory_capture_enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("personalization_enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("settings_updated_at", sa.DateTime(timezone=True), server_default=utc_now, nullable=False),
        sa.Column("memory_settings_version", sa.BigInteger(), server_default="1", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=utc_now, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=utc_now, nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("length(trim(title)) BETWEEN 1 AND 120", name="ck_courses_title_length"),
        sa.CheckConstraint("length(description) <= 2000", name="ck_courses_description_length"),
        sa.CheckConstraint("answer_mode IN ('COURSE_ONLY', 'COURSE_WITH_GENERAL_KNOWLEDGE')", name="ck_courses_answer_mode"),
        sa.CheckConstraint("version >= 1", name="ck_courses_version_positive"),
        sa.UniqueConstraint("active_index_alias", name="uq_courses_active_index_alias"),
    )
    op.create_index("ix_courses_owner_created", "courses", ["owner_id", "created_at", "id"])

    # Application services must set updated_at in the same transaction as mutations.
    op.execute("""
        CREATE OR REPLACE FUNCTION zhiyi_set_updated_at() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            NEW.updated_at := CURRENT_TIMESTAMP;
            RETURN NEW;
        END;
        $$
    """)
    for table in ("users", "courses"):
        op.execute(f"CREATE TRIGGER {table}_set_updated_at BEFORE UPDATE ON {table} FOR EACH ROW EXECUTE FUNCTION zhiyi_set_updated_at()")


def downgrade() -> None:
    for table in ("courses", "users"):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_set_updated_at ON {table}")
    op.execute("DROP FUNCTION IF EXISTS zhiyi_set_updated_at()")
    op.drop_table("courses")
    op.drop_table("auth_sessions")
    op.drop_table("users")
