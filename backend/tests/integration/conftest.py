import os
import re
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from app.core.config import Settings


@pytest.fixture
def migrated_engine(migration_settings: Settings):
    from alembic import command
    from alembic.config import Config

    from app.db.session import create_engine as create_app_engine

    engine = create_app_engine(migration_settings)
    config = Config("migrations/alembic.ini")
    config.attributes["engine"] = engine
    command.upgrade(config, "head")
    yield engine
    engine.dispose()


@pytest.fixture
def job_sessions(migrated_engine):
    from app.db.session import session_factory

    return session_factory(migrated_engine)


@pytest.fixture
def job_owner_id(migrated_engine):
    user_id = uuid4()
    with migrated_engine.begin() as connection:
        connection.execute(
            text("INSERT INTO users (id, email, password_hash) VALUES (:id, :email, :hash)"),
            {"id": user_id, "email": f"{user_id.hex}@example.test", "hash": "not-a-real-hash"},
        )
    return user_id


@pytest.fixture
def job_course_id(migrated_engine, job_owner_id):
    course_id = uuid4()
    with migrated_engine.begin() as connection:
        connection.execute(
            text("""
                INSERT INTO courses
                    (id, owner_id, title, active_index_alias, embedding_profile)
                VALUES (:id, :owner, 'Worker test course', :alias, 'siliconflow:BAAI/bge-m3:1024')
            """),
            {"id": course_id, "owner": job_owner_id, "alias": f"zhiyi-course-{course_id.hex}"},
        )
    return course_id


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


@pytest.fixture
def document_bucket(migration_settings):
    from minio.error import S3Error
    from app.adapters.minio import minio_client

    bucket = f"zhiyi-docs-test-{uuid4().hex[:16]}"
    client = minio_client(migration_settings)
    client.make_bucket(bucket)
    try:
        yield migration_settings.model_copy(update={"minio_bucket": bucket})
    finally:
        try:
            for item in client.list_objects(bucket, recursive=True):
                client.remove_object(bucket, item.object_name)
        except S3Error:
            pass
        try:
            client.remove_bucket(bucket)
        except S3Error:
            pass


class DocumentTestHelpers:
    @staticmethod
    def course(client, title: str = "测试课程"):
        from uuid import UUID

        response = client.post(
            "/api/v1/courses",
            headers={"Idempotency-Key": str(uuid4())},
            json={"title": title},
        )
        assert response.status_code == 201, response.text
        return UUID(response.json()["id"])

    @staticmethod
    def upload(client, course_id, files, *, key=None, replace_document_id=None, headers=None):
        request_headers = {"Idempotency-Key": key or str(uuid4())}
        if headers:
            request_headers.update(headers)
        data = {}
        if replace_document_id is not None:
            data["replace_document_id"] = str(replace_document_id)
        return client.post(
            f"/api/v1/courses/{course_id}/documents",
            headers=request_headers,
            files=files,
            data=data,
        )

    @staticmethod
    def owner_id(client):
        from uuid import UUID

        return UUID(client.get("/api/v1/auth/session").json()["user_id"])

    @staticmethod
    def rows(client, sql: str, **params):
        from sqlalchemy import text

        with client.app.state.sessions() as db:
            return db.execute(text(sql), params).mappings().all()

    @staticmethod
    def execute(client, sql: str, **params):
        from sqlalchemy import text

        with client.app.state.sessions.begin() as db:
            result = db.execute(text(sql), params)
            return result.mappings().all() if result.returns_rows else None

    @staticmethod
    def list_object_keys(client):
        from app.adapters.minio import minio_client

        settings = client.app.state.settings
        return sorted(
            item.object_name
            for item in minio_client(settings).list_objects(settings.minio_bucket, recursive=True)
        )

    @staticmethod
    def object_bytes(client, key: str) -> bytes:
        from app.adapters.minio import minio_client

        settings = client.app.state.settings
        response = minio_client(settings).get_object(settings.minio_bucket, key)
        try:
            return response.read()
        finally:
            response.close()
            response.release_conn()


@pytest.fixture
def doc_helpers() -> DocumentTestHelpers:
    return DocumentTestHelpers()


@pytest.fixture
def documents_api(document_bucket, tmp_path):
    from contextlib import ExitStack
    from alembic import command
    from alembic.config import Config
    from fastapi.testclient import TestClient
    from app.db.session import create_engine as create_app_engine
    from app.main import create_app

    base = document_bucket.model_copy(
        update={
            "document_temp_dir": str(tmp_path / "staging"),
            "auth_origins": ("https://testserver",),
        }
    )
    migration_engine = create_app_engine(base)
    config = Config("migrations/alembic.ini")
    config.attributes["engine"] = migration_engine
    command.upgrade(config, "head")
    migration_engine.dispose()

    origin = "https://testserver"
    with ExitStack() as stack:
        apps: dict[tuple, object] = {}

        def make(email=None, **overrides):
            key = tuple(sorted(overrides.items()))
            app = apps.get(key)
            if app is None:
                app = create_app(base.model_copy(update=overrides))
                apps[key] = app
                stack.callback(lambda app=app: app.state.sessions.kw["bind"].dispose())
            client = stack.enter_context(
                TestClient(app, base_url=origin, headers={"Origin": origin})
            )
            client.staging_dir = tmp_path / "staging"
            if email:
                body = {"email": email, "password": "test-only-sample"}
                assert client.post("/api/v1/auth/register", json=body).status_code == 201
                csrf = client.get("/api/v1/auth/session").json()["csrf_token"]
                client.headers["X-CSRF-Token"] = csrf
            return client

        make.base_settings = base
        make.staging_dir = tmp_path / "staging"
        yield make
