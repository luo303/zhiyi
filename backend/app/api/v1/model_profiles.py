import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request

from app.api.v1.bounded import SmallJsonRoute
from app.api.v1.identity import ERRORS, Reader, Writer, conflict
from app.core.errors import ApiError
from app.schemas.api_models import ErrorResponse
from app.schemas.common import CursorPage
from app.schemas.models import (
    ModelProfileCreate,
    ModelProfileUpdate,
    ModelProfileView,
    ModelTestRequest,
    ModelTestResult,
)

router = APIRouter(
    route_class=SmallJsonRoute,
    prefix="/api/v1/model-profiles",
    tags=["model-profiles"],
    responses={**ERRORS, 404: {"model": ErrorResponse}},
)
Match = Annotated[str | None, Header(alias="If-Match")]
VERSION_CONFLICT = conflict("RESOURCE_VERSION_CONFLICT", "模型配置已变化，请刷新。")


def _version(header: str | None, body_version: int | None = None) -> int:
    if header is not None:
        if not re.fullmatch(r'"[1-9][0-9]{0,9}"', header):
            raise ApiError("VALIDATION_ERROR", "If-Match 需要带引号的版本号。", 422)
        value = int(header[1:-1])
        if body_version is not None and value != body_version:
            raise ApiError("RESOURCE_VERSION_CONFLICT", "提交的版本号不一致。", 409)
        return value
    if body_version is None:
        raise ApiError("VALIDATION_ERROR", "请提供模型配置版本号。", 422)
    return body_version


def _require_confirm(confirm: bool) -> None:
    if not confirm:
        raise ApiError("VALIDATION_ERROR", "请确认替换或删除模型配置。", 422)


@router.get("")
def list_profiles(
    request: Request,
    user: Reader,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=4096)] = None,
) -> CursorPage[ModelProfileView]:
    return request.app.state.model_profiles.list_profiles(user.user_id, limit, cursor)


@router.post("", status_code=201, responses=VERSION_CONFLICT)
def create_profile(
    request: Request, user: Writer, body: ModelProfileCreate
) -> ModelProfileView:
    return request.app.state.model_profiles.create(user.user_id, body)


@router.post("/test")
async def test_unsaved_profile(
    request: Request, user: Writer, body: ModelTestRequest
) -> ModelTestResult:
    return await request.app.state.model_profiles.test_unsaved(user.user_id, body)


@router.get("/{profile_id}")
def get_profile(request: Request, user: Reader, profile_id: UUID) -> ModelProfileView:
    return request.app.state.model_profiles.get_owned(user.user_id, profile_id)


@router.patch("/{profile_id}", responses=VERSION_CONFLICT)
def replace_profile(
    request: Request,
    user: Writer,
    profile_id: UUID,
    body: ModelProfileUpdate,
    confirm: bool = False,
    if_match: Match = None,
) -> ModelProfileView:
    _require_confirm(confirm)
    version = _version(if_match, body.version)
    if version != body.version:
        raise ApiError("RESOURCE_VERSION_CONFLICT", "提交的版本号不一致。", 409)
    return request.app.state.model_profiles.replace(user.user_id, profile_id, body)


@router.delete("/{profile_id}", status_code=204, responses=VERSION_CONFLICT)
def delete_profile(
    request: Request,
    user: Writer,
    profile_id: UUID,
    confirm: bool,
    if_match: Annotated[str, Header()],
) -> None:
    _require_confirm(confirm)
    version = _version(if_match)
    request.app.state.model_profiles.delete(user.user_id, profile_id, version)


@router.post("/{profile_id}/test")
async def test_saved_profile(
    request: Request, user: Writer, profile_id: UUID
) -> ModelTestResult:
    return await request.app.state.model_profiles.test_saved(user.user_id, profile_id)
