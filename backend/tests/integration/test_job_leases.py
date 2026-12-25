from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

from sqlalchemy import text

BASE = datetime(2026, 1, 1, tzinfo=UTC)


def _enqueue(service, sessions, owner, *, key="lease-key", task_type="noop"):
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
    )
    with sessions.begin() as tx:
        return service.enqueue(tx, event, task)


def _row(sessions, task_id):
    with sessions() as db:
        return db.execute(
            text("SELECT * FROM job_tasks WHERE id=:id"), {"id": task_id}
        ).mappings().one()


def test_concurrent_workers_claim_at_most_one_valid_lease(
    job_sessions, migration_settings, job_owner_id
) -> None:
    from app.services.jobs import JobService

    service = JobService(job_sessions, migration_settings, clock=lambda: BASE)
    created = _enqueue(service, job_sessions, job_owner_id)
    barrier = Barrier(2)

    def claim(worker_id):
        barrier.wait(timeout=10)
        return service.claim_next(worker_id, BASE)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(claim, ["worker-a", "worker-b"]))
    claimed = [item for item in results if item is not None]
    assert len(claimed) == 1
    winner = claimed[0]
    assert winner.id == created.id
    assert winner.attempts == 1
    assert winner.lease_expires_at == BASE + timedelta(
        seconds=migration_settings.job_lease_seconds
    )
    row = _row(job_sessions, created.id)
    assert row.status == "LEASED"
    assert row.attempts == 1
    assert row.lease_token == winner.lease_token
    assert row.lease_owner == winner.lease_owner
    assert row.started_at == BASE


def test_unexpired_lease_cannot_be_stolen_and_expired_lease_is_reclaimed(
    job_sessions, migration_settings, job_owner_id
) -> None:
    from app.services.jobs import JobService

    service = JobService(job_sessions, migration_settings, clock=lambda: BASE)
    created = _enqueue(service, job_sessions, job_owner_id)
    first = service.claim_next("worker-a", BASE)
    assert first is not None and first.id == created.id

    lease = migration_settings.job_lease_seconds
    assert service.claim_next("worker-b", BASE + timedelta(seconds=lease - 1)) is None
    assert service.claim_next("worker-b", BASE + timedelta(seconds=lease - 1, microseconds=999_999)) is None

    second = service.claim_next("worker-b", BASE + timedelta(seconds=lease))
    assert second is not None
    assert second.id == first.id
    assert second.attempts == 2
    assert second.lease_token != first.lease_token
    assert second.lease_owner == "worker-b"
    row = _row(job_sessions, created.id)
    assert row.lease_owner == "worker-b"
    assert row.attempts == 2


def test_heartbeat_requires_valid_lease_and_extends_expiry(
    job_sessions, migration_settings, job_owner_id
) -> None:
    from app.services.jobs import JobService

    service = JobService(job_sessions, migration_settings, clock=lambda: BASE)
    created = _enqueue(service, job_sessions, job_owner_id)
    claim = service.claim_next("worker-a", BASE)
    assert claim is not None
    lease = migration_settings.job_lease_seconds

    assert service.heartbeat(claim.id, claim.lease_token, claim.attempts, BASE + timedelta(seconds=10))
    assert not service.heartbeat(claim.id, uuid4(), claim.attempts, BASE + timedelta(seconds=10))
    assert not service.heartbeat(claim.id, claim.lease_token, claim.attempts + 1, BASE + timedelta(seconds=10))
    assert (
        service.heartbeat(
            claim.id, claim.lease_token, claim.attempts, BASE + timedelta(seconds=lease + 10)
        )
        is False
    )

    # A successful heartbeat at +10 renews the lease through +70.
    assert service.claim_next("worker-b", BASE + timedelta(seconds=lease + 5)) is None
    row = _row(job_sessions, created.id)
    assert row.last_heartbeat_at is not None
    assert row.lease_expires_at >= BASE + timedelta(seconds=lease + 10)
    # Without another heartbeat the lease expires at +70 and can be taken over.
    assert service.claim_next("worker-b", BASE + timedelta(seconds=lease + 10)) is not None


def test_release_unstarted_lease_returns_task_without_consuming_attempt(
    job_sessions, migration_settings, job_owner_id
) -> None:
    from app.services.jobs import JobService

    service = JobService(job_sessions, migration_settings, clock=lambda: BASE)
    created = _enqueue(service, job_sessions, job_owner_id)
    claim = service.claim_next("worker-a", BASE)
    assert claim is not None
    assert service.release_unstarted(claim, BASE + timedelta(seconds=5)) is True
    assert service.release_unstarted(claim, BASE + timedelta(seconds=6)) is False
    row = _row(job_sessions, created.id)
    assert row.status == "PENDING"
    assert row.attempts == 0
    assert row.lease_owner is None and row.lease_token is None and row.lease_expires_at is None
    assert row.next_attempt_at == BASE + timedelta(seconds=5)
    assert service.claim_next("worker-b", BASE + timedelta(seconds=5)) is not None


def test_retry_wait_is_not_claimed_before_next_attempt_at(
    job_sessions, migration_settings, job_owner_id
) -> None:
    from app.services.jobs import JobService
    from sqlalchemy import text as sql_text

    service = JobService(job_sessions, migration_settings, clock=lambda: BASE)
    created = _enqueue(service, job_sessions, job_owner_id, key="retry-key")
    with job_sessions.begin() as tx:
        tx.execute(
            text(
                "UPDATE job_tasks SET status='RETRY_WAIT', attempts=1, "
                "next_attempt_at=:due WHERE id=:id"
            ),
            {"due": BASE + timedelta(seconds=10), "id": created.id},
        )
    assert service.claim_next("worker-a", BASE) is None
    claimed = service.claim_next("worker-a", BASE + timedelta(seconds=10))
    assert claimed is not None and claimed.attempts == 2
