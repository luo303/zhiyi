from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4

from sqlalchemy import text

BASE = datetime(2026, 1, 1, tzinfo=UTC)


class FixedRandom:
    def __call__(self, low: float, high: float) -> float:
        return 0.0


def _enqueue(service, sessions, owner, *, key="recovery-key", task_type="noop", max_attempts=None):
    from app.schemas.jobs import NewJobTask, NewOutboxEvent

    aggregate = uuid4()
    event = NewOutboxEvent(
        owner_id=owner,
        event_type="DOCUMENT_INGEST_REQUESTED",
        aggregate_type="course",
        aggregate_id=aggregate,
        generation=1,
        payload={"generation": 1},
    )
    task = NewJobTask(
        owner_id=owner,
        task_type=task_type,
        aggregate_type="course",
        aggregate_id=aggregate,
        idempotency_key=key,
        payload={"generation": 1},
        max_attempts=max_attempts,
    )
    with sessions.begin() as tx:
        return service.enqueue(tx, event, task)


def _row(sessions, task_id):
    with sessions() as db:
        return db.execute(
            text("SELECT * FROM job_tasks WHERE id=:id"), {"id": task_id}
        ).mappings().one()


def test_recover_dead_letters_exhausted_expired_leases_only(
    job_sessions, migration_settings, job_owner_id
) -> None:
    from app.services.jobs import JobService

    settings = migration_settings.model_copy(update={"job_max_attempts": 2})
    clock = [BASE]
    service = JobService(
        job_sessions, settings, clock=lambda: clock[0], rng=FixedRandom()
    )
    exhausted = _enqueue(service, job_sessions, job_owner_id, key="exhausted")
    first = service.claim_next("worker-a", BASE)
    assert first is not None and first.id == exhausted.id
    clock[0] = BASE + timedelta(seconds=61)
    second = service.claim_next("worker-b", clock[0])
    assert second is not None and second.id == exhausted.id and second.attempts == 2
    clock[0] = BASE + timedelta(seconds=122)
    assert service.recover(clock[0]) == [exhausted.id]
    row = _row(job_sessions, exhausted.id)
    assert row.status == "DEAD_LETTER"
    assert row.attempts == 2 and row.max_attempts == 2
    assert row.completed_at == clock[0]
    assert row.last_error_code == "LEASE_EXHAUSTED"
    assert row.lease_owner is None and row.lease_token is None and row.lease_expires_at is None
    assert service.claim_next("worker-c", clock[0]) is None

    # Expired leases below max_attempts remain reclaimable and are not dead-lettered.
    reclaimable = _enqueue(service, job_sessions, job_owner_id, key="reclaimable")
    claim = service.claim_next("worker-a", clock[0])
    assert claim is not None and claim.id == reclaimable.id
    assert service.recover(clock[0] + timedelta(seconds=61)) == []
    assert _row(job_sessions, claim.id).status == "LEASED"
    reclaimed = service.claim_next("worker-b", clock[0] + timedelta(seconds=61))
    assert reclaimed is not None and reclaimed.id == reclaimable.id
    assert reclaimed.attempts == 2


def test_cancel_prevents_stale_worker_commit(
    job_sessions, migration_settings, job_owner_id, migrated_engine
) -> None:
    from app.services.jobs import JobService

    with migrated_engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS job_test_business "
                "(id uuid PRIMARY KEY, marker text NOT NULL)"
            )
        )
    service = JobService(
        job_sessions, migration_settings, clock=lambda: BASE, rng=FixedRandom()
    )
    created = _enqueue(service, job_sessions, job_owner_id, key="cancel-key")
    claim = service.claim_next("worker-a", BASE)
    assert claim is not None
    assert service.cancel(created.id, owner_id=uuid4()) is False
    assert service.cancel(created.id, owner_id=job_owner_id) is True
    assert service.cancel(created.id, owner_id=job_owner_id) is False
    row = _row(job_sessions, created.id)
    assert row.status == "CANCELLED"
    assert row.completed_at == BASE
    assert row.lease_owner is None and row.lease_token is None
    called = []
    with job_sessions.begin() as tx:
        assert service.commit_if_owner(
            tx, claim, None, lambda tx: called.append("apply")
        ) is False
    assert called == []
    assert service.claim_next("worker-b", BASE) is None

    pending = _enqueue(service, job_sessions, job_owner_id, key="cancel-pending")
    assert service.cancel(pending.id, owner_id=job_owner_id) is True
    assert _row(job_sessions, pending.id).status == "CANCELLED"


