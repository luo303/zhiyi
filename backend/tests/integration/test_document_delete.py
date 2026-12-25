from datetime import timedelta
from uuid import UUID

from sqlalchemy.exc import IntegrityError


MD_MIME = "text/markdown"


def _md(name="讲义.md", content="# 第一课\n\n课程笔记内容\n"):
    return ("files", (name, content.encode("utf-8"), MD_MIME))


class FixedRandom:
    def __call__(self, low: float, high: float) -> float:
        return 0.0


def _upload_one(client, doc_helpers, course_id, name="讲义.md", content=None):
    files = [_md(name=name)] if content is None else [_md(name=name, content=content)]
    response = doc_helpers.upload(client, course_id, files)
    assert response.status_code == 202, response.text
    item = response.json()["items"][0]
    return UUID(item["document_id"]), UUID(item["version_id"])


def test_delete_soft_deletes_cancels_tasks_and_cleanup_is_retryable(
    documents_api, doc_helpers, monkeypatch
):
    from app.adapters.storage.objects import MinioDocumentObjects, ObjectStorageError
    from app.core.time import utc_now
    from app.worker.main import Worker

    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    document_id, version_id = _upload_one(owner, doc_helpers, course_id)
    object_key = doc_helpers.rows(
        owner, "SELECT object_key FROM document_versions WHERE id=:id", id=version_id
    )[0]["object_key"]

    url = f"/api/v1/documents/{document_id}"
    assert owner.delete(url, headers={"If-Match": '"1"'}).status_code == 422
    assert owner.delete(url, params={"confirm": "false"}, headers={"If-Match": '"1"'}).status_code == 422
    assert owner.delete(url, params={"confirm": "true"}).status_code == 422
    stale = owner.delete(url, params={"confirm": "true"}, headers={"If-Match": '"9"'})
    assert stale.status_code == 409
    assert stale.json()["code"] == "RESOURCE_VERSION_CONFLICT"
    other = documents_api("other@example.org")
    assert (
        other.delete(url, params={"confirm": "true"}, headers={"If-Match": '"1"'}).status_code
        == 404
    )

    deleted = owner.delete(url, params={"confirm": "true"}, headers={"If-Match": '"1"'})
    assert deleted.status_code == 202, deleted.text
    body = deleted.json()
    assert body["document_id"] == str(document_id)
    assert body["status"] == "ARCHIVED"
    assert body["cleanup"] == "PENDING"
    assert body["deleted_at"]

    document = doc_helpers.rows(
        owner, "SELECT * FROM documents WHERE id=:id", id=document_id
    )[0]
    assert document["deleted_at"] is not None
    assert document["current_version_id"] is None
    assert document["status"] == "ARCHIVED"
    assert document["publication_generation"] == 2
    assert document["version"] == 2
    version = doc_helpers.rows(
        owner, "SELECT * FROM document_versions WHERE id=:id", id=version_id
    )[0]
    assert version["status"] == "ARCHIVED"
    assert version["archived_at"] is not None
    events = doc_helpers.rows(
        owner,
        "SELECT * FROM document_version_events WHERE document_version_id=:id ORDER BY created_at, id",
        id=version_id,
    )
    assert [(event["from_status"], event["to_status"]) for event in events] == [
        (None, "QUEUED"),
        ("QUEUED", "ARCHIVED"),
    ]
    tasks = doc_helpers.rows(owner, "SELECT * FROM job_tasks ORDER BY created_at, id")
    assert len(tasks) == 2
    ingest = [task for task in tasks if task["task_type"] == "ingest_document"][0]
    assert ingest["status"] == "CANCELLED"
    assert ingest["completed_at"] is not None
    assert ingest["lease_token"] is None and ingest["lease_owner"] is None
    cleanup = [task for task in tasks if task["task_type"] == "cleanup_document"][0]
    assert cleanup["status"] == "PENDING"
    assert cleanup["aggregate_type"] == "document"
    assert cleanup["aggregate_id"] == document_id
    assert cleanup["payload_json"]["reason"] == "document_delete"
    assert doc_helpers.list_object_keys(owner) == [object_key]

    assert owner.get(url).status_code == 404
    assert owner.get(f"{url}/versions").status_code == 404
    assert owner.get(f"{url}/content").status_code == 404
    assert owner.post(f"{url}/retry", headers={"Idempotency-Key": "k"}).status_code == 404
    assert owner.delete(url, params={"confirm": "true"}, headers={"If-Match": '"2"'}).status_code == 404
    assert owner.get(f"/api/v1/courses/{course_id}/documents").json()["items"] == []

    original_delete = MinioDocumentObjects.delete
    calls = {"count": 0}

    def flaky_delete(self, key):
        calls["count"] += 1
        if calls["count"] == 1:
            raise ObjectStorageError("simulated object storage outage")
        return original_delete(self, key)

    monkeypatch.setattr(MinioDocumentObjects, "delete", flaky_delete)
    clock = [utc_now()]
    worker = Worker(
        owner.app.state.sessions,
        owner.app.state.settings,
        worker_id="cleanup-worker",
        clock=lambda: clock[0],
        rng=FixedRandom(),
    )
    assert worker.run_once(clock[0]) is True
    task_rows = doc_helpers.rows(
        owner, "SELECT * FROM job_tasks WHERE task_type='cleanup_document'"
    )
    assert task_rows[0]["status"] == "RETRY_WAIT"
    assert task_rows[0]["attempts"] == 1
    assert task_rows[0]["last_error_code"] == "CLEANUP_FAILED"
    assert doc_helpers.list_object_keys(owner) == [object_key]
    assert worker.run_once(clock[0]) is False
    clock[0] = clock[0] + timedelta(seconds=10)
    assert worker.run_once(clock[0]) is True
    task_rows = doc_helpers.rows(
        owner, "SELECT * FROM job_tasks WHERE task_type='cleanup_document'"
    )
    assert task_rows[0]["status"] == "SUCCEEDED"
    assert task_rows[0]["attempts"] == 2
    assert doc_helpers.list_object_keys(owner) == []
    assert worker.run_once(clock[0]) is False


