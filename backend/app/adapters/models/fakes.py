"""Programmable zero-cost model test fakes; they never pretend real capabilities."""

from collections.abc import Iterable
from typing import Any

from app.adapters.models.base import (
    EmbeddingBatch,
    GenerationEvent,
    GenerationRequest,
    GenerationResult,
)
from app.adapters.models.errors import ModelProviderError
from app.adapters.security.credentials import DecryptedCredential


class FakeEmbeddingProvider:
    def __init__(
        self,
        *,
        batch: EmbeddingBatch | None = None,
        error: ModelProviderError | Exception | None = None,
    ) -> None:
        self.batch = batch
        self.error = error
        self.calls: list[tuple[list[str], str]] = []

    async def embed(self, texts: list[str], *, purpose: str) -> EmbeddingBatch:
        self.calls.append((list(texts), purpose))
        if self.error is not None:
            raise self.error
        if self.batch is None:
            raise ModelProviderError("MODEL_UNAVAILABLE")
        return self.batch


class FakeGenerationProvider:
    def __init__(
        self,
        *,
        result: GenerationResult | None = None,
        events: Iterable[GenerationEvent | Exception] | None = None,
        error: ModelProviderError | Exception | None = None,
        stream_error: ModelProviderError | Exception | None = None,
    ) -> None:
        self.result = result
        self.events = list(events or [])
        self.error = error
        self.stream_error = stream_error
        self.calls: list[tuple[GenerationRequest, DecryptedCredential]] = []
        self.stream_calls: list[tuple[GenerationRequest, DecryptedCredential]] = []

    async def generate(
        self, request: GenerationRequest, credential: DecryptedCredential
    ) -> GenerationResult:
        self.calls.append((request, credential))
        if self.error is not None:
            raise self.error
        if self.result is None:
            raise ModelProviderError("MODEL_UNAVAILABLE")
        return self.result

    async def stream(
        self, request: GenerationRequest, credential: DecryptedCredential
    ):
        self.stream_calls.append((request, credential))
        if self.error is not None:
            raise self.error
        for event in self.events:
            if isinstance(event, BaseException):
                raise event
            yield event
        if self.stream_error is not None:
            raise self.stream_error

    def __repr__(self) -> str:
        return (
            f"FakeGenerationProvider(generate_calls={len(self.calls)}, "
            f"stream_calls={len(self.stream_calls)}, configured={self.result is not None})"
        )
