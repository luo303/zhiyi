"""Pure job retry, failure and payload-safety rules without framework imports."""

import json
import math
import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

MAX_PAYLOAD_BYTES = 16 * 1024
MAX_PAYLOAD_DEPTH = 6
MAX_PAYLOAD_KEYS = 64
MAX_LIST_ITEMS = 64
MAX_STRING_LENGTH = 4096
DEFAULT_BACKOFF_CAP_SECONDS = 300
DEFAULT_JITTER_SECONDS = 5

_SAFE_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,79}")
_PAYLOAD_KEY = re.compile(r"[a-z][a-z0-9_]{0,63}")
_SENSITIVE_PARTS = {
    "password",
    "passwd",
    "secret",
    "token",
    "credential",
    "credentials",
    "cookie",
    "authorization",
    "apikey",
}
_SENSITIVE_KEYS = {
    "api_key",
    "access_key",
    "secret_key",
    "private_key",
    "session_token",
    "csrf_token",
    "set_cookie",
}
_DYNAMIC_IMPORT_KEYS = {
    "handler",
    "handlers",
    "module",
    "module_path",
    "import",
    "imports",
    "import_path",
    "callable",
    "entrypoint",
    "class",
    "function",
    "factory",
    "python_path",
}


def safe_error_code(value: object, fallback: str = "JOB_ERROR") -> str:
    """Normalize an error code to uppercase snake form or use a fixed safe fallback."""
    fallback = fallback if isinstance(fallback, str) and _SAFE_CODE.fullmatch(fallback) else "JOB_ERROR"
    if not isinstance(value, str):
        return fallback
    text = value.strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,79}", text):
        return fallback
    return text.upper()


class JobValidationError(ValueError):
    """A job definition violated a stable contract (never carries user secrets)."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class LeaseLostError(RuntimeError):
    """Raised when a worker can no longer prove ownership of its task lease."""


class JobError(Exception):
    default_code = "JOB_ERROR"

    def __init__(self, code: str | None = None, message: str | None = None) -> None:
        self.code = safe_error_code(code, self.default_code)
        super().__init__(message if message is not None else self.code)


class JobPermanentError(JobError):
    default_code = "JOB_PERMANENT_ERROR"


class JobRetryableError(JobError):
    default_code = "JOB_RETRYABLE_ERROR"


class JobCancelledError(JobError):
    default_code = "JOB_CANCELLED_ERROR"


class FailureKind(StrEnum):
    PERMANENT = "PERMANENT"
    RETRYABLE = "RETRYABLE"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True)
class FailureDecision:
    status: str
    retry_delay_seconds: float | None = None


def compute_backoff_delay(
    attempts: int,
    rng: Callable[[float, float], float] = random.uniform,
    *,
    cap: int = DEFAULT_BACKOFF_CAP_SECONDS,
    jitter: int = DEFAULT_JITTER_SECONDS,
) -> float:
    """Return min(cap, 2 ** (attempts - 1)) + injected jitter value in [0, jitter]."""
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    if cap < 0 or jitter < 0:
        raise ValueError("backoff bounds must be non-negative")
    base = float(min(cap, 1 << min(attempts - 1, 20)))
    extra = float(rng(0, jitter)) if jitter else 0.0
    if not math.isfinite(extra) or extra < 0:
        raise ValueError("invalid jitter")
    return base + min(float(jitter), extra)


def decide_failure(
    attempts: int,
    max_attempts: int,
    kind: FailureKind | str,
    rng: Callable[[float, float], float] = random.uniform,
    *,
    cap: int = DEFAULT_BACKOFF_CAP_SECONDS,
    jitter: int = DEFAULT_JITTER_SECONDS,
) -> FailureDecision:
    if attempts < 0 or max_attempts < 1:
        raise ValueError("invalid attempt counters")
    kind = FailureKind(kind)
    if kind is FailureKind.CANCELLED:
        return FailureDecision("CANCELLED")
    if kind is FailureKind.PERMANENT:
        return FailureDecision("FAILED")
    if attempts >= max_attempts:
        return FailureDecision("DEAD_LETTER")
    return FailureDecision(
        "RETRY_WAIT", compute_backoff_delay(attempts, rng, cap=cap, jitter=jitter)
    )


def _forbidden_key(key: object) -> bool:
    if not isinstance(key, str) or not _PAYLOAD_KEY.fullmatch(key):
        return True
    if key in _SENSITIVE_KEYS or key in _DYNAMIC_IMPORT_KEYS:
        return True
    if set(key.split("_")) & _SENSITIVE_PARTS:
        return True
    return key.endswith(("_api_key", "_secret", "_password", "_token", "_credential", "_cookie"))


def validate_job_payload(payload: object) -> dict[str, Any]:
    """Validate a bounded, secret-free, non-executable JSON payload object."""
    if not isinstance(payload, dict):
        raise JobValidationError("JOB_PAYLOAD_NOT_OBJECT")
    state = {"keys": 0, "items": 0}

    def visit(value: Any, depth: int) -> Any:
        if depth > MAX_PAYLOAD_DEPTH:
            raise JobValidationError("JOB_PAYLOAD_TOO_DEEP")
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, int):
            if not -(2**63) <= value <= 2**63 - 1:
                raise JobValidationError("JOB_PAYLOAD_INTEGER_RANGE")
            return value
        if isinstance(value, float):
            if not math.isfinite(value):
                raise JobValidationError("JOB_PAYLOAD_NON_FINITE")
            return value
        if isinstance(value, str):
            if len(value) > MAX_STRING_LENGTH or "\x00" in value:
                raise JobValidationError("JOB_PAYLOAD_STRING_LIMIT")
            return value
        if isinstance(value, list):
            if len(value) > MAX_LIST_ITEMS or state["items"] + len(value) > MAX_PAYLOAD_KEYS * 4:
                raise JobValidationError("JOB_PAYLOAD_LIST_LIMIT")
            state["items"] += len(value)
            return [visit(item, depth + 1) for item in value]
        if isinstance(value, dict):
            state["keys"] += len(value)
            if state["keys"] > MAX_PAYLOAD_KEYS:
                raise JobValidationError("JOB_PAYLOAD_KEY_LIMIT")
            result: dict[str, Any] = {}
            for key, item in value.items():
                if _forbidden_key(key):
                    raise JobValidationError("JOB_PAYLOAD_FORBIDDEN_KEY")
                result[key] = visit(item, depth + 1)
            return result
        raise JobValidationError("JOB_PAYLOAD_VALUE_TYPE")

    checked = visit(payload, 0)
    try:
        encoded = json.dumps(
            checked, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise JobValidationError("JOB_PAYLOAD_NOT_SERIALIZABLE") from None
    if len(encoded) > MAX_PAYLOAD_BYTES:
        raise JobValidationError("JOB_PAYLOAD_TOO_LARGE")
    return checked
