"""Add user-BYOK model profiles and separated encrypted credentials.

Revision ID: 0004_model_profiles
Revises: 0003_job_outbox
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_model_profiles"
down_revision: str | None = "0003_job_outbox"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

utc_now = sa.text("CURRENT_TIMESTAMP")


def upgrade() -> None:
    op.create_table(
        "model_profiles",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT", name="fk_model_profiles_owner"),
            nullable=True,
        ),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("display_name", sa.String(100), nullable=False),
        sa.Column("protocol", sa.String(48), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("model_name", sa.String(200), nullable=False),
        sa.Column(
            "parameters_json",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("status", sa.String(24), nullable=False, server_default="UNVERIFIED"),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "capabilities_json",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("last_verified_at", sa.DateTime(timezone=True)),
        sa.Column("last_error_code", sa.String(80)),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=utc_now),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=utc_now),
        sa.UniqueConstraint("id", "owner_id", name="uq_model_profiles_id_owner"),
        sa.CheckConstraint(
            "purpose IN ('chat','learning','embedding')", name="ck_model_profiles_purpose"
        ),
        sa.CheckConstraint(
            "(purpose = 'embedding' AND owner_id IS NULL) OR "
            "(purpose IN ('chat','learning') AND owner_id IS NOT NULL)",
            name="ck_model_profiles_owner_purpose",
        ),
        sa.CheckConstraint(
            "status IN ('UNVERIFIED','AVAILABLE','FAILED')", name="ck_model_profiles_status"
        ),
        sa.CheckConstraint(
            "NOT is_default OR (purpose = 'chat' AND owner_id IS NOT NULL)",
            name="ck_model_profiles_default_chat",
        ),
        sa.CheckConstraint(
            "length(trim(display_name)) BETWEEN 1 AND 100",
            name="ck_model_profiles_display_name",
        ),
        sa.CheckConstraint(
            "length(trim(model_name)) BETWEEN 1 AND 200",
            name="ck_model_profiles_model_name",
        ),
        sa.CheckConstraint(
            "length(base_url) BETWEEN 1 AND 2048", name="ck_model_profiles_base_url"
        ),
        sa.CheckConstraint("length(protocol) BETWEEN 1 AND 48", name="ck_model_profiles_protocol"),
        sa.CheckConstraint(
            "jsonb_typeof(parameters_json) = 'object'",
            name="ck_model_profiles_parameters_object",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(capabilities_json) = 'object'",
            name="ck_model_profiles_capabilities_object",
        ),
        sa.CheckConstraint("version >= 1", name="ck_model_profiles_version"),
        sa.CheckConstraint(
            "last_error_code IS NULL OR length(last_error_code) BETWEEN 1 AND 80",
            name="ck_model_profiles_error_code",
        ),
    )
    op.create_index("ix_model_profiles_owner_created", "model_profiles", ["owner_id", "created_at", "id"])
    op.create_index("ix_model_profiles_lookup", "model_profiles", ["id", "owner_id", "deleted_at"])
    op.create_index(
        "uq_model_profiles_default_chat",
        "model_profiles",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text(
            "purpose = 'chat' AND is_default AND deleted_at IS NULL AND owner_id IS NOT NULL"
        ),
    )
    op.execute(
        "CREATE TRIGGER model_profiles_set_updated_at BEFORE UPDATE ON model_profiles "
        "FOR EACH ROW EXECUTE FUNCTION zhiyi_set_updated_at()"
    )

    op.create_table(
        "model_credentials",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "profile_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "model_profiles.id",
                ondelete="CASCADE",
                name="fk_model_credentials_profile",
            ),
            nullable=False,
            unique=True,
        ),
        sa.Column("wrapped_dek", sa.LargeBinary(), nullable=False),
        sa.Column("encrypted_secret", sa.LargeBinary(), nullable=False),
        sa.Column("wrap_nonce", sa.LargeBinary(), nullable=False),
        sa.Column("secret_nonce", sa.LargeBinary(), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=utc_now),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=False, server_default=utc_now),
        sa.CheckConstraint("key_version >= 1", name="ck_model_credentials_key_version"),
        sa.CheckConstraint("length(wrap_nonce) = 12", name="ck_model_credentials_wrap_nonce"),
        sa.CheckConstraint("length(secret_nonce) = 12", name="ck_model_credentials_secret_nonce"),
        sa.CheckConstraint(
            "length(wrapped_dek) = 48", name="ck_model_credentials_wrapped_dek"
        ),
        sa.CheckConstraint(
            "length(encrypted_secret) BETWEEN 17 AND 4112",
            name="ck_model_credentials_encrypted_secret",
        ),
    )

    # A course may only reference a profile owned by the same user. Purpose and
    # soft-delete state remain enforced by the service transaction.
    op.execute(
        "ALTER TABLE courses ADD CONSTRAINT fk_courses_generation_profile_owner "
        "FOREIGN KEY (generation_profile_id, owner_id) "
        "REFERENCES model_profiles (id, owner_id) ON DELETE RESTRICT"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE courses DROP CONSTRAINT IF EXISTS fk_courses_generation_profile_owner"
    )
    op.execute("DROP TRIGGER IF EXISTS model_profiles_set_updated_at ON model_profiles")
    op.drop_table("model_credentials")
    op.drop_table("model_profiles")
