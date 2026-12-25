"""OpenAI-compatible Chat Completions adapter with bounded structured retries and SSE."""

import codecs
import json
import math
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import replace
from typing import Any

from app.adapters.models.base import (
    GenerationEvent,
    GenerationRequest,
    GenerationResult,
)
from app.adapters.models.errors import ModelProviderError, from_egress, from_http_status
from app.adapters.network.egress import EgressError, ProviderHttpClient
from app.adapters.security.credentials import DecryptedCredential
from app.core.config import Settings
from app.domain.models import ParameterValidationError, normalize_parameters

_ALLOWED_ROLES = frozenset({"system", "user", "assistant"})
_ALLOWED_FINISH = frozenset({"stop", "content_filter"})


def _invalid() -> ModelProviderError:
    return ModelProviderError("MODEL_INVALID_RESPONSE")


class _InvalidStructured(ValueError):
    pass


def _reject_constant(value: str) -> Any:
    raise ValueError("non-finite JSON number")


def _schema_matches(value: Any, schema: Any) -> bool:
    if not isinstance(schema, Mapping):
        return False
    expected = schema.get("type")
    if expected == "object":
        if not isinstance(value, dict):
            return False
        properties = schema.get("properties", {})
        if not isinstance(properties, Mapping):
            return False
        required = schema.get("required", [])
        if not isinstance(required, list) or any(
            not isinstance(name, str) for name in required
        ):
            return False
        if any(name not in value for name in required):
            return False
        if schema.get("additionalProperties") is False and any(
            key not in properties for key in value
        ):
            return False
        return all(
            _schema_matches(item, properties[key])
            for key, item in value.items()
            if key in properties
        )
    if expected == "array":
        if not isinstance(value, list):
            return False
        if "items" in schema:
            return all(_schema_matches(item, schema["items"]) for item in value)
        return True
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
        )
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return False


def _parse_structured(text: str, schema: Mapping[str, Any]) -> Any:
    try:
        value = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, TypeError):
        raise _InvalidStructured() from None
    if not _schema_matches(value, schema):
        raise _InvalidStructured()
    return value


def _messages(
    messages: Sequence[Mapping[str, Any]], schema: Mapping[str, Any] | None
) -> list[dict[str, str]]:
    if isinstance(messages, (str, bytes)) or not isinstance(messages, Sequence) or not messages:
        raise _invalid()
    normalized: list[dict[str, str]] = []
    for item in messages:
        if not isinstance(item, Mapping) or set(item) - {"role", "content"}:
            raise _invalid()
        role = item.get("role")
        content = item.get("content")
        if role not in _ALLOWED_ROLES or not isinstance(content, str):
            raise _invalid()
        normalized.append({"role": str(role), "content": content})
    if schema is not None:
        if not isinstance(schema, Mapping):
            raise _invalid()
        try:
            schema_text = json.dumps(
                schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
        except (TypeError, ValueError):
            raise _invalid() from None
        normalized.insert(
            0,
            {
                "role": "system",
                "content": (
                    "Return only a JSON value matching this JSON schema "
                    f"without markdown fences: {schema_text}"
                ),
            },
        )
    return normalized


def _payload(request: GenerationRequest, *, stream: bool) -> dict[str, Any]:
    if not isinstance(request.base_url, str) or not request.base_url:
        raise _invalid()
    if not isinstance(request.model_name, str) or not request.model_name.strip():
        raise _invalid()
    try:
        parameters = normalize_parameters(request.parameters)
    except ParameterValidationError:
        raise _invalid() from None
    payload: dict[str, Any] = {
        "model": request.model_name,
        "messages": _messages(request.messages, request.response_schema),
        "stream": stream,
    }
    payload.update(parameters)
    return payload


def _headers(credential: DecryptedCredential) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credential.reveal()}",
        "Content-Type": "application/json",
    }


def _request_id(headers: Mapping[str, Any], payload: Mapping[str, Any]) -> str | None:
    for name, value in headers.items():
        if str(name).lower() in {"x-request-id", "request-id"} and isinstance(value, str):
            return value
    identifier = payload.get("id")
    return identifier if isinstance(identifier, str) else None


