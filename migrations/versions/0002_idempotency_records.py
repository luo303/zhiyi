"""Track owner-scoped idempotent operations and replayable results."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002_idempotency_records"
down_revision = "0001_identity_courses"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "idempotency_records",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("owner_id", sa.UUID(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("operation", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("aggregate_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("result_ref", JSONB()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "owner_id", "operation", "idempotency_key", name="uq_idempotency_scope"
        ),
        sa.CheckConstraint("operation IN ('COURSE_CREATE')", name="ck_idempotency_operation"),
        sa.CheckConstraint("length(idempotency_key) BETWEEN 1 AND 128", name="ck_idempotency_key"),
        sa.CheckConstraint(
            "(status='PENDING' AND result_ref IS NULL) OR (status='COMPLETED' AND result_ref IS NOT NULL)",
            name="ck_idempotency_result",
        ),
    )


def downgrade():
    op.drop_table("idempotency_records")
