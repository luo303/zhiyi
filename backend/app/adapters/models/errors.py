"""Stable model-provider error mapping; messages never carry upstream details."""

import json
from typing import Any

from app.adapters.network.egress import EgressError
from app.domain.models import MODEL_ERROR_CODES, ModelProviderError

__all__ = [
    "MODEL_ERROR_CODES",
    "ModelProviderError",
    "from_egress",
    "from_http_status",
]

_CONTEXT_HINTS = (
    "context_length_exceeded",
    "context length",
    "maximum context",
    "too many tokens",
    "too long",
)


def _context_too_long(body: bytes) -> bool:
    if not body:
        return False
    try:
        payload: Any = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    candidates = []
    error = payload.get("error")
    if isinstance(error, dict):
        candidates.extend(
            value
            for key in ("code", "type", "message")
            if isinstance((value := error.get(key)), str)
        )
    elif isinstance(error, str):
        candidates.append(error)
    if isinstance((message := payload.get("message")), str):
        candidates.append(message)
    text = " ".join(candidates).lower()
    return any(hint in text for hint in _CONTEXT_HINTS)


def from_egress(error: EgressError) -> ModelProviderError:
    mapping = {
        "TIMEOUT": "MODEL_TIMEOUT",
        "RATE_LIMITED": "MODEL_RATE_LIMITED",
        "RESPONSE_TOO_LARGE": "MODEL_INVALID_RESPONSE",
        "TLS_ERROR": "MODEL_UNAVAILABLE",
    }
    return ModelProviderError(mapping.get(error.code, "MODEL_UNAVAILABLE"))


def from_http_status(status_code: int, body: bytes = b"") -> ModelProviderError:
    if status_code in (401, 403):
        return ModelProviderError("MODEL_AUTH_FAILED")
    if status_code == 429:
        return ModelProviderError("MODEL_RATE_LIMITED")
    if status_code in (400, 422):
        if _context_too_long(body):
            return ModelProviderError("MODEL_CONTEXT_TOO_LONG")
        return ModelProviderError("MODEL_INVALID_RESPONSE")
    if status_code == 408:
        return ModelProviderError("MODEL_TIMEOUT")
    if 500 <= status_code <= 599:
        return ModelProviderError("MODEL_UNAVAILABLE")
    return ModelProviderError("MODEL_INVALID_RESPONSE")
