import json
import threading
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx2


class ChatConfigurationError(ValueError):
    """BYOK chat endpoint is not a valid OpenAI Chat Completions base URL."""


class ChatProviderError(RuntimeError):
    """Safe, user-facing chat provider failure."""

    def __init__(self, message: str, *, status_code: int | None = None, detail: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail or message


@dataclass(frozen=True)
class ToolCallPart:
    """One streamed fragment of a tool call (concatenated by `index` by the caller)."""

    index: int
    id: str = ""
    name: str = ""
    arguments: str = ""


@dataclass(frozen=True)
class ChatDelta:
    """One streamed model fragment; reasoning is for display only."""

    content: str = ""
    reasoning: str = ""
    tool_calls: tuple[ToolCallPart, ...] = ()
    finish_reason: str = ""


class ThinkTagFilter:
    """Split leading `<think>...</think>` text out of `content` into reasoning.

    Only a `<think>` tag before any real answer content is recognized, so `<think>`
    inside code samples or later paragraphs stays normal answer text. Partial tags
    split across chunks are buffered until they can be decided.
    """

    _OPEN = "<think>"
    _CLOSE = "</think>"
    _WHITESPACE = " \t\r\n"

    def __init__(self) -> None:
        self._state = "leading"
        self._buf = ""
        self._reasoning_started = False

    def feed(self, text: str) -> ChatDelta:
        if not text:
            return ChatDelta()
        if self._state == "normal":
            return ChatDelta(content=text)

        self._buf += text
        reasoning_parts: list[str] = []
        content_parts: list[str] = []

        if self._state == "leading":
            stripped = self._buf.lstrip(self._WHITESPACE)
            leading_ws = self._buf[: len(self._buf) - len(stripped)]
            lower = stripped.lower()
            if self._OPEN.startswith(lower) and len(lower) < len(self._OPEN):
                # Still only whitespace plus a possible prefix of "<think>".
                return ChatDelta()
            if lower.startswith(self._OPEN):
                self._state = "in_think"
                self._buf = stripped[len(self._OPEN):]
            else:
                self._state = "normal"
                content_parts.append(leading_ws + stripped)
                self._buf = ""

        if self._state == "in_think":
            while True:
                lower = self._buf.lower()
                close_at = lower.find(self._CLOSE)
                if close_at != -1:
                    reasoning_parts.append(self._buf[:close_at])
                    self._buf = self._buf[close_at + len(self._CLOSE):]
                    self._state = "normal"
                    break
                # Hold back up to 7 chars in case "</think>" is split across chunks.
                keep = len(self._CLOSE) - 1
                if len(self._buf) > keep:
                    reasoning_parts.append(self._buf[:-keep])
                    self._buf = self._buf[-keep:]
                break

        if self._state == "normal" and self._buf:
            content_parts.append(self._buf)
            self._buf = ""

        reasoning = "".join(reasoning_parts)
        if reasoning and not self._reasoning_started:
            reasoning = reasoning.lstrip(self._WHITESPACE)
            self._reasoning_started = bool(reasoning)
        return ChatDelta(content="".join(content_parts), reasoning=reasoning)

    def flush(self) -> ChatDelta:
        rest = self._buf
        self._buf = ""
        if self._state == "in_think":
            reasoning = rest.lstrip(self._WHITESPACE) if not self._reasoning_started else rest
            return ChatDelta(reasoning=reasoning)
        return ChatDelta(content=rest)


def validate_chat_base_url(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 500:
        raise ChatConfigurationError("接口地址不能为空且不能超过 500 个字符")
    parts = urlsplit(value)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.netloc
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ChatConfigurationError("接口地址不合法")
    if parts.path.rstrip("/").endswith("/responses"):
        raise ChatConfigurationError(
            "当前仅支持 OpenAI Chat Completions 协议，请填写以 /chat/completions 结尾的地址或 Base URL"
        )
    return value.rstrip("/")


def chat_completions_url(base_url: str) -> str:
    base = validate_chat_base_url(base_url)
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _provider_error(status_code: int, body: bytes) -> str:
    detail = ""
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            detail = str(error.get("message") or error.get("code") or "")
        elif isinstance(error, str):
            detail = error
        if not detail and isinstance(payload, dict):
            detail = str(payload.get("message") or "")
    except (ValueError, TypeError):
        detail = body.decode("utf-8", "replace")
    detail = " ".join(detail.split())[:260]
    prefix = f"对话模型返回错误（HTTP {status_code}）"
    return f"{prefix}：{detail}" if detail else prefix


def _provider_detail(body: bytes) -> str:
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError):
        return body.decode("utf-8", "replace")[:500]
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error.get("code") or "")[:500]
        if isinstance(error, str):
            return error[:500]
    return body.decode("utf-8", "replace")[:500]


