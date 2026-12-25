from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

ROOT = Path(__file__).parents[3]


def _config(url: str) -> Config:
    config = Config(str(ROOT / "migrations" / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    config.attributes["engine"] = create_engine(url, pool_pre_ping=True)
    return config


def test_job_migration_downgrades_to_previous_revision_and_reapplies(
    migration_settings,
) -> None:
    url = migration_settings.sync_database_url
    config = _config(url)
    command.upgrade(config, "head")
    engine = create_engine(url)
    with engine.connect() as connection:
        assert {"job_tasks", "outbox_events"} <= set(inspect(connection).get_table_names())
    command.downgrade(config, "0002_idempotency_records")
    with engine.connect() as connection:
        tables = set(inspect(connection).get_table_names())
        assert {"users", "auth_sessions", "courses", "idempotency_records"} <= tables
        assert "job_tasks" not in tables and "outbox_events" not in tables
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert {"job_tasks", "outbox_events"} <= set(inspect(connection).get_table_names())
    engine.dispose()
