from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

COURSES = "/api/v1/courses"
DOCUMENTS = "/api/v1/documents"
NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def _summary(document_id: UUID, version_id: UUID):
    from app.domain.documents import DocumentVersionState
    from app.schemas.documents import DocumentVersionSummary

    return DocumentVersionSummary(
        id=version_id,
        document_id=document_id,
        version_no=1,
        status=DocumentVersionState.QUEUED,
        original_filename="讲义.md",
        media_type="text/markdown",
        file_extension="md",
        size_bytes=12,
        sha256="a" * 64,
        embedding_profile="siliconflow:BAAI/bge-m3:1024",
        failure_code=None,
        created_at=NOW,
        activated_at=None,
        archived_at=None,
    )


def _view(document_id: UUID, version_id: UUID, course_id: UUID):
    from app.domain.documents import DocumentVersionState
    from app.schemas.documents import DocumentView

    return DocumentView(
        id=document_id,
        course_id=course_id,
        title="讲义.md",
        status=DocumentVersionState.QUEUED,
        current_version_id=None,
        version=1,
        latest_version=_summary(document_id, version_id),
        current_version=None,
        chunk_count=0,
        created_at=NOW,
        updated_at=NOW,
    )


class StubDocuments:
    def __init__(self):
        self.calls = []
        self.error = None

    def _maybe_raise(self):
        if self.error is not None:
            raise self.error

    def list_documents(self, owner_id, course_id, limit, cursor):
        from app.schemas.common import CursorPage
        from app.schemas.documents import DocumentView

        self._maybe_raise()
        self.calls.append(("list", owner_id, course_id, limit, cursor))
        doc, version = uuid4(), uuid4()
        return CursorPage[DocumentView](
            items=[_view(doc, version, course_id)], has_more=False, next_cursor=None
        )

    def upload(self, owner, course_id, uploads, replace_document_id, idempotency_key):
        from app.domain.documents import DocumentVersionState
        from app.schemas.documents import DocumentUploadEntry, DocumentUploadResult

        self._maybe_raise()
        self.calls.append(
            (
                "upload",
                owner.user_id,
                course_id,
                [(upload.filename, upload.content_type) for upload in uploads],
                replace_document_id,
                idempotency_key,
            )
        )
        document_id, version_id = uuid4(), uuid4()
        return DocumentUploadResult(
            items=[
                DocumentUploadEntry(
                    document_id=document_id,
                    version_id=version_id,
                    title="讲义.md",
                    original_filename="讲义.md",
                    status=DocumentVersionState.QUEUED,
                    version_no=1,
                    size_bytes=12,
                    sha256="a" * 64,
                    duplicate=False,
                )
            ]
        )

    def get_document(self, owner_id, document_id):
        self._maybe_raise()
        self.calls.append(("get", owner_id, document_id))
        version_id = uuid4()
        return _view(document_id, version_id, uuid4())

    def list_versions(self, owner_id, document_id, limit, cursor):
        from app.schemas.common import CursorPage
        from app.schemas.documents import DocumentVersionSummary

        self._maybe_raise()
        self.calls.append(("versions", owner_id, document_id, limit, cursor))
        return CursorPage[DocumentVersionSummary](
            items=[_summary(document_id, uuid4())], has_more=False, next_cursor=None
        )

    def retry(self, owner_id, document_id, idempotency_key):
        from app.domain.documents import DocumentVersionState
        from app.schemas.documents import DocumentRetryResult

        self._maybe_raise()
        self.calls.append(("retry", owner_id, document_id, idempotency_key))
        return DocumentRetryResult(
            document_id=document_id,
            version_id=uuid4(),
            status=DocumentVersionState.QUEUED,
            version_no=1,
        )

    def delete_document(self, owner_id, document_id, expected_version):
        from app.domain.documents import DocumentVersionState
        from app.schemas.documents import DocumentDeleteResult

        self._maybe_raise()
        self.calls.append(("delete", owner_id, document_id, expected_version))
        return DocumentDeleteResult(
            document_id=document_id,
            status=DocumentVersionState.ARCHIVED,
            deleted_at=NOW,
            cleanup="PENDING",
        )

    def content_link(self, owner_id, document_id, version_id):
        from app.schemas.documents import DocumentContentLink

        self._maybe_raise()
        self.calls.append(("content", owner_id, document_id, version_id))
        chosen = version_id or uuid4()
        return DocumentContentLink(
            version_id=chosen,
            url="http://127.0.0.1:19000/signed-url",
            expires_at=NOW,
            media_type="text/markdown",
            original_filename="讲义.md",
        )


def _upload_files():
    return [("files", ("讲义.md", "# 标题\n".encode(), "text/markdown"))]


