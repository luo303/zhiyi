import urllib.request
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError

PDF_MIME = "application/pdf"
MD_MIME = "text/markdown"


def _md(name="讲义.md", content="# 第一课\n\n课程笔记内容\n"):
    return ("files", (name, content.encode("utf-8"), MD_MIME))


def _activate(client, document_id, version_id):
    """Test setup: promote a processed version to ACTIVE after the F06 pipeline."""
    from sqlalchemy import text

    with client.app.state.sessions.begin() as db:
        db.execute(
            text(
                "UPDATE document_versions SET status='ACTIVE', activated_at=now() WHERE id=:id"
            ),
            {"id": version_id},
        )
        db.execute(
            text(
                "UPDATE documents SET status='ACTIVE', current_version_id=:version WHERE id=:id"
            ),
            {"version": version_id, "id": document_id},
        )


def _mark_failed(client, document_id, version_id, code="NO_TEXT_LAYER"):
    from sqlalchemy import text

    with client.app.state.sessions.begin() as db:
        db.execute(
            text(
                "UPDATE document_versions SET status='FAILED', failure_code=:code, "
                "failure_detail='internal parser detail' WHERE id=:id"
            ),
            {"id": version_id, "code": code},
        )
        db.execute(
            text("UPDATE documents SET status='FAILED' WHERE id=:id"), {"id": document_id}
        )


def test_document_versions_pagination_and_audit_history(documents_api, document_builders, doc_helpers):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    first = doc_helpers.upload(owner, course_id, [_md()]).json()["items"][0]
    document_id, first_version = UUID(first["document_id"]), UUID(first["version_id"])
    _activate(owner, document_id, first_version)

    second_item = doc_helpers.upload(
        owner,
        course_id,
        [("files", ("第二版.pdf", document_builders.pdf(b"v2"), PDF_MIME))],
        replace_document_id=document_id,
    ).json()["items"][0]
    second_version = UUID(second_item["version_id"])
    doc_helpers.execute(
        owner,
        "UPDATE document_versions SET status='ACTIVE', activated_at=now() WHERE id=:id",
        id=second_version,
    )
    # Move the document pointer before retiring the old ACTIVE version: the
    # status guard rejects ACTIVE -> ARCHIVED while it is still current.
    doc_helpers.execute(
        owner,
        "UPDATE documents SET status='ACTIVE', current_version_id=:version WHERE id=:id",
        version=second_version,
        id=document_id,
    )
    doc_helpers.execute(
        owner,
        "UPDATE document_versions SET status='ARCHIVED', archived_at=now() WHERE id=:id",
        id=first_version,
    )

    page_one = owner.get(
        f"/api/v1/documents/{document_id}/versions", params={"limit": 1}
    )
    assert page_one.status_code == 200
    body_one = page_one.json()
    assert len(body_one["items"]) == 1
    assert body_one["items"][0]["version_no"] == 2
    assert body_one["items"][0]["id"] == str(second_version)
    assert body_one["has_more"] is True
    page_two = owner.get(
        f"/api/v1/documents/{document_id}/versions",
        params={"limit": 1, "cursor": body_one["next_cursor"]},
    ).json()
    assert len(page_two["items"]) == 1
    assert page_two["items"][0]["version_no"] == 1
    assert page_two["items"][0]["status"] == "ARCHIVED"
    assert page_two["has_more"] is False
    assert "object_key" not in page_one.text
    assert "failure_detail" not in page_one.text
    assert "object_key" not in page_two["items"][0]
    assert "failure_detail" not in page_two["items"][0]

    detail = owner.get(f"/api/v1/documents/{document_id}").json()
    assert detail["status"] == "ACTIVE"
    assert detail["current_version_id"] == str(second_version)
    assert detail["current_version"]["id"] == str(second_version)
    assert detail["latest_version"]["id"] == str(second_version)
    assert detail["version"] == 2

    other = documents_api("other@example.org")
    doc_helpers.course(other)
    assert other.get(
        f"/api/v1/documents/{document_id}/versions",
        params={"cursor": body_one["next_cursor"]},
    ).status_code == 404
    assert owner.get(
        f"/api/v1/documents/{document_id}/versions", params={"cursor": "bad"}
    ).status_code == 422
    other_document = doc_helpers.upload(owner, course_id, [_md(name="second.md")]).json()["items"][0]
    wrong_scope_cursor = owner.get(
        f"/api/v1/documents/{other_document['document_id']}/versions",
        params={"cursor": body_one["next_cursor"]},
    )
    assert wrong_scope_cursor.status_code == 422
    assert wrong_scope_cursor.json()["code"] == "CURSOR_INVALID"

    context = owner.app.state.documents.get_document_context(
        doc_helpers.owner_id(owner), document_id
    )
    assert context.document_id == document_id
    assert context.document_version_id == second_version
    assert context.course_id == course_id
    explicit = owner.app.state.documents.get_document_context(
        doc_helpers.owner_id(owner), document_id, first_version
    )
    assert explicit.document_version_id == first_version
    from app.core.errors import ApiError

    try:
        owner.app.state.documents.get_document_context(doc_helpers.owner_id(other), document_id)
    except ApiError as error:
        assert error.status == 404
    else:
        raise AssertionError("cross-owner context must fail")


