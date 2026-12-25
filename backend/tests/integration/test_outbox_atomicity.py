from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

BASE = datetime(2026, 1, 1, tzinfo=UTC)


def _pair(
    owner,
    *,
    course=None,
    aggregate_id=None,
    key="job-key-1",
    generation=2,
    payload=None,
    task_type="noop",
    event_type="DOCUMENT_INGEST_REQUESTED",
    max_attempts=None,
    event_id=None,
):
    from app.schemas.jobs import NewJobTask, NewOutboxEvent

    aggregate_id = aggregate_id or uuid4()
    payload = {"generation": generation} if payload is None else payload
    event = NewOutboxEvent(
        id=event_id,
        owner_id=owner,
        course_id=course,
        event_type=event_type,
        aggregate_type="course",
        aggregate_id=aggregate_id,
        generation=generation,
        payload=payload,
    )
    task = NewJobTask(
        owner_id=owner,
        course_id=course,
        task_type=task_type,
        aggregate_type="course",
        aggregate_id=aggregate_id,
        idempotency_key=key,
        payload=payload,
        max_attempts=max_attempts,
    )
    return event, task


def _business_table(engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS job_test_business "
                "(id uuid PRIMARY KEY, marker text NOT NULL)"
            )
        )


def _counts(engine) -> tuple[int, int, int]:
    with engine.connect() as connection:
        return tuple(
            connection.scalar(text(f"SELECT count(*) FROM {table}"))
            for table in ("job_test_business", "job_tasks", "outbox_events")
        )


def test_enqueue_failure_rolls_back_business_event_and_task_together(
    job_sessions, migration_settings, job_owner_id, migrated_engine, monkeypatch
) -> None:
    from app.repositories import jobs as repo
    from app.services.jobs import JobService

    _business_table(migrated_engine)
    service = JobService(job_sessions, migration_settings, clock=lambda: BASE)
    event, task = _pair(job_owner_id)

    def fail_event(*args, **kwargs):
        raise RuntimeError("injected outbox insert failure")

    with monkeypatch.context() as patch:
        patch.setattr(repo, "insert_outbox_event", fail_event)
        with pytest.raises(RuntimeError):
            with job_sessions.begin() as tx:
                tx.execute(
                    text("INSERT INTO job_test_business (id, marker) VALUES (:id, 'business')"),
                    {"id": uuid4()},
                )
                service.enqueue(tx, event, task)
    assert _counts(migrated_engine) == (0, 0, 0)

    def fail_task(*args, **kwargs):
        raise RuntimeError("injected task insert failure")

    with monkeypatch.context() as patch:
        patch.setattr(repo, "insert_job_task", fail_task)
        with pytest.raises(RuntimeError):
            with job_sessions.begin() as tx:
                tx.execute(
                    text("INSERT INTO job_test_business (id, marker) VALUES (:id, 'business')"),
                    {"id": uuid4()},
                )
                service.enqueue(tx, event, task)
    assert _counts(migrated_engine) == (0, 0, 0)


def test_enqueue_persists_business_task_and_immutable_event_in_one_commit(
    job_sessions, migration_settings, job_owner_id, job_course_id, migrated_engine
) -> None:
    from app.services.jobs import JobService

    _business_table(migrated_engine)
    service = JobService(job_sessions, migration_settings, clock=lambda: BASE)
    event_id = uuid4()
    event, task = _pair(
        job_owner_id,
        course=job_course_id,
        key="request-42",
        generation=3,
        payload={"generation": 3, "content_hash": "a" * 64},
        event_id=event_id,
    )

    with pytest.raises(RuntimeError):
        with job_sessions.begin() as tx:
            tx.execute(
                text("INSERT INTO job_test_business (id, marker) VALUES (:id, 'business')"),
                {"id": uuid4()},
            )
            created = service.enqueue(tx, event, task)
            raise RuntimeError("rollback after enqueue")

    assert _counts(migrated_engine) == (0, 0, 0)

    with job_sessions.begin() as tx:
        tx.execute(
            text("INSERT INTO job_test_business (id, marker) VALUES (:id, 'business')"),
            {"id": uuid4()},
        )
        created = service.enqueue(tx, event, task)
    assert created.task_type == "noop"
    assert created.status.value == "PENDING"
    assert created.attempts == 0
    assert created.max_attempts == migration_settings.job_max_attempts
    assert created.course_id == job_course_id

    with job_sessions.begin() as tx:
        replay = service.enqueue(tx, event, task)
    assert replay.id == created.id
    assert _counts(migrated_engine) == (1, 1, 1)
    with migrated_engine.connect() as connection:
        event_row = connection.execute(text("SELECT * FROM outbox_events")).mappings().one()
        task_row = connection.execute(text("SELECT * FROM job_tasks")).mappings().one()
    assert event_row.id == event_id
    assert event_row.job_task_id == created.id
    assert event_row.owner_id == job_owner_id
    assert event_row.course_id == job_course_id
    assert event_row.generation == 3
    assert event_row.payload_json == {"generation": 3, "content_hash": "a" * 64}
    assert task_row.id == created.id
    assert task_row.payload_json == {"generation": 3, "content_hash": "a" * 64}

    with pytest.raises(DBAPIError):
        with job_sessions.begin() as tx:
            tx.execute(
                text("UPDATE outbox_events SET payload_json='{\"tampered\": true}'::jsonb WHERE id=:id"),
                {"id": event_id},
            )
    with pytest.raises(DBAPIError):
        with job_sessions.begin() as tx:
            tx.execute(text("DELETE FROM outbox_events WHERE id=:id"), {"id": event_id})
    with migrated_engine.connect() as connection:
        unchanged = connection.execute(text("SELECT * FROM outbox_events")).mappings().one()
    assert unchanged.payload_json == {"generation": 3, "content_hash": "a" * 64}


def test_enqueue_rejects_cross_owner_course_and_scope_mismatch(
    job_sessions, migration_settings, job_owner_id, job_course_id, migrated_engine
) -> None:
    from app.domain.jobs import JobValidationError
    from app.services.jobs import JobService

    service = JobService(job_sessions, migration_settings, clock=lambda: BASE)
    other = uuid4()
    with migrated_engine.begin() as connection:
        connection.execute(
            text("INSERT INTO users (id, email, password_hash) VALUES (:id, :email, :hash)"),
            {"id": other, "email": f"{other.hex}@example.test", "hash": "not-a-real-hash"},
        )
    event, task = _pair(other, course=job_course_id)
    with pytest.raises(JobValidationError):
        with job_sessions.begin() as tx:
            service.enqueue(tx, event, task)
    with migrated_engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM job_tasks")) == 0
        assert connection.scalar(text("SELECT count(*) FROM outbox_events")) == 0

    event, task = _pair(job_owner_id, key="scope-key")
    with job_sessions.begin() as tx:
        created = service.enqueue(tx, event, task)
    # The same stable scope presented by another owner must not be replayed.
    other_event, other_task = _pair(
        other,
        aggregate_id=created.aggregate_id,
        key="scope-key",
    )
    with pytest.raises(JobValidationError):
        with job_sessions.begin() as tx:
            service.enqueue(tx, other_event, other_task)
    with migrated_engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM job_tasks")) == 1
        assert connection.scalar(text("SELECT count(*) FROM outbox_events")) == 1
