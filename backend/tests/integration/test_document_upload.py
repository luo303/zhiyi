import hashlib
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError, IntegrityError

PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
MD_MIME = "text/markdown"


def _md(name="讲义.md", content="# 第一课\n\n课程笔记内容\n"):
    return ("files", (name, content.encode("utf-8"), MD_MIME))


def _four_format_files(builders):
    payloads = [
        ("课件.pdf", builders.pdf(), PDF_MIME, "pdf"),
        ("文档.docx", builders.docx(), DOCX_MIME, "docx"),
        ("幻灯片.pptx", builders.pptx(), PPTX_MIME, "pptx"),
        ("笔记.md", builders.markdown(), MD_MIME, "md"),
    ]
    files = [("files", (name, raw, mime)) for name, raw, mime, _ in payloads]
    return files, payloads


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


def _staging_files(api) -> list[Path]:
    staging = Path(api.staging_dir)
    if not staging.exists():
        return []
    return [path for path in staging.rglob("*") if path.is_file()]


def test_upload_four_formats_persists_queued_versions_and_objects(
    documents_api, document_builders, doc_helpers
):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner, "软件测试")
    files, payloads = _four_format_files(document_builders)
    response = doc_helpers.upload(owner, course_id, files, key="upload-four-1")
    assert response.status_code == 202, response.text
    items = response.json()["items"]
    assert [item["title"] for item in items] == ["课件.pdf", "文档.docx", "幻灯片.pptx", "笔记.md"]
    assert [item["version_no"] for item in items] == [1, 1, 1, 1]
    assert all(item["status"] == "QUEUED" and item["duplicate"] is False for item in items)
    assert len({item["document_id"] for item in items}) == 4
    for forbidden in ("object_key", "users/", "lease_token", "source.", "failure_detail"):
        assert forbidden not in response.text

    owner_id = doc_helpers.owner_id(owner)
    documents = doc_helpers.rows(owner, "SELECT * FROM documents ORDER BY title")
    assert len(documents) == 4
    for document in documents:
        assert document["owner_id"] == owner_id
        assert document["course_id"] == course_id
        assert document["status"] == "QUEUED"
        assert document["current_version_id"] is None
        assert document["deleted_at"] is None
        assert document["publication_generation"] == 1
        assert document["version"] == 1

    versions = doc_helpers.rows(owner, "SELECT * FROM document_versions ORDER BY id")
    assert len(versions) == 4
    by_document = {version["document_id"]: version for version in versions}
    for item, (name, raw, mime, extension) in zip(items, payloads, strict=True):
        version = by_document[UUID(item["document_id"])]
        assert version["id"] == UUID(item["version_id"])
        assert version["version_no"] == 1
        assert version["owner_id"] == owner_id
        assert version["course_id"] == course_id
        assert version["original_filename"] == name
        assert version["media_type"] == (
            "text/markdown" if extension == "md" else mime
        )
        assert version["file_extension"] == extension
        assert version["sha256"] == hashlib.sha256(raw).hexdigest()
        assert version["size_bytes"] == len(raw)
        assert version["status"] == "QUEUED"
        assert version["failure_code"] is None and version["failure_detail"] is None
        assert version["parser_profile"] is None and version["chunking_profile"] is None
        assert version["index_name"] is None
        assert version["embedding_profile"] == "siliconflow:BAAI/bge-m3:1024"
        expected_key = (
            f"users/{owner_id}/courses/{course_id}/documents/{item['document_id']}"
            f"/versions/{item['version_id']}/source.{extension}"
        )
        assert version["object_key"] == expected_key
        assert name not in version["object_key"]
        assert "课件" not in version["object_key"]
        assert doc_helpers.object_bytes(owner, expected_key) == raw

    tasks = doc_helpers.rows(owner, "SELECT * FROM job_tasks ORDER BY created_at, id")
    assert len(tasks) == 4
    task_ids = {task["id"] for task in tasks}
    for task in tasks:
        assert task["owner_id"] == owner_id
        assert task["course_id"] == course_id
        assert task["task_type"] == "ingest_document"
        assert task["aggregate_type"] == "document_version"
        assert task["status"] == "PENDING"
        assert task["attempts"] == 0
        assert task["lease_token"] is None and task["lease_owner"] is None
        payload = task["payload_json"]
        assert payload["course_id"] == str(course_id)
        assert payload["publication_generation"] == 1
        assert UUID(payload["document_id"]) in by_document
        assert UUID(payload["document_version_id"]) == task["aggregate_id"]
        assert task["aggregate_id"] in {v["id"] for v in versions}
        assert task["idempotency_key"] == f"ingest:{task['aggregate_id'].hex}"

    outbox = doc_helpers.rows(owner, "SELECT * FROM outbox_events ORDER BY created_at, id")
    assert len(outbox) == 4
    for event in outbox:
        assert event["owner_id"] == owner_id
        assert event["course_id"] == course_id
        assert event["event_type"] == "DOCUMENT_INGEST_REQUESTED"
        assert event["aggregate_type"] == "document_version"
        assert event["generation"] == 1
        assert event["aggregate_id"] in {v["id"] for v in versions}
        assert event["job_task_id"] in task_ids
        assert "object_key" not in str(dict(event["payload_json"]))

    events = doc_helpers.rows(owner, "SELECT * FROM document_version_events")
    assert len(events) == 4
    for event in events:
        assert event["document_version_id"] in {v["id"] for v in versions}
        assert event["from_status"] is None
        assert event["to_status"] == "QUEUED"
        assert event["task_id"] in task_ids
        assert event["error_code"] is None

    detail = owner.get(f"/api/v1/documents/{items[0]['document_id']}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["id"] == items[0]["document_id"]
    assert body["course_id"] == str(course_id)
    assert body["title"] == "课件.pdf"
    assert body["status"] == "QUEUED"
    assert body["current_version_id"] is None
    assert body["current_version"] is None
    assert body["version"] == 1
    assert body["chunk_count"] == 0
    assert body["latest_version"]["id"] == items[0]["version_id"]
    assert body["latest_version"]["sha256"] == items[0]["sha256"]
    assert body["latest_version"]["failure_code"] is None
    assert "object_key" not in detail.text
    assert "failure_detail" not in detail.text
    assert doc_helpers.object_bytes(owner, versions[0]["object_key"]) is not None

    first_page = owner.get(
        f"/api/v1/courses/{course_id}/documents", params={"limit": 3}
    ).json()
    assert len(first_page["items"]) == 3
    assert first_page["has_more"] is True
    assert first_page["next_cursor"]
    second_page = owner.get(
        f"/api/v1/courses/{course_id}/documents",
        params={"limit": 3, "cursor": first_page["next_cursor"]},
    ).json()
    assert len(second_page["items"]) == 1
    assert second_page["has_more"] is False
    assert second_page["next_cursor"] is None
    collected = {entry["id"] for entry in first_page["items"] + second_page["items"]}
    assert collected == {item["document_id"] for item in items}
    assert owner.get(
        f"/api/v1/courses/{course_id}/documents", params={"cursor": "bad"}
    ).status_code == 422

    other = documents_api("other@example.org")
    other_course = doc_helpers.course(other, "另一门课")
    mismatched = other.get(
        f"/api/v1/courses/{other_course}/documents",
        params={"cursor": first_page["next_cursor"]},
    )
    assert mismatched.status_code == 422
    assert mismatched.json()["code"] == "CURSOR_INVALID"
    assert other.get(f"/api/v1/courses/{course_id}/documents").status_code == 404
    assert other.get(f"/api/v1/documents/{items[0]['document_id']}").status_code == 404
    assert (
        other.get(f"/api/v1/documents/{items[0]['document_id']}/versions").status_code == 404
    )

    versions_response = owner.get(f"/api/v1/documents/{items[0]['document_id']}/versions")
    assert versions_response.status_code == 200
    listed_versions = versions_response.json()["items"]
    assert len(listed_versions) == 1
    assert listed_versions[0]["id"] == items[0]["version_id"]
    assert listed_versions[0]["status"] == "QUEUED"
    assert "object_key" not in versions_response.text
    assert _staging_files(owner) == []


def test_upload_rejects_invalid_files_without_side_effects(
    documents_api, document_builders, doc_helpers
):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    builders = document_builders
    cases = [
        ("unsupported_extension", ("virus.exe", b"MZ", "application/octet-stream"), 415, "UNSUPPORTED_MEDIA_TYPE"),
        ("unsupported_text", ("notes.txt", b"hello", "text/plain"), 415, "UNSUPPORTED_MEDIA_TYPE"),
        ("mismatched_pdf_mime", ("fake.pdf", builders.pdf(), "text/plain"), 415, "UNSUPPORTED_MEDIA_TYPE"),
        ("forged_pdf", ("bad.pdf", b"plain text pretending pdf", PDF_MIME), 422, "INVALID_FILE_SIGNATURE"),
        ("bad_zip_docx", ("bad.docx", b"not a zip", DOCX_MIME), 422, "INVALID_FILE_SIGNATURE"),
        ("missing_docx_main", ("missing.docx", builders.docx(with_main=False), DOCX_MIME), 422, "INVALID_FILE_SIGNATURE"),
        ("missing_pptx_main", ("missing.pptx", builders.pptx(with_main=False), PPTX_MIME), 422, "INVALID_FILE_SIGNATURE"),
        ("swapped_extension", ("swapped.docx", builders.pptx(), DOCX_MIME), 422, "INVALID_FILE_SIGNATURE"),
        ("empty_file", ("empty.pdf", b"", PDF_MIME), 422, "EMPTY_DOCUMENT"),
        ("non_utf8_markdown", ("latin.md", b"\xff\xfe\x00bad", MD_MIME), 422, "INVALID_FILE_SIGNATURE"),
        ("blank_markdown", ("blank.md", b" \n\t\r\n", MD_MIME), 422, "EMPTY_DOCUMENT"),
        ("encrypted_office", ("enc.docx", builders.encrypted_office(), DOCX_MIME), 422, "ENCRYPTED_DOCUMENT"),
        ("encrypted_zip_entry", ("flag.docx", builders.zip_with_encrypted_entry(), DOCX_MIME), 422, "ENCRYPTED_DOCUMENT"),
        ("encrypted_pdf", ("enc.pdf", builders.encrypted_pdf(), PDF_MIME), 422, "ENCRYPTED_DOCUMENT"),
        ("zip_bomb", ("bomb.docx", builders.zip_bomb(), DOCX_MIME), 422, "INVALID_FILE_SIGNATURE"),
    ]
    for label, (name, raw, mime), expected_status, expected_code in cases:
        response = doc_helpers.upload(owner, course_id, [("files", (name, raw, mime))])
        assert response.status_code == expected_status, (label, response.text)
        assert response.json()["code"] == expected_code, label
        assert set(response.json()) == {"code", "message", "details", "request_id"}
        for secret in (raw.decode("latin-1", "ignore")[:30], name):
            if len(secret) > 4:
                assert secret not in response.text

    mixed = [
        _md(),
        ("files", ("bad.pdf", b"not a pdf", PDF_MIME)),
    ]
    mixed_response = doc_helpers.upload(owner, course_id, mixed)
    assert mixed_response.status_code == 422
    assert mixed_response.json()["code"] == "INVALID_FILE_SIGNATURE"

    too_many = [("files", (f"note-{index}.md", b"# content\n", MD_MIME)) for index in range(21)]
    too_many_response = doc_helpers.upload(owner, course_id, too_many)
    assert too_many_response.status_code == 422
    assert too_many_response.json()["code"] == "TOO_MANY_FILES"

    missing = owner.post(
        f"/api/v1/courses/{course_id}/documents", headers={"Idempotency-Key": "no-files"}
    )
    assert missing.status_code == 422
    assert missing.json()["code"] == "VALIDATION_ERROR"

    assert doc_helpers.rows(owner, "SELECT * FROM documents") == []
    assert doc_helpers.rows(owner, "SELECT * FROM document_versions") == []
    assert doc_helpers.rows(owner, "SELECT * FROM job_tasks") == []
    assert doc_helpers.rows(owner, "SELECT * FROM outbox_events") == []
    assert doc_helpers.list_object_keys(owner) == []
    assert _staging_files(owner) == []


def test_upload_accepts_exactly_twenty_files(documents_api, doc_helpers):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    files = [("files", (f"note-{index}.md", f"# content {index}\n".encode(), MD_MIME)) for index in range(20)]
    response = doc_helpers.upload(owner, course_id, files, key="twenty-files")
    assert response.status_code == 202, response.text
    assert len(response.json()["items"]) == 20
    assert len(doc_helpers.rows(owner, "SELECT * FROM documents")) == 20
    assert len(doc_helpers.rows(owner, "SELECT * FROM job_tasks")) == 20
    assert len(doc_helpers.list_object_keys(owner)) == 20


def test_upload_size_limit_streams_and_cleans_temp_files(documents_api, doc_helpers):
    owner = documents_api("owner@example.org", document_max_bytes=2048)
    course_id = doc_helpers.course(owner)
    oversized = doc_helpers.upload(
        owner, course_id, [("files", ("big.md", b"a" * 2049, MD_MIME))]
    )
    assert oversized.status_code == 413
    assert oversized.json()["code"] == "FILE_TOO_LARGE"
    assert doc_helpers.rows(owner, "SELECT * FROM documents") == []
    assert doc_helpers.rows(owner, "SELECT * FROM job_tasks") == []
    assert doc_helpers.list_object_keys(owner) == []
    assert _staging_files(owner) == []

    boundary = doc_helpers.upload(
        owner, course_id, [("files", ("exact.md", b"a" * 2048, MD_MIME))]
    )
    assert boundary.status_code == 202, boundary.text
    version = doc_helpers.rows(owner, "SELECT * FROM document_versions")[0]
    assert version["size_bytes"] == 2048
    assert doc_helpers.object_bytes(owner, version["object_key"]) == b"a" * 2048
    assert _staging_files(owner) == []


def test_upload_idempotency_replay_conflict_and_duplicate_content(
    documents_api, doc_helpers
):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    other_course = doc_helpers.course(owner, "另一门课")
    files = [_md()]
    first = doc_helpers.upload(owner, course_id, files, key="upload-key-1")
    assert first.status_code == 202
    first_item = first.json()["items"][0]
    assert first_item["duplicate"] is False
    counts = {
        "documents": len(doc_helpers.rows(owner, "SELECT * FROM documents")),
        "versions": len(doc_helpers.rows(owner, "SELECT * FROM document_versions")),
        "tasks": len(doc_helpers.rows(owner, "SELECT * FROM job_tasks")),
        "events": len(doc_helpers.rows(owner, "SELECT * FROM outbox_events")),
        "objects": len(doc_helpers.list_object_keys(owner)),
    }
    assert counts == {"documents": 1, "versions": 1, "tasks": 1, "events": 1, "objects": 1}

    replay = doc_helpers.upload(owner, course_id, files, key="upload-key-1")
    assert replay.status_code == 202
    assert replay.json() == first.json()
    assert len(doc_helpers.rows(owner, "SELECT * FROM job_tasks")) == 1
    assert len(doc_helpers.list_object_keys(owner)) == 1

    conflict = doc_helpers.upload(
        owner, course_id, [("files", ("讲义.md", b"# different\n", MD_MIME))], key="upload-key-1"
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert len(doc_helpers.rows(owner, "SELECT * FROM documents")) == 1

    conflict_replace = doc_helpers.upload(
        owner,
        course_id,
        files,
        key="upload-key-1",
        replace_document_id=UUID(first_item["document_id"]),
    )
    assert conflict_replace.status_code == 409
    assert conflict_replace.json()["code"] == "IDEMPOTENCY_CONFLICT"

    duplicate = doc_helpers.upload(owner, course_id, files, key="upload-key-2")
    assert duplicate.status_code == 202
    duplicate_item = duplicate.json()["items"][0]
    assert duplicate_item["duplicate"] is True
    assert duplicate_item["document_id"] == first_item["document_id"]
    assert duplicate_item["version_id"] == first_item["version_id"]
    assert duplicate_item["status"] == "QUEUED"
    assert len(doc_helpers.rows(owner, "SELECT * FROM documents")) == 1
    assert len(doc_helpers.rows(owner, "SELECT * FROM job_tasks")) == 1
    assert len(doc_helpers.list_object_keys(owner)) == 1
    assert _staging_files(owner) == []

    # Duplicate identity is content/profile based; renaming or changing the
    # Markdown extension alias must not start a second ingest.
    renamed = doc_helpers.upload(
        owner,
        course_id,
        [("files", ("改名.markdown", "# 第一课\n\n课程笔记内容\n".encode(), MD_MIME))],
        key="upload-key-4",
    )
    assert renamed.status_code == 202, renamed.text
    renamed_item = renamed.json()["items"][0]
    assert renamed_item["duplicate"] is True
    assert renamed_item["document_id"] == first_item["document_id"]
    assert renamed_item["version_id"] == first_item["version_id"]
    assert renamed_item["title"] == first_item["title"]
    assert renamed_item["original_filename"] == "讲义.md"
    assert len(doc_helpers.rows(owner, "SELECT * FROM documents")) == 1
    assert len(doc_helpers.rows(owner, "SELECT * FROM document_versions")) == 1
    assert len(doc_helpers.rows(owner, "SELECT * FROM job_tasks")) == 1
    assert len(doc_helpers.list_object_keys(owner)) == 1
    assert _staging_files(owner) == []

    other_content = doc_helpers.upload(owner, other_course, files, key="upload-key-3")
    assert other_content.status_code == 202
    assert other_content.json()["items"][0]["duplicate"] is False
    assert other_content.json()["items"][0]["document_id"] != first_item["document_id"]
    assert len(doc_helpers.rows(owner, "SELECT * FROM documents")) == 2
    assert len(doc_helpers.list_object_keys(owner)) == 2

    missing_key = owner.post(
        f"/api/v1/courses/{course_id}/documents",
        files=files,
    )
    assert missing_key.status_code == 422


def test_upload_deduplicates_identical_files_within_batch(
    documents_api, doc_helpers
):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    content = "# 第一课\n\n课程笔记内容\n".encode()
    response = doc_helpers.upload(
        owner,
        course_id,
        [
            ("files", ("原稿.md", content, MD_MIME)),
            ("files", ("副本.md", content, MD_MIME)),
        ],
        key="batch-dup-1",
    )
    assert response.status_code == 202, response.text
    first, second = response.json()["items"]
    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert second["document_id"] == first["document_id"]
    assert second["version_id"] == first["version_id"]
    assert second["title"] == "原稿.md"
    assert second["original_filename"] == "原稿.md"
    assert len(doc_helpers.rows(owner, "SELECT * FROM documents")) == 1
    assert len(doc_helpers.rows(owner, "SELECT * FROM document_versions")) == 1
    assert len(doc_helpers.rows(owner, "SELECT * FROM job_tasks")) == 1
    assert len(doc_helpers.rows(owner, "SELECT * FROM outbox_events")) == 1
    assert len(doc_helpers.list_object_keys(owner)) == 1
    assert _staging_files(owner) == []


def test_replacement_upload_keeps_active_version_and_enforces_single_unfinished(
    documents_api, document_builders, doc_helpers
):
    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    first = doc_helpers.upload(owner, course_id, [_md()])
    assert first.status_code == 202
    item = first.json()["items"][0]
    document_id = UUID(item["document_id"])
    first_version = UUID(item["version_id"])
    doc_helpers.execute(
        owner,
        "UPDATE document_versions SET status='ACTIVE', activated_at=now() WHERE id=:id",
        id=first_version,
    )
    doc_helpers.execute(
        owner,
        "UPDATE documents SET status='ACTIVE', current_version_id=:version WHERE id=:id",
        version=first_version,
        id=document_id,
    )

    replacement = doc_helpers.upload(
        owner,
        course_id,
        [("files", ("新版.pdf", document_builders.pdf(b"new version"), PDF_MIME))],
        replace_document_id=document_id,
        key="replace-1",
    )
    assert replacement.status_code == 202, replacement.text
    new_item = replacement.json()["items"][0]
    assert new_item["document_id"] == str(document_id)
    assert new_item["version_no"] == 2
    assert new_item["status"] == "QUEUED"
    assert new_item["title"] == "讲义.md"
    assert new_item["version_id"] != item["version_id"]

    document = doc_helpers.rows(
        owner, "SELECT * FROM documents WHERE id=:id", id=document_id
    )[0]
    assert document["title"] == "讲义.md"
    assert document["current_version_id"] == first_version
    assert document["status"] == "ACTIVE"
    assert document["publication_generation"] == 2
    assert document["version"] == 2

    versions = doc_helpers.rows(
        owner, "SELECT * FROM document_versions WHERE document_id=:id ORDER BY version_no", id=document_id
    )
    assert [version["version_no"] for version in versions] == [1, 2]
    assert [version["status"] for version in versions] == ["ACTIVE", "QUEUED"]
    assert versions[0]["object_key"] != versions[1]["object_key"]
    assert doc_helpers.object_bytes(owner, versions[0]["object_key"]) == _md()[1][1]
    assert doc_helpers.object_bytes(owner, versions[1]["object_key"]) == document_builders.pdf(b"new version")
    assert "新版" not in versions[1]["object_key"]
    assert versions[1]["original_filename"] == "新版.pdf"

    clash_version = uuid4()
    with pytest.raises(IntegrityError):
        doc_helpers.execute(
            owner,
            "INSERT INTO document_versions (id, document_id, course_id, owner_id, version_no, "
            "object_key, original_filename, sha256, size_bytes, media_type, file_extension, status) "
            "VALUES (:id, :document, :course, :owner, 9, :key, 'x.pdf', :sha, 10, 'application/pdf', "
            "'pdf', 'QUEUED')",
            id=clash_version,
            document=document_id,
            course=course_id,
            owner=doc_helpers.owner_id(owner),
            key=(
                f"users/{doc_helpers.owner_id(owner)}/courses/{course_id}/documents/{document_id}"
                f"/versions/{clash_version}/source.pdf"
            ),
            sha="b" * 64,
        )
    with pytest.raises(DBAPIError):
        doc_helpers.execute(
            owner,
            "UPDATE documents SET current_version_id=:version WHERE id=:id",
            version=UUID(new_item["version_id"]),
            id=document_id,
        )

    second_version_task = doc_helpers.rows(
        owner,
        "SELECT * FROM job_tasks WHERE aggregate_id=:id",
        id=UUID(new_item["version_id"]),
    )[0]
    assert second_version_task["task_type"] == "ingest_document"
    assert second_version_task["idempotency_key"] == f"ingest:{UUID(new_item['version_id']).hex}"
    assert second_version_task["payload_json"]["publication_generation"] == 2
    events = doc_helpers.rows(
        owner,
        "SELECT * FROM document_version_events WHERE document_version_id=:id",
        id=UUID(new_item["version_id"]),
    )
    assert len(events) == 1
    assert events[0]["from_status"] is None and events[0]["to_status"] == "QUEUED"

    while_processing = doc_helpers.upload(
        owner,
        course_id,
        [("files", ("第三版.pdf", document_builders.pdf(b"third"), PDF_MIME))],
        replace_document_id=document_id,
    )
    assert while_processing.status_code == 409
    assert while_processing.json()["code"] == "VERSION_CONFLICT"
    assert len(doc_helpers.rows(owner, "SELECT * FROM document_versions WHERE document_id=:id", id=document_id)) == 2
    assert doc_helpers.list_object_keys(owner) and len(doc_helpers.list_object_keys(owner)) == 2

    doc_helpers.execute(
        owner,
        "UPDATE document_versions SET status='FAILED', failure_code='NO_TEXT_LAYER' WHERE id=:id",
        id=UUID(new_item["version_id"]),
    )
    third = doc_helpers.upload(        owner,
        course_id,
        [("files", ("第三版.pdf", document_builders.pdf(b"third"), PDF_MIME))],
        replace_document_id=document_id,
    )
    assert third.status_code == 202
    assert third.json()["items"][0]["version_no"] == 3
    assert third.json()["items"][0]["status"] == "QUEUED"
    assert doc_helpers.rows(
        owner, "SELECT * FROM documents WHERE id=:id", id=document_id
    )[0]["status"] == "ACTIVE"

    other = documents_api("other@example.org")
    other_course = doc_helpers.course(other)
    assert doc_helpers.upload(
        other, course_id, [_md(name="steal.md")], replace_document_id=document_id
    ).status_code == 404
    wrong_course = doc_helpers.course(owner, "其他课程")
    assert doc_helpers.upload(
        owner, wrong_course, [_md(name="wrong.md")], replace_document_id=document_id
    ).status_code == 404
    assert doc_helpers.upload(
        other, other_course, [_md(name="steal2.md")], replace_document_id=document_id
    ).status_code == 404
    unknown = doc_helpers.upload(
        owner, course_id, [_md(name="unknown.md")], replace_document_id=uuid4()
    )
    assert unknown.status_code == 404

    multi_replace = doc_helpers.upload(
        owner,
        course_id,
        [_md(name="a.md"), _md(name="b.md", content="# b\n")],
        replace_document_id=document_id,
    )
    assert multi_replace.status_code == 422
    assert multi_replace.json()["code"] == "VALIDATION_ERROR"


def test_minio_failure_leaves_no_rows_and_cleans_up(documents_api, doc_helpers, monkeypatch):
    from app.adapters.storage.objects import MinioDocumentObjects, ObjectStorageError

    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    real_store = owner.app.state.documents.objects
    assert isinstance(real_store, MinioDocumentObjects)

    class FailingStore:
        def __init__(self, inner, fail_on):
            self.inner = inner
            self.fail_on = fail_on
            self.calls = 0

        def put_file(self, key, path, **kwargs):
            self.calls += 1
            if self.calls == self.fail_on:
                raise ObjectStorageError("simulated secret minio detail")
            return self.inner.put_file(key, path, **kwargs)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    owner.app.state.documents.objects = FailingStore(real_store, fail_on=1)
    single = doc_helpers.upload(owner, course_id, [_md(name="first.md")])
    assert single.status_code == 503
    assert single.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "simulated" not in single.text and "minio" not in single.text.lower()
    assert doc_helpers.rows(owner, "SELECT * FROM documents") == []
    assert doc_helpers.rows(owner, "SELECT * FROM job_tasks") == []
    assert doc_helpers.list_object_keys(owner) == []
    assert _staging_files(owner) == []

    owner.app.state.documents.objects = FailingStore(real_store, fail_on=2)
    batch = doc_helpers.upload(
        owner,
        course_id,
        [_md(name="a.md", content="# a\n"), _md(name="b.md", content="# b\n")],
    )
    assert batch.status_code == 503
    assert doc_helpers.rows(owner, "SELECT * FROM documents") == []
    assert doc_helpers.rows(owner, "SELECT * FROM document_versions") == []
    assert doc_helpers.rows(owner, "SELECT * FROM job_tasks") == []
    assert doc_helpers.rows(owner, "SELECT * FROM outbox_events") == []
    assert doc_helpers.list_object_keys(owner) == []
    assert _staging_files(owner) == []

    owner.app.state.documents.objects = real_store
    recovered = doc_helpers.upload(owner, course_id, [_md(name="recovered.md")])
    assert recovered.status_code == 202
    assert len(doc_helpers.rows(owner, "SELECT * FROM documents")) == 1


def test_database_failure_after_object_write_schedules_orphan_cleanup(
    documents_api, doc_helpers, monkeypatch
):
    from app.repositories import documents as documents_repo
    from app.worker.main import Worker

    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    real_insert = documents_repo.insert_version
    calls = {"count": 0}

    def failing_insert(db, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("injected database commit failure with secret details")
        return real_insert(db, **kwargs)

    monkeypatch.setattr(documents_repo, "insert_version", failing_insert)
    response = doc_helpers.upload(owner, course_id, [_md(name="orphan.md")])
    assert response.status_code == 503
    assert response.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "injected" not in response.text and "secret" not in response.text
    assert doc_helpers.rows(owner, "SELECT * FROM documents") == []
    assert doc_helpers.rows(owner, "SELECT * FROM document_versions") == []
    assert _staging_files(owner) == []

    tasks = doc_helpers.rows(owner, "SELECT * FROM job_tasks")
    assert len(tasks) == 1
    task = tasks[0]
    assert task["task_type"] == "cleanup_document"
    assert task["aggregate_type"] == "document_version"
    assert task["status"] == "PENDING"
    payload = task["payload_json"]
    assert payload["reason"] == "orphan"
    object_key = payload["object_key"]
    owner_id = doc_helpers.owner_id(owner)
    assert object_key.startswith(
        f"users/{owner_id}/courses/{course_id}/documents/{payload['document_id']}/versions/{payload['version_id']}/source.md"
    )
    events = doc_helpers.rows(owner, "SELECT * FROM outbox_events")
    assert len(events) == 1
    assert events[0]["event_type"] == "DOCUMENT_CLEANUP_REQUESTED"
    assert events[0]["job_task_id"] == task["id"]
    assert doc_helpers.list_object_keys(owner) == [object_key]

    worker = Worker(
        owner.app.state.sessions,
        owner.app.state.settings,
        worker_id="orphan-cleanup-worker",
    )
    assert worker.run_once() is True
    assert worker.run_once() is False
    after = doc_helpers.rows(owner, "SELECT * FROM job_tasks")[0]
    assert after["status"] == "SUCCEEDED"
    assert after["attempts"] == 1
    assert doc_helpers.list_object_keys(owner) == []
    assert doc_helpers.rows(owner, "SELECT * FROM idempotency_records WHERE operation='DOCUMENT_MUTATION'") == []


def test_persist_rejection_with_cleanup_failure_schedules_orphan_cleanup(
    documents_api, document_builders, doc_helpers, monkeypatch
):
    from uuid import UUID

    from app.adapters.storage.objects import ObjectStorageError
    from app.worker.main import Worker

    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    first = doc_helpers.upload(owner, course_id, [_md(name="origin.md")])
    assert first.status_code == 202
    document_id = UUID(first.json()["items"][0]["document_id"])
    store = owner.app.state.documents.objects
    real_delete = store.delete

    def failing_delete(key):
        raise ObjectStorageError("simulated cleanup outage with secret detail")

    monkeypatch.setattr(store, "delete", failing_delete)
    with _document_logs() as log_records:
        rejected = doc_helpers.upload(
            owner,
            course_id,
            [("files", ("新版.pdf", document_builders.pdf(b"v2"), PDF_MIME))],
            replace_document_id=document_id,
            key="replace-reject-1",
        )
    assert rejected.status_code == 409
    assert rejected.json()["code"] == "VERSION_CONFLICT"
    cleanup_rows = doc_helpers.rows(
        owner, "SELECT * FROM job_tasks WHERE task_type='cleanup_document'"
    )
    assert len(cleanup_rows) == 1
    task = cleanup_rows[0]
    assert task["status"] == "PENDING"
    payload = task["payload_json"]
    assert payload["reason"] == "orphan"
    assert payload["document_id"] == str(document_id)
    assert payload["course_id"] == str(course_id)
    assert len(doc_helpers.list_object_keys(owner)) == 2
    assert (
        doc_helpers.rows(
            owner,
            "SELECT * FROM idempotency_records WHERE idempotency_key=:key",
            key="replace-reject-1",
        )
        == []
    )
    messages = [record.getMessage() for record in log_records]
    assert "artifact_cleanup_failed" in messages
    assert all("simulated" not in message and "secret" not in message for message in messages)

    monkeypatch.setattr(store, "delete", real_delete)
    worker = Worker(
        owner.app.state.sessions,
        owner.app.state.settings,
        worker_id="orphan-worker",
        rng=lambda low, high: 0.0,
    )
    while worker.run_once():
        pass
    cleaned = doc_helpers.rows(
        owner, "SELECT * FROM job_tasks WHERE task_type='cleanup_document'"
    )[0]
    assert cleaned["status"] == "SUCCEEDED"
    assert len(doc_helpers.list_object_keys(owner)) == 1


def test_object_write_failure_with_cleanup_failure_schedules_orphan_cleanup(
    documents_api, doc_helpers, monkeypatch
):
    from app.adapters.storage.objects import ObjectStorageError
    from app.worker.main import Worker

    owner = documents_api("owner@example.org")
    course_id = doc_helpers.course(owner)
    store = owner.app.state.documents.objects
    real_put = store.put_file
    real_delete = store.delete
    puts = {"count": 0}

    def flaky_put(key, path, **kwargs):
        puts["count"] += 1
        if puts["count"] == 2:
            raise ObjectStorageError("simulated write outage with secret detail")
        return real_put(key, path, **kwargs)

    def failing_delete(key):
        raise ObjectStorageError("simulated delete outage with secret detail")

    monkeypatch.setattr(store, "put_file", flaky_put)
    monkeypatch.setattr(store, "delete", failing_delete)
    with _document_logs() as log_records:
        response = doc_helpers.upload(
            owner,
            course_id,
            [
                _md(name="a.md", content="# a\n\nfirst\n"),
                _md(name="b.md", content="# b\n\nsecond\n"),
            ],
            key="put-fail-batch",
        )
    assert response.status_code == 503
    assert response.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "simulated" not in response.text and "secret" not in response.text
    assert doc_helpers.rows(owner, "SELECT * FROM documents") == []
    assert doc_helpers.rows(owner, "SELECT * FROM document_versions") == []
    assert doc_helpers.rows(owner, "SELECT * FROM idempotency_records WHERE operation='DOCUMENT_MUTATION'") == []
    cleanup_rows = doc_helpers.rows(
        owner, "SELECT * FROM job_tasks WHERE task_type='cleanup_document' ORDER BY id"
    )
    assert len(cleanup_rows) == 2
    assert all(row["status"] == "PENDING" for row in cleanup_rows)
    assert all(row["payload_json"]["reason"] == "orphan" for row in cleanup_rows)
    assert len(doc_helpers.list_object_keys(owner)) == 1
    messages = [record.getMessage() for record in log_records]
    assert messages.count("artifact_cleanup_failed") == 2
    assert all("simulated" not in message and "secret" not in message for message in messages)

    monkeypatch.setattr(store, "put_file", real_put)
    monkeypatch.setattr(store, "delete", real_delete)
    worker = Worker(
        owner.app.state.sessions,
        owner.app.state.settings,
        worker_id="orphan-batch-worker",
        rng=lambda low, high: 0.0,
    )
    while worker.run_once():
        pass
    cleanup_rows = doc_helpers.rows(
        owner, "SELECT * FROM job_tasks WHERE task_type='cleanup_document' ORDER BY id"
    )
    assert all(row["status"] == "SUCCEEDED" for row in cleanup_rows)
    assert doc_helpers.list_object_keys(owner) == []
    assert _staging_files(owner) == []


def test_upload_requires_origin_csrf_and_unarchived_course(documents_api, doc_helpers):
    owner = documents_api("owner@example.org")
    other = documents_api("other@example.org")
    course_id = doc_helpers.course(owner)

    owner.headers["Origin"] = "https://invalid.example"
    bad_origin = doc_helpers.upload(owner, course_id, [_md()])
    assert bad_origin.status_code == 403
    owner.headers["Origin"] = "https://testserver"
    owner.headers["X-CSRF-Token"] = other.headers["X-CSRF-Token"]
    bad_csrf = doc_helpers.upload(owner, course_id, [_md()])
    assert bad_csrf.status_code == 403
    assert bad_csrf.json()["code"] == "CSRF_INVALID"
    owner.headers["X-CSRF-Token"] = owner.cookies.get("zhiyi_csrf")
    assert doc_helpers.rows(owner, "SELECT * FROM documents") == []

    assert doc_helpers.upload(other, course_id, [_md(name="other.md")]).status_code == 404
    archived = owner.delete(
        f"/api/v1/courses/{course_id}",
        params={"confirm": "true"},
        headers={"If-Match": '"1"'},
    )
    assert archived.status_code == 204
    archived_upload = doc_helpers.upload(owner, course_id, [_md(name="late.md")])
    assert archived_upload.status_code == 404
    assert owner.get(f"/api/v1/courses/{course_id}/documents").status_code == 404
    assert doc_helpers.rows(owner, "SELECT * FROM documents") == []
    assert doc_helpers.list_object_keys(owner) == []