def test_retry_failed_version_is_idempotent_and_keeps_version_identity(documents_api, doc_helpers):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    item = doc_helpers.upload(owner, course_id, [_md()]).json()["items"][0]
    document_id, version_id = UUID(item["document_id"]), UUID(item["version_id"])
    _mark_failed(owner, document_id, version_id)

    before = doc_helpers.rows(owner, "SELECT * FROM documents WHERE id=:id", id=document_id)[0]
    assert before["status"] == "FAILED"
    versions = doc_helpers.rows(
        owner, "SELECT * FROM document_versions WHERE id=:id", id=version_id
    )
    assert versions[0]["failure_detail"] == "internal parser detail"

    missing_key = owner.post(f"/api/v1/documents/{document_id}/retry")
    assert missing_key.status_code == 422

    retried = owner.post(
        f"/api/v1/documents/{document_id}/retry", headers={"Idempotency-Key": "retry-1"}
    )
    assert retried.status_code == 202, retried.text
    body = retried.json()
    assert body == {
        "document_id": str(document_id),
        "version_id": str(version_id),
        "status": "QUEUED",
        "version_no": 1,
    }
    after = doc_helpers.rows(owner, "SELECT * FROM documents WHERE id=:id", id=document_id)[0]
    assert after["status"] == "QUEUED"
    assert after["publication_generation"] == before["publication_generation"] + 1
    assert after["version"] == before["version"] + 1
    assert after["current_version_id"] is None
    version = doc_helpers.rows(
        owner, "SELECT * FROM document_versions WHERE id=:id", id=version_id
    )[0]
    assert version["status"] == "QUEUED"
    assert version["failure_code"] is None and version["failure_detail"] is None
    events = doc_helpers.rows(
        owner,
        "SELECT * FROM document_version_events WHERE document_version_id=:id ORDER BY created_at, id",
        id=version_id,
    )
    assert [(e["from_status"], e["to_status"]) for e in events] == [
        (None, "QUEUED"),
        ("FAILED", "QUEUED"),
    ]
    tasks = doc_helpers.rows(
        owner, "SELECT * FROM job_tasks WHERE aggregate_id=:id ORDER BY created_at, id", id=version_id
    )
    assert len(tasks) == 2
    assert tasks[0]["status"] == "PENDING" and tasks[1]["status"] == "PENDING"
    assert tasks[1]["payload_json"]["publication_generation"] == 2
    assert tasks[1]["idempotency_key"] != tasks[0]["idempotency_key"]
    assert tasks[1]["idempotency_key"].startswith("retry:")
    outbox = doc_helpers.rows(owner, "SELECT * FROM outbox_events WHERE aggregate_id=:id", id=version_id)
    assert len(outbox) == 2
    assert max(event["generation"] for event in outbox) == 2

    replay = owner.post(
        f"/api/v1/documents/{document_id}/retry", headers={"Idempotency-Key": "retry-1"}
    )
    assert replay.status_code == 202
    assert replay.json() == body
    assert len(doc_helpers.rows(owner, "SELECT * FROM job_tasks")) == 2
    assert len(doc_helpers.rows(owner, "SELECT * FROM document_version_events")) == 2
    assert doc_helpers.rows(owner, "SELECT * FROM documents WHERE id=:id", id=document_id)[0][
        "publication_generation"
    ] == 2

    conflict = doc_helpers.upload(
        owner,
        course_id,
        [("files", ("不同的.md", b"# other content\n", MD_MIME))],
        key="retry-1",
    )
    assert conflict.status_code == 409

    while_processing = owner.post(
        f"/api/v1/documents/{document_id}/retry", headers={"Idempotency-Key": "retry-2"}
    )
    assert while_processing.status_code == 409
    assert while_processing.json()["code"] == "VERSION_CONFLICT"
    assert len(doc_helpers.rows(owner, "SELECT * FROM job_tasks")) == 2

    not_failed = doc_helpers.upload(owner, course_id, [_md(name="good.md")]).json()["items"][0]
    not_failed_retry = owner.post(
        f"/api/v1/documents/{not_failed['document_id']}/retry",
        headers={"Idempotency-Key": "retry-good"},
    )
    assert not_failed_retry.status_code == 409
    assert not_failed_retry.json()["code"] == "VERSION_CONFLICT"

    other = documents_api("other@example.org")
    assert other.post(
        f"/api/v1/documents/{document_id}/retry", headers={"Idempotency-Key": "foreign"}
    ).status_code == 404
    assert owner.post(
        f"/api/v1/documents/{uuid4()}/retry", headers={"Idempotency-Key": "missing"}
    ).status_code == 404


