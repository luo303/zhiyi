import logging

from fastapi import FastAPI

from app.api import auth, chat, courses, documents, model_settings
from app.api.health import router as health_router
from app.core.config import get_settings


def create_app() -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    app = FastAPI(title=settings.app_name, version="0.1.0")
    app.include_router(health_router)
    app.include_router(auth.router)
    app.include_router(courses.router)
    app.include_router(chat.router)
    app.include_router(documents.router)
    app.include_router(model_settings.router)
    return app


app = create_app()
