"""PostgreSQL persistence for durable jobs, leases, and immutable outbox facts."""

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.schemas.jobs import ClaimedTask, NewJobTask, NewOutboxEvent


def course_owned(db: Session, owner_id: UUID, course_id: UUID) -> bool:
    return (
        db.scalar(
            text("SELECT 1 FROM courses WHERE id=:course AND owner_id=:owner"),
            {"course": course_id, "owner": owner_id},
        )
        is not None
    )


def insert_job_task(
    db: Session,
    *,
    task_id: UUID,
    task: NewJobTask,
    max_attempts: int,
    next_attempt_at: datetime,
    now: datetime,
):
    return (
        db.execute(
            text("""
                INSERT INTO job_tasks
                    (id, owner_id, course_id, task_type, aggregate_type, aggregate_id,
                     idempotency_key, payload_json, status, attempts, max_attempts,
                     next_attempt_at, created_at, updated_at)
                VALUES
                    (:id, :owner_id, :course_id, :task_type, :aggregate_type, :aggregate_id,
                     :idempotency_key, CAST(:payload AS jsonb), 'PENDING', 0, :max_attempts,
                     :next_attempt_at, :now, :now)
                ON CONFLICT ON CONSTRAINT uq_job_tasks_scope DO NOTHING
                RETURNING *
            """),
            {
                "id": task_id,
                "owner_id": task.owner_id,
                "course_id": task.course_id,
                "task_type": task.task_type,
                "aggregate_type": task.aggregate_type,
                "aggregate_id": task.aggregate_id,
                "idempotency_key": task.idempotency_key,
                "payload": json.dumps(task.payload, ensure_ascii=False, sort_keys=True),
                "max_attempts": max_attempts,
                "next_attempt_at": next_attempt_at,
                "now": now,
            },
        )
        .mappings()
        .one_or_none()
    )


def find_task_by_scope(
    db: Session, task_type: str, aggregate_id: UUID, idempotency_key: str
):
    return (
        db.execute(
            text("""
                SELECT * FROM job_tasks
                WHERE task_type=:task_type AND aggregate_id=:aggregate_id
                  AND idempotency_key=:key
            """),
            {
                "task_type": task_type,
                "aggregate_id": aggregate_id,
                "key": idempotency_key,
            },
        )
        .mappings()
        .one_or_none()
    )


def insert_outbox_event(
    db: Session,
    *,
    event_id: UUID,
    event: NewOutboxEvent,
    job_task_id: UUID,
    created_at: datetime,
):
    return (
        db.execute(
            text("""
                INSERT INTO outbox_events
                    (id, owner_id, course_id, event_type, aggregate_type, aggregate_id,
                     generation, payload_json, job_task_id, created_at)
                VALUES
                    (:id, :owner_id, :course_id, :event_type, :aggregate_type, :aggregate_id,
                     :generation, CAST(:payload AS jsonb), :job_task_id, :created_at)
                RETURNING *
            """),
            {
                "id": event_id,
                "owner_id": event.owner_id,
                "course_id": event.course_id,
                "event_type": event.event_type,
                "aggregate_type": event.aggregate_type,
                "aggregate_id": event.aggregate_id,
                "generation": event.generation,
                "payload": json.dumps(event.payload, ensure_ascii=False, sort_keys=True),
                "job_task_id": job_task_id,
                "created_at": created_at,
            },
        )
        .mappings()
        .one()
    )


def claim_next(
    db: Session,
    *,
    worker_id: str,
    lease_token: UUID,
    now: datetime,
    lease_expires_at: datetime,
):
    return (
        db.execute(
            text("""
                WITH candidate AS (
                    SELECT id
                    FROM job_tasks
                    WHERE attempts < max_attempts
                      AND (
                        (status IN ('PENDING', 'RETRY_WAIT') AND next_attempt_at <= :now)
                        OR (status = 'LEASED' AND lease_expires_at <= :now)
                      )
                    ORDER BY next_attempt_at ASC, created_at ASC, id ASC
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                UPDATE job_tasks AS task
                SET status='LEASED',
                    attempts=task.attempts + 1,
                    lease_owner=:worker_id,
                    lease_token=:lease_token,
                    lease_expires_at=:lease_expires_at,
                    started_at=COALESCE(task.started_at, :now),
                    last_heartbeat_at=:now,
                    updated_at=:now
                FROM candidate
                WHERE task.id=candidate.id
                RETURNING task.*
            """),
            {
                "worker_id": worker_id,
                "lease_token": lease_token,
                "lease_expires_at": lease_expires_at,
                "now": now,
            },
        )
        .mappings()
        .one_or_none()
    )


def heartbeat(
    db: Session,
    *,
    task_id: UUID,
    lease_token: UUID,
    attempts: int,
    now: datetime,
    lease_expires_at: datetime,
) -> bool:
    updated = db.scalar(
        text("""
            UPDATE job_tasks
            SET lease_expires_at=:lease_expires_at,
                last_heartbeat_at=:now,
                updated_at=:now
            WHERE id=:id AND lease_token=:lease_token AND attempts=:attempts
              AND status='LEASED' AND lease_expires_at > :now
            RETURNING id
        """),
        {
            "id": task_id,
            "lease_token": lease_token,
            "attempts": attempts,
            "now": now,
            "lease_expires_at": lease_expires_at,
        },
    )
    return updated is not None


