from typing import Any

from sqlalchemy import create_engine, text

from app.core.config import Settings


def postgres_client(settings: Settings):
    return create_engine(
        settings.sync_database_url, pool_timeout=2, connect_args={"connect_timeout": 2}
    )


def probe_postgres(settings: Settings) -> None:
    engine = postgres_client(settings)
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1")).scalar_one()
    finally:
        engine.dispose()


def probe_postgres_capabilities(settings: Settings) -> dict[str, Any]:
    engine = postgres_client(settings)
    try:
        with engine.begin() as connection:
            version = connection.execute(text("SHOW server_version")).scalar_one()
            encoding = connection.execute(text("SHOW server_encoding")).scalar_one()
            timezone = connection.execute(text("SHOW TIME ZONE")).scalar_one()
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            dimensions = connection.execute(
                text("SELECT vector_dims('[1,0,0]'::vector)")
            ).scalar_one()
            connection.execute(text("CREATE TEMP TABLE zhiyi_probe_lock (id INT PRIMARY KEY) ON COMMIT DROP"))
            connection.execute(text("INSERT INTO zhiyi_probe_lock VALUES (1)"))
            locked = connection.execute(
                text("SELECT id FROM zhiyi_probe_lock FOR UPDATE SKIP LOCKED")
            ).scalar_one()
        with engine.begin() as connection:
            connection.execute(text("CREATE TEMP TABLE zhiyi_probe_tx (id INT) ON COMMIT PRESERVE ROWS"))
            connection.execute(text("SAVEPOINT zhiyi_probe"))
            connection.execute(text("INSERT INTO zhiyi_probe_tx VALUES (1)"))
            connection.execute(text("ROLLBACK TO SAVEPOINT zhiyi_probe"))
            rollback_observed = connection.execute(
                text("SELECT count(*) FROM zhiyi_probe_tx")
            ).scalar_one() == 0
            connection.execute(text("DROP TABLE zhiyi_probe_tx"))
        return {
            "server_version": version, "encoding": encoding, "timezone": timezone,
            "skip_locked": locked == 1, "vector_dimensions": dimensions,
            "transaction_rollback": True, "rollback_observed": rollback_observed,
        }
    finally:
        engine.dispose()