def test_retry_latest_failed_keeps_existing_active_version_serving(documents_api, document_builders, doc_helpers):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    first = doc_helpers.upload(owner, course_id, [_md()]).json()["items"][0]
    document_id, first_version = UUID(first["document_id"]), UUID(first["version_id"])
    _activate(owner, document_id, first_version)
    second = doc_helpers.upload(
        owner,
        course_id,
        [("files", ("second.pdf", document_builders.pdf(b"2"), PDF_MIME))],
        replace_document_id=document_id,
    ).json()["items"][0]
    second_version = UUID(second["version_id"])
    doc_helpers.execute(
        owner,
        "UPDATE document_versions SET status='FAILED', failure_code='PARSING_FAILED' WHERE id=:id",
        id=second_version,
    )
    retried = owner.post(
        f"/api/v1/documents/{document_id}/retry", headers={"Idempotency-Key": "retry-v2"}
    )
    assert retried.status_code == 202
    document = doc_helpers.rows(owner, "SELECT * FROM documents WHERE id=:id", id=document_id)[0]
    assert document["status"] == "ACTIVE"
    assert document["current_version_id"] == first_version
    assert document["publication_generation"] == 3
    versions = doc_helpers.rows(
        owner, "SELECT * FROM document_versions WHERE document_id=:id ORDER BY version_no", id=document_id
    )
    assert [version["status"] for version in versions] == ["ACTIVE", "QUEUED"]


def _download(url: str):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=5) as response:
        return response.status, response.headers, response.read()


def test_content_link_requires_active_version_and_downloads_fixed_version(
    documents_api, document_builders, doc_helpers
):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    first_raw = "# 第一版\n\n旧内容\n".encode()
    first = doc_helpers.upload(
        owner, course_id, [("files", ("讲义.md", first_raw, MD_MIME))]
    ).json()["items"][0]
    document_id, first_version = UUID(first["document_id"]), UUID(first["version_id"])

    not_active = owner.get(f"/api/v1/documents/{document_id}/content")
    assert not_active.status_code == 409
    assert not_active.json()["code"] == "DOCUMENT_NOT_ACTIVE"
    explicit_not_active = owner.get(
        f"/api/v1/documents/{document_id}/content", params={"version_id": str(first_version)}
    )
    assert explicit_not_active.status_code == 409
    assert explicit_not_active.json()["code"] == "DOCUMENT_NOT_ACTIVE"

    _activate(owner, document_id, first_version)
    link_response = owner.get(f"/api/v1/documents/{document_id}/content")
    assert link_response.status_code == 200
    assert link_response.headers["cache-control"] == "no-store"
    link = link_response.json()
    assert link["version_id"] == str(first_version)
    assert link["media_type"] == "text/markdown"
    assert link["original_filename"] == "讲义.md"
    expires_at = datetime.fromisoformat(link["expires_at"].replace("Z", "+00:00"))
    assert timedelta(seconds=30) <= expires_at - datetime.now(UTC) <= timedelta(seconds=3600)
    status, headers, raw = _download(link["url"])
    assert status == 200
    assert raw == first_raw
    assert headers.get("Content-Type", "").startswith("text/markdown")
    disposition = headers.get("Content-Disposition", "")
    assert disposition.startswith("attachment;")
    assert "讲义" not in disposition and "script" not in disposition.lower()

    second_raw = b"%PDF-1.4\nsecond version\n%%EOF\n"
    second = doc_helpers.upload(
        owner,
        course_id,
        [("files", ("新版.pdf", second_raw, PDF_MIME))],
        replace_document_id=document_id,
    ).json()["items"][0]
    second_version = UUID(second["version_id"])
    doc_helpers.execute(
        owner,
        "UPDATE document_versions SET status='ACTIVE', activated_at=now() WHERE id=:id",
        id=second_version,
    )
    # Move the document pointer before retiring the old ACTIVE version: the
    # status guard rejects ACTIVE -> ARCHIVED while it is still current.
    doc_helpers.execute(
        owner,
        "UPDATE documents SET status='ACTIVE', current_version_id=:version WHERE id=:id",
        version=second_version,
        id=document_id,
    )
    doc_helpers.execute(
        owner,
        "UPDATE document_versions SET status='ARCHIVED', archived_at=now() WHERE id=:id",
        id=first_version,
    )
    current_link = owner.get(f"/api/v1/documents/{document_id}/content")
    assert current_link.status_code == 200
    assert current_link.json()["version_id"] == str(second_version)
    _, current_headers, current_raw = _download(current_link.json()["url"])
    assert current_raw == second_raw
    assert current_headers.get("Content-Type", "").startswith("application/pdf")

    historical = owner.get(
        f"/api/v1/documents/{document_id}/content", params={"version_id": str(first_version)}
    )
    assert historical.status_code == 200
    assert historical.json()["version_id"] == str(first_version)
    assert _download(historical.json()["url"])[2] == first_raw

    other = documents_api("other@example.org")
    doc_helpers.course(other)
    assert other.get(f"/api/v1/documents/{document_id}/content").status_code == 404
    assert owner.get(
        f"/api/v1/documents/{document_id}/content", params={"version_id": str(uuid4())}
    ).status_code == 404
    assert owner.get(
        f"/api/v1/documents/{document_id}/content", params={"version_id": "bad"}
    ).status_code == 422

    other_doc = doc_helpers.upload(owner, course_id, [_md(name="other.md")]).json()["items"][0]
    assert owner.get(
        f"/api/v1/documents/{other_doc['document_id']}/content",
        params={"version_id": str(first_version)},
    ).status_code == 404


