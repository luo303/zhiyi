from typing import Literal

from pydantic import Field

from app.schemas.common import CamelModel


class ErrorDetails(CamelModel):
    field: str | None = None
    retry_after_seconds: int | None = Field(default=None, ge=0)


class ErrorResponse(CamelModel):
    code: str
    message: str
    details: ErrorDetails | None = None
    request_id: str


class LiveResponse(CamelModel):
    status: Literal["ok"]


class DependencyStatus(CamelModel):
    status: Literal["ok", "unavailable"]
    error_code: str | None = None


class ReadinessResponse(CamelModel):
    status: Literal["ready", "not_ready"]
    dependencies: dict[str, DependencyStatus]