def test_document_endpoints_require_session(client):
    course_id = uuid4()
    document_id = uuid4()
    assert client.get(f"{COURSES}/{course_id}/documents").status_code == 401
    assert (
        client.post(
            f"{COURSES}/{course_id}/documents",
            headers={"Idempotency-Key": "k"},
            files=_upload_files(),
        ).status_code
        == 401
    )
    assert client.get(f"{DOCUMENTS}/{document_id}").status_code == 401
    assert client.get(f"{DOCUMENTS}/{document_id}/versions").status_code == 401
    assert client.post(f"{DOCUMENTS}/{document_id}/retry", headers={"Idempotency-Key": "k"}).status_code == 401
    assert client.delete(f"{DOCUMENTS}/{document_id}", params={"confirm": "true"}).status_code == 401
    assert client.get(f"{DOCUMENTS}/{document_id}/content").status_code == 401


@pytest.fixture
def writer(client):
    from app.api.v1.identity import authenticated, verified
    from app.schemas.common import AuthenticatedUser

    user = AuthenticatedUser(user_id=uuid4(), session_id=uuid4(), csrf_verified=True)
    client.app.dependency_overrides[authenticated] = lambda: user
    client.app.dependency_overrides[verified] = lambda: user
    client.app.state.documents = StubDocuments()
    return client


def test_upload_accepts_multipart_batch_and_passes_arguments(writer):
    course_id = uuid4()
    replace_id = uuid4()
    files = [
        ("files", ("第一名.md", b"# one\n", "text/markdown")),
        ("files", ("second.md", b"# two\n", "text/markdown")),
    ]
    response = writer.post(
        f"{COURSES}/{course_id}/documents",
        headers={"Idempotency-Key": "upload-key-1"},
        files=files,
        data={"replace_document_id": str(replace_id)},
    )
    assert response.status_code == 202
    body = response.json()
    assert set(body) == {"items"}
    assert body["items"][0]["status"] == "QUEUED"
    assert "object_key" not in response.text
    assert "failure_detail" not in response.text
    call = writer.app.state.documents.calls[0]
    assert call[0] == "upload"
    assert UUID(str(call[1])) == writer.app.state.documents.calls[0][1]
    assert call[2] == course_id
    assert call[3] == [("第一名.md", "text/markdown"), ("second.md", "text/markdown")]
    assert call[4] == replace_id
    assert call[5] == "upload-key-1"


def test_read_retry_content_delete_routes_delegate_cleanly(writer):
    course_id, document_id = uuid4(), uuid4()
    listed = writer.get(f"{COURSES}/{course_id}/documents", params={"limit": 2})
    assert listed.status_code == 200
    assert listed.json()["items"][0]["latest_version"]["status"] == "QUEUED"
    assert writer.get(f"{DOCUMENTS}/{document_id}").status_code == 200
    versions = writer.get(f"{DOCUMENTS}/{document_id}/versions", params={"limit": 1})
    assert versions.status_code == 200
    assert versions.json()["items"][0]["version_no"] == 1
    retried = writer.post(
        f"{DOCUMENTS}/{document_id}/retry", headers={"Idempotency-Key": "retry-1"}
    )
    assert retried.status_code == 202
    assert retried.json()["status"] == "QUEUED"
    link = writer.get(f"{DOCUMENTS}/{document_id}/content")
    assert link.status_code == 200
    assert link.headers["cache-control"] == "no-store"
    assert set(link.json()) == {
        "version_id",
        "url",
        "expires_at",
        "media_type",
        "original_filename",
    }
    deleted = writer.delete(
        f"{DOCUMENTS}/{document_id}",
        params={"confirm": "true"},
        headers={"If-Match": '"3"'},
    )
    assert deleted.status_code == 202
    assert deleted.json()["status"] == "ARCHIVED"
    assert deleted.json()["cleanup"] == "PENDING"
    assert ("delete", writer.app.state.documents.calls[-1][1], document_id, 3) == (
        writer.app.state.documents.calls[-1]
    )


def test_upload_request_validation(writer):
    url = f"{COURSES}/{uuid4()}/documents"
    assert writer.post(url, files=_upload_files()).status_code == 422
    for headers in [
        {"Idempotency-Key": "k" * 129},
        {"Idempotency-Key": "bad key"},
    ]:
        response = writer.post(url, headers=headers, files=_upload_files())
        assert response.status_code == 422, headers
        assert response.json()["code"] == "VALIDATION_ERROR"
    missing_files = writer.post(url, headers={"Idempotency-Key": "k"})
    assert missing_files.status_code == 422
    assert missing_files.json()["code"] == "VALIDATION_ERROR"
    bad_replace = writer.post(
        url,
        headers={"Idempotency-Key": "k"},
        files=_upload_files(),
        data={"replace_document_id": "not-a-uuid"},
    )
    assert bad_replace.status_code == 422
    assert bad_replace.json()["code"] == "VALIDATION_ERROR"
    wrong_type = writer.post(
        url,
        headers={"Idempotency-Key": "k", "Content-Type": "application/json"},
        content=b"{}",
    )
    assert wrong_type.status_code in {415, 422}
    assert wrong_type.json()["code"] == "VALIDATION_ERROR"


