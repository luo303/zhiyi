"""Model provider contracts shared by real adapters and test fakes."""

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from app.adapters.security.credentials import DecryptedCredential


@dataclass(frozen=True)
class EmbeddingBatch:
    vectors: list[list[float]]
    actual_model: str
    dimensions: int
    usage: Mapping[str, Any] = field(default_factory=dict)
    provider_request_id: str | None = None
    model_version: str | None = None


@dataclass(frozen=True)
class GenerationRequest:
    base_url: str
    model_name: str
    messages: Sequence[Mapping[str, Any]]
    parameters: Mapping[str, Any] = field(default_factory=dict)
    response_schema: Mapping[str, Any] | None = None
    purpose: str = "chat"


@dataclass(frozen=True)
class GenerationResult:
    text: str
    structured: Any | None
    actual_model: str
    usage: Mapping[str, Any]
    stop_reason: str
    provider_request_id: str | None
    latency_ms: int


@dataclass(frozen=True)
class GenerationEvent:
    type: str
    text: str = ""
    result: GenerationResult | None = None


@runtime_checkable
class EmbeddingProvider(Protocol):
    async def embed(self, texts: list[str], *, purpose: str) -> EmbeddingBatch: ...


@runtime_checkable
class GenerationProvider(Protocol):
    async def generate(
        self, request: GenerationRequest, credential: DecryptedCredential
    ) -> GenerationResult: ...

    def stream(
        self, request: GenerationRequest, credential: DecryptedCredential
    ) -> AsyncIterator[GenerationEvent]: ...
