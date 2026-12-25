import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

ROOT = Path(__file__).parents[3]


def migration_config(database_url: str) -> Config:
    config = Config(str(ROOT / "migrations" / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", database_url)
    config.attributes["engine"] = create_engine(database_url, pool_pre_ping=True)
    return config


def test_empty_database_upgrade_constraints_repeat_and_downgrade(
    migration_settings,
) -> None:
    from app.db.session import create_engine

    url = migration_settings.sync_database_url
    config = migration_config(url)
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    engine = create_engine(migration_settings)
    with engine.connect() as connection:
        tables = set(inspect(connection).get_table_names())
        assert {"users", "auth_sessions", "courses", "alembic_version"} <= tables
        assert {"job_tasks", "outbox_events"} <= tables
        foreign_keys = inspect(connection).get_foreign_keys("courses")
        assert any(key["referred_table"] == "users" for key in foreign_keys)
        job_constraints = {
            constraint["name"]
            for constraint in inspect(connection).get_unique_constraints("job_tasks")
        }
        assert "uq_job_tasks_scope" in job_constraints
        assert any(
            key["referred_table"] == "job_tasks"
            for key in inspect(connection).get_foreign_keys("outbox_events")
        )
        owner_id = uuid4()
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        connection.execute(
            text("INSERT INTO users (id, email, password_hash) VALUES (:id, :email, :hash)"),
            {"id": owner_id, "email": "test@example.test", "hash": "not-a-real-hash"},
        )
        with pytest.raises(Exception):
            connection.execute(
                text("INSERT INTO courses (id, owner_id, title, active_index_alias, embedding_profile, answer_mode) VALUES (:id, :owner, 'x', 'x', 'x', 'FREE_FORM')"),
                {"id": uuid4(), "owner": owner_id},
            )
        connection.rollback()
    command.downgrade(config, "base")
    with engine.connect() as connection:
        assert "users" not in inspect(connection).get_table_names()
    engine.dispose()


def test_nonempty_database_is_not_silently_stamped(migration_settings) -> None:
    from app.db.session import create_engine

    engine = create_engine(migration_settings)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE pre_existing_data (id INTEGER PRIMARY KEY)"))
    with pytest.raises(Exception):
        command.upgrade(migration_config(migration_settings.sync_database_url), "head")
    engine.dispose()
