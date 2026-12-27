import asyncio
import threading

import pytest

from app.clients import llm
from app.core.config import Settings
from app.clients.llm import (
    ChatConfigurationError,
    chat_completions_url,
    validate_chat_base_url,
)


@pytest.mark.parametrize(
    "value",
    [
        "https://api.example.com/v1",
        "https://api.example.com/v2/chat/completions",
        "http://127.0.0.1:9000/v1",
    ],
)
def test_valid_base_urls(value: str) -> None:
    assert validate_chat_base_url(value) == value


@pytest.mark.parametrize(
    "value",
    [
        "",
        "ftp://api.example.com/v1",
        "api.example.com/v1",
        "https://user:pass@api.example.com/v1",
        "https://api.example.com/v1?x=1",
        "https://api.example.com/v1/responses",
    ],
)
def test_invalid_base_urls(value: str) -> None:
    with pytest.raises(ChatConfigurationError):
        validate_chat_base_url(value)


def test_chat_completions_url_normalization() -> None:
    assert chat_completions_url("https://api.example.com/v1") == (
        "https://api.example.com/v1/chat/completions"
    )
    assert chat_completions_url("https://api.example.com/v2/chat/completions") == (
        "https://api.example.com/v2/chat/completions"
    )


def test_complete_chat_completion_returns_message_content(monkeypatch) -> None:
    captured: dict = {}

    class FakeResponse:
        status_code = 200
        content = b"{}"

        def json(self):
            return {
                "choices": [
                    {"message": {"role": "assistant", "content": '[{"source_id": 1}]'}}
                ]
            }

    class FakeClient:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            captured["url"] = url
            captured["headers"] = headers
            captured["payload"] = json
            return FakeResponse()

    monkeypatch.setattr(llm.httpx2, "Client", FakeClient)
    content = llm.complete_chat_completion(
        base_url="https://api.example.com/v1",
        api_key="sk-test",
        model="test-model",
        messages=[{"role": "user", "content": "hello"}],
        max_tokens=256,
    )
    assert content == '[{"source_id": 1}]'
    assert captured["url"] == "https://api.example.com/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer sk-test"
    assert captured["payload"]["stream"] is False
    assert captured["payload"]["model"] == "test-model"


def _mock_async_client_factory(transport):
    import unittest.mock as mock

    real_client = llm.httpx2.AsyncClient

    def factory(**kwargs):
        kwargs.pop("transport", None)
        return real_client(transport=transport, **kwargs)

    return mock.patch.object(llm.httpx2, "AsyncClient", side_effect=factory)


async def _collect_async_deltas(**kwargs) -> list:
    out = []
    async for delta in llm.stream_chat_completion(
        base_url="https://api.example.com/v1",
        api_key="sk-test",
        model="m",
        messages=[{"role": "user", "content": "hi"}],
        max_tokens=100,
        **kwargs,
    ):
        out.append(delta)
    return out


def _byte_chunk_transport(chunks: list[str], chunk_bytes: int = 5) -> llm.httpx2.AsyncByteStream:
    raw = "".join(chunks).encode("utf-8")

    class ChunkStream(llm.httpx2.AsyncByteStream):
        async def __aiter__(self):
            for i in range(0, len(raw), chunk_bytes):
                yield raw[i:i + chunk_bytes]

    return ChunkStream()


def _sse_payloads(deltas: list[dict]) -> list[str]:
    lines = [f"data: {llm.json.dumps(d, ensure_ascii=False)}\n\n" for d in deltas]
    lines.append("data: [DONE]\n\n")
    return lines


def test_stream_chat_completion_separates_reasoning_content() -> None:
    chunks = _sse_payloads([
        {"choices": [{"delta": {"reasoning_content": "  先核对"}}]},
        {"choices": [{"delta": {"reasoning_content": "课程资料。"}}]},
        {"choices": [{"delta": {"content": "黑盒方法"}}]},
        {"choices": [{"delta": {"content": "[1]"}}]},
    ])
    stream = _byte_chunk_transport(chunks, chunk_bytes=3)
    transport = llm.httpx2.MockTransport(
        lambda request: llm.httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, stream=stream
        )
    )
    with _mock_async_client_factory(transport):
        out = asyncio.run(_collect_async_deltas())
    assert "".join(d.reasoning for d in out) == "  先核对课程资料。"
    assert "".join(d.content for d in out) == "黑盒方法[1]"


