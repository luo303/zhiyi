import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import JSONResponse

from app.api import auth, chat, courses, documents, memory, model_settings
from app.api.health import router as health_router
from app.core.config import get_settings
from app.memory.service import MemoryConflict, MemoryInvalid, MemoryNotFound


def create_app() -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    app = FastAPI(title=settings.app_name, version="0.1.0")
    app.include_router(health_router)
    app.include_router(auth.router)
    app.include_router(courses.router)
    app.include_router(chat.router)
    app.include_router(documents.router)
    app.include_router(memory.router)
    app.include_router(model_settings.router)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        if request.url.path.startswith("/api/v1/model-settings"):
            return JSONResponse(status_code=422, content={"detail": "模型配置格式或长度不正确"})
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(MemoryInvalid)
    async def memory_invalid_handler(request: Request, exc: MemoryInvalid):
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(MemoryNotFound)
    async def memory_not_found_handler(request: Request, exc: MemoryNotFound):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(MemoryConflict)
    async def memory_conflict_handler(request: Request, exc: MemoryConflict):
        return JSONResponse(status_code=409, content={"detail": str(exc)})
    return app


app = create_app()
