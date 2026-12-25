import asyncio
from uuid import uuid4

import pytest

from app.adapters.models import fakes
from app.adapters.models.base import (
    EmbeddingBatch,
    GenerationEvent,
    GenerationRequest,
    GenerationResult,
)
from app.adapters.models.errors import ModelProviderError
from app.adapters.security.credentials import CredentialIdentity, DecryptedCredential

SECRET = "sk-fake-secret-canary"


def _credential():
    return DecryptedCredential(SECRET, CredentialIdentity(uuid4(), uuid4(), "chat", 1))


def _request():
    return GenerationRequest(
        base_url="https://provider.example/v1",
        model_name="model-a",
        messages=[{"role": "user", "content": "hello"}],
        parameters={"temperature": 0.2},
    )


def test_fake_embedding_provider_records_calls_and_returns_configured_batch():
    batch = EmbeddingBatch(
        vectors=[[1.0, 0.0]],
        actual_model="BAAI/bge-m3",
        dimensions=2,
        usage={"total_tokens": 1},
        provider_request_id="fake-1",
    )
    provider = fakes.FakeEmbeddingProvider(batch=batch)
    result = asyncio.run(provider.embed(["hello"], purpose="document"))
    assert result is batch
    assert provider.calls == [(["hello"], "document")]

    failing = fakes.FakeEmbeddingProvider(error=ModelProviderError("MODEL_TIMEOUT"))
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(failing.embed(["hello"], purpose="document"))
    assert error.value.code == "MODEL_TIMEOUT"

    default = fakes.FakeEmbeddingProvider()
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(default.embed(["hello"], purpose="document"))
    assert error.value.code == "MODEL_UNAVAILABLE"


def test_fake_generation_provider_records_generate_and_stream_and_never_fakes_capability():
    result = GenerationResult(
        text="ok",
        structured=None,
        actual_model="model-a",
        usage={},
        stop_reason="stop",
        provider_request_id="fake-2",
        latency_ms=0,
    )
    events = [
        GenerationEvent(type="delta", text="o"),
        GenerationEvent(type="delta", text="k"),
        GenerationEvent(type="done", result=result),
    ]
    provider = fakes.FakeGenerationProvider(result=result, events=events)
    credential = _credential()
    request = _request()
    assert asyncio.run(provider.generate(request, credential)) is result
    assert provider.calls == [(request, credential)]

    async def collect():
        return [event async for event in provider.stream(request, credential)]

    assert asyncio.run(collect()) == events
    assert provider.stream_calls == [(request, credential)]
    assert provider.calls == [(request, credential)]

    failing = fakes.FakeGenerationProvider(error=ModelProviderError("MODEL_RATE_LIMITED"))
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(failing.generate(request, credential))
    assert error.value.code == "MODEL_RATE_LIMITED"

    async def failing_stream():
        async for _ in failing.stream(request, credential):
            pass

    with pytest.raises(ModelProviderError) as error:
        asyncio.run(failing_stream())
    assert error.value.code == "MODEL_RATE_LIMITED"

    default = fakes.FakeGenerationProvider()
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(default.generate(request, credential))
    assert error.value.code == "MODEL_UNAVAILABLE"
    assert SECRET not in repr(provider)
    assert SECRET not in repr(default)


def test_model_protocol_registry_only_accepts_fixed_protocol_objects():
    from app.worker.registry import (
        ModelProtocolRegistry,
        UnregisteredModelProtocolError,
        resolve_model_protocol,
    )

    embedding = fakes.FakeEmbeddingProvider()
    generation = fakes.FakeGenerationProvider()
    registry = ModelProtocolRegistry(embedding=embedding, generation=generation)
    assert resolve_model_protocol(registry, "embedding") is embedding
    assert resolve_model_protocol(registry, "generation") is generation
    for bad in ["", "os.system", "app.adapters.models.openai", "embedding ", "chat"]:
        with pytest.raises(UnregisteredModelProtocolError):
            resolve_model_protocol(registry, bad)
    with pytest.raises(TypeError):
        ModelProtocolRegistry(embedding="os.system")
    with pytest.raises(TypeError):
        ModelProtocolRegistry(generation={"import": "os"})
    empty = ModelProtocolRegistry()
    with pytest.raises(UnregisteredModelProtocolError):
        resolve_model_protocol(empty, "embedding")
