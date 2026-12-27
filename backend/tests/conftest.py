import os
import secrets
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

INTEGRATION_ENABLED = os.environ.get("ZHIYI_INTEGRATION") == "1"


@pytest.fixture(scope="session")
def integration_env() -> Iterator[None]:
    if not INTEGRATION_ENABLED:
        pytest.skip("set ZHIYI_INTEGRATION=1 with local PostgreSQL/Elasticsearch/MinIO to run integration tests")

    from app.core.config import Settings, get_settings

    base = Settings()
    token = secrets.token_hex(4)
    database = f"zhiyi_test_{token}"
    index_prefix = f"zhiyi_test_{token}"
    bucket = f"zhiyi-test-{token}"
    previous = {
        key: os.environ.get(key)
        for key in ("POSTGRES_DB", "ELASTICSEARCH_INDEX_PREFIX", "MINIO_BUCKET", "LOG_LEVEL")
    }

    import psycopg
    from psycopg import sql

    admin = psycopg.connect(**base.postgres_admin_conninfo, autocommit=True)
    try:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
    finally:
        admin.close()

    os.environ["POSTGRES_DB"] = database
    os.environ["ELASTICSEARCH_INDEX_PREFIX"] = index_prefix
    os.environ["MINIO_BUCKET"] = bucket
    os.environ["LOG_LEVEL"] = "WARNING"
    get_settings.cache_clear()

    from app.db.connection import connect
    from app.db.migrate import MigrationRunner

    with connect(autocommit=True) as conn:
        MigrationRunner(conn).up()

    try:
        yield
    finally:
        try:
            from app.clients import storage
            from app.clients.search import _client as search_client

            settings = get_settings()
            minio = storage._client()
            try:
                for item in minio.list_objects(settings.minio_bucket, recursive=True):
                    minio.remove_object(settings.minio_bucket, item.object_name)
                minio.remove_bucket(settings.minio_bucket)
            except Exception:
                pass
            elasticsearch = search_client()
            try:
                elasticsearch.indices.delete(index=settings.chunks_index, ignore_unavailable=True)
            finally:
                elasticsearch.close()
        finally:
            cleanup = psycopg.connect(**base.postgres_admin_conninfo, autocommit=True)
            try:
                cleanup.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(database))
                )
            finally:
                cleanup.close()
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            get_settings.cache_clear()


@pytest.fixture
def client(integration_env) -> Iterator[TestClient]:
    from app.main import create_app

    with TestClient(create_app()) as test_client:
        yield test_client


@pytest.fixture
def fake_models(monkeypatch):
    from app.api import chat as chat_api
    from app.clients import embedding
    from app.memory import extraction as extraction_module

    fake = SimpleNamespace(
        chat_calls=[], extraction_calls=[], extraction_handler=None, chat_script=None
    )

    def fake_embed_texts(texts):
        return [[0.01] * 1024 for _ in texts]

    def fake_embed_query(text):
        return [0.01] * 1024

    from app.clients.llm import ChatDelta

    async def fake_stream_chat_completion(
        *, base_url, api_key, model, messages, max_tokens, cancel_event=None, tools=None
    ):
        from app.clients.llm import ToolCallPart

        fake.chat_calls.append(
            {
                "base_url": base_url,
                "api_key": api_key,
                "model": model,
                "messages": [dict(m) for m in messages],
                "max_tokens": max_tokens,
                "tools": tools,
            }
        )
        if fake.chat_script is not None:
            async for d in fake.chat_script(
                {"base_url": base_url, "api_key": api_key, "model": model, "messages": messages, "tools": tools}
            ):
                yield d
            return

        has_tool_result = any(m.get("role") == "tool" for m in messages) or any(
            "<tool_response" in str(m.get("content") or "") for m in messages if m.get("role") == "user"
        )
        if not has_tool_result and tools:
            yield ChatDelta(
                tool_calls=(
                    ToolCallPart(
                        index=0,
                        id="fake-search-1",
                        name="search_hybrid",
                        arguments='{"query": "等价类划分", "top_k": 4}',
                    ),
                )
            )
            return
        yield ChatDelta(content="根据课程资料，等价类划分是一种黑盒测试方法[1]。")

    def fake_complete_chat_completion(*, base_url, api_key, model, messages, max_tokens):
        call = {
            "base_url": base_url,
            "api_key": api_key,
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        fake.extraction_calls.append(call)
        if fake.extraction_handler is not None:
            return fake.extraction_handler(call)
        return "[]"

    monkeypatch.setattr(embedding, "embed_texts", fake_embed_texts)
    monkeypatch.setattr(embedding, "embed_query", fake_embed_query)
    monkeypatch.setattr(chat_api, "stream_chat_completion", fake_stream_chat_completion)
    monkeypatch.setattr(
        extraction_module,
        "complete_chat_completion",
        fake_complete_chat_completion,
    )
    return fake
