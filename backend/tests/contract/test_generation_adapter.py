import asyncio
import json
from uuid import uuid4

import pytest

from app.adapters.models.errors import ModelProviderError
from app.adapters.models.openai import (
    OpenAICompatibleGenerationProvider,
    OpenAICompatibleProbe,
)
from app.adapters.network.egress import EgressError, ProviderResponse
from app.adapters.security.credentials import CredentialIdentity, DecryptedCredential

SECRET = "sk-gen-secret-canary-0123456789"
SCHEMA = {
    "type": "object",
    "properties": {"name": {"type": "string"}, "score": {"type": "number"}},
    "required": ["name"],
    "additionalProperties": False,
}


class FakeJsonClient:
    def __init__(self, responses=None, error=None, streams=None):
        self.responses = list(responses or [])
        self.error = error
        self.streams = list(streams or [])
        self.calls = []
        self.stream_calls = []

    async def post_json(self, path, *, payload, headers):
        self.calls.append({"path": path, "payload": payload, "headers": dict(headers)})
        if self.error is not None:
            raise self.error
        return self.responses.pop(0)

    def stream(self, path, *, payload, headers):
        self.stream_calls.append(
            {"path": path, "payload": payload, "headers": dict(headers)}
        )
        return _StreamContext(self.streams.pop(0))


class _StreamContext:
    def __init__(self, response):
        self._response = response

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, *args):
        return False


class FakeStream:
    def __init__(self, *, status_code=200, headers=None, chunks=()):
        self.status_code = status_code
        self.headers = headers or {}
        self._chunks = list(chunks)

    async def aiter_bytes(self):
        for chunk in self._chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk


def _settings(settings_env):
    from app.core.config import Settings

    return Settings(_env_file=None)


def _credential():
    return DecryptedCredential(
        SECRET, CredentialIdentity(uuid4(), uuid4(), "chat", 1)
    )


def _request(**extra):
    from app.adapters.models.base import GenerationRequest

    values = {
        "base_url": "https://provider.example/v1",
        "model_name": "model-a",
        "messages": [{"role": "user", "content": "hi"}],
        "parameters": {"temperature": 0.2, "max_tokens": 64, "top_p": 0.9},
    } | extra
    return GenerationRequest(**values)


def _completion(
    content="hello",
    *,
    model="model-a",
    finish="stop",
    status=200,
    body=None,
    headers=None,
):
    if body is None:
        body = {
            "id": "chatcmpl-1",
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": finish,
                }
            ],
            "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5},
        }
    return ProviderResponse(
        status_code=status,
        headers=headers if headers is not None else {"x-request-id": "req-gen-1"},
        body=body if isinstance(body, bytes) else json.dumps(body).encode(),
    )


def _provider(settings_env, client):
    return OpenAICompatibleGenerationProvider(_settings(settings_env), client=client)


def test_generate_text_uses_whitelisted_parameters_and_returns_metadata(settings_env):
    client = FakeJsonClient([_completion()])
    provider = _provider(settings_env, client)
    credential = _credential()
    result = asyncio.run(provider.generate(_request(), credential))

    assert result.text == "hello"
    assert result.structured is None
    assert result.actual_model == "model-a"
    assert result.stop_reason == "stop"
    assert result.usage == {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}
    assert result.provider_request_id == "req-gen-1"
    assert isinstance(result.latency_ms, int) and result.latency_ms >= 0
    assert SECRET not in repr(result)
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["path"] == "/chat/completions"
    assert call["payload"] == {
        "model": "model-a",
        "messages": [{"role": "user", "content": "hi"}],
        "stream": False,
        "temperature": 0.2,
        "max_tokens": 64,
        "top_p": 0.9,
    }
    assert call["headers"]["Authorization"] == f"Bearer {SECRET}"
    assert "response_format" not in call["payload"]


