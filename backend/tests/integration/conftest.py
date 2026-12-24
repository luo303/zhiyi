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
        role = infrastructure_settings.postgres_admin_user
        connection.execute(text(f'CREATE DATABASE "{database}" OWNER "{role}"'))
    admin_engine.dispose()
    settings = infrastructure_settings.model_copy(
        update={"postgres_db": database}
    )
    yield settings
    admin_engine = create_engine(
        infrastructure_settings.admin_database_url, isolation_level="AUTOCOMMIT"
    )
    with admin_engine.connect() as connection:
        connection.execute(text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :database"), {"database": database})
        connection.execute(text(f'DROP DATABASE IF EXISTS "{database}"'))
    admin_engine.dispose()