def test_retry_delete_and_content_parameter_validation(writer):
    document_id = uuid4()
    assert writer.post(f"{DOCUMENTS}/{document_id}/retry").status_code == 422
    delete_url = f"{DOCUMENTS}/{document_id}"
    assert writer.delete(delete_url, headers={"If-Match": '"1"'}).status_code == 422
    assert writer.delete(delete_url, params={"confirm": "true"}).status_code == 422
    assert (
        writer.delete(delete_url, params={"confirm": "false"}, headers={"If-Match": '"1"'}).status_code
        == 422
    )
    for bad in ['"0"', '"abc"', "1", '"1"x']:
        response = writer.delete(delete_url, params={"confirm": "true"}, headers={"If-Match": bad})
        assert response.status_code == 422, bad
    assert writer.get(f"{DOCUMENTS}/{document_id}/content", params={"version_id": "bad"}).status_code == 422


def test_error_responses_keep_stable_codes_and_do_not_leak(writer):
    from app.core.errors import ApiError

    writer.app.state.documents.error = ApiError("FILE_TOO_LARGE", "文件超过大小限制。", 413)
    response = writer.post(
        f"{COURSES}/{uuid4()}/documents",
        headers={"Idempotency-Key": "k"},
        files=_upload_files(),
    )
    assert response.status_code == 413
    assert response.json()["code"] == "FILE_TOO_LARGE"
    assert set(response.json()) == {"code", "message", "details", "request_id"}


def test_openapi_document_contract_never_exposes_internal_storage_fields(settings_env):
    from app.main import create_app

    schema = create_app().openapi()
    list_path = f"{COURSES}/{{course_id}}/documents"
    assert list_path in schema["paths"]
    assert f"{DOCUMENTS}/{{document_id}}" in schema["paths"]
    assert f"{DOCUMENTS}/{{document_id}}/versions" in schema["paths"]
    assert f"{DOCUMENTS}/{{document_id}}/retry" in schema["paths"]
    assert f"{DOCUMENTS}/{{document_id}}/content" in schema["paths"]

    upload = schema["paths"][list_path]["post"]
    content = upload["requestBody"]["content"]
    assert "multipart/form-data" in content
    form_schema = content["multipart/form-data"]["schema"]
    properties = form_schema.get("properties") or {}
    if "$ref" in form_schema:
        component = schema["components"]["schemas"][form_schema["$ref"].rsplit("/", 1)[-1]]
        properties = component.get("properties") or {}
    assert "files" in properties
    files_schema = properties["files"]
    assert files_schema["type"] == "array"
    assert files_schema["items"].get("format") == "binary"
    assert "replace_document_id" in properties
    header_parameters = {
        parameter["name"]: parameter for parameter in upload.get("parameters", [])
    }
    assert "idempotency-key" in {name.lower() for name in header_parameters}
    assert any(not parameter.get("required") is False for parameter in header_parameters.values())

    response_refs = []
    for path, operations in schema["paths"].items():
        if not path.startswith("/api/v1/courses") and not path.startswith("/api/v1/documents"):
            continue
        for operation in operations.values():
            if not isinstance(operation, dict):
                continue
            for response in operation.get("responses", {}).values():
                ref_schema = response.get("content", {}).get("application/json", {}).get("schema")
                if ref_schema:
                    response_refs.append(ref_schema)
    seen: set[str] = set()
    forbidden = {
        "object_key",
        "failure_detail",
        "lease_token",
        "lease_owner",
        "hostname",
        "wrapped_dek",
        "encrypted_secret",
        "result_ref",
    }

    def walk(node):
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
                name = ref.rsplit("/", 1)[-1]
                if name not in seen:
                    seen.add(name)
                    walk(schema["components"]["schemas"][name])
            for key, value in node.items():
                if key == "properties" and isinstance(value, dict):
                    assert not (set(value) & forbidden), set(value) & forbidden
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for ref in response_refs:
        walk(ref)
    assert {"DocumentView", "DocumentVersionSummary", "DocumentUploadResult"} <= seen
    assert "DocumentUploadEntry" in seen
    result_schema = schema["components"]["schemas"]["DocumentUploadResult"]
    items_schema = result_schema["properties"]["items"]
    assert items_schema.get("minItems") == 1
    assert items_schema.get("maxItems") == 20
    assert "object_key" not in schema["components"]["schemas"]["DocumentVersionSummary"]["properties"]