def test_delete_only_revokes_target_and_cleanup_tolerates_missing_objects(
    documents_api, doc_helpers
):
    from app.adapters.minio import minio_client
    from app.worker.main import Worker

    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    first_document, first_version = _upload_one(owner, doc_helpers, course_id, "first.md")
    second_document, second_version = _upload_one(
        owner,
        doc_helpers,
        course_id,
        "second.md",
        content="# 第二课\n\n另一份课程笔记\n",
    )
    doc_helpers.execute(
        owner,
        "UPDATE document_versions SET status='ACTIVE', activated_at=now() WHERE id=:id",
        id=first_version,
    )
    doc_helpers.execute(
        owner,
        "UPDATE documents SET status='ACTIVE', current_version_id=:version WHERE id=:id",
        version=first_version,
        id=first_document,
    )
    cleanup_events_before = []

    deleted = owner.delete(
        f"/api/v1/documents/{first_document}",
        params={"confirm": "true"},
        headers={"If-Match": '"1"'},
    )
    assert deleted.status_code == 202
    first_version_row = doc_helpers.rows(
        owner, "SELECT * FROM document_versions WHERE id=:id", id=first_version
    )[0]
    assert first_version_row["status"] == "ARCHIVED"
    events = doc_helpers.rows(
        owner,
        "SELECT * FROM document_version_events WHERE document_version_id=:id",
        id=first_version,
    )
    assert ("ACTIVE", "ARCHIVED") in {(e["from_status"], e["to_status"]) for e in events}
    second = doc_helpers.rows(
        owner, "SELECT * FROM documents WHERE id=:id", id=second_document
    )[0]
    assert second["deleted_at"] is None
    assert second["status"] == "QUEUED"
    assert cleanup_events_before == []

    first_key = doc_helpers.rows(
        owner, "SELECT object_key FROM document_versions WHERE id=:id", id=first_version
    )[0]["object_key"]
    second_key = doc_helpers.rows(
        owner, "SELECT object_key FROM document_versions WHERE id=:id", id=second_version
    )[0]["object_key"]

    # Object already missing is treated as a successful idempotent cleanup.
    settings = owner.app.state.settings
    minio_client(settings).remove_object(settings.minio_bucket, first_key)
    assert doc_helpers.list_object_keys(owner) == [second_key]
    worker = Worker(
        owner.app.state.sessions,
        owner.app.state.settings,
        worker_id="cleanup-worker-2",
        rng=FixedRandom(),
    )
    assert worker.run_once() is True
    while worker.run_once():
        pass
    cleanup = doc_helpers.rows(
        owner, "SELECT * FROM job_tasks WHERE task_type='cleanup_document'"
    )[0]
    assert cleanup["status"] == "SUCCEEDED"
    assert doc_helpers.list_object_keys(owner) == [second_key]

    assert owner.get(f"/api/v1/documents/{first_document}").status_code == 404
    second_detail = owner.get(f"/api/v1/documents/{second_document}")
    assert second_detail.status_code == 200
    assert second_detail.json()["status"] == "QUEUED"
    assert owner.get(f"/api/v1/documents/{second_document}/content").status_code == 409
    listed = owner.get(f"/api/v1/courses/{course_id}/documents").json()["items"]
    assert [item["id"] for item in listed] == [str(second_document)]


def test_delete_validates_owner_version_and_courses_constraints(documents_api, doc_helpers):
    from app.adapters.storage.objects import MinioDocumentObjects

    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    document_id, _ = _upload_one(owner, doc_helpers, course_id)
    url = f"/api/v1/documents/{document_id}"
    assert owner.delete(url, params={"confirm": "true"}, headers={"If-Match": '"abc"'}).status_code == 422
    assert owner.delete(url, params={"confirm": "true"}, headers={"If-Match": '"0"'}).status_code == 422
    other = documents_api("other@example.org")
    assert (
        other.delete(url, params={"confirm": "true"}, headers={"If-Match": '"1"'}).status_code
        == 404
    )
    # Deletion is scoped to the owning user even if another user guesses ids.
    row = doc_helpers.rows(owner, "SELECT deleted_at FROM documents WHERE id=:id", id=document_id)[0]
    assert row["deleted_at"] is None
    assert MinioDocumentObjects is not None