def _usage(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return {}


def _elapsed_ms(started: float) -> int:
    return max(0, int(round((time.monotonic() - started) * 1000)))


class OpenAICompatibleGenerationProvider:
    def __init__(self, settings: Settings, *, client: Any | None = None) -> None:
        self.settings = settings
        self._client = client

    def _client_for(
        self, request: GenerationRequest, credential: DecryptedCredential
    ) -> Any:
        if self._client is not None:
            return self._client
        return ProviderHttpClient(
            request.base_url,
            self.settings,
            owner_id=credential.identity.owner_id,
        )

    def _completion(
        self, response: Any, expected_model: str, started: float
    ) -> GenerationResult:
        if response.status_code != 200:
            raise from_http_status(response.status_code, response.body)
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise _invalid() from None
        if not isinstance(payload, Mapping):
            raise _invalid()
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
            raise _invalid()
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, Mapping):
            raise _invalid()
        content = message.get("content")
        if not isinstance(content, str):
            raise _invalid()
        finish_reason = choice.get("finish_reason")
        if finish_reason == "length":
            raise ModelProviderError("OUTPUT_TRUNCATED")
        if finish_reason not in _ALLOWED_FINISH:
            raise _invalid()
        model = payload.get("model")
        if not isinstance(model, str) or model != expected_model:
            raise _invalid()
        return GenerationResult(
            text=content,
            structured=None,
            actual_model=model,
            usage=_usage(payload.get("usage")),
            stop_reason=finish_reason,
            provider_request_id=_request_id(response.headers, payload),
            latency_ms=_elapsed_ms(started),
        )

    async def generate(
        self, request: GenerationRequest, credential: DecryptedCredential
    ) -> GenerationResult:
        started = time.monotonic()
        payload = _payload(request, stream=False)
        headers = _headers(credential)
        client = self._client_for(request, credential)
        attempts = 2 if request.response_schema is not None else 1
        for attempt in range(attempts):
            try:
                response = await client.post_json(
                    "/chat/completions", payload=payload, headers=headers
                )
            except EgressError as error:
                raise from_egress(error) from None
            result = self._completion(response, request.model_name, started)
            if request.response_schema is None:
                return result
            try:
                structured = _parse_structured(result.text, request.response_schema)
            except _InvalidStructured:
                if attempt + 1 < attempts:
                    continue
                raise _invalid() from None
            return replace(result, structured=structured)
        raise _invalid()

    async def stream(
        self, request: GenerationRequest, credential: DecryptedCredential
    ) -> AsyncIterator[GenerationEvent]:
        started = time.monotonic()
        payload = _payload(request, stream=True)
        headers = _headers(credential)
        client = self._client_for(request, credential)
        text_parts: list[str] = []
        usage: dict[str, Any] = {}
        request_id: str | None = None
        actual_model: str | None = None
        finish_reason: str | None = None
        saw_done = False
        try:
            async with client.stream(
                "/chat/completions", payload=payload, headers=headers
            ) as stream:
                if stream.status_code != 200:
                    raise from_http_status(stream.status_code)
                async for frame in _iter_sse_frames(stream):
                    for data in _sse_data(frame):
                        if data == "[DONE]":
                            saw_done = True
                            continue
                        try:
                            chunk = json.loads(data, parse_constant=_reject_constant)
                        except (ValueError, TypeError):
                            raise _invalid() from None
                        if not isinstance(chunk, Mapping):
                            raise _invalid()
                        if "error" in chunk:
                            raise ModelProviderError("MODEL_UNAVAILABLE")
                        model = chunk.get("model")
                        if model is not None:
                            if not isinstance(model, str) or model != request.model_name:
                                raise _invalid()
                            actual_model = model
                        chunk_usage = chunk.get("usage")
                        if isinstance(chunk_usage, Mapping):
                            usage = _usage(chunk_usage)
                        identifier = chunk.get("id")
                        if isinstance(identifier, str) and request_id is None:
                            request_id = identifier
                        choices = chunk.get("choices")
                        if not isinstance(choices, list):
                            raise _invalid()
                        if not choices:
                            if isinstance(chunk_usage, Mapping):
                                continue
                            raise _invalid()
                        choice = choices[0]
                        if not isinstance(choice, Mapping):
                            raise _invalid()
                        delta = choice.get("delta")
                        if delta is not None and not isinstance(delta, Mapping):
                            raise _invalid()
                        content = delta.get("content") if isinstance(delta, Mapping) else None
                        if content is not None:
                            if not isinstance(content, str):
                                raise _invalid()
                            text_parts.append(content)
                            yield GenerationEvent(type="delta", text=content)
                        finish = choice.get("finish_reason")
                        if finish is not None:
                            if not isinstance(finish, str):
                                raise _invalid()
                            finish_reason = finish
        except EgressError as error:
            raise from_egress(error) from None
        if not saw_done:
            raise _invalid()
        if finish_reason == "length":
            raise ModelProviderError("OUTPUT_TRUNCATED")
        if finish_reason not in _ALLOWED_FINISH:
            raise _invalid()
        if actual_model is None or actual_model != request.model_name:
            raise _invalid()
        text = "".join(text_parts)
        structured = None
        if request.response_schema is not None:
            try:
                structured = _parse_structured(text, request.response_schema)
            except _InvalidStructured:
                raise _invalid() from None
        yield GenerationEvent(
            type="done",
            result=GenerationResult(
                text=text,
                structured=structured,
                actual_model=actual_model,
                usage=usage,
                stop_reason=finish_reason,
                provider_request_id=request_id,
                latency_ms=_elapsed_ms(started),
            ),
        )


