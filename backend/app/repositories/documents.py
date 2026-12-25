"""PostgreSQL persistence for documents, immutable versions and audit events."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.domain.documents import UNFINISHED_STATES

_UNFINISHED_SQL = ", ".join(f"'{state.value}'" for state in sorted(UNFINISHED_STATES))


def owned_course(
    db: Session, owner_id: UUID, course_id: UUID, *, include_archived: bool = False
):
    sql = "SELECT * FROM courses WHERE id=:course AND owner_id=:owner"
    if not include_archived:
        sql += " AND archived_at IS NULL"
    return db.execute(
        text(sql), {"course": course_id, "owner": owner_id}
    ).mappings().one_or_none()


def get_document(
    db: Session,
    owner_id: UUID,
    document_id: UUID,
    *,
    lock: bool = False,
    include_deleted: bool = False,
):
    sql = "SELECT * FROM documents WHERE id=:id AND owner_id=:owner"
    if not include_deleted:
        sql += " AND deleted_at IS NULL"
    if lock:
        sql += " FOR UPDATE"
    return db.execute(
        text(sql), {"id": document_id, "owner": owner_id}
    ).mappings().one_or_none()


def list_documents_page(
    db: Session,
    owner_id: UUID,
    course_id: UUID,
    limit: int,
    before: tuple[datetime, UUID] | None,
):
    sql = (
        "SELECT * FROM documents "
        "WHERE owner_id=:owner AND course_id=:course AND deleted_at IS NULL"
    )
    params: dict[str, Any] = {"owner": owner_id, "course": course_id, "limit": limit}
    if before is not None:
        sql += " AND (created_at, id) < (:created, :before_id)"
        params.update(created=before[0], before_id=before[1])
    sql += " ORDER BY created_at DESC, id DESC LIMIT :limit"
    return db.execute(text(sql), params).mappings().all()


def insert_document(
    db: Session,
    *,
    document_id: UUID,
    course_id: UUID,
    owner_id: UUID,
    title: str,
    status: str,
    publication_generation: int,
    version: int,
    now: datetime,
):
    return (
        db.execute(
            text("""
                INSERT INTO documents
                    (id, course_id, owner_id, title, current_version_id, status,
                     publication_generation, version, created_at, updated_at)
                VALUES
                    (:id, :course_id, :owner_id, :title, NULL, :status,
                     :publication_generation, :version, :now, :now)
                RETURNING *
            """),
            {
                "id": document_id,
                "course_id": course_id,
                "owner_id": owner_id,
                "title": title,
                "status": status,
                "publication_generation": publication_generation,
                "version": version,
                "now": now,
            },
        )
        .mappings()
        .one()
    )


def insert_version(
    db: Session,
    *,
    version_id: UUID,
    document_id: UUID,
    course_id: UUID,
    owner_id: UUID,
    version_no: int,
    object_key: str,
    original_filename: str,
    sha256: str,
    size_bytes: int,
    media_type: str,
    file_extension: str,
    embedding_profile: str | None,
    status: str = "QUEUED",
    parser_profile: str | None = None,
    chunking_profile: str | None = None,
    index_name: str | None = None,
    created_at: datetime,
):
    return (
        db.execute(
            text("""
                INSERT INTO document_versions
                    (id, document_id, course_id, owner_id, version_no, object_key,
                     original_filename, sha256, size_bytes, media_type, file_extension,
                     parser_profile, chunking_profile, embedding_profile, index_name,
                     status, failure_code, failure_detail, created_at)
                VALUES
                    (:id, :document_id, :course_id, :owner_id, :version_no, :object_key,
                     :original_filename, :sha256, :size_bytes, :media_type, :file_extension,
                     :parser_profile, :chunking_profile, :embedding_profile, :index_name,
                     :status, NULL, NULL, :created_at)
                RETURNING *
            """),
            {
                "id": version_id,
                "document_id": document_id,
                "course_id": course_id,
                "owner_id": owner_id,
                "version_no": version_no,
                "object_key": object_key,
                "original_filename": original_filename,
                "sha256": sha256,
                "size_bytes": size_bytes,
                "media_type": media_type,
                "file_extension": file_extension,
                "parser_profile": parser_profile,
                "chunking_profile": chunking_profile,
                "embedding_profile": embedding_profile,
                "index_name": index_name,
                "status": status,
                "created_at": created_at,
            },
        )
        .mappings()
        .one()
    )


def get_version(
    db: Session,
    version_id: UUID,
    *,
    document_id: UUID | None = None,
    lock: bool = False,
):
    sql = "SELECT * FROM document_versions WHERE id=:id"
    params: dict[str, Any] = {"id": version_id}
    if document_id is not None:
        sql += " AND document_id=:document_id"
        params["document_id"] = document_id
    if lock:
        sql += " FOR UPDATE"
    return db.execute(text(sql), params).mappings().one_or_none()


def latest_version(db: Session, document_id: UUID, *, lock: bool = False):
    sql = (
        "SELECT * FROM document_versions WHERE document_id=:document_id "
        "ORDER BY version_no DESC, id DESC LIMIT 1"
    )
    if lock:
        sql += " FOR UPDATE"
    return db.execute(text(sql), {"document_id": document_id}).mappings().one_or_none()


def max_version_no(db: Session, document_id: UUID) -> int:
    return int(
        db.scalar(
            text(
                "SELECT COALESCE(MAX(version_no), 0) FROM document_versions "
                "WHERE document_id=:document_id"
            ),
            {"document_id": document_id},
        )
        or 0
    )


def has_unfinished_version(db: Session, document_id: UUID) -> bool:
    return (
        db.scalar(
            text(
                "SELECT 1 FROM document_versions "
                f"WHERE document_id=:document_id AND status IN ({_UNFINISHED_SQL}) LIMIT 1"
            ),
            {"document_id": document_id},
        )
        is not None
    )


def list_versions_page(
    db: Session,
    document_id: UUID,
    limit: int,
    before: tuple[int, UUID] | None,
):
    sql = "SELECT * FROM document_versions WHERE document_id=:document_id"
    params: dict[str, Any] = {"document_id": document_id, "limit": limit}
    if before is not None:
        sql += " AND (version_no, id) < (:version_no, :before_id)"
        params.update(version_no=before[0], before_id=before[1])
    sql += " ORDER BY version_no DESC, id DESC LIMIT :limit"
    return db.execute(text(sql), params).mappings().all()


def document_versions(db: Session, document_id: UUID):
    return (
        db.execute(
            text(
                "SELECT * FROM document_versions WHERE document_id=:document_id "
                "ORDER BY version_no ASC, id ASC"
            ),
            {"document_id": document_id},
        )
        .mappings()
        .all()
    )


def version_object_keys(db: Session, document_id: UUID) -> list[str]:
    return list(
        db.scalars(
            text(
                "SELECT object_key FROM document_versions WHERE document_id=:document_id "
                "ORDER BY version_no ASC, id ASC"
            ),
            {"document_id": document_id},
        ).all()
    )


def update_document_for_replacement(
    db: Session,
    *,
    owner_id: UUID,
    document_id: UUID,
    status: str,
    now: datetime,
):
    return (
        db.execute(
            text("""
                UPDATE documents
                SET status=:status,
                    publication_generation=publication_generation+1,
                    version=version+1,
                    updated_at=:now
                WHERE id=:id AND owner_id=:owner AND deleted_at IS NULL
                RETURNING *
            """),
            {"status": status, "now": now, "id": document_id, "owner": owner_id},
        )
        .mappings()
        .one_or_none()
    )


def reset_version_for_retry(
    db: Session, *, owner_id: UUID, version_id: UUID, now: datetime
):
    return (
        db.execute(
            text("""
                UPDATE document_versions
                SET status='QUEUED', failure_code=NULL, failure_detail=NULL
                WHERE id=:id AND owner_id=:owner AND status='FAILED'
                RETURNING *
            """),
            {"id": version_id, "owner": owner_id},
        )
        .mappings()
        .one_or_none()
    )


def update_document_for_retry(
    db: Session,
    *,
    owner_id: UUID,
    document_id: UUID,
    status: str,
    now: datetime,
):
    return (
        db.execute(
            text("""
                UPDATE documents
                SET status=:status,
                    publication_generation=publication_generation+1,
                    version=version+1,
                    updated_at=:now
                WHERE id=:id AND owner_id=:owner AND deleted_at IS NULL
                RETURNING *
            """),
            {"status": status, "now": now, "id": document_id, "owner": owner_id},
        )
        .mappings()
        .one_or_none()
    )


def archive_document(
    db: Session,
    *,
    owner_id: UUID,
    document_id: UUID,
    expected_version: int,
    now: datetime,
):
    return (
        db.execute(
            text("""
                UPDATE documents
                SET deleted_at=:now,
                    current_version_id=NULL,
                    status='ARCHIVED',
                    publication_generation=publication_generation+1,
                    version=version+1,
                    updated_at=:now
                WHERE id=:id AND owner_id=:owner AND deleted_at IS NULL
                  AND version=:expected_version
                RETURNING *
            """),
            {
                "now": now,
                "id": document_id,
                "owner": owner_id,
                "expected_version": expected_version,
            },
        )
        .mappings()
        .one_or_none()
    )


def archive_versions(db: Session, document_id: UUID, *, now: datetime):
    rows = (
        db.execute(
            text(
                "SELECT * FROM document_versions WHERE document_id=:document_id "
                "AND status <> 'ARCHIVED' ORDER BY version_no ASC FOR UPDATE"
            ),
            {"document_id": document_id},
        )
        .mappings()
        .all()
    )
    if rows:
        db.execute(
            text(
                "UPDATE document_versions SET status='ARCHIVED', archived_at=:now "
                "WHERE document_id=:document_id AND status <> 'ARCHIVED'"
            ),
            {"document_id": document_id, "now": now},
        )
    return rows


def cancel_ingest_tasks(db: Session, version_ids: list[UUID], *, now: datetime) -> int:
    changed = 0
    for version_id in version_ids:
        changed += db.execute(
            text("""
                UPDATE job_tasks
                SET status='CANCELLED',
                    lease_owner=NULL,
                    lease_token=NULL,
                    lease_expires_at=NULL,
                    completed_at=:now,
                    updated_at=:now
                WHERE task_type='ingest_document'
                  AND aggregate_type='document_version'
                  AND aggregate_id=:aggregate_id
                  AND status IN ('PENDING','RETRY_WAIT','LEASED')
            """),
            {"aggregate_id": version_id, "now": now},
        ).rowcount or 0
    return changed


def insert_version_event(
    db: Session,
    *,
    event_id: UUID,
    document_version_id: UUID,
    from_status: str | None,
    to_status: str,
    task_id: UUID | None,
    error_code: str | None,
    now: datetime,
):
    return (
        db.execute(
            text("""
                INSERT INTO document_version_events
                    (id, document_version_id, from_status, to_status, task_id,
                     error_code, created_at)
                VALUES
                    (:id, :version_id, :from_status, :to_status, :task_id,
                     :error_code, :now)
                RETURNING *
            """),
            {
                "id": event_id,
                "version_id": document_version_id,
                "from_status": from_status,
                "to_status": to_status,
                "task_id": task_id,
                "error_code": error_code,
                "now": now,
            },
        )
        .mappings()
        .one()
    )


def find_duplicate_version(
    db: Session,
    *,
    owner_id: UUID,
    course_id: UUID,
    sha256: str,
    parser_profile: str | None,
    chunking_profile: str | None,
    embedding_profile: str,
):
    """Same course content hash plus identical parse/chunk/embedding profiles.

    The original filename is display-only and intentionally not part of duplicate
    detection; content identity is the immutable SHA-256 and processing profile.
    """
    return (
        db.execute(
            text("""
                SELECT version.*, document.title AS document_title
                FROM document_versions AS version
                JOIN documents AS document ON document.id = version.document_id
                WHERE document.owner_id=:owner_id
                  AND document.course_id=:course_id
                  AND document.deleted_at IS NULL
                  AND version.sha256=:sha256
                  AND version.parser_profile IS NOT DISTINCT FROM :parser_profile
                  AND version.chunking_profile IS NOT DISTINCT FROM :chunking_profile
                  AND version.embedding_profile IS NOT DISTINCT FROM :embedding_profile
                  AND version.status NOT IN ('FAILED','ARCHIVED')
                ORDER BY version.created_at ASC, version.id ASC
                LIMIT 1
            """),
            {
                "owner_id": owner_id,
                "course_id": course_id,
                "sha256": sha256,
                "parser_profile": parser_profile,
                "chunking_profile": chunking_profile,
                "embedding_profile": embedding_profile,
            },
        )
        .mappings()
        .one_or_none()
    )
