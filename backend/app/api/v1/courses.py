import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request

from app.api.v1.bounded import SmallJsonRoute
from app.api.v1.identity import ERRORS, Reader, Writer, conflict
from app.core.errors import ApiError
from app.schemas.api_models import ErrorResponse
from app.schemas.common import CursorPage
from app.schemas.courses import (
    CourseCreate,
    CourseUpdate,
    CourseView,
    MemoryUpdate,
    MemoryView,
)

router = APIRouter(
    route_class=SmallJsonRoute,
    prefix="/api/v1/courses",
    tags=["courses"],
    responses={**ERRORS, 404: {"model": ErrorResponse}},
)
Match = Annotated[str | None, Header(alias="If-Match")]
VERSION_CONFLICT = conflict("RESOURCE_VERSION_CONFLICT", "课程状态已变化，请刷新。")


def _version(header: str | None, body_version: int | None = None) -> int:
    if header is not None:
        if not re.fullmatch(r'"[1-9][0-9]{0,9}"', header):
            raise ApiError("VALIDATION_ERROR", "If-Match 需要带引号的版本号。", 422)
        value = int(header[1:-1])
        if body_version is not None and value != body_version:
            raise ApiError("RESOURCE_VERSION_CONFLICT", "提交的版本号不一致。", 409)
        return value
    if body_version is None:
        raise ApiError("VALIDATION_ERROR", "请提供课程版本号。", 422)
    return body_version


@router.get("")
def list_courses(
    request: Request,
    user: Reader,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=4096)] = None,
    include_archived: bool = False,
) -> CursorPage[CourseView]:
    return request.app.state.courses.list_courses(user.user_id, include_archived, limit, cursor)


@router.post(
    "",
    status_code=201,
    responses=conflict("IDEMPOTENCY_CONFLICT", "幂等键已用于其他请求或请求处理中。"),
)
def create_course(
    request: Request,
    user: Writer,
    body: CourseCreate,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=128, pattern=r"^[!-~]+$")],
) -> CourseView:
    return request.app.state.courses.create(user.user_id, body, idempotency_key)


@router.get("/{course_id}")
def get_course(request: Request, user: Reader, course_id: UUID) -> CourseView:
    return request.app.state.courses.read(user.user_id, course_id)


@router.patch("/{course_id}", responses=VERSION_CONFLICT)
def patch_course(
    request: Request, user: Writer, course_id: UUID, body: CourseUpdate, if_match: Match = None
) -> CourseView:
    return request.app.state.courses.update(
        user.user_id, course_id, _version(if_match, body.version), body
    )


@router.delete("/{course_id}", status_code=204, responses=VERSION_CONFLICT)
def archive_course(
    request: Request,
    user: Writer,
    course_id: UUID,
    confirm: bool,
    if_match: Annotated[str, Header()],
) -> None:
    if not confirm:
        raise ApiError("VALIDATION_ERROR", "请确认归档课程，原文将保留。", 422)
    request.app.state.courses.update(user.user_id, course_id, _version(if_match), None)


def _memory(course: CourseView) -> MemoryView:
    return MemoryView(**course.model_dump(include=set(MemoryView.model_fields)))


@router.get("/{course_id}/memory-settings")
def get_memory_settings(request: Request, user: Reader, course_id: UUID) -> MemoryView:
    return _memory(request.app.state.courses.read(user.user_id, course_id))


@router.patch("/{course_id}/memory-settings", responses=VERSION_CONFLICT)
def patch_memory_settings(
    request: Request, user: Writer, course_id: UUID, body: MemoryUpdate, if_match: Match = None
) -> MemoryView:
    version = _version(if_match, body.version)
    return _memory(request.app.state.courses.update(user.user_id, course_id, version, body))
