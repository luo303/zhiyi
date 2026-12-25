import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.routing import APIRoute

from app.api.v1.identity import ERRORS, Reader, Writer, conflict
from app.core.errors import ApiError
from app.schemas.api_models import ErrorResponse
from app.schemas.common import CursorPage
from app.schemas.documents import (
    DocumentContentLink,
    DocumentDeleteResult,
    DocumentRetryResult,
    DocumentUploadResult,
    DocumentVersionSummary,
    DocumentView,
)

UPLOAD_PATH = re.compile(r"^/api/v1/courses/[^/]+/documents$")


class DocumentRoute(APIRoute):
    """Reject non-multipart upload bodies before form parsing; keep other routes plain."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def guarded(request: Request):
            if request.method == "POST" and UPLOAD_PATH.fullmatch(request.url.path):
                content_type = request.headers.get("content-type")
                if content_type is not None and not content_type.lower().startswith(
                    "multipart/form-data"
                ):
                    raise ApiError(
                        "VALIDATION_ERROR", "请使用 multipart/form-data 上传文件。", 415
                    )
            return await handler(request)

        return guarded


router = APIRouter(
    route_class=DocumentRoute,
    tags=["documents"],
    responses={**ERRORS, 404: {"model": ErrorResponse}},
)
IDEMPOTENCY_KEY = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=128,
        pattern=r"^[!-~]+$",
    ),
]
IfMatch = Annotated[str, Header(alias="If-Match")]
VERSION_CONFLICT = conflict("RESOURCE_VERSION_CONFLICT", "文档状态已变化，请刷新。")
IDEMPOTENCY_CONFLICT = conflict(
    "IDEMPOTENCY_CONFLICT", "幂等键已用于其他请求或请求处理中。"
)


def _version(header: str) -> int:
    if not re.fullmatch(r'"[1-9][0-9]{0,9}"', header):
        raise ApiError("VALIDATION_ERROR", "If-Match 需要带引号的版本号。", 422)
    return int(header[1:-1])


@router.get("/api/v1/courses/{course_id}/documents")
def list_documents(
    request: Request,
    user: Reader,
    course_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=4096)] = None,
) -> CursorPage[DocumentView]:
    return request.app.state.documents.list_documents(
        user.user_id, course_id, limit, cursor
    )


@router.post(
    "/api/v1/courses/{course_id}/documents",
    status_code=202,
    responses={
        **IDEMPOTENCY_CONFLICT,
        **conflict("VERSION_CONFLICT", "该文档仍有待处理的版本。"),
    },
)
def upload_documents(
    request: Request,
    course_id: UUID,
    user: Writer,
    idempotency_key: IDEMPOTENCY_KEY,
    files: Annotated[list[UploadFile], File()],
    replace_document_id: Annotated[UUID | None, Form()] = None,
) -> DocumentUploadResult:
    return request.app.state.documents.upload(
        user, course_id, files, replace_document_id, idempotency_key
    )


@router.get("/api/v1/documents/{document_id}")
def get_document(
    request: Request, user: Reader, document_id: UUID
) -> DocumentView:
    return request.app.state.documents.get_document(user.user_id, document_id)


@router.get("/api/v1/documents/{document_id}/versions")
def list_versions(
    request: Request,
    user: Reader,
    document_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=4096)] = None,
) -> CursorPage[DocumentVersionSummary]:
    return request.app.state.documents.list_versions(
        user.user_id, document_id, limit, cursor
    )


@router.post(
    "/api/v1/documents/{document_id}/retry",
    status_code=202,
    responses={
        **IDEMPOTENCY_CONFLICT,
        **conflict("VERSION_CONFLICT", "只有失败的文档版本可以重试。"),
    },
)
def retry_document(
    request: Request,
    user: Writer,
    document_id: UUID,
    idempotency_key: IDEMPOTENCY_KEY,
) -> DocumentRetryResult:
    return request.app.state.documents.retry(
        user.user_id, document_id, idempotency_key
    )


@router.get("/api/v1/documents/{document_id}/content")
def document_content(
    request: Request,
    response: Response,
    user: Reader,
    document_id: UUID,
    version_id: Annotated[UUID | None, Query()] = None,
) -> DocumentContentLink:
    link = request.app.state.documents.content_link(
        user.user_id, document_id, version_id
    )
    response.headers["Cache-Control"] = "no-store"
    return link


@router.delete(
    "/api/v1/documents/{document_id}",
    status_code=202,
    responses=VERSION_CONFLICT,
)
def delete_document(
    request: Request,
    user: Writer,
    document_id: UUID,
    confirm: bool,
    if_match: IfMatch,
) -> DocumentDeleteResult:
    if not confirm:
        raise ApiError("VALIDATION_ERROR", "请确认删除文档。", 422)
    return request.app.state.documents.delete_document(
        user.user_id, document_id, _version(if_match)
    )
