import pytest

from app.domain.documents import (
    UNFINISHED_STATES,
    DocumentRuleError,
    DocumentVersionState,
    build_object_key,
    classify_upload,
    ensure_transition,
    object_key_matches,
    sanitize_filename,
    validate_file_count,
)


def test_valid_lifecycle_transitions_are_accepted() -> None:
    chain = [
        DocumentVersionState.UPLOADING,
        DocumentVersionState.QUEUED,
        DocumentVersionState.PARSING,
        DocumentVersionState.CHUNKING,
        DocumentVersionState.EMBEDDING,
        DocumentVersionState.INDEXING,
        DocumentVersionState.READY,
        DocumentVersionState.ACTIVE,
        DocumentVersionState.RETIRING,
        DocumentVersionState.ARCHIVED,
    ]
    for current, target in zip(chain, chain[1:]):
        assert ensure_transition(current, target) is target


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (DocumentVersionState.FAILED, DocumentVersionState.FAILED),
        (DocumentVersionState.ARCHIVED, DocumentVersionState.ARCHIVED),
    ],
)
@pytest.mark.parametrize(
    "current",
    [
        DocumentVersionState.UPLOADING,
        DocumentVersionState.QUEUED,
        DocumentVersionState.PARSING,
        DocumentVersionState.CHUNKING,
        DocumentVersionState.EMBEDDING,
        DocumentVersionState.INDEXING,
        DocumentVersionState.READY,
    ],
)
def test_processing_states_may_fail_or_be_archived(
    current: DocumentVersionState, target: DocumentVersionState, expected: DocumentVersionState
) -> None:
    assert ensure_transition(current, target) is expected


def test_retry_and_delete_transitions() -> None:
    assert ensure_transition(
        DocumentVersionState.FAILED, DocumentVersionState.QUEUED
    ) is DocumentVersionState.QUEUED
    assert ensure_transition(
        DocumentVersionState.FAILED, DocumentVersionState.ARCHIVED
    ) is DocumentVersionState.ARCHIVED
    assert ensure_transition(
        DocumentVersionState.ACTIVE, DocumentVersionState.ARCHIVED
    ) is DocumentVersionState.ARCHIVED
    assert ensure_transition(
        DocumentVersionState.READY, DocumentVersionState.FAILED
    ) is DocumentVersionState.FAILED


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (DocumentVersionState.QUEUED, DocumentVersionState.ACTIVE),
        (DocumentVersionState.FAILED, DocumentVersionState.ACTIVE),
        (DocumentVersionState.INDEXING, DocumentVersionState.ACTIVE),
        (DocumentVersionState.QUEUED, DocumentVersionState.READY),
        (DocumentVersionState.READY, DocumentVersionState.RETIRING),
        (DocumentVersionState.ACTIVE, DocumentVersionState.READY),
        (DocumentVersionState.ACTIVE, DocumentVersionState.QUEUED),
        (DocumentVersionState.ARCHIVED, DocumentVersionState.ACTIVE),
        (DocumentVersionState.ARCHIVED, DocumentVersionState.QUEUED),
        (DocumentVersionState.RETIRING, DocumentVersionState.ACTIVE),
        (DocumentVersionState.QUEUED, DocumentVersionState.QUEUED),
        (DocumentVersionState.UPLOADING, DocumentVersionState.ACTIVE),
        (DocumentVersionState.FAILED, DocumentVersionState.RETIRING),
    ],
)
def test_illegal_state_jumps_are_rejected(
    current: DocumentVersionState, target: DocumentVersionState
) -> None:
    with pytest.raises(DocumentRuleError) as error:
        ensure_transition(current, target)
    assert error.value.code == "INVALID_STATE_TRANSITION"
    assert str(error.value) == "INVALID_STATE_TRANSITION"


def test_unfinished_states_exclude_active_and_terminal_states() -> None:
    assert UNFINISHED_STATES == {
        DocumentVersionState.UPLOADING,
        DocumentVersionState.QUEUED,
        DocumentVersionState.PARSING,
        DocumentVersionState.CHUNKING,
        DocumentVersionState.EMBEDDING,
        DocumentVersionState.INDEXING,
        DocumentVersionState.READY,
    }