def test_worker_noop_completes_and_is_idempotent_per_claim(
    job_sessions, migration_settings, job_owner_id
) -> None:
    from app.services.jobs import JobService
    from app.worker.main import Worker

    service = JobService(job_sessions, migration_settings, clock=lambda: BASE)
    created = _enqueue(service, job_sessions, job_owner_id, key="noop-key")
    worker = Worker(
        job_sessions,
        migration_settings,
        worker_id="test-worker",
        clock=lambda: BASE,
        rng=FixedRandom(),
    )
    assert worker.run_once(BASE) is True
    row = _row(job_sessions, created.id)
    assert row.status == "SUCCEEDED"
    assert row.attempts == 1
    assert row.completed_at == BASE
    assert row.last_error_code is None and row.last_error_detail is None
    assert row.lease_owner is None and row.lease_token is None
    assert worker.run_once(BASE) is False
    with job_sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM job_tasks")) == 1
        assert db.scalar(text("SELECT count(*) FROM outbox_events")) == 1


def test_worker_classifies_permanent_retryable_cancelled_and_unknown_tasks(
    job_sessions, migration_settings, job_owner_id
) -> None:
    from app.domain.jobs import JobCancelledError, JobPermanentError, JobRetryableError
    from app.services.jobs import JobService
    from app.worker.main import Worker

    settings = migration_settings.model_copy(update={"job_max_attempts": 2})
    clock = [BASE]
    service = JobService(job_sessions, settings, clock=lambda: clock[0], rng=FixedRandom())

    def permanent(ctx):
        raise JobPermanentError("unsupported_format")

    def retryable(ctx):
        raise JobRetryableError("temporary_upstream")

    def cancelled(ctx):
        raise JobCancelledError("source_revoked")

    def leaky(ctx):
        raise RuntimeError("super-secret-password-value")

    registry = {
        "test_permanent": permanent,
        "test_retryable": retryable,
        "test_cancelled": cancelled,
        "test_leaky": leaky,
    }
    worker = Worker(
        job_sessions,
        settings,
        worker_id="test-worker",
        registry=registry,
        clock=lambda: clock[0],
        rng=FixedRandom(),
    )

    perm = _enqueue(service, job_sessions, job_owner_id, key="perm", task_type="test_permanent")
    assert worker.run_once(clock[0]) is True
    row = _row(job_sessions, perm.id)
    assert row.status == "FAILED"
    assert row.attempts == 1
    assert row.last_error_code == "UNSUPPORTED_FORMAT"
    assert row.completed_at == clock[0]
    assert row.next_attempt_at == clock[0]

    cancel = _enqueue(service, job_sessions, job_owner_id, key="cancel", task_type="test_cancelled")
    assert worker.run_once(clock[0]) is True
    row = _row(job_sessions, cancel.id)
    assert row.status == "CANCELLED"
    assert row.last_error_code == "SOURCE_REVOKED"

    retry = _enqueue(service, job_sessions, job_owner_id, key="retry", task_type="test_retryable")
    assert worker.run_once(clock[0]) is True
    row = _row(job_sessions, retry.id)
    assert row.status == "RETRY_WAIT"
    assert row.attempts == 1
    assert row.completed_at is None
    assert row.next_attempt_at == clock[0] + timedelta(seconds=1)
    assert row.last_error_code == "TEMPORARY_UPSTREAM"
    assert row.lease_token is None
    assert worker.run_once(clock[0]) is False
    clock[0] = BASE + timedelta(seconds=1)
    assert worker.run_once(clock[0]) is True
    row = _row(job_sessions, retry.id)
    assert row.status == "DEAD_LETTER"
    assert row.attempts == 2
    assert row.completed_at == clock[0]
    assert row.last_error_code == "TEMPORARY_UPSTREAM"

    leaky = _enqueue(service, job_sessions, job_owner_id, key="leaky", task_type="test_leaky")
    assert worker.run_once(clock[0]) is True
    row = _row(job_sessions, leaky.id)
    assert row.status == "RETRY_WAIT"
    assert row.last_error_code == "HANDLER_ERROR"
    assert row.last_error_detail is None
    with job_sessions() as db:
        raw = db.execute(
            text("SELECT row_to_json(t)::text FROM job_tasks t WHERE id=:id"),
            {"id": leaky.id},
        ).scalar()
    assert "super-secret-password-value" not in raw

    unknown = _enqueue(service, job_sessions, job_owner_id, key="unknown", task_type="unknown_task")
    default_worker = Worker(
        job_sessions,
        settings,
        worker_id="default-worker",
        clock=lambda: clock[0],
        rng=FixedRandom(),
    )
    assert default_worker.run_once(clock[0]) is True
    row = _row(job_sessions, unknown.id)
    assert row.status == "FAILED"
    assert row.last_error_code == "UNREGISTERED_TASK_TYPE"


