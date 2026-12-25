from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

BASE = datetime(2026, 1, 1, tzinfo=UTC)


def _enqueue(service, sessions, owner, *, key="fence-key", generation=5):
    from app.schemas.jobs import NewJobTask, NewOutboxEvent

    aggregate = uuid4()
    event = NewOutboxEvent(
        owner_id=owner,
        event_type="DOCUMENT_INGEST_REQUESTED",
        aggregate_type="course",
        aggregate_id=aggregate,
        generation=generation,
        payload={"generation": generation},
    )
    task = NewJobTask(
        owner_id=owner,
        task_type="noop",
        aggregate_type="course",
        aggregate_id=aggregate,
        idempotency_key=key,
        payload={"generation": generation},
    )
    with sessions.begin() as tx:
        return service.enqueue(tx, event, task)


def _business(engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS job_test_business "
                "(id uuid PRIMARY KEY, marker text NOT NULL)"
            )
        )


def _rows(sessions):
    with sessions() as db:
        task = db.execute(text("SELECT * FROM job_tasks")).mappings().one()
        markers = db.execute(text("SELECT count(*) FROM job_test_business")).scalar()
    return task, markers


def test_stale_worker_cannot_commit_after_lease_is_reclaimed(
    job_sessions, migration_settings, job_owner_id, migrated_engine
) -> None:
    from app.services.jobs import JobService

    _business(migrated_engine)
    clock = [BASE]
    service = JobService(job_sessions, migration_settings, clock=lambda: clock[0])
    created = _enqueue(service, job_sessions, job_owner_id)

    stale = service.claim_next("worker-a", BASE)
    assert stale is not None
    clock[0] = BASE + timedelta(seconds=61)
    current = service.claim_next("worker-b", clock[0])
    assert current is not None and current.id == created.id

    applied = []

    def stale_write(tx):
        applied.append("stale")
        tx.execute(
            text("INSERT INTO job_test_business (id, marker) VALUES (:id, 'stale')"),
            {"id": uuid4()},
        )

    with job_sessions.begin() as tx:
        assert service.commit_if_owner(tx, stale, None, stale_write) is False
    assert applied == []
    task, markers = _rows(job_sessions)
    assert task.id == created.id
    assert task.status == "LEASED"
    assert task.lease_owner == "worker-b"
    assert task.lease_token == current.lease_token
    assert markers == 0

    def current_write(tx):
        applied.append("current")
        tx.execute(
            text("INSERT INTO job_test_business (id, marker) VALUES (:id, 'current')"),
            {"id": uuid4()},
        )

    with job_sessions.begin() as tx:
        assert service.commit_if_owner(tx, current, None, current_write) is True
    assert applied == ["current"]
    task, markers = _rows(job_sessions)
    assert task.status == "SUCCEEDED"
    assert task.lease_owner is None and task.lease_token is None and task.lease_expires_at is None
    assert task.completed_at is not None
    assert markers == 1
    with job_sessions.begin() as tx:
        assert service.commit_if_owner(tx, current, None, current_write) is False
    assert applied == ["current"]


def test_generation_mismatch_and_expired_own_lease_block_commit(
    job_sessions, migration_settings, job_owner_id, migrated_engine
) -> None:
    from app.services.jobs import JobService

    _business(migrated_engine)
    clock = [BASE]
    service = JobService(job_sessions, migration_settings, clock=lambda: clock[0])
    created = _enqueue(service, job_sessions, job_owner_id, key="gen-key", generation=5)
    claim = service.claim_next("worker-a", BASE)
    assert claim is not None
    calls = []

    def apply(tx):
        calls.append("applied")
        tx.execute(
            text("INSERT INTO job_test_business (id, marker) VALUES (:id, 'gen')"),
            {"id": uuid4()},
        )

    with job_sessions.begin() as tx:
        assert service.commit_if_owner(tx, claim, 4, apply) is False
    assert calls == []
    task, markers = _rows(job_sessions)
    assert task.id == created.id and task.status == "LEASED" and markers == 0

    clock[0] = BASE + timedelta(seconds=60)
    with job_sessions.begin() as tx:
        assert service.commit_if_owner(tx, claim, 5, apply) is False
    assert calls == []
    task, markers = _rows(job_sessions)
    assert task.status == "LEASED" and task.lease_owner == "worker-a" and markers == 0

    # A fresh claim with the matching generation can still succeed.
    reclaimed = service.claim_next("worker-b", clock[0])
    assert reclaimed is not None and reclaimed.id == created.id
    with job_sessions.begin() as tx:
        assert service.commit_if_owner(tx, reclaimed, 5, apply) is True
    assert calls == ["applied"]
    task, markers = _rows(job_sessions)
    assert task.status == "SUCCEEDED" and markers == 1


def test_failed_business_write_rolls_back_lease_consumption(
    job_sessions, migration_settings, job_owner_id, migrated_engine
) -> None:
    from app.services.jobs import JobService

    _business(migrated_engine)
    service = JobService(job_sessions, migration_settings, clock=lambda: BASE)
    _enqueue(service, job_sessions, job_owner_id, key="rollback-key")
    claim = service.claim_next("worker-a", BASE)
    assert claim is not None

    def failing_apply(tx):
        tx.execute(
            text("INSERT INTO job_test_business (id, marker) VALUES (:id, 'rolled-back')"),
            {"id": uuid4()},
        )
        raise RuntimeError("apply failed")

    with pytest.raises(RuntimeError):
        with job_sessions.begin() as tx:
            service.commit_if_owner(tx, claim, None, failing_apply)
    task, markers = _rows(job_sessions)
    assert task.status == "LEASED"
    assert task.lease_token == claim.lease_token
    assert task.completed_at is None
    assert markers == 0

    def good_apply(tx):
        tx.execute(
            text("INSERT INTO job_test_business (id, marker) VALUES (:id, 'ok')"),
            {"id": uuid4()},
        )

    with job_sessions.begin() as tx:
        assert service.commit_if_owner(tx, claim, None, good_apply) is True
    task, markers = _rows(job_sessions)
    assert task.status == "SUCCEEDED" and markers == 1
