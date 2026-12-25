import logging
from contextlib import asynccontextmanager
from functools import partial

from fastapi import FastAPI, Request
from pydantic import Field
from sqlalchemy.exc import OperationalError, TimeoutError as PoolTimeout

from app.api.v1.router import configure_health, router
from app.core.config import Settings, get_settings
from app.core.errors import ApiError, error_response, register_error_handlers
from app.db.session import create_engine, session_factory
from app.services.identity import IdentityService, LoginLimits
from app.services.courses import CourseService
from app.services.documents import DocumentService
from app.services.models import ModelProfileService
from app.adapters.models.openai import OpenAICompatibleProbe
from app.core.health import probe_dependencies
from app.core.logging import SecretRedactionFilter, configure_logging
from app.core.time import new_request_id
from app.schemas.api_models import ErrorResponse
from app.schemas.common import EmptyRequest

logger = logging.getLogger("zhiyi")
logger.addFilter(SecretRedactionFilter())


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    engine = create_engine(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(
        lifespan=lifespan,
        title="知忆 API",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        responses={500: {"model": ErrorResponse}},
    )
    app.state.settings = settings
    app.state.sessions = session_factory(engine)
    app.state.identity = IdentityService(app.state.sessions, settings.session_days)
    app.state.courses = CourseService(app.state.sessions, settings)
    app.state.model_profiles = ModelProfileService(app.state.sessions, settings)
    if settings.app_env != "test":
        app.state.model_profiles.probe = OpenAICompatibleProbe(settings)
    app.state.documents = DocumentService(app.state.sessions, settings)
    app.state.login_limits = LoginLimits()

    @app.exception_handler(OperationalError)
    @app.exception_handler(PoolTimeout)
    async def database_unavailable(request: Request, error: Exception):
        return error_response(request, 503, "DEPENDENCY_UNAVAILABLE", "数据库暂不可用。")

    app.state.logger_safe_event = lambda event, **fields: logger.info(
        "%s", event, extra={"context": fields}
    )
    configure_health(app, partial(probe_dependencies, settings))

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request.state.request_id = new_request_id()
        response = await call_next(request)
        response.headers["X-Request-ID"] = str(request.state.request_id)
        return response

    register_error_handlers(app)
    app.include_router(router)
    if settings.app_env == "test":
        _register_contract_test_routes(app)
    return app


def _register_contract_test_routes(app: FastAPI) -> None:
    """Exercise public exception mapping without shipping test routes in production."""

    class ContractValidationRequest(EmptyRequest):
        required_field: str = Field(min_length=1)

    @app.post("/_test/validation", include_in_schema=False)
    def validation(body: ContractValidationRequest) -> None:
        return None

    mappings = {
        "unauthenticated": (401, "UNAUTHENTICATED", "请先登录。"),
        "forbidden": (403, "FORBIDDEN", "没有执行此操作的权限。"),
        "not-found": (404, "RESOURCE_NOT_FOUND", "请求的资源不存在。"),
        "conflict": (409, "IDEMPOTENCY_CONFLICT", "请求与已有操作冲突。"),
        "rate-limit": (429, "RATE_LIMITED", "请求过于频繁，请稍后重试。"),
        "unavailable": (503, "DEPENDENCY_UNAVAILABLE", "依赖服务暂不可用，请稍后重试。"),
    }
    for name, (status, code, message) in mappings.items():

        def contract_error(error_status=status, error_code=code, error_message=message):
            raise ApiError(error_code, error_message, error_status)

        app.post(f"/_test/{name}", include_in_schema=False)(contract_error)

    @app.post("/_test/internal-error", include_in_schema=False)
    def internal_error() -> None:
        raise RuntimeError("sensitive upstream response")


app = create_app()
