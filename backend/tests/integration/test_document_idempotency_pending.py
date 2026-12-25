import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event, Lock
from uuid import UUID, uuid4

import pytest

MD_MIME = "text/markdown"


@contextmanager
def _document_logs():
    import logging

    logger = logging.getLogger("zhiyi.documents")
    records = []
    handler = logging.Handler()
    handler.emit = records.append
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)


def _md(name="讲义.md", content="# 第一课\n\n课程笔记内容\n"):
    return ("files", (name, content.encode("utf-8"), MD_MIME))


def _second_client(documents_api, owner):
    second = documents_api()
    second.cookies.update(owner.cookies)
    second.headers["X-CSRF-Token"] = owner.headers["X-CSRF-Token"]
    return second


def _block_first_put(owner, monkeypatch):
    """Block only the first object write so a request stays between reservation and persist."""
    store = owner.app.state.documents.objects
    original_put = store.put_file
    entered = Event()
    release = Event()
    guard = Lock()
    calls = {"count": 0, "blocked": False}

    def blocking_put(key, path, **kwargs):
        with guard:
            calls["count"] += 1
            should_block = not calls["blocked"]
            if should_block:
                calls["blocked"] = True
        if should_block:
            entered.set()
            if not release.wait(timeout=15):
                raise AssertionError("timed out waiting to release upload")
        return original_put(key, path, **kwargs)

    monkeypatch.setattr(store, "put_file", blocking_put)
    return entered, release, calls


def test_pending_upload_replay_returns_original_snapshot_without_second_side_effect(
    documents_api, doc_helpers, monkeypatch
):
    owner = documents_api("same@example.org")
    second = _second_client(documents_api, owner)
    course_id = doc_helpers.course(owner)
    files = [_md()]
    entered, release, calls = _block_first_put(owner, monkeypatch)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_future = pool.submit(
            doc_helpers.upload, owner, course_id, files, key="pending-key-1"
        )
        replay = None
        try:
            assert entered.wait(timeout=15), "first upload never reached object write"
            records = doc_helpers.rows(owner, "SELECT * FROM idempotency_records WHERE operation='DOCUMENT_MUTATION'")
            assert len(records) == 1
            record = records[0]
            assert record["status"] == "PENDING"
            snapshot = record["result_ref"]
            assert snapshot is not None
            pending_item = snapshot["items"][0]
            assert pending_item["status"] == "QUEUED"
            assert pending_item["duplicate"] is False

            replay = doc_helpers.upload(second, course_id, files, key="pending-key-1")
            assert replay.status_code == 202, replay.text
            assert replay.json() == snapshot
            assert calls["count"] == 1

            conflict = doc_helpers.upload(
                second,
                course_id,
                [("files", ("讲义.md", b"# other content\n", MD_MIME))],
                key="pending-key-1",
            )
            assert conflict.status_code == 409
            assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
        finally:
            release.set()
        first = first_future.result(timeout=15)

    assert first.status_code == 202, first.text
    assert first.json() == replay.json()
    final_records = doc_helpers.rows(owner, "SELECT * FROM idempotency_records WHERE operation='DOCUMENT_MUTATION'")
    assert len(final_records) == 1
    assert final_records[0]["status"] == "COMPLETED"
    assert final_records[0]["result_ref"] == replay.json()
    assert len(doc_helpers.rows(owner, "SELECT * FROM documents")) == 1
    assert len(doc_helpers.rows(owner, "SELECT * FROM document_versions")) == 1
    assert len(doc_helpers.rows(owner, "SELECT * FROM job_tasks")) == 1
    assert len(doc_helpers.list_object_keys(owner)) == 1


def test_stale_pending_upload_is_taken_over_and_old_attempt_is_fenced(
    documents_api, doc_helpers, monkeypatch
):
    owner = documents_api("same@example.org")
    second = _second_client(documents_api, owner)
    course_id = doc_helpers.course(owner)
    files = [_md()]
    entered, release, calls = _block_first_put(owner, monkeypatch)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_future = pool.submit(
            doc_helpers.upload, owner, course_id, files, key="stale-key-1"
        )
        try:
            assert entered.wait(timeout=15), "first upload never reached object write"
            before = doc_helpers.rows(owner, "SELECT * FROM idempotency_records WHERE operation='DOCUMENT_MUTATION'")[0]
            old_item = before["result_ref"]["items"][0]
            doc_helpers.execute(
                owner,
                "UPDATE idempotency_records "
                "SET updated_at = now() - interval '10 minutes' "
                "WHERE idempotency_key = :key",
                key="stale-key-1",
            )
            takeover = doc_helpers.upload(second, course_id, files, key="stale-key-1")
            assert takeover.status_code == 202, takeover.text
            new_item = takeover.json()["items"][0]
            assert new_item["document_id"] != old_item["document_id"]
            assert new_item["version_id"] != old_item["version_id"]
            assert calls["count"] == 2
        finally:
            release.set()
        first = first_future.result(timeout=15)

    assert first.status_code == 409, first.text
    assert first.json()["code"] == "IDEMPOTENCY_CONFLICT"
    documents = doc_helpers.rows(owner, "SELECT * FROM documents")
    assert [row["id"] for row in documents] == [UUID(new_item["document_id"])]
    assert len(doc_helpers.rows(owner, "SELECT * FROM document_versions")) == 1
    tasks = doc_helpers.rows(owner, "SELECT * FROM job_tasks")
    assert len(tasks) == 1 and tasks[0]["task_type"] == "ingest_document"
    # The abandoned attempt's object was deleted by compensation, still one object.
    keys = doc_helpers.list_object_keys(owner)
    assert len(keys) == 1
    assert str(new_item["document_id"]) in keys[0]
    records = doc_helpers.rows(owner, "SELECT * FROM idempotency_records WHERE operation='DOCUMENT_MUTATION'")
    assert len(records) == 1
    assert records[0]["status"] == "COMPLETED"
    assert records[0]["result_ref"]["items"][0]["document_id"] == new_item["document_id"]


