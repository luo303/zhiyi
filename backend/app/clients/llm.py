import json
from collections.abc import Iterator, Sequence
from typing import Any
from urllib.parse import urlsplit

import httpx2


class ChatConfigurationError(ValueError):
    """BYOK chat endpoint is not a valid OpenAI Chat Completions base URL."""


class ChatProviderError(RuntimeError):
    """Safe, user-facing chat provider failure."""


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


def _json_error(payload: Any) -> str | None:
    if not isinstance(payload, dict) or "error" not in payload:
        return None
    error = payload["error"]
    if isinstance(error, dict):
        return " ".join(str(error.get("message") or error.get("code") or "").split())[:260]
    return " ".join(str(error).split())[:260]


def stream_chat_completion(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: Sequence[dict[str, str]],
    max_tokens: int,
) -> Iterator[str]:
    """Yield content deltas from an OpenAI Chat Completions compatible provider."""
    endpoint = chat_completions_url(base_url)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }
    payload = {
        "model": model,
        "messages": list(messages),
        "stream": True,
        "max_tokens": max_tokens,
    }
    timeout = httpx2.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
    try:
        with httpx2.Client(timeout=timeout) as client:
            with client.stream("POST", endpoint, headers=headers, json=payload) as response:
                if response.status_code >= 400:
                    raise ChatProviderError(_provider_error(response.status_code, response.read()))
                content_type = response.headers.get("content-type", "")
                if "application/json" in content_type:
                    data = response.json()
                    message = data.get("choices", [{}])[0].get("message", {})
                    content = message.get("content") if isinstance(message, dict) else None
                    if isinstance(content, str) and content:
                        yield content
                    return
                for raw in response.iter_lines():
                    line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
                    line = line.strip()
                    if not line or line.startswith(":") or line.startswith("event:"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    try:
                        chunk = json.loads(data)
                    except (ValueError, TypeError) as exc:
                        raise ChatProviderError("对话模型返回了无法解析的数据") from exc
                    error = _json_error(chunk)
                    if error is not None:
                        raise ChatProviderError(f"对话模型返回错误：{error}" if error else "对话模型返回错误")
                    choices = chunk.get("choices") if isinstance(chunk, dict) else None
                    if not isinstance(choices, list) or not choices:
                        continue
                    choice = choices[0] if isinstance(choices[0], dict) else {}
                    delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
                    content = delta.get("content")
                    if isinstance(content, str) and content:
                        yield content
    except ChatProviderError:
        raise
    except httpx2.HTTPError as exc:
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