@pytest.mark.parametrize(
    "parameters",
    [
        {"frequency_penalty": 1},
        {"temperature": 3.0},
        {"max_tokens": 0},
        {"top_p": -1},
        {"temperature": True},
    ],
)
def test_generate_rejects_non_whitelisted_or_invalid_parameters(settings_env, parameters):
    client = FakeJsonClient([_completion()])
    provider = _provider(settings_env, client)
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(provider.generate(_request(parameters=parameters), _credential()))
    assert error.value.code == "MODEL_INVALID_RESPONSE"
    assert client.calls == []


def test_generate_structured_valid_json_validates_schema_without_strict_schema_api(settings_env):
    content = json.dumps({"name": "ok", "score": 1.5})
    client = FakeJsonClient([_completion(content)])
    provider = _provider(settings_env, client)
    result = asyncio.run(
        provider.generate(_request(response_schema=SCHEMA), _credential())
    )
    assert result.text == content
    assert result.structured == {"name": "ok", "score": 1.5}
    assert len(client.calls) == 1
    payload = client.calls[0]["payload"]
    assert set(payload) == {
        "model",
        "messages",
        "stream",
        "temperature",
        "max_tokens",
        "top_p",
    }
    assert "response_format" not in payload
    assert payload["messages"][1:] == [{"role": "user", "content": "hi"}]
    assert payload["messages"][0]["role"] == "system"
    assert "additionalProperties" in payload["messages"][0]["content"]


def test_generate_structured_invalid_json_retries_once_then_succeeds(settings_env):
    good = json.dumps({"name": "ok"})
    client = FakeJsonClient([_completion("not json"), _completion(good)])
    provider = _provider(settings_env, client)
    result = asyncio.run(
        provider.generate(_request(response_schema=SCHEMA), _credential())
    )
    assert result.structured == {"name": "ok"}
    assert len(client.calls) == 2
    assert client.calls[0]["payload"] == client.calls[1]["payload"]


@pytest.mark.parametrize(
    "invalid",
    [
        "not json",
        json.dumps({}),
        json.dumps({"name": "ok", "extra": 1}),
        json.dumps({"name": 1}),
        '{"name": NaN}',
    ],
)
def test_generate_structured_invalid_payload_retries_once_then_fails(settings_env, invalid):
    client = FakeJsonClient([_completion(invalid), _completion(invalid)])
    provider = _provider(settings_env, client)
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(
            provider.generate(_request(response_schema=SCHEMA), _credential())
        )
    assert error.value.code == "MODEL_INVALID_RESPONSE"
    assert len(client.calls) == 2
    assert invalid not in str(error.value)


def test_generate_truncated_output_fails_without_retry(settings_env):
    client = FakeJsonClient([_completion("partial", finish="length")])
    provider = _provider(settings_env, client)
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(provider.generate(_request(), _credential()))
    assert error.value.code == "OUTPUT_TRUNCATED"
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (401, b'{"error":{"message":"bad key sk-secret-canary"}}', "MODEL_AUTH_FAILED"),
        (403, b'{"error":{"message":"forbidden"}}', "MODEL_AUTH_FAILED"),
        (429, b'{"error":{"message":"slow down"}}', "MODEL_RATE_LIMITED"),
        (500, b'{"error":{"message":"oops"}}', "MODEL_UNAVAILABLE"),
        (503, b'{"error":{"message":"oops"}}', "MODEL_UNAVAILABLE"),
        (
            400,
            b'{"error":{"code":"context_length_exceeded","message":"maximum context length"}}',
            "MODEL_CONTEXT_TOO_LONG",
        ),
        (400, b'{"error":{"message":"bad request"}}', "MODEL_INVALID_RESPONSE"),
    ],
)
def test_generate_maps_http_errors_safely(settings_env, status, body, expected):
    client = FakeJsonClient([_completion(status=status, body=body)])
    provider = _provider(settings_env, client)
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(provider.generate(_request(), _credential()))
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
def test_generate_maps_egress_errors(settings_env, egress_code, expected):
    client = FakeJsonClient(error=EgressError(egress_code))
    provider = _provider(settings_env, client)
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(provider.generate(_request(), _credential()))
    assert error.value.code == expected


