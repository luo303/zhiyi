from datetime import UTC, datetime, timedelta
from uuid import uuid4

MD_MIME = "text/markdown"


class FixedRandom:
    def __call__(self, low: float, high: float) -> float:
        return 0.0


def test_ingest_tasks_stay_pending_until_f06_replaces_placeholder(
    documents_api, doc_helpers
):
    from app.core.time import utc_now
    from app.worker.main import Worker

    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    response = doc_helpers.upload(
        owner,
        course_id,
        [("files", ("讲义.md", "# 第一课\n\n课程笔记内容\n".encode("utf-8"), MD_MIME))],
    )
    assert response.status_code == 202, response.text
    item = response.json()["items"][0]
    document_id = item["document_id"]
    version_id = item["version_id"]

    clock = [utc_now() + timedelta(seconds=1)]
    worker = Worker(
        owner.app.state.sessions,
        owner.app.state.settings,
        worker_id="defer-worker",
        clock=lambda: clock[0],
        rng=FixedRandom(),
    )
    assert worker.run_once() is True
    task = doc_helpers.rows(owner, "SELECT * FROM job_tasks WHERE task_type='ingest_document'")[0]
    assert task["status"] == "PENDING"
    assert task["attempts"] == 0
    assert task["lease_owner"] is None and task["lease_token"] is None
    assert task["lease_expires_at"] is None
    assert task["completed_at"] is None and task["last_error_code"] is None
    assert task["next_attempt_at"] == clock[0] + timedelta(seconds=60)

    version = doc_helpers.rows(
        owner, "SELECT * FROM document_versions WHERE id=:id", id=version_id
    )[0]
    document = doc_helpers.rows(
        owner, "SELECT * FROM documents WHERE id=:id", id=document_id
    )[0]
    assert version["status"] == "QUEUED"
    assert document["status"] == "QUEUED"
    assert len(doc_helpers.rows(owner, "SELECT * FROM document_version_events")) == 1

    # Deferred tasks are not claimable again before the delay elapses.
    assert worker.run_once() is False
    clock[0] = clock[0] + timedelta(seconds=61)
    assert worker.run_once() is True
    task = doc_helpers.rows(owner, "SELECT * FROM job_tasks WHERE task_type='ingest_document'")[0]
    assert task["status"] == "PENDING"
    assert task["attempts"] == 0
    assert task["next_attempt_at"] == clock[0] + timedelta(seconds=60)
    assert worker.run_once() is False

    # A retry task uses the same handler and also remains pending, never FAILED.
    doc_helpers.execute(
        owner,
        "UPDATE document_versions SET status='FAILED', failure_code='NO_TEXT_LAYER' WHERE id=:id",
        id=version_id,
    )
    doc_helpers.execute(
        owner, "UPDATE documents SET status='FAILED' WHERE id=:id", id=document_id
    )
    retried = owner.post(
        f"/api/v1/documents/{document_id}/retry",
        headers={"Idempotency-Key": "defer-retry-1"},
    )
    assert retried.status_code == 202, retried.text
    assert worker.run_once() is True
    tasks = doc_helpers.rows(
        owner, "SELECT * FROM job_tasks WHERE task_type='ingest_document' ORDER BY created_at, id"
    )
    assert len(tasks) == 2
    assert all(task["status"] == "PENDING" and task["attempts"] == 0 for task in tasks)
    assert all(task["last_error_code"] is None for task in tasks)
    assert worker.run_once() is False


def test_malformed_ingest_payload_fails_permanently(documents_api, doc_helpers):
    from app.schemas.jobs import NewJobTask, NewOutboxEvent
    from app.services.jobs import JobService
    from app.worker.main import Worker

    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    owner_id = doc_helpers.owner_id(owner)
    aggregate_id = uuid4()
    payload = {
        "course_id": str(course_id),
        "document_id": str(uuid4()),
        "publication_generation": 0,
    }
    with owner.app.state.sessions.begin() as db:
        service = JobService(owner.app.state.sessions, owner.app.state.settings)
        event = NewOutboxEvent(
            owner_id=owner_id,
            course_id=course_id,
            event_type="TEST_EVENT",
            aggregate_type="document_version",
            aggregate_id=aggregate_id,
            generation=1,
            payload=payload,
        )
        task = NewJobTask(
            owner_id=owner_id,
            course_id=course_id,
            task_type="ingest_document",
            aggregate_type="document_version",
            aggregate_id=aggregate_id,
            idempotency_key="bad-ingest-1",
            payload=payload,
        )
        service.enqueue(db, event, task)

    worker = Worker(
        owner.app.state.sessions,
        owner.app.state.settings,
        worker_id="bad-payload-worker",
    )
    assert worker.run_once() is True
    row = doc_helpers.rows(owner, "SELECT * FROM job_tasks")[0]
    assert row["status"] == "FAILED"
    assert row["last_error_code"] == "INGEST_PAYLOAD_INVALID"
    assert row["attempts"] == 1
    assert row["completed_at"] is not None
    assert worker.run_once() is False


def test_ingest_defer_requires_owned_lease(documents_api, doc_helpers):
    """Deleting a document cancels queued ingest tasks before they can be deferred."""
    from app.worker.main import Worker

    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    response = doc_helpers.upload(
        owner,
        course_id,
        [("files", ("讲义.md", "# 第一课\n\n课程笔记内容\n".encode("utf-8"), MD_MIME))],
    )
    assert response.status_code == 202
    assert (
        owner.delete(
            f"/api/v1/documents/{response.json()['items'][0]['document_id']}",
            params={"confirm": "true"},
            headers={"If-Match": '"1"'},
        ).status_code
        == 202
    )
    worker = Worker(
        owner.app.state.sessions,
        owner.app.state.settings,
        worker_id="cancelled-worker",
    )
    # Only the cleanup task remains claimable; the cancelled ingest task is never touched.
    assert worker.run_once() is True
    ingest = doc_helpers.rows(
        owner, "SELECT * FROM job_tasks WHERE task_type='ingest_document'"
    )[0]
    assert ingest["status"] == "CANCELLED"
    assert ingest["attempts"] == 0
    assert worker.run_once() is False
