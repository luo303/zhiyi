import asyncio
import json
import math

import pytest

from app.adapters.models.errors import ModelProviderError
from app.adapters.models.siliconflow import (
    MAX_EMBEDDING_BATCH,
    MAX_EMBEDDING_INPUT_CHARS,
    SiliconFlowEmbeddingProvider,
)
from app.adapters.network.egress import EgressError, ProviderResponse

SECRET = "test-only-embedding-key"


class FakeJsonClient:
    def __init__(self, responses=None, error=None):
        self.responses = list(responses or [])
        self.error = error
        self.calls = []

    async def post_json(self, path, *, payload, headers):
        self.calls.append({"path": path, "payload": payload, "headers": dict(headers)})
        if self.error is not None:
            raise self.error
        return self.responses.pop(0)


def _settings(settings_env):
    from app.core.config import Settings

    return Settings(_env_file=None)


def _vector(value=1.0):
    vector = [0.0] * 1024
    vector[0] = 3.0 * value
    vector[1] = 4.0 * value
    return vector


def _response(
    *,
    model="BAAI/bge-m3",
    data=None,
    status=200,
    headers=None,
    usage=None,
):
    body = {
        "object": "list",
        "model": model,
        "data": data
        if data is not None
        else [
            {"object": "embedding", "index": 0, "embedding": _vector()},
            {"object": "embedding", "index": 1, "embedding": [1.0] * 1024},
        ],
        "usage": usage if usage is not None else {"prompt_tokens": 4, "total_tokens": 4},
    }
    return ProviderResponse(
        status_code=status,
        headers=headers if headers is not None else {"x-request-id": "req-embed-1"},
        body=json.dumps(body).encode(),
    )


def _provider(settings_env, client, settings=None):
    settings = settings or _settings(settings_env)
    return SiliconFlowEmbeddingProvider(settings, client=client), settings


def test_embed_success_validates_and_l2_normalizes(settings_env):
    client = FakeJsonClient([_response()])
    provider, settings = _provider(settings_env, client)
    texts = ["hello", "world"]
    batch = asyncio.run(provider.embed(texts, purpose="document"))

    assert batch.actual_model == "BAAI/bge-m3"
    assert batch.dimensions == 1024
    assert len(batch.vectors) == 2
    assert batch.vectors[0][0] == pytest.approx(0.6)
    assert batch.vectors[0][1] == pytest.approx(0.8)
    assert batch.vectors[0][2] == pytest.approx(0.0)
    assert math.isclose(sum(x * x for x in batch.vectors[0]), 1.0, rel_tol=1e-9)
    assert batch.vectors[1][0] == pytest.approx(1 / 32)
    assert math.isclose(sum(x * x for x in batch.vectors[1]), 1.0, rel_tol=1e-9)
    assert batch.usage == {"prompt_tokens": 4, "total_tokens": 4}
    assert batch.provider_request_id == "req-embed-1"
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["path"] == "/embeddings"
    assert call["payload"] == {"model": settings.embedding_model, "input": texts}
    assert call["headers"]["Authorization"] == (
        f"Bearer {settings.siliconflow_api_key.get_secret_value()}"
    )
    assert "api_key" not in call["headers"]


def test_embed_rejects_empty_and_oversized_inputs_without_calling(settings_env):
    client = FakeJsonClient([])
    provider, _ = _provider(settings_env, client)
    for texts, expected in [
        ([], "MODEL_INVALID_RESPONSE"),
        ([""], "MODEL_INVALID_RESPONSE"),
        (["x" * (MAX_EMBEDDING_INPUT_CHARS + 1)], "MODEL_CONTEXT_TOO_LONG"),
        (["ok"] * (MAX_EMBEDDING_BATCH + 1), "MODEL_INVALID_RESPONSE"),
        (["ok", 1], "MODEL_INVALID_RESPONSE"),
    ]:
        with pytest.raises(ModelProviderError) as error:
            asyncio.run(provider.embed(texts, purpose="document"))
        assert error.value.code == expected
    assert client.calls == []


@pytest.mark.parametrize(
    "data",
    [
        [{"object": "embedding", "index": 0, "embedding": _vector()}],
        [
            {"object": "embedding", "index": 1, "embedding": _vector()},
            {"object": "embedding", "index": 0, "embedding": _vector()},
        ],
        [
            {"object": "embedding", "index": 0, "embedding": _vector()},
            {"object": "embedding", "index": 2, "embedding": _vector()},
        ],
        [
            {"object": "embedding", "index": 0, "embedding": _vector()},
            {"object": "embedding", "index": 1},
        ],
    ],
)
def test_embed_rejects_count_or_order_mismatch(settings_env, data):
    client = FakeJsonClient([_response(data=data)])
    provider, _ = _provider(settings_env, client)
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(provider.embed(["a", "b"], purpose="document"))
    assert error.value.code == "MODEL_INVALID_RESPONSE"