def test_file_count_limits() -> None:
    validate_file_count(1, 20)
    validate_file_count(20, 20)
    with pytest.raises(DocumentRuleError) as error:
        validate_file_count(21, 20)
    assert error.value.code == "TOO_MANY_FILES"
    for bad in (0, -1):
        with pytest.raises(DocumentRuleError) as error:
            validate_file_count(bad, 20)
        assert error.value.code == "VALIDATION_ERROR"


def test_sanitize_filename_strips_paths_controls_and_bounds_length() -> None:
    assert sanitize_filename("../../etc/passwd.pdf") == "passwd.pdf"
    assert sanitize_filename("C:\\Users\\student\\讲义.DOCX") == "讲义.DOCX"
    assert sanitize_filename("bad\x00na\x1fme\n.md") == "badname.md"
    assert sanitize_filename("   ") == "未命名资料"
    assert sanitize_filename(None) == "未命名资料"
    long_name = "a" * 300 + ".pdf"
    assert len(sanitize_filename(long_name)) == 255


def test_classify_upload_maps_four_supported_formats() -> None:
    assert classify_upload("讲义.pdf", "application/pdf") == (
        "讲义.pdf",
        "pdf",
        "application/pdf",
    )
    assert classify_upload(
        "guide.DOCX",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ) == (
        "guide.DOCX",
        "docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert classify_upload(
        "slides.PPTX",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation; charset=binary",
    ) == (
        "slides.PPTX",
        "pptx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )
    assert classify_upload("notes.md", "text/markdown") == ("notes.md", "md", "text/markdown")
    assert classify_upload("notes.markdown", "text/plain; charset=utf-8") == (
        "notes.markdown",
        "md",
        "text/markdown",
    )
    assert classify_upload("notes.md", "text/x-markdown")[1:] == ("md", "text/markdown")


@pytest.mark.parametrize(
    ("filename", "declared"),
    [
        ("virus.exe", "application/octet-stream"),
        ("notes.txt", "text/plain"),
        ("archive.zip", "application/zip"),
        ("no-extension", "text/plain"),
        ("empty.", "text/plain"),
        ("file.pdf", "text/plain"),
        ("file.pdf", "application/octet-stream"),
        ("file.pdf", ""),
        ("file.pdf", None),
        ("file.docx", "application/pdf"),
        ("file.pptx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("file.md", "application/pdf"),
    ],
)
def test_classify_upload_rejects_unsupported_or_mismatched_types(
    filename: str, declared: str | None
) -> None:
    with pytest.raises(DocumentRuleError) as error:
        classify_upload(filename, declared)
    assert error.value.code == "UNSUPPORTED_MEDIA_TYPE"


def test_object_key_is_server_generated_and_scope_validated() -> None:
    from uuid import uuid4

    owner, course, document, version = uuid4(), uuid4(), uuid4(), uuid4()
    key = build_object_key(owner, course, document, version, "pdf")
    assert key == (
        f"users/{owner}/courses/{course}/documents/{document}/versions/{version}/source.pdf"
    )
    assert object_key_matches(key, owner_id=owner, course_id=course, document_id=document, version_id=version)
    assert not object_key_matches(key, owner_id=uuid4(), course_id=course, document_id=document, version_id=version)
    assert not object_key_matches(key, owner_id=owner, course_id=course, document_id=document, version_id=uuid4())
    assert not object_key_matches(
        f"../{key}", owner_id=owner, course_id=course, document_id=document, version_id=version
    )
    assert not object_key_matches(
        key + "/extra", owner_id=owner, course_id=course, document_id=document, version_id=version
    )
    assert not object_key_matches(
        key.replace("source.pdf", "source.exe"),
        owner_id=owner,
        course_id=course,
        document_id=document,
        version_id=version,
    )
    with pytest.raises(DocumentRuleError):
        build_object_key(owner, course, document, version, "exe")
