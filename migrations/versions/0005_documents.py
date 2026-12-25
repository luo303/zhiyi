"""Add immutable course documents, versions and version audit events.

Revision ID: 0005_documents
Revises: 0004_model_profiles
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_documents"
down_revision: str | None = "0004_model_profiles"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

utc_now = sa.text("CURRENT_TIMESTAMP")
STATES = (
    "'UPLOADING','QUEUED','PARSING','CHUNKING','EMBEDDING','INDEXING',"
    "'READY','ACTIVE','RETIRING','ARCHIVED','FAILED'"
)
UNFINISHED = "'UPLOADING','QUEUED','PARSING','CHUNKING','EMBEDDING','INDEXING','READY'"


def upgrade() -> None:
    # Owner scope is enforced through composite keys across courses, documents
    # and document versions.
    op.create_unique_constraint("uq_courses_id_owner", "courses", ["id", "owner_id"])

    op.create_table(
        "documents",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("course_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("current_version_id", postgresql.UUID(as_uuid=True)),
        sa.Column("status", sa.String(24), nullable=False, server_default="QUEUED"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=utc_now),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=utc_now),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("publication_generation", sa.Integer(), nullable=False, server_default="1"),
        sa.ForeignKeyConstraint(
            ["course_id", "owner_id"],
            ["courses.id", "courses.owner_id"],
            name="fk_documents_course_owner",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "id", "course_id", "owner_id", name="uq_documents_scope"
        ),
        sa.CheckConstraint(f"status IN ({STATES})", name="ck_documents_status"),
        sa.CheckConstraint(
            "length(trim(title)) BETWEEN 1 AND 255", name="ck_documents_title"
        ),
        sa.CheckConstraint("version >= 1", name="ck_documents_version"),
        sa.CheckConstraint(
            "publication_generation >= 1", name="ck_documents_publication_generation"
        ),
    )
    op.create_index(
        "ix_documents_course_created",
        "documents",
        ["course_id", "created_at", "id"],
    )
    op.create_index(
        "ix_documents_owner_course",
        "documents",
        ["owner_id", "course_id", "deleted_at"],
    )
    op.create_index("ix_documents_current_version", "documents", ["current_version_id"])

    op.create_table(
        "document_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("course_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("object_key", sa.String(512), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("sha256", sa.CHAR(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("media_type", sa.String(150), nullable=False),
        sa.Column("file_extension", sa.String(12), nullable=False),
        sa.Column("parser_profile", sa.String(80)),
        sa.Column("chunking_profile", sa.String(80)),
        sa.Column("embedding_profile", sa.String(128)),
        sa.Column("index_name", sa.String(255)),
        sa.Column("status", sa.String(24), nullable=False, server_default="QUEUED"),
        sa.Column("failure_code", sa.String(80)),
        sa.Column("failure_detail", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=utc_now),
        sa.Column("activated_at", sa.DateTime(timezone=True)),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["document_id", "course_id", "owner_id"],
            ["documents.id", "documents.course_id", "documents.owner_id"],
            name="fk_document_versions_document_scope",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("object_key", name="uq_document_versions_object_key"),
        sa.UniqueConstraint(
            "document_id", "version_no", name="uq_document_versions_version_no"
        ),
        sa.CheckConstraint("version_no >= 1", name="ck_document_versions_version_no"),
        sa.CheckConstraint("size_bytes >= 0", name="ck_document_versions_size_bytes"),
        sa.CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$'", name="ck_document_versions_sha256"
        ),
        sa.CheckConstraint(f"status IN ({STATES})", name="ck_document_versions_status"),
        sa.CheckConstraint(
            "failure_code IS NULL OR length(failure_code) BETWEEN 1 AND 80",
            name="ck_document_versions_failure_code",
        ),
        sa.CheckConstraint(
            "length(original_filename) BETWEEN 1 AND 255",
            name="ck_document_versions_original_filename",
        ),
        sa.CheckConstraint(
            "length(object_key) BETWEEN 1 AND 512",
            name="ck_document_versions_object_key",
        ),
        sa.CheckConstraint(
            "file_extension IN ('pdf','docx','pptx','md')",
            name="ck_document_versions_extension",
        ),
    )
    op.create_index(
        "ix_document_versions_document_version",
        "document_versions",
        ["document_id", "version_no", "id"],
    )
    op.create_index(
        "ix_document_versions_course_sha",
        "document_versions",
        ["course_id", "sha256"],
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_document_versions_one_unfinished "
        "ON document_versions (document_id) "
        f"WHERE status IN ({UNFINISHED})"
    )

    op.create_table(
        "document_version_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("document_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("from_status", sa.String(24)),
        sa.Column("to_status", sa.String(24), nullable=False),
        sa.Column("task_id", postgresql.UUID(as_uuid=True)),
        sa.Column("error_code", sa.String(80)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=utc_now),
        sa.ForeignKeyConstraint(
            ["document_version_id"],
            ["document_versions.id"],
            name="fk_document_version_events_version",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["job_tasks.id"],
            name="fk_document_version_events_task",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            f"from_status IS NULL OR from_status IN ({STATES})",
            name="ck_document_version_events_from_status",
        ),
        sa.CheckConstraint(
            f"to_status IN ({STATES})", name="ck_document_version_events_to_status"
        ),
        sa.CheckConstraint(
            "error_code IS NULL OR length(error_code) BETWEEN 1 AND 80",
            name="ck_document_version_events_error_code",
        ),
    )
    op.create_index(
        "ix_document_version_events_version_created",
        "document_version_events",
        ["document_version_id", "created_at", "id"],
    )

    op.execute(
        "CREATE TRIGGER documents_set_updated_at BEFORE UPDATE ON documents "
        "FOR EACH ROW EXECUTE FUNCTION zhiyi_set_updated_at()"
    )

    # A document may only point at an ACTIVE version of the same document.
    op.execute("""
        CREATE OR REPLACE FUNCTION zhiyi_validate_document_current_version() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.current_version_id IS NOT NULL THEN
                IF NOT EXISTS (
                    SELECT 1 FROM document_versions AS version
                    WHERE version.id = NEW.current_version_id
                      AND version.document_id = NEW.id
                      AND version.course_id = NEW.course_id
                      AND version.owner_id = NEW.owner_id
                      AND version.status = 'ACTIVE'
                ) THEN
                    RAISE EXCEPTION 'current_version_id must reference an ACTIVE version of the same document'
                        USING ERRCODE = 'check_violation';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute(
        "CREATE TRIGGER documents_validate_current_version "
        "BEFORE INSERT OR UPDATE OF current_version_id ON documents "
        "FOR EACH ROW EXECUTE FUNCTION zhiyi_validate_document_current_version()"
    )

    # Extend idempotency operations via a forward migration instead of editing 0002.
    op.drop_constraint("ck_idempotency_operation", "idempotency_records", type_="check")
    op.create_check_constraint(
        "ck_idempotency_operation",
        "idempotency_records",
        "operation IN ('COURSE_CREATE','DOCUMENT_MUTATION')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_idempotency_operation", "idempotency_records", type_="check")
    op.create_check_constraint(
        "ck_idempotency_operation",
        "idempotency_records",
        "operation IN ('COURSE_CREATE')",
    )
    op.execute("DROP TRIGGER IF EXISTS documents_validate_current_version ON documents")
    op.execute("DROP FUNCTION IF EXISTS zhiyi_validate_document_current_version()")
    op.execute("DROP TRIGGER IF EXISTS documents_set_updated_at ON documents")
    op.drop_table("document_version_events")
    op.execute("DROP INDEX IF EXISTS uq_document_versions_one_unfinished")
    op.drop_table("document_versions")
    op.drop_table("documents")
    op.drop_constraint("uq_courses_id_owner", "courses", type_="unique")