def test_worker_loses_lease_without_overwriting_new_owner(
    job_sessions, migration_settings, job_owner_id
) -> None:
    from app.services.jobs import JobService
    from app.worker.main import Worker

    clock = [BASE]
    settings = migration_settings.model_copy(update={"job_max_attempts": 2})
    service = JobService(
        job_sessions, settings, clock=lambda: clock[0], rng=FixedRandom()
    )
    created = _enqueue(service, job_sessions, job_owner_id, key="lost-lease", task_type="steal")

    def steal_commit(ctx):
        clock[0] = BASE + timedelta(seconds=61)
        stolen = service.claim_next("worker-b", clock[0])
        assert stolen is not None and stolen.id == created.id
        with ctx.sessions.begin() as tx:
            assert ctx.service.commit_if_owner(tx, ctx.claim, None, lambda tx: None) is False

    worker = Worker(
        job_sessions,
        settings,
        worker_id="worker-a",
        registry={"steal": steal_commit},
        clock=lambda: clock[0],
        rng=FixedRandom(),
    )
    assert worker.run_once(BASE) is True
    row = _row(job_sessions, created.id)
    assert row.status == "LEASED"
    assert row.lease_owner == "worker-b"
    assert row.attempts == 2


def test_worker_graceful_stop_finishes_current_task_and_stops_claiming(
    job_sessions, migration_settings, job_owner_id
) -> None:
    from app.services.jobs import JobService
    from app.worker.main import Worker

    stop = Event()
    settings = migration_settings.model_copy(update={"worker_poll_seconds": 0.01})
    service = JobService(job_sessions, settings, clock=lambda: BASE, rng=FixedRandom())
    first = _enqueue(service, job_sessions, job_owner_id, key="stop-1", task_type="stopper")
    second = _enqueue(service, job_sessions, job_owner_id, key="stop-2", task_type="stopper")

    def stopper(ctx):
        ctx.commit(lambda tx: None)
        stop.set()

    worker = Worker(
        job_sessions,
        settings,
        worker_id="graceful-worker",
        registry={"stopper": stopper},
        clock=lambda: BASE,
        rng=FixedRandom(),
    )
    worker.run(stop)
    rows = {
        row.id: row
        for row in job_sessions().execute(text("SELECT * FROM job_tasks")).mappings()
    }
    statuses = sorted((rows[first.id].status, rows[second.id].status))
    assert statuses == ["PENDING", "SUCCEEDED"]
    pending = rows[first.id] if rows[first.id].status == "PENDING" else rows[second.id]
    assert pending.attempts == 0
    assert pending.lease_owner is None

    # An already-stopped worker does not claim newly available work.
    before = dict(_row(job_sessions, pending.id))
    pre_stopped = Event()
    pre_stopped.set()
    worker.run(pre_stopped)
    assert dict(_row(job_sessions, pending.id)) == before
