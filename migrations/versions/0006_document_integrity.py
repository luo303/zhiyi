"""Add pending idempotency snapshots and guard the current document version.

Revision ID: 0006_document_integrity
Revises: 0005_documents
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_document_integrity"
down_revision: str | None = "0005_documents"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Pending upload idempotency records store the planned response snapshot so a
    # same-request replay can return REPLAY_PENDING with the original aggregate IDs.
    op.add_column(
        "idempotency_records",
        sa.Column("attempt_token", sa.UUID(), nullable=True),
    )
    op.drop_constraint("ck_idempotency_result", "idempotency_records", type_="check")
    op.create_check_constraint(
        "ck_idempotency_result",
        "idempotency_records",
        "status IN ('PENDING','COMPLETED') AND "
        "(status = 'PENDING' OR result_ref IS NOT NULL)",
    )

    # document_versions.status ACTIVE -> anything else is rejected while the
    # document still points at that version; callers must first move or clear
    # documents.current_version_id (e.g. F06 publish or T05 delete).
    op.execute("""
        CREATE OR REPLACE FUNCTION zhiyi_guard_document_version_status() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.status = 'ACTIVE' AND NEW.status <> 'ACTIVE' THEN
                IF EXISTS (
                    SELECT 1 FROM documents WHERE current_version_id = OLD.id
                ) THEN
                    RAISE EXCEPTION 'current document version must be retired through documents.current_version_id'
                        USING ERRCODE = 'check_violation';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute(
        "CREATE TRIGGER document_versions_guard_status "
        "BEFORE UPDATE OF status ON document_versions "
        "FOR EACH ROW EXECUTE FUNCTION zhiyi_guard_document_version_status()"
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS document_versions_guard_status ON document_versions"
    )
    op.execute("DROP FUNCTION IF EXISTS zhiyi_guard_document_version_status()")
    op.drop_constraint("ck_idempotency_result", "idempotency_records", type_="check")
    # Restore the original 0002 constraint; pending snapshots cannot be represented.
    op.execute(
        "UPDATE idempotency_records SET result_ref = NULL WHERE status = 'PENDING'"
    )
    op.create_check_constraint(
        "ck_idempotency_result",
        "idempotency_records",
        "(status='PENDING' AND result_ref IS NULL) OR "
        "(status='COMPLETED' AND result_ref IS NOT NULL)",
    )
    op.drop_column("idempotency_records", "attempt_token")