def test_planning_failure_rolls_back_reservation_and_returns_503(
    documents_api, doc_helpers, monkeypatch
):
    from app.repositories import documents as documents_repo

    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    files = [_md()]

    def failing_plan(*args, **kwargs):
        raise RuntimeError("injected planning failure with secret detail")

    with monkeypatch.context() as patch:
        patch.setattr(documents_repo, "find_duplicate_version", failing_plan)
        failed = doc_helpers.upload(owner, course_id, files, key="plan-fail-1")
    assert failed.status_code == 503
    assert failed.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "injected" not in failed.text and "secret" not in failed.text
    assert doc_helpers.rows(owner, "SELECT * FROM documents") == []
    assert doc_helpers.rows(owner, "SELECT * FROM document_versions") == []
    assert doc_helpers.rows(owner, "SELECT * FROM job_tasks") == []
    assert doc_helpers.rows(owner, "SELECT * FROM outbox_events") == []
    assert doc_helpers.rows(owner, "SELECT * FROM idempotency_records WHERE operation='DOCUMENT_MUTATION'") == []
    assert doc_helpers.list_object_keys(owner) == []

    retried = doc_helpers.upload(owner, course_id, files, key="plan-fail-1")
    assert retried.status_code == 202, retried.text
    assert len(doc_helpers.rows(owner, "SELECT * FROM documents")) == 1


def test_legacy_pending_record_without_snapshot_is_taken_over(
    documents_api, doc_helpers
):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    raw = "# 第一课\n\n课程笔记内容\n".encode("utf-8")
    files = [("files", ("讲义.md", raw, MD_MIME))]
    file_meta = {
        "original_filename": "讲义.md",
        "file_extension": "md",
        "media_type": "text/markdown",
        "size_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    body = {
        "operation": "upload",
        "course_id": str(course_id),
        "replace_document_id": None,
        "files": [file_meta],
    }
    fingerprint = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    record_id = uuid4()
    doc_helpers.execute(
        owner,
        "INSERT INTO idempotency_records "
        "(id, owner_id, operation, idempotency_key, request_hash, aggregate_id, status) "
        "VALUES (:id, :owner, 'DOCUMENT_MUTATION', :key, :hash, :aggregate, 'PENDING')",
        id=record_id,
        owner=doc_helpers.owner_id(owner),
        key="legacy-key-1",
        hash=fingerprint,
        aggregate=uuid4(),
    )

    response = doc_helpers.upload(owner, course_id, files, key="legacy-key-1")
    assert response.status_code == 202, response.text
    item = response.json()["items"][0]
    assert item["duplicate"] is False
    assert len(doc_helpers.rows(owner, "SELECT * FROM documents")) == 1
    record = doc_helpers.rows(owner, "SELECT * FROM idempotency_records WHERE operation='DOCUMENT_MUTATION'")[0]
    assert record["id"] == record_id
    assert record["status"] == "COMPLETED"
    assert record["aggregate_id"] == UUID(item["document_id"])


def test_release_failure_is_logged_without_leaking_details(
    documents_api, doc_helpers, monkeypatch
):
    from app.repositories import documents as documents_repo

    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)

    def failing_insert(db, **kwargs):
        raise RuntimeError("injected database commit failure with secret details")

    def failing_release(*args, **kwargs):
        raise RuntimeError("simulated release outage with secret detail")

    from app.services.idempotency import IdempotencyService

    with monkeypatch.context() as patch:
        patch.setattr(documents_repo, "insert_version", failing_insert)
        patch.setattr(IdempotencyService, "release", failing_release)
        with _document_logs() as log_records:
            failed = doc_helpers.upload(owner, course_id, [_md()], key="release-fail-1")
    assert failed.status_code == 503
    assert failed.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "injected" not in failed.text
    messages = [record.getMessage() for record in log_records]
    assert "idempotency_release_failed" in messages
    assert "orphan_cleanup_enqueue_failed" not in messages
    assert all("simulated" not in message and "secret" not in message for message in messages)
    tasks = doc_helpers.rows(owner, "SELECT * FROM job_tasks")
    assert len(tasks) == 1 and tasks[0]["task_type"] == "cleanup_document"
    # The pending reservation remains until TTL takeover because release could not run.
    pending = doc_helpers.rows(
        owner,
        "SELECT * FROM idempotency_records WHERE operation='DOCUMENT_MUTATION'",
    )
    assert len(pending) == 1
    assert pending[0]["status"] == "PENDING"
