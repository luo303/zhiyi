"""Fixed task-type -> handler allowlist; task payloads never choose imports or callables."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.adapters.models.base import EmbeddingProvider, GenerationProvider
from app.services.jobs import Handler
from app.worker.handlers import noop_handler
from app.worker.handlers.cleanup_document import cleanup_document_handler
from app.worker.handlers.ingest_document import ingest_document_handler


class UnregisteredTaskError(LookupError):
    """Raised when a task type is not in the fixed handler registry."""


class UnregisteredModelProtocolError(LookupError):
    """Raised when a model protocol name is not explicitly bound in the registry."""


HANDLERS: dict[str, Handler] = {
    "noop": noop_handler,
    "cleanup_document": cleanup_document_handler,
    "ingest_document": ingest_document_handler,
}


@dataclass(frozen=True)
class ModelProtocolRegistry:
    """Explicit protocol objects only; strings/import paths and secrets are rejected."""

    embedding: EmbeddingProvider | None = None
    generation: GenerationProvider | None = None

    def __post_init__(self) -> None:
        if self.embedding is not None:
            if isinstance(self.embedding, (str, bytes, Mapping, list, tuple)) or not callable(
                getattr(self.embedding, "embed", None)
            ):
                raise TypeError("embedding must be an explicit EmbeddingProvider object")
        if self.generation is not None:
            if isinstance(
                self.generation, (str, bytes, Mapping, list, tuple)
            ) or not (
                callable(getattr(self.generation, "generate", None))
                and callable(getattr(self.generation, "stream", None))
            ):
                raise TypeError("generation must be an explicit GenerationProvider object")


def resolve_model_protocol(registry: ModelProtocolRegistry, name: Any) -> Any:
    if not isinstance(name, str) or name not in {"embedding", "generation"}:
        raise UnregisteredModelProtocolError("model protocol is not registered")
    value = getattr(registry, name)
    if value is None:
        raise UnregisteredModelProtocolError("model protocol is not registered")
    return value


def resolve_handler(
    task_type: str, registry: Mapping[str, Handler] | None = None
) -> Handler:
    table = HANDLERS if registry is None else registry
    if not isinstance(task_type, str) or task_type not in table:
        raise UnregisteredTaskError("task type is not registered")
    handler = table[task_type]
    if not callable(handler):
        raise UnregisteredTaskError("registered handler is not callable")
    return handler
