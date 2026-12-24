from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import redact
from app.core.time import new_request_id


class ApiError(Exception):
    def __init__(
        self, code: str, message: str, status: int, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details


def error_response(
    request: Request, status: int, code: str, message: str, details: Any = None
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", new_request_id())
    return JSONResponse(
        status_code=status,
        content={
            "code": code,
            "message": message,
            "details": redact(details) if details is not None else None,
            "request_id": str(request_id),
        },
    )


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error(request: Request, error: ApiError) -> JSONResponse:
        return error_response(request, error.status, error.code, error.message, error.details)

    @app.exception_handler(RequestValidationError)
    async def validation_error(
        request: Request, error: RequestValidationError
    ) -> JSONResponse:
        error_types = {item.get("type") for item in error.errors()}
        if "json_invalid" in error_types:
            return error_response(request, 400, "VALIDATION_ERROR", "请求不是有效的 JSON。")
        status = 415 if "model_attributes_type" in error_types else 422
        return error_response(request, status, "VALIDATION_ERROR", "请求格式或字段不符合要求。")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        mapping = {
            400: ("VALIDATION_ERROR", "请求不是有效的 JSON。"),
            401: ("UNAUTHENTICATED", "请先登录。"),
            403: ("FORBIDDEN", "没有执行此操作的权限。"),
            404: ("RESOURCE_NOT_FOUND", "请求的资源不存在。"),
            405: ("VALIDATION_ERROR", "请求方法不受支持。"),
            409: ("IDEMPOTENCY_CONFLICT", "请求与已有操作冲突。"),
            413: ("PAYLOAD_TOO_LARGE", "请求内容超过大小限制。"),
            415: ("VALIDATION_ERROR", "请求 Content-Type 不受支持。"),
            422: ("VALIDATION_ERROR", "请求格式或字段不符合要求。"),
            429: ("RATE_LIMITED", "请求过于频繁，请稍后重试。"),
            503: ("DEPENDENCY_UNAVAILABLE", "依赖服务暂不可用，请稍后重试。"),
        }
        code, message = mapping.get(error.status_code, ("INTERNAL_ERROR", "服务暂时无法处理请求。"))
        return error_response(request, error.status_code, code, message)

    @app.exception_handler(Exception)
    async def internal_error(request: Request, error: Exception) -> JSONResponse:
        # Do not log exception args: upstream errors can contain credentials or course content.
        request_id = getattr(request.state, "request_id", None)
        app.state.logger_safe_event("unhandled_exception", request_id=request_id)
        return error_response(request, 500, "INTERNAL_ERROR", "服务暂时无法处理请求。")
