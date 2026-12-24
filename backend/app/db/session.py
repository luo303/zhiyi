from sqlalchemy import Engine, create_engine as sqlalchemy_create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings


def create_engine(settings: Settings) -> Engine:
    """Synchronous engine; each Session is bounded to one thread and unit of work."""
    return sqlalchemy_create_engine(
        settings.sync_database_url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        pool_timeout=2,
        connect_args={"connect_timeout": 2},
    )


def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, class_=Session)