@pytest.mark.parametrize(
    "response",
    [
        _completion(model="other-model"),
        _completion(body=b"not-json"),
        _completion(
            body={
                "model": "model-a",
                "choices": [
                    {"message": {"role": "assistant", "content": None}, "finish_reason": "stop"}
                ],
            }
        ),
        _completion(body={"model": "model-a", "choices": [], "usage": {}}),
        _completion(
            body={
                "model": "model-a",
                "choices": [
                    {"message": {"role": "assistant", "content": "x"}, "finish_reason": "tool_calls"}
                ],
            }
        ),
    ],
)
def test_generate_rejects_invalid_or_mismatched_response(settings_env, response):
    client = FakeJsonClient([response])
    provider = _provider(settings_env, client)
    with pytest.raises(ModelProviderError) as error:
        asyncio.run(provider.generate(_request(), _credential()))
    assert error.value.code == "MODEL_INVALID_RESPONSE"


def _sse(events, *, done=True):
    wire = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    if done:
        wire += "data: [DONE]\n\n"
    return wire


def _stream_events(client):
    provider = _provider(client.settings, client) if hasattr(client, "settings") else None
    return provider


def _collect(provider, request=None):
    async def run():
        events = []
        async for event in provider.stream(request or _request(), _credential()):
            events.append(event)
        return events

    return asyncio.run(run())


def _chunked(wire: str, size: int):
    return [wire[index : index + size].encode() for index in range(0, len(wire), size)]


