import os
import re
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from app.core.config import Settings


@pytest.fixture
def infrastructure_settings() -> Settings:
    if os.getenv("ZHIYI_INTEGRATION") != "1":
        pytest.skip("Real infrastructure is NOT_RUN; set ZHIYI_INTEGRATION=1 after starting zhiyi-dev.")
    return Settings()


@pytest.fixture
def migration_settings(infrastructure_settings: Settings):
    database = f"zhiyi_test_{uuid4().hex}"
    admin_engine = create_engine(
        infrastructure_settings.admin_database_url, isolation_level="AUTOCOMMIT"
    )
    with admin_engine.connect() as connection:
        role = admin_engine.dialect.identifier_preparer.quote_identifier(
            infrastructure_settings.postgres_admin_user
        )
        connection.exec_driver_sql(f'CREATE DATABASE "{database}" OWNER {role}')
    admin_engine.dispose()
    settings = infrastructure_settings.model_copy(
        update={"postgres_db": database}
    )
    yield settings
    assert re.fullmatch(r"zhiyi_test_[0-9a-f]{32}", database)
    admin_engine = create_engine(
        infrastructure_settings.admin_database_url, isolation_level="AUTOCOMMIT"
    )
    with admin_engine.connect() as connection:
        connection.execute(text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :database"), {"database": database})
        connection.execute(text(f'DROP DATABASE IF EXISTS "{database}"'))
    admin_engine.dispose()


@pytest.fixture
def api(migration_settings):
    from contextlib import ExitStack
    from alembic import command
    from alembic.config import Config
    from fastapi.testclient import TestClient
    from app.main import create_app

    assert re.fullmatch(r"zhiyi_test_[0-9a-f]{32}", migration_settings.postgres_db)
    origin = "https://testserver"
    app = create_app(migration_settings.model_copy(update={"auth_origins": (origin,)}))
    engine = app.state.sessions.kw["bind"]
    config = Config("migrations/alembic.ini")
    config.attributes["engine"] = engine
    with ExitStack() as stack:
        stack.callback(engine.dispose)
        command.upgrade(config, "head")

        def make(email=None):
            client = stack.enter_context(TestClient(app, base_url=origin, headers={"Origin": origin}))
            if email:
                body = {"email": email, "password": "test-only-sample"}
                assert client.post("/api/v1/auth/register", json=body).status_code == 201
                csrf = client.get("/api/v1/auth/session").json()["csrf_token"]
                client.headers["X-CSRF-Token"] = csrf
            return client

        yield make
