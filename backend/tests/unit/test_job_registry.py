import re
from uuid import uuid4

import pytest


def test_noop_is_the_only_builtin_test_handler() -> None:
    from app.worker.registry import HANDLERS, resolve_handler

    assert "noop" in HANDLERS
    assert callable(resolve_handler("noop"))
    for task_type in HANDLERS:
        assert re.fullmatch(r"[a-z][a-z0-9_]{0,63}", task_type)


def test_document_handlers_are_registered_in_fixed_allowlist() -> None:
    from app.worker.registry import HANDLERS, resolve_handler

    assert {"cleanup_document", "ingest_document"} <= set(HANDLERS)
    assert callable(resolve_handler("cleanup_document"))
    assert callable(resolve_handler("ingest_document"))


@pytest.mark.parametrize(
    "task_type",
    ["", "Noop", "os.system", "app.worker.handlers.noop", "../noop", "unknown_task"],
)
def test_unknown_handlers_are_rejected_without_dynamic_import(task_type: str) -> None:
    from app.worker.registry import UnregisteredTaskError, resolve_handler

    with pytest.raises(UnregisteredTaskError):
        resolve_handler(task_type)


def test_registry_resolution_never_imports_unknown_modules(monkeypatch) -> None:
    import builtins

    from app.worker.registry import UnregisteredTaskError, resolve_handler

    def forbidden_import(*args, **kwargs):
        raise AssertionError("dynamic import attempted")

    monkeypatch.setattr(builtins, "__import__", forbidden_import)
    with pytest.raises(UnregisteredTaskError):
        resolve_handler("os")
    with pytest.raises(UnregisteredTaskError):
        resolve_handler("app.worker.handlers.evil")


def _event_and_task(payload):
    from app.schemas.jobs import NewJobTask, NewOutboxEvent

    owner, aggregate = uuid4(), uuid4()
    event = NewOutboxEvent(
        owner_id=owner,
        event_type="TEST_EVENT",
        aggregate_type="course",
        aggregate_id=aggregate,
        generation=1,
        payload=payload,
    )
    task = NewJobTask(
        owner_id=owner,
        task_type="noop",
        aggregate_type="course",
        aggregate_id=aggregate,
        idempotency_key="key-1",
        payload=payload,
    )
    return event, task


@pytest.mark.parametrize(
    "payload",
    [
        {"api_key": "plain"},
        {"nested": {"password": "plain"}},
        {"Authorization": "Bearer plain"},
        {"access_token": "plain"},
        {"minio_secret_key": "plain"},
        {"cookie": "session=plain"},
        {"credentials": {"user": "plain"}},
        {"handler": "os.system"},
        {"module": "app.worker.handlers"},
        {"import": "os"},
        {"module_path": "os"},
        {"callable": "os.system"},
        {"entrypoint": "os.system"},
        [{"ok": 1}],
    ],
)
def test_payload_rejects_secrets_dynamic_import_fields_and_non_objects(payload) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        _event_and_task(payload)


def test_payload_rejects_oversized_content() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        _event_and_task({"note": "x" * 4097})
    many = {f"field_{index}": "x" for index in range(100)}
    with pytest.raises(ValidationError):
        _event_and_task(many)
    with pytest.raises(ValidationError):
        _event_and_task({"blob": "x" * 4000, "other": "y" * 4000, "third": "z" * 4000, "fourth": "q" * 4000, "fifth": "w" * 1000})


def test_valid_payload_accepts_resource_ids_and_fingerprints() -> None:
    anchor = str(uuid4())
    event, task = _event_and_task(
        {
            "document_version_id": anchor,
            "generation": 2,
            "content_hash": "a" * 64,
            "embedding_profile": "siliconflow:BAAI/bge-m3:1024",
            "batch_ids": [str(uuid4())],
        }
    )
    assert event.payload["document_version_id"] == anchor
    assert task.payload["embedding_profile"] == "siliconflow:BAAI/bge-m3:1024"


def test_schema_rejects_invalid_task_and_event_identifiers() -> None:
    from pydantic import ValidationError

    from app.schemas.jobs import NewJobTask, NewOutboxEvent

    owner, aggregate = uuid4(), uuid4()
    with pytest.raises(ValidationError):
        NewJobTask(
            owner_id=owner,
            task_type="Bad-Type",
            aggregate_type="course",
            aggregate_id=aggregate,
            idempotency_key="key",
            payload={},
        )
    with pytest.raises(ValidationError):
        NewJobTask(
            owner_id=owner,
            task_type="noop",
            aggregate_type="course",
            aggregate_id=aggregate,
            idempotency_key="",
            payload={},
        )
    with pytest.raises(ValidationError):
        NewJobTask(
            owner_id=owner,
            task_type="noop",
            aggregate_type="course",
            aggregate_id=aggregate,
            idempotency_key="k" * 161,
            payload={},
        )
    with pytest.raises(ValidationError):
        NewOutboxEvent(
            owner_id=owner,
            event_type="bad event",
            aggregate_type="course",
            aggregate_id=aggregate,
            generation=0,
            payload={},
        )
