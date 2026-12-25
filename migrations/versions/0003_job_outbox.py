"""Add PostgreSQL durable job tasks, leases, and immutable outbox events.

Revision ID: 0003_job_outbox
Revises: 0002_idempotency_records
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_job_outbox"
down_revision: str | None = "0002_idempotency_records"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

utc_now = sa.text("CURRENT_TIMESTAMP")


def upgrade() -> None:
    op.create_table(
        "job_tasks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT", name="fk_job_tasks_owner"),
            nullable=False,
        ),
        sa.Column(
            "course_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("courses.id", ondelete="RESTRICT", name="fk_job_tasks_course"),
            nullable=True,
        ),
        sa.Column("task_type", sa.String(64), nullable=False),
        sa.Column("aggregate_type", sa.String(40), nullable=False),
        sa.Column("aggregate_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(24), nullable=False, server_default="PENDING"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(128)),
        sa.Column("lease_token", postgresql.UUID(as_uuid=True)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=utc_now),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("last_error_code", sa.String(80)),
        sa.Column("last_error_detail", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=utc_now),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=utc_now),
        sa.UniqueConstraint(
            "task_type", "aggregate_id", "idempotency_key", name="uq_job_tasks_scope"
        ),
        sa.CheckConstraint(
            "status IN ('PENDING','LEASED','RETRY_WAIT','SUCCEEDED','FAILED','DEAD_LETTER','CANCELLED')",
            name="ck_job_tasks_status",
        ),
        sa.CheckConstraint(
            "attempts >= 0 AND max_attempts >= 1 AND attempts <= max_attempts",
            name="ck_job_tasks_attempts",
        ),
        sa.CheckConstraint(
            "(status = 'LEASED' AND lease_owner IS NOT NULL AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) "
            "OR (status <> 'LEASED' AND lease_owner IS NULL AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_job_tasks_lease_fields",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(payload_json) = 'object'", name="ck_job_tasks_payload_object"
        ),
        sa.CheckConstraint(
            "length(idempotency_key) BETWEEN 1 AND 160", name="ck_job_tasks_idempotency_key"
        ),
        sa.CheckConstraint(
            "last_error_code IS NULL OR length(last_error_code) BETWEEN 1 AND 80",
            name="ck_job_tasks_error_code",
        ),
        sa.CheckConstraint(
            "lease_owner IS NULL OR length(lease_owner) BETWEEN 1 AND 128",
            name="ck_job_tasks_lease_owner",
        ),
    )
    op.create_index("ix_job_tasks_status_due", "job_tasks", ["status", "next_attempt_at"])
    op.create_index("ix_job_tasks_aggregate", "job_tasks", ["aggregate_type", "aggregate_id"])
    op.create_index(
        "ix_job_tasks_owner_course_created", "job_tasks", ["owner_id", "course_id", "created_at"]
    )
    op.execute(
        "CREATE TRIGGER job_tasks_set_updated_at BEFORE UPDATE ON job_tasks "
        "FOR EACH ROW EXECUTE FUNCTION zhiyi_set_updated_at()"
    )

    op.create_table(
        "outbox_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT", name="fk_outbox_owner"),
            nullable=False,
        ),
        sa.Column(
            "course_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("courses.id", ondelete="RESTRICT", name="fk_outbox_course"),
            nullable=True,
        ),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("aggregate_type", sa.String(40), nullable=False),
        sa.Column("aggregate_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column(
            "job_task_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("job_tasks.id", ondelete="RESTRICT", name="fk_outbox_job_task"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=utc_now),
        sa.CheckConstraint("generation >= 1", name="ck_outbox_generation"),
        sa.CheckConstraint(
            "jsonb_typeof(payload_json) = 'object'", name="ck_outbox_payload_object"
        ),
    )
    op.create_index(
        "ix_outbox_owner_course_created", "outbox_events", ["owner_id", "course_id", "created_at"]
    )
    op.create_index("ix_outbox_aggregate", "outbox_events", ["aggregate_type", "aggregate_id"])
    op.create_index("ix_outbox_job_task", "outbox_events", ["job_task_id"])

    op.execute("""
        CREATE OR REPLACE FUNCTION zhiyi_forbid_outbox_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'outbox_events are immutable';
        END;
        $$
    """)
    op.execute(
        "CREATE TRIGGER outbox_events_immutable BEFORE UPDATE OR DELETE ON outbox_events "
        "FOR EACH ROW EXECUTE FUNCTION zhiyi_forbid_outbox_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TABLE outbox_events")
    op.execute("DROP FUNCTION IF EXISTS zhiyi_forbid_outbox_mutation()")
    op.execute("DROP TABLE job_tasks")