@pytest.mark.parametrize(
    "pieces,expected_reasoning,expected_content",
    [
        (["<think>", "先想一想", "</think>", "正式回答"], "先想一想", "正式回答"),
        (["  <th", "ink>", "先", "</th", "ink>", "\n正式", "回答"], "先", "正式回答"),
        (["<think>", "思考A", "思考B"], "思考A思考B", ""),
    ],
)
def test_think_tag_filter_handles_split_tags(
    pieces: list[str], expected_reasoning: str, expected_content: str
) -> None:
    filt = llm.ThinkTagFilter()
    reasoning = ""
    content = ""
    for piece in pieces:
        d = filt.feed(piece)
        reasoning += d.reasoning
        content += d.content
    tail = filt.flush()
    reasoning += tail.reasoning
    content += tail.content
    assert reasoning == expected_reasoning
    assert content.strip() == expected_content


def test_think_tag_in_middle_of_answer_is_not_reasoning() -> None:
    filt = llm.ThinkTagFilter()
    d1 = filt.feed("代码示例：")
    d2 = filt.feed("<think>不要解析</think>")
    assert d1.content == "代码示例："
    assert d2.content == "<think>不要解析</think>"
    assert d1.reasoning == d2.reasoning == ""


def test_stream_chat_completion_reads_reasoning_alias_and_json_fallback() -> None:
    chunks = _sse_payloads([
        {"choices": [{"delta": {"reasoning": "想"}}]},
        {"choices": [{"delta": {"content": "答"}}]},
    ])
    transport = llm.httpx2.MockTransport(
        lambda request: llm.httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content="".join(chunks).encode()
        )
    )
    with _mock_async_client_factory(transport):
        out = asyncio.run(_collect_async_deltas())
    assert [(d.reasoning, d.content) for d in out] == [("想", ""), ("", "答")]

    transport_json = llm.httpx2.MockTransport(
        lambda request: llm.httpx2.Response(
            200,
            headers={"content-type": "application/json"},
            json={"choices": [{"message": {"role": "assistant", "reasoning_content": "推理", "content": "正文"}}]},
        )
    )
    with _mock_async_client_factory(transport_json):
        out = asyncio.run(_collect_async_deltas())
    assert out == [llm.ChatDelta(content="正文", reasoning="推理")]


def test_stream_chat_completion_stops_cleanly_on_cancel_event() -> None:
    cancel = threading.Event()
    chunks = _sse_payloads([
        {"choices": [{"delta": {"content": "第一段"}}]},
        {"choices": [{"delta": {"content": "第二段"}}]},
    ])
    transport = llm.httpx2.MockTransport(
        lambda request: llm.httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_byte_chunk_transport(chunks, chunk_bytes=1),
        )
    )
    out: list = []

    with _mock_async_client_factory(transport):
        # Drive manually so cancel_event is set between yielded deltas.
        async def run():
            collected = []
            async for delta in llm.stream_chat_completion(
                base_url="https://api.example.com/v1",
                api_key="sk-test",
                model="m",
                messages=[{"role": "user", "content": "hi"}],
                max_tokens=100,
                cancel_event=cancel,
            ):
                collected.append(delta)
                cancel.set()
            return collected

        result = asyncio.run(run())
    assert len(result) == 1 and result[0].content == "第一段"


def test_stream_chat_completion_sends_tools_only_when_provided() -> None:
    captured: list[dict] = []

    def handler(request):
        captured.append(llm.json.loads(request.content))
        return llm.httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="".join(_sse_payloads([{"choices": [{"delta": {"content": "ok"}}]}])).encode(),
        )

    transport = llm.httpx2.MockTransport(handler)
    tools = [{"type": "function", "function": {"name": "search_hybrid", "parameters": {"type": "object"}}}]
    with _mock_async_client_factory(transport):
        out = asyncio.run(_collect_async_deltas(tools=tools))
    assert "".join(d.content for d in out) == "ok"
    assert captured[0]["tools"] == tools
    assert captured[0]["tool_choice"] == "auto"
    assert "enable_thinking" not in captured[0]

    captured.clear()
    with _mock_async_client_factory(transport):
        asyncio.run(_collect_async_deltas())
    assert "tools" not in captured[0]
    assert "tool_choice" not in captured[0]