def _json_error(payload: Any) -> str | None:
    if not isinstance(payload, dict) or "error" not in payload:
        return None
    error = payload["error"]
    if isinstance(error, dict):
        return " ".join(str(error.get("message") or error.get("code") or "").split())[:260]
    return " ".join(str(error).split())[:260]


def _delta_reasoning(delta: dict[str, Any]) -> str:
    for field in ("reasoning_content", "reasoning"):
        value = delta.get(field)
        if isinstance(value, str) and value:
            return value
    return ""


def _tool_call_parts(raw_calls: Any) -> tuple[ToolCallPart, ...]:
    if not isinstance(raw_calls, list):
        return ()
    parts: list[ToolCallPart] = []
    for position, item in enumerate(raw_calls):
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        if not isinstance(index, int) or isinstance(index, bool):
            index = position
        function = item.get("function") if isinstance(item.get("function"), dict) else {}
        call_id = item.get("id") if isinstance(item.get("id"), str) else ""
        name = function.get("name") if isinstance(function.get("name"), str) else ""
        arguments = function.get("arguments") if isinstance(function.get("arguments"), str) else ""
        parts.append(ToolCallPart(index=index, id=call_id, name=name, arguments=arguments))
    return tuple(parts)


async def stream_chat_completion(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: Sequence[dict[str, Any]],
    max_tokens: int,
    cancel_event: threading.Event | None = None,
    tools: Sequence[dict[str, Any]] | None = None,
) -> AsyncIterator[ChatDelta]:
    """Yield content, reasoning and raw tool_call parts from OpenAI Chat Completions.

    Closing the async generator (or setting `cancel_event`) closes the upstream HTTP
    stream immediately so the provider stops generating and billing tokens.
    """
    endpoint = chat_completions_url(base_url)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }
    payload: dict[str, Any] = {
        "model": model,
        "messages": list(messages),
        "stream": True,
        "max_tokens": max_tokens,
    }
    if tools:
        payload["tools"] = list(tools)
        payload["tool_choice"] = "auto"
    timeout = httpx2.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
    cancelled = cancel_event if cancel_event is not None else threading.Event()
    try:
        async with httpx2.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", endpoint, headers=headers, json=payload) as response:
                if response.status_code >= 400:
                    body = await response.aread()
                    raise ChatProviderError(
                        _provider_error(response.status_code, body),
                        status_code=response.status_code,
                        detail=_provider_detail(body),
                    )
                content_type = response.headers.get("content-type", "")
                think_filter = ThinkTagFilter()
                if "application/json" in content_type:
                    data = response.json()
                    choices = data.get("choices", []) if isinstance(data, dict) else []
                    choice = choices[0] if choices and isinstance(choices[0], dict) else {}
                    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
                    raw_finish = choice.get("finish_reason")
                    finish_reason = raw_finish if isinstance(raw_finish, str) else ""
                    if isinstance(message, dict):
                        reasoning = _delta_reasoning(message)
                        content = message.get("content")
                        parsed = think_filter.feed(content if isinstance(content, str) else "")
                        tail = think_filter.flush()
                        tool_parts = _tool_call_parts(message.get("tool_calls"))
                        if (
                            parsed.content
                            or parsed.reasoning
                            or reasoning
                            or tail.content
                            or tail.reasoning
                            or tool_parts
                        ):
                            yield ChatDelta(
                                content=parsed.content + tail.content,
                                reasoning=reasoning + parsed.reasoning + tail.reasoning,
                                tool_calls=tool_parts,
                                finish_reason=finish_reason,
                            )
                        if finish_reason and not (parsed.content or tail.content or reasoning or parsed.reasoning or tool_parts):
                            yield ChatDelta(finish_reason=finish_reason)
                    elif finish_reason:
                        yield ChatDelta(finish_reason=finish_reason)
                    return

                async for raw in response.aiter_lines():
                    if cancelled.is_set():
                        return
                    line = raw.strip()
                    if not line or line.startswith(":") or line.startswith("event:"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        tail = think_filter.flush()
                        if tail.content or tail.reasoning:
                            yield tail
                        return
                    try:
                        chunk = json.loads(data)
                    except (ValueError, TypeError) as exc:
                        raise ChatProviderError("对话模型返回了无法解析的数据") from exc
                    error = _json_error(chunk)
                    if error is not None:
                        raise ChatProviderError(
                            f"对话模型返回错误：{error}" if error else "对话模型返回错误"
                        )
                    choices = chunk.get("choices") if isinstance(chunk, dict) else None
                    if not isinstance(choices, list) or not choices:
                        continue
                    choice = choices[0] if isinstance(choices[0], dict) else {}
                    delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
                    raw_finish = choice.get("finish_reason")
                    finish_reason = raw_finish if isinstance(raw_finish, str) else ""
                    reasoning = _delta_reasoning(delta)
                    content = delta.get("content")
                    tool_parts = _tool_call_parts(delta.get("tool_calls"))
                    parsed = think_filter.feed(content if isinstance(content, str) else "")
                    if parsed.content or parsed.reasoning or reasoning or tool_parts or finish_reason:
                        yield ChatDelta(
                            content=parsed.content,
                            reasoning=reasoning + parsed.reasoning,
                            tool_calls=tool_parts,
                            finish_reason=finish_reason,
                        )
                tail = think_filter.flush()
                if tail.content or tail.reasoning:
                    yield tail
    except ChatProviderError:
        if cancelled.is_set():
            return
        raise
    except httpx2.TimeoutException as exc:
        if cancelled.is_set():
            return
        raise ChatProviderError("对话模型响应超时，请稍后重试") from exc
    except httpx2.HTTPError as exc:
        if cancelled.is_set():
            return
        raise ChatProviderError("无法连接对话模型服务") from exc


def complete_chat_completion(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: Sequence[dict[str, str]],
    max_tokens: int,
) -> str:
    """Return one non-streaming answer; used by background memory extraction."""
    endpoint = chat_completions_url(base_url)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = {
        "model": model,
        "messages": list(messages),
        "stream": False,
        "max_tokens": max_tokens,
    }
    timeout = httpx2.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
    try:
        with httpx2.Client(timeout=timeout) as client:
            response = client.post(endpoint, headers=headers, json=payload)
    except httpx2.HTTPError as exc:
        raise ChatProviderError("无法连接对话模型服务") from exc
    if response.status_code >= 400:
        raise ChatProviderError(_provider_error(response.status_code, response.content))
    try:
        data = response.json()
    except ValueError as exc:
        raise ChatProviderError("对话模型返回了无法解析的数据") from exc
    error = _json_error(data)
    if error is not None:
        raise ChatProviderError(f"对话模型返回错误：{error}" if error else "对话模型返回错误")
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        raise ChatProviderError("对话模型没有返回内容")
    choice = choices[0] if isinstance(choices[0], dict) else {}
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ChatProviderError("对话模型没有返回内容")
    return content