def test_failed_version_cannot_receive_presigned_link(documents_api, doc_helpers):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    item = doc_helpers.upload(owner, course_id, [_md()]).json()["items"][0]
    document_id, version_id = UUID(item["document_id"]), UUID(item["version_id"])
    _mark_failed(owner, document_id, version_id)
    response = owner.get(
        f"/api/v1/documents/{document_id}/content", params={"version_id": str(version_id)}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "DOCUMENT_NOT_ACTIVE"


def test_current_version_constraint_requires_active_version(documents_api, doc_helpers):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    item = doc_helpers.upload(owner, course_id, [_md()]).json()["items"][0]
    document_id, version_id = UUID(item["document_id"]), UUID(item["version_id"])
    with pytest.raises(DBAPIError):
        doc_helpers.execute(
            owner,
            "UPDATE documents SET current_version_id=:version WHERE id=:id",
            version=version_id,
            id=document_id,
        )


def test_document_context_rejects_unpublished_explicit_version(documents_api, doc_helpers):
    from app.core.errors import ApiError

    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    item = doc_helpers.upload(owner, course_id, [_md()]).json()["items"][0]
    document_id, version_id = UUID(item["document_id"]), UUID(item["version_id"])
    owner_id = doc_helpers.owner_id(owner)

    with pytest.raises(ApiError) as no_current:
        owner.app.state.documents.get_document_context(owner_id, document_id)
    assert no_current.value.code == "DOCUMENT_NOT_ACTIVE"
    assert no_current.value.status == 409

    with pytest.raises(ApiError) as queued:
        owner.app.state.documents.get_document_context(owner_id, document_id, version_id)
    assert queued.value.code == "DOCUMENT_NOT_ACTIVE"
    assert queued.value.status == 409

    _mark_failed(owner, document_id, version_id)
    with pytest.raises(ApiError) as failed:
        owner.app.state.documents.get_document_context(
            owner_id, document_id, version_id
        )
    assert failed.value.code == "DOCUMENT_NOT_ACTIVE"
    assert failed.value.status == 409


def test_current_version_status_guard_blocks_direct_retirement(documents_api, doc_helpers):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    item = doc_helpers.upload(owner, course_id, [_md()]).json()["items"][0]
    document_id, version_id = UUID(item["document_id"]), UUID(item["version_id"])
    _activate(owner, document_id, version_id)

    with pytest.raises(DBAPIError):
        doc_helpers.execute(
            owner,
            "UPDATE document_versions SET status='RETIRING' WHERE id=:id",
            id=version_id,
        )
    with pytest.raises(DBAPIError):
        doc_helpers.execute(
            owner,
            "UPDATE document_versions SET status='ARCHIVED' WHERE id=:id",
            id=version_id,
        )
    still_active = doc_helpers.rows(
        owner, "SELECT status FROM document_versions WHERE id=:id", id=version_id
    )[0]
    assert still_active["status"] == "ACTIVE"

    # Releasing the document pointer first allows the version to retire.
    doc_helpers.execute(
        owner,
        "UPDATE documents SET current_version_id=NULL WHERE id=:id",
        id=document_id,
    )
    doc_helpers.execute(
        owner,
        "UPDATE document_versions SET status='RETIRING' WHERE id=:id",
        id=version_id,
    )
    retired = doc_helpers.rows(
        owner, "SELECT status FROM document_versions WHERE id=:id", id=version_id
    )[0]
    assert retired["status"] == "RETIRING"
