from fastapi import APIRouter, FastAPI, Request
from starlette.responses import Response

from app.core.errors import error_response
from app.core.health import DependencyProbe, unavailable_dependencies
from app.schemas.api_models import ErrorResponse, LiveResponse


ERROR_RESPONSES = {
    500: {"model": ErrorResponse},
    503: {"model": ErrorResponse},
}

router = APIRouter()


@router.get(
    "/health/live",
    response_model=LiveResponse,
    responses={500: {"model": ErrorResponse}},
    tags=["health"],
)
def live() -> LiveResponse:
    return LiveResponse(status="ok")


@router.get(
    "/health/ready",
    response_model=LiveResponse,
    responses=ERROR_RESPONSES,
    tags=["health"],
)
def ready(request: Request) -> Response:
    report = request.app.state.readiness_probe()
    if not report.ready:
        return error_response(
            request, 503, "DEPENDENCY_UNAVAILABLE", "依赖服务暂不可用，请稍后重试。"
        )
    return LiveResponse(status="ok")


def configure_health(
    app: FastAPI, readiness_probe: DependencyProbe = unavailable_dependencies
) -> None:
    app.state.readiness_probe = readiness_probe


__all__ = ["configure_health", "router"]