def _pop_frame(buffer: str) -> tuple[str | None, str]:
    best: tuple[int, str] | None = None
    for separator in ("\r\n\r\n", "\n\n", "\r\r"):
        index = buffer.find(separator)
        if index != -1 and (best is None or index < best[0]):
            best = (index, separator)
    if best is None:
        return None, buffer
    index, separator = best
    return buffer[:index], buffer[index + len(separator) :]


def _sse_data(frame: str) -> list[str]:
    data: list[str] = []
    for raw_line in frame.splitlines():
        line = raw_line.rstrip("\r")
        if not line or line.startswith(":"):
            continue
        if line.startswith("data:"):
            value = line[5:]
            if value.startswith(" "):
                value = value[1:]
            data.append(value)
    return data


async def _iter_sse_frames(stream: Any) -> AsyncIterator[str]:
    decoder = codecs.getincrementaldecoder("utf-8")()
    buffer = ""
    async for chunk in stream.aiter_bytes():
        if not isinstance(chunk, (bytes, bytearray)):
            raise _invalid()
        try:
            buffer += decoder.decode(bytes(chunk))
        except UnicodeDecodeError:
            raise _invalid() from None
        while True:
            frame, buffer = _pop_frame(buffer)
            if frame is None:
                break
            if frame.strip():
                yield frame
    try:
        buffer += decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        raise _invalid() from None
    if buffer.strip():
        yield buffer


class OpenAICompatibleProbe:
    """Fixed minimal connection probe; only claims text completion capability."""

    def __init__(
        self,
        settings: Settings,
        *,
        provider: OpenAICompatibleGenerationProvider | Any | None = None,
    ) -> None:
        self.settings = settings
        self.provider = provider or OpenAICompatibleGenerationProvider(settings)

    async def probe(
        self, request: Any, credential: DecryptedCredential
    ) -> Mapping[str, bool]:
        await self.provider.generate(
            GenerationRequest(
                base_url=request.base_url,
                model_name=request.model_name,
                messages=[{"role": "user", "content": request.prompt}],
                parameters={"max_tokens": 8, "temperature": 0.0},
                purpose=getattr(request, "purpose", "chat"),
            ),
            credential,
        )
        return {"text": True, "streaming": False, "structured": False}
