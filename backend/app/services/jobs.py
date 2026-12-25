"""Transactional job enqueue, leased claims, failure transitions and fencing."""

import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.time import utc_now
from app.domain.jobs import (
    FailureDecision,
    FailureKind,
    JobValidationError,
    LeaseLostError,
    decide_failure,
    safe_error_code,
)
from app.repositories import jobs as repo
from app.schemas.enums import JobState
from app.schemas.jobs import ClaimedTask, JobTask, NewJobTask, NewOutboxEvent


def _job_task(row) -> JobTask:
    values = dict(row)
    values["status"] = JobState(values["status"])
    return JobTask.model_validate(values)


def _claimed(row) -> ClaimedTask:
    return ClaimedTask(
        id=row["id"],
        owner_id=row["owner_id"],
        course_id=row["course_id"],
        task_type=row["task_type"],
        aggregate_type=row["aggregate_type"],
        aggregate_id=row["aggregate_id"],
        idempotency_key=row["idempotency_key"],
        payload_json=dict(row["payload_json"]),
        attempts=row["attempts"],
        max_attempts=row["max_attempts"],
        lease_token=row["lease_token"],
        lease_owner=row["lease_owner"],
        lease_expires_at=row["lease_expires_at"],
    )


class JobService:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        settings: Settings,
        *,
        clock: Callable[[], datetime] = utc_now,
        rng: Callable[[float, float], float] = random.uniform,
    ):
        self.sessions = sessions
        self.settings = settings
        self.clock = clock
        self.rng = rng

    def enqueue(self, tx: Session, event: NewOutboxEvent, task: NewJobTask) -> JobTask:
        """Write one task and its immutable outbox event in the caller's transaction."""
        if event.owner_id != task.owner_id or event.course_id != task.course_id:
            raise JobValidationError("JOB_SCOPE_MISMATCH")
        if event.aggregate_type != task.aggregate_type or event.aggregate_id != task.aggregate_id:
            raise JobValidationError("JOB_AGGREGATE_MISMATCH")
        if task.course_id is not None and not repo.course_owned(tx, task.owner_id, task.course_id):
            raise JobValidationError("JOB_COURSE_NOT_OWNED")

        now = self.clock()
        max_attempts = task.max_attempts or self.settings.job_max_attempts
        row = repo.insert_job_task(
            tx,
            task_id=uuid4(),
            task=task,
            max_attempts=max_attempts,
            next_attempt_at=now,
            now=now,
        )
        if row is None:
            existing = repo.find_task_by_scope(
                tx, task.task_type, task.aggregate_id, task.idempotency_key
            )
            if existing is None:
                raise JobValidationError("JOB_TASK_CONFLICT_UNRESOLVED")
            if (
                existing.owner_id != task.owner_id
                or existing.course_id != task.course_id
                or existing.aggregate_type != task.aggregate_type
            ):
                raise JobValidationError("JOB_IDEMPOTENCY_SCOPE_MISMATCH")
            return _job_task(existing)

        repo.insert_outbox_event(
            tx,
            event_id=event.id or uuid4(),
            event=event,
            job_task_id=row["id"],
            created_at=now,
        )
        return _job_task(row)

    def claim_next(self, worker_id: str, now: datetime) -> ClaimedTask | None:
        if (
            not isinstance(worker_id, str)
            or not 1 <= len(worker_id.strip()) <= 128
            or any(ord(char) < 32 or ord(char) == 127 for char in worker_id)
        ):
            raise ValueError("invalid worker id")
        token = uuid4()
        with self.sessions.begin() as db:
            row = repo.claim_next(
                db,
                worker_id=worker_id.strip(),
                lease_token=token,
                now=now,
                lease_expires_at=now
                + timedelta(seconds=self.settings.job_lease_seconds),
            )
            return _claimed(row) if row is not None else None

    def heartbeat(
        self, task_id: UUID, lease_token: UUID, expected_attempts: int, now: datetime
    ) -> bool:
        with self.sessions.begin() as db:
            return repo.heartbeat(
                db,
                task_id=task_id,
                lease_token=lease_token,
                attempts=expected_attempts,
                now=now,
                lease_expires_at=now
                + timedelta(seconds=self.settings.job_lease_seconds),
            )

    def commit_if_owner(
        self,
        tx: Session,
        claim: ClaimedTask,
        expected_generation: int | None,
        apply: Callable[[Session], None],
    ) -> bool:
        """Consume the lease only if still owned, then apply business writes atomically."""
        if not repo.consume_success(
            tx, claim, now=self.clock(), expected_generation=expected_generation
        ):
            return False
        apply(tx)
        return True

    def record_failure(
        self,
        claim: ClaimedTask,
        kind: FailureKind | str,
        error_code: str | None = None,
        now: datetime | None = None,
    ) -> str | None:
        """Record a lease-guarded failure transition; None means ownership was lost."""
        kind = FailureKind(kind)
        now = now or self.clock()
        defaults = {
            FailureKind.PERMANENT: "JOB_PERMANENT_ERROR",
            FailureKind.RETRYABLE: "JOB_RETRYABLE_ERROR",
            FailureKind.CANCELLED: "JOB_CANCELLED_ERROR",
        }
        code = safe_error_code(error_code, defaults[kind])
        decision: FailureDecision = decide_failure(
            claim.attempts,
            claim.max_attempts,
            kind,
            self.rng,
            cap=self.settings.job_backoff_cap_seconds,
            jitter=self.settings.job_backoff_jitter_seconds,
        )
        terminal = decision.status in {"FAILED", "DEAD_LETTER", "CANCELLED"}
        next_attempt_at = now
        if decision.status == "RETRY_WAIT":
            next_attempt_at = now + timedelta(seconds=decision.retry_delay_seconds or 0.0)
        with self.sessions.begin() as db:
            changed = repo.finish_failure(
                db,
                claim,
                status=decision.status,
                terminal=terminal,
                next_attempt_at=next_attempt_at,
                error_code=code,
                now=now,
            )
        return decision.status if changed else None

    def cancel(self, task_id: UUID, owner_id: UUID | None = None) -> bool:
        with self.sessions.begin() as db:
            return repo.cancel_task(
                db, task_id=task_id, owner_id=owner_id, now=self.clock()
            )

    def recover(self, now: datetime | None = None) -> list[UUID]:
        """Dead-letter only expired leases already at max_attempts."""
        now = now or self.clock()
        with self.sessions.begin() as db:
            return repo.recover_expired(db, now=now)

    def release_unstarted(self, claim: ClaimedTask, now: datetime | None = None) -> bool:
        now = now or self.clock()
        with self.sessions.begin() as db:
            return repo.release_lease(db, claim, now=now)

    def defer(
        self, claim: ClaimedTask, delay_seconds: float, now: datetime | None = None
    ) -> bool:
        """Return an owned lease to PENDING without consuming an attempt."""
        if delay_seconds < 0:
            raise ValueError("defer delay must be non-negative")
        now = now or self.clock()
        with self.sessions.begin() as db:
            return repo.release_lease(
                db,
                claim,
                now=now,
                next_attempt_at=now + timedelta(seconds=delay_seconds),
            )

    def get_task(self, task_id: UUID) -> JobTask | None:
        with self.sessions() as db:
            row = repo.get_task(db, task_id)
        return _job_task(row) if row is not None else None


def _noop_apply(tx: Session) -> None:
    return None


@dataclass(frozen=True)
class JobContext:
    """Per-claim handler context; handlers must use commit() for terminal success."""

    claim: ClaimedTask
    sessions: sessionmaker[Session]
    service: JobService

    def commit(
        self,
        apply: Callable[[Session], None] = _noop_apply,
        expected_generation: int | None = None,
    ) -> None:
        with self.sessions.begin() as tx:
            if not self.service.commit_if_owner(tx, self.claim, expected_generation, apply):
                raise LeaseLostError("task lease is no longer owned")


Handler = Callable[[JobContext], None]