def consume_success(
    db: Session,
    claim: ClaimedTask,
    *,
    now: datetime,
    expected_generation: int | None,
) -> bool:
    updated = db.scalar(
        text("""
            UPDATE job_tasks AS task
            SET status='SUCCEEDED',
                lease_owner=NULL,
                lease_token=NULL,
                lease_expires_at=NULL,
                completed_at=:now,
                last_error_code=NULL,
                last_error_detail=NULL,
                updated_at=:now
            WHERE task.id=:id
              AND task.lease_token=:lease_token
              AND task.attempts=:attempts
              AND task.status='LEASED'
              AND task.lease_expires_at > :now
              AND (
                CAST(:expected_generation AS integer) IS NULL
                OR EXISTS (
                    SELECT 1 FROM outbox_events AS event
                    WHERE event.job_task_id=task.id
                      AND event.generation=:expected_generation
                )
              )
            RETURNING task.id
        """),
        {
            "id": claim.id,
            "lease_token": claim.lease_token,
            "attempts": claim.attempts,
            "now": now,
            "expected_generation": expected_generation,
        },
    )
    return updated is not None


def finish_failure(
    db: Session,
    claim: ClaimedTask,
    *,
    status: str,
    terminal: bool,
    next_attempt_at: datetime,
    error_code: str,
    now: datetime,
) -> bool:
    updated = db.scalar(
        text("""
            UPDATE job_tasks
            SET status=:status,
                lease_owner=NULL,
                lease_token=NULL,
                lease_expires_at=NULL,
                next_attempt_at=:next_attempt_at,
                completed_at=CASE WHEN :terminal THEN :now ELSE NULL END,
                last_error_code=:error_code,
                last_error_detail=NULL,
                updated_at=:now
            WHERE id=:id AND lease_token=:lease_token AND attempts=:attempts
              AND status='LEASED' AND lease_expires_at > :now
            RETURNING id
        """),
        {
            "status": status,
            "terminal": terminal,
            "next_attempt_at": next_attempt_at,
            "error_code": error_code,
            "now": now,
            "id": claim.id,
            "lease_token": claim.lease_token,
            "attempts": claim.attempts,
        },
    )
    return updated is not None


def recover_expired(db: Session, *, now: datetime) -> list[UUID]:
    rows = db.scalars(
        text("""
            UPDATE job_tasks
            SET status='DEAD_LETTER',
                lease_owner=NULL,
                lease_token=NULL,
                lease_expires_at=NULL,
                next_attempt_at=:now,
                completed_at=:now,
                last_error_code='LEASE_EXHAUSTED',
                last_error_detail=NULL,
                updated_at=:now
            WHERE status='LEASED'
              AND lease_expires_at <= :now
              AND attempts >= max_attempts
            RETURNING id
        """),
        {"now": now},
    ).all()
    return sorted(rows, key=str)


def release_lease(
    db: Session,
    claim: ClaimedTask,
    *,
    now: datetime,
    next_attempt_at: datetime | None = None,
) -> bool:
    """Return an owned lease to PENDING without consuming an attempt."""
    released = db.scalar(
        text("""
            UPDATE job_tasks
            SET status='PENDING',
                attempts=GREATEST(attempts - 1, 0),
                lease_owner=NULL,
                lease_token=NULL,
                lease_expires_at=NULL,
                next_attempt_at=:next_attempt_at,
                updated_at=:now
            WHERE id=:id AND lease_token=:lease_token AND attempts=:attempts
              AND status='LEASED' AND lease_expires_at > :now
            RETURNING id
        """),
        {
            "id": claim.id,
            "lease_token": claim.lease_token,
            "attempts": claim.attempts,
            "now": now,
            "next_attempt_at": next_attempt_at or now,
        },
    )
    return released is not None


def cancel_task(
    db: Session, *, task_id: UUID, owner_id: UUID | None, now: datetime
) -> bool:
    cancelled = db.scalar(
        text("""
            UPDATE job_tasks
            SET status='CANCELLED',
                lease_owner=NULL,
                lease_token=NULL,
                lease_expires_at=NULL,
                completed_at=:now,
                updated_at=:now
            WHERE id=:id
              AND (CAST(:owner_id AS uuid) IS NULL OR owner_id=:owner_id)
              AND status IN ('PENDING', 'RETRY_WAIT', 'LEASED')
            RETURNING id
        """),
        {"id": task_id, "owner_id": owner_id, "now": now},
    )
    return cancelled is not None


def get_task(db: Session, task_id: UUID) -> dict[str, Any] | None:
    row = (
        db.execute(text("SELECT * FROM job_tasks WHERE id=:id"), {"id": task_id})
        .mappings()
        .one_or_none()
    )
    return dict(row) if row is not None else None