def test_embed_rejects_wrong_actual_model_or_dimensions_or_values(settings_env):
    cases = [
        _response(model="Other/bge-m3"),
        _response(
            data=[
                {"object": "embedding", "index": 0, "embedding": _vector()[:1023]},
                {"object": "embedding", "index": 1, "embedding": _vector()},
            ]
        ),
        _response(
            data=[
                {"object": "embedding", "index": 0, "embedding": _vector() + [0.0]},
                {"object": "embedding", "index": 1, "embedding": _vector()},
            ]
        ),
        _response(
            data=[
                {"object": "embedding", "index": 0, "embedding": ["1"] + _vector()[1:]},
                {"object": "embedding", "index": 1, "embedding": _vector()},
            ]
        ),
        ProviderResponse(
            status_code=200,
            headers={},
            body=(
                '{"model":"BAAI/bge-m3","data":['
                '{"index":0,"embedding":['
                + ",".join(["NaN"] + ["0"] * 1023)
                + ']},{"index":1,"embedding":['
                + ",".join(["Infinity"] + ["0"] * 1023)
                + "]}]}"
            ).encode(),
        ),
        ProviderResponse(
            status_code=200,
            headers={},
            body=(
                '{"model":"BAAI/bge-m3","data":['
                '{"index":0,"embedding":['
                + ",".join(["1"] * 1024)
                + ']},{"index":1,"embedding":['
                + ",".join(["0"] * 1024)
                + "]}]}"
            ).encode(),
        ),
        ProviderResponse(status_code=200, headers={}, body=b"not-json"),
    ]
    for response in cases:
        client = FakeJsonClient([response])
        provider, _ = _provider(settings_env, client)
        with pytest.raises(ModelProviderError) as error:
            asyncio.run(provider.embed(["a", "b"], purpose="document"))
        assert error.value.code == "MODEL_INVALID_RESPONSE"


@pytest.mark.parametrize(
    "status,expected",
    [
        (401, "MODEL_AUTH_FAILED"),
        (403, "MODEL_AUTH_FAILED"),
        (429, "MODEL_RATE_LIMITED"),
        (500, "MODEL_UNAVAILABLE"),
        (503, "MODEL_UNAVAILABLE"),
        (400, "MODEL_INVALID_RESPONSE"),
    ],
)
def test_embed_maps_http_errors(settings_env, status, expected):
    body = b'{"error":{"message":"incorrect api key sk-secret-canary"}}'
    response = ProviderResponse(status_code=status, headers={}, body=body)
    client = FakeJsonClient([response])
    provider, _ = _provider(settings_env, client)
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(provider.embed(["hello"], purpose="document"))
    assert error.value.code == expected
    assert "sk-secret-canary" not in str(error.value)
    assert "provider" not in str(error.value)


@pytest.mark.parametrize(
    "egress_code,expected",
    [
        ("TIMEOUT", "MODEL_TIMEOUT"),
        ("RATE_LIMITED", "MODEL_RATE_LIMITED"),
        ("RESPONSE_TOO_LARGE", "MODEL_INVALID_RESPONSE"),
        ("UNAVAILABLE", "MODEL_UNAVAILABLE"),
        ("TLS_ERROR", "MODEL_UNAVAILABLE"),
        ("REDIRECT_BLOCKED", "MODEL_UNAVAILABLE"),
        ("BLOCKED_TARGET", "MODEL_UNAVAILABLE"),
    ],
)
def test_embed_maps_egress_errors(settings_env, egress_code, expected):
    client = FakeJsonClient(error=EgressError(egress_code))
    provider, _ = _provider(settings_env, client)
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(provider.embed(["hello"], purpose="document"))
    assert error.value.code == expected


def test_embed_missing_deployment_key_is_safe(settings_env):
    settings = _settings(settings_env).model_copy(update={"siliconflow_api_key": None})
    client = FakeJsonClient([])
    provider, _ = _provider(settings_env, client, settings)
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(provider.embed(["hello"], purpose="document"))
    assert error.value.code == "MODEL_AUTH_FAILED"
    assert client.calls == []
    assert SECRET not in str(error.value)
