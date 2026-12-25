from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session


def owned(db: Session, owner: UUID, course: UUID, include_archived: bool, lock: bool):
    sql = "SELECT * FROM courses WHERE owner_id=:owner AND id=:id"
    if not include_archived:
        sql += " AND archived_at IS NULL"
    if lock:
        sql += " FOR UPDATE"
    return db.execute(text(sql), dict(owner=owner, id=course)).mappings().one_or_none()


def page(
    db: Session,
    owner: UUID,
    include_archived: bool,
    limit: int,
    before: tuple[datetime, UUID] | None,
):
    sql = "SELECT * FROM courses WHERE owner_id=:owner"
    params = dict(owner=owner, limit=limit)
    if not include_archived:
        sql += " AND archived_at IS NULL"
    if before:
        sql += " AND (created_at, id) < (:created, :id)"
        params.update(created=before[0], id=before[1])
    sql += " ORDER BY created_at DESC, id DESC LIMIT :limit"
    return db.execute(text(sql), params).mappings().all()


def create(
    db: Session,
    owner: UUID,
    course: UUID,
    title: str,
    description: str,
    profile: str,
    *,
    generation_profile_id: UUID | None = None,
):
    return (
        db.execute(
            text("""
        INSERT INTO courses
            (id, owner_id, title, description, active_index_alias, embedding_profile,
             generation_profile_id)
        VALUES (:id, :owner, :title, :description, :alias, :profile, :generation_profile)
        RETURNING *
    """),
            dict(
                id=course,
                owner=owner,
                title=title,
                description=description,
                alias=f"zhiyi-course-{course.hex}",
                profile=profile,
                generation_profile=generation_profile_id,
            ),
        )
        .mappings()
        .one()
    )


def update(
    db: Session, owner: UUID, course: UUID, version: int, changes: dict, memory_changed: bool
):
    allowed = {
        "title",
        "description",
        "answer_mode",
        "generation_profile_id",
        "archived_at",
        "memory_capture_enabled",
        "personalization_enabled",
    }
    if changes.keys() - allowed:
        raise ValueError("unsupported course changes")
    assignments = [f"{key}=:{key}" for key in changes]
    assignments.append("version=version+1")
    if memory_changed:
        assignments.extend(
            ["settings_updated_at=now()", "memory_settings_version=memory_settings_version+1"]
        )
    sql = "UPDATE courses SET " + ", ".join(assignments)
    sql += " WHERE owner_id=:owner AND id=:id AND version=:version RETURNING *"
    return (
        db.execute(text(sql), dict(changes, owner=owner, id=course, version=version))
        .mappings()
        .one()
    )