def test_stream_chat_completion_parses_streamed_tool_call_parts_and_json_fallback() -> None:
    chunks = _sse_payloads([
        {"choices": [{"delta": {"reasoning_content": "先查"}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "call_1", "type": "function", "function": {"name": "read_doc", "arguments": "{\"doc"}},
            {"index": 1, "id": "call_2", "type": "function", "function": {"name": "search", "arguments": "{\"q\""}},
        ]}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": "ument_id\": 3}"}},
            {"index": 1, "function": {"arguments": ": \"边界\"}"}},
        ]}}]},
    ])
    transport = llm.httpx2.MockTransport(
        lambda request: llm.httpx2.Response(
            200, headers={"content-type": "text/event-stream"},
            stream=_byte_chunk_transport(chunks, chunk_bytes=2),
        )
    )
    with _mock_async_client_factory(transport):
        out = asyncio.run(_collect_async_deltas())
    parts = [p for d in out for p in d.tool_calls]
    assert len(parts) == 4
    assert parts[0].index == 0 and parts[0].id == "call_1" and parts[0].name == "read_doc"
    assert "".join(p.arguments for p in parts if p.index == 0) == '{"document_id": 3}'
    assert "".join(p.arguments for p in parts if p.index == 1) == '{"q": "边界"}'
    assert "".join(d.reasoning for d in out) == "先查"

    transport_json = llm.httpx2.MockTransport(
        lambda request: llm.httpx2.Response(
            200,
            headers={"content-type": "application/json"},
            json={"choices": [{"message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "call_9", "type": "function", "function": {"name": "list_documents", "arguments": "{}"}}],
            }}]},
        )
    )
    with _mock_async_client_factory(transport_json):
        out_json = asyncio.run(_collect_async_deltas())
    flat = [p for d in out_json for p in d.tool_calls]
    assert len(flat) == 1 and flat[0].id == "call_9" and flat[0].name == "list_documents" and flat[0].arguments == "{}"


def test_chat_provider_error_carries_status_code_and_detail() -> None:
    transport = llm.httpx2.MockTransport(
        lambda request: llm.httpx2.Response(
            400, json={"error": {"message": "Invalid parameter: tools is not supported by this model"}}
        )
    )
    with _mock_async_client_factory(transport):
        with pytest.raises(llm.ChatProviderError) as excinfo:
            asyncio.run(_collect_async_deltas(tools=[{"type": "function", "function": {"name": "x"}}]))
    assert excinfo.value.status_code == 400
    assert "tools" in excinfo.value.detail


def test_stream_chat_completion_yields_finish_reason_length() -> None:
    chunks = _sse_payloads([
        {"choices": [{"delta": {"content": "前半句"}}]},
        {"choices": [{"delta": {}, "finish_reason": "length"}]},
        {"choices": [{"delta": {"content": ""}, "finish_reason": None}]},
    ])
    transport = llm.httpx2.MockTransport(
        lambda request: llm.httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content="".join(chunks).encode()
        )
    )
    with _mock_async_client_factory(transport):
        out = asyncio.run(_collect_async_deltas())
    assert "".join(d.content for d in out) == "前半句"
    assert [d.finish_reason for d in out if d.finish_reason] == ["length"]


def test_stream_chat_completion_json_fallback_carries_finish_reason_even_without_content() -> None:
    transport = llm.httpx2.MockTransport(
        lambda request: llm.httpx2.Response(
            200,
            headers={"content-type": "application/json"},
            json={"choices": [{"message": {"role": "assistant", "content": None}, "finish_reason": "length"}]},
        )
    )
    with _mock_async_client_factory(transport):
        out = asyncio.run(_collect_async_deltas())
    assert [d.finish_reason for d in out] == ["length"]


def test_default_llm_max_tokens_allows_long_reviews_and_continuations_config() -> None:
    s = Settings(
        _env_file=None,
        APP_SECRET_KEY="x" * 40,
        POSTGRES_PASSWORD="pw",
        ELASTICSEARCH_PASSWORD="pw",
        MINIO_ACCESS_KEY="minio",
        MINIO_SECRET_KEY="minio-secret",
        EMBEDDING_API_KEY="emb",
    )
    assert s.llm_max_tokens == 8192
    assert s.llm_max_continuations == 3