def test_stream_parses_split_sse_frames_and_multiple_events_per_packet(settings_env):
    events = [
        {"id": "chatcmpl-stream-1", "model": "model-a", "choices": [{"delta": {"content": "Hel"}}]},
        {"id": "chatcmpl-stream-1", "model": "model-a", "choices": [{"delta": {"content": "lo"}}]},
        {
            "id": "chatcmpl-stream-1",
            "model": "model-a",
            "choices": [{"delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        },
    ]
    wire = _sse(events)
    chunks = _chunked(wire, 7)
    assert len(chunks) > len(events)
    client = FakeJsonClient(streams=[FakeStream(chunks=chunks)])
    provider = _provider(settings_env, client)
    result_events = _collect(provider)

    deltas = [event.text for event in result_events if event.type == "delta"]
    assert "".join(deltas) == "Hello"
    done = [event for event in result_events if event.type == "done"]
    assert len(done) == 1
    result = done[0].result
    assert result.text == "Hello"
    assert result.actual_model == "model-a"
    assert result.stop_reason == "stop"
    assert result.usage == {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}
    assert result.provider_request_id == "chatcmpl-stream-1"
    assert SECRET not in repr(result)
    assert client.stream_calls[0]["path"] == "/chat/completions"
    assert client.stream_calls[0]["payload"]["stream"] is True
    assert client.stream_calls[0]["headers"]["Authorization"] == f"Bearer {SECRET}"

    combined = _chunked(wire, len(wire))
    client2 = FakeJsonClient(streams=[FakeStream(chunks=combined)])
    events2 = _collect(_provider(settings_env, client2))
    assert [event.text for event in events2 if event.type == "delta"] == ["Hel", "lo"]


def test_stream_requires_done_frame_and_safe_error_frames(settings_env):
    base = [{"model": "model-a", "choices": [{"delta": {"content": "Hi"}}]}]
    no_done = FakeJsonClient(streams=[FakeStream(chunks=_chunked(_sse(base, done=False), 9))])
    with pytest.raises(ModelProviderError) as error:
        _collect(_provider(settings_env, no_done))
    assert error.value.code == "MODEL_INVALID_RESPONSE"

    bad_json = FakeJsonClient(
        streams=[FakeStream(chunks=[b"data: {not-json}\n\ndata: [DONE]\n\n"])]
    )
    with pytest.raises(ModelProviderError) as error:
        _collect(_provider(settings_env, bad_json))
    assert error.value.code == "MODEL_INVALID_RESPONSE"
    assert "not-json" not in str(error.value)


def test_stream_length_finish_is_truncated_and_model_mismatch_fails(settings_env):
    length_wire = _sse(
        [
            {"model": "model-a", "choices": [{"delta": {"content": "Hi"}}]},
            {"model": "model-a", "choices": [{"delta": {}, "finish_reason": "length"}]},
        ]
    )
    client = FakeJsonClient(streams=[FakeStream(chunks=[length_wire.encode()])])
    with pytest.raises(ModelProviderError) as error:
        _collect(_provider(settings_env, client))
    assert error.value.code == "OUTPUT_TRUNCATED"

    mismatch = _sse(
        [{"model": "other-model", "choices": [{"delta": {"content": "Hi"}}]}]
    )
    client2 = FakeJsonClient(streams=[FakeStream(chunks=[mismatch.encode()])])
    with pytest.raises(ModelProviderError) as error:
        _collect(_provider(settings_env, client2))
    assert error.value.code == "MODEL_INVALID_RESPONSE"


@pytest.mark.parametrize(
    "status,expected",
    [
        (401, "MODEL_AUTH_FAILED"),
        (403, "MODEL_AUTH_FAILED"),
        (429, "MODEL_RATE_LIMITED"),
        (500, "MODEL_UNAVAILABLE"),
        (400, "MODEL_INVALID_RESPONSE"),
    ],
)
def test_stream_maps_http_status_errors(settings_env, status, expected):
    client = FakeJsonClient(
        streams=[FakeStream(status_code=status, chunks=[b"error should not leak"])]
    )
    with pytest.raises(ModelProviderError) as error:
        _collect(_provider(settings_env, client))
    assert error.value.code == expected
    assert "error should not leak" not in str(error.value)


@pytest.mark.parametrize(
    "chunks,expected",
    [
        ([EgressError("TIMEOUT")], "MODEL_TIMEOUT"),
        ([EgressError("RESPONSE_TOO_LARGE")], "MODEL_INVALID_RESPONSE"),
        ([EgressError("UNAVAILABLE")], "MODEL_UNAVAILABLE"),
        ([b"data: ", EgressError("TIMEOUT")], "MODEL_TIMEOUT"),
    ],
)
def test_stream_maps_egress_errors(settings_env, chunks, expected):
    client = FakeJsonClient(streams=[FakeStream(chunks=chunks)])
    with pytest.raises(ModelProviderError) as error:
        _collect(_provider(settings_env, client))
    assert error.value.code == expected


def test_probe_sends_only_fixed_minimal_prompt_and_reports_only_text(settings_env):
    from app.adapters.models.base import GenerationResult
    from app.services.models import PROBE_PROMPT, ProbeRequest

    settings = _settings(settings_env)
    calls = []

    class FakeProvider:
        async def generate(self, request, credential):
            calls.append((request, credential))
            return GenerationResult(
                text="OK",
                structured=None,
                actual_model=request.model_name,
                usage={},
                stop_reason="stop",
                provider_request_id="probe-1",
                latency_ms=1,
            )

    probe = OpenAICompatibleProbe(settings, provider=FakeProvider())
    credential = _credential()
    request = ProbeRequest(
        purpose="chat",
        protocol="openai_chat_completions",
        base_url="https://provider.example/v1",
        model_name="model-a",
        parameters={"max_tokens": 4096, "temperature": 1.5},
    )
    result = asyncio.run(probe.probe(request, credential))
    assert result == {"text": True, "streaming": False, "structured": False}
    assert len(calls) == 1
    sent_request, sent_credential = calls[0]
    assert sent_request.base_url == "https://provider.example/v1"
    assert sent_request.model_name == "model-a"
    assert sent_request.messages == [{"role": "user", "content": PROBE_PROMPT}]
    assert sent_request.parameters == {"max_tokens": 8, "temperature": 0.0}
    assert sent_request.response_schema is None
    assert sent_credential.reveal() == SECRET
    assert "course" not in repr(sent_request)
