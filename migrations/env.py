import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import inspect

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import Settings  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.session import create_engine  # noqa: E402

config = context.config
if config.config_file_name is not None:
    # Keep application loggers alive when migrations run in-process (tests/tooling).
    fileConfig(config.config_file_name, disable_existing_loggers=False)
target_metadata = Base.metadata


def get_url() -> str:
    configured = config.get_main_option("sqlalchemy.url")
    return configured or Settings().sync_database_url


def run_migrations_offline() -> None:
    context.configure(
        url=get_url(), target_metadata=target_metadata, literal_binds=True,
        dialect_opts={"paramstyle": "named"}, compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # Tests and operational tooling may inject an existing connection/engine.
    # Otherwise use the command's URL, never silently load a different environment.
    connection = config.attributes.get("connection")
    if connection is not None:
        execute_migrations(connection)
        return
    engine = config.attributes.get("engine")
    if engine is None:
        from sqlalchemy import create_engine as make_engine

        engine = make_engine(get_url(), pool_pre_ping=True, connect_args={"connect_timeout": 2})
    with engine.connect() as connection:
        execute_migrations(connection)


def execute_migrations(connection) -> None:
    # Inspection implicitly starts a SQLAlchemy transaction. Commit it before
    # Alembic so the migration owns and commits its own transactional DDL.
    tables = set(inspect(connection).get_table_names())
    if tables and "alembic_version" not in tables:
        connection.rollback()
        raise RuntimeError("Refusing to migrate a nonempty database without Alembic history.")
    connection.commit()
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
