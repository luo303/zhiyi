"""Pure model-profile rules: parameter whitelist, fingerprint and profile selection."""

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

MAX_TEMPERATURE = 2.0
MAX_TOP_P = 1.0
MAX_TOKENS = 8192
ALLOWED_PARAMETERS = frozenset({"temperature", "max_tokens", "top_p"})


class ModelPurpose(StrEnum):
    CHAT = "chat"
    LEARNING = "learning"
    EMBEDDING = "embedding"


class ModelProfileStatus(StrEnum):
    UNVERIFIED = "UNVERIFIED"
    AVAILABLE = "AVAILABLE"
    FAILED = "FAILED"


class ModelProtocol(StrEnum):
    OPENAI_CHAT_COMPLETIONS = "openai_chat_completions"
    SILICONFLOW_EMBEDDING = "siliconflow_embedding"


class ParameterValidationError(ValueError):
    """Requested generation parameter is outside the bounded whitelist."""


class ModelProfileUnavailable(RuntimeError):
    """Model profile is missing, deleted, revoked or at a stale version."""

    def __init__(self, code: str = "GENERATION_PROFILE_REQUIRED") -> None:
        self.code = code
        super().__init__(code)


MODEL_ERROR_CODES = frozenset(
    {
        "MODEL_AUTH_FAILED",
        "MODEL_RATE_LIMITED",
        "MODEL_TIMEOUT",
        "MODEL_UNAVAILABLE",
        "MODEL_INVALID_RESPONSE",
        "MODEL_CONTEXT_TOO_LONG",
        "MODEL_UNSUPPORTED_CAPABILITY",
        "OUTPUT_TRUNCATED",
    }
)


class ModelProviderError(RuntimeError):
    """Safe provider failure carrying only one stable MODEL_* code."""

    def __init__(self, code: str) -> None:
        self.code = code if code in MODEL_ERROR_CODES else "MODEL_UNAVAILABLE"
        super().__init__(self.code)


@dataclass(frozen=True)
class ModelProfile:
    id: UUID
    owner_id: UUID | None
    purpose: str
    display_name: str
    protocol: str
    base_url: str
    model_name: str
    parameters: Mapping[str, Any]
    status: str
    is_default: bool
    capabilities: Mapping[str, Any]
    last_verified_at: datetime | None
    last_error_code: str | None
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime


def normalize_parameters(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ParameterValidationError("parameters must be an object")
    unknown = set(raw) - ALLOWED_PARAMETERS
    if unknown:
        raise ParameterValidationError("unsupported generation parameter")
    normalized: dict[str, Any] = {}
    for key in ("temperature", "max_tokens", "top_p"):
        if key not in raw:
            continue
        value = raw[key]
        if isinstance(value, bool):
            raise ParameterValidationError(f"invalid {key}")
        if key == "max_tokens":
            if not isinstance(value, int) or not 1 <= value <= MAX_TOKENS:
                raise ParameterValidationError("invalid max_tokens")
            normalized[key] = value
        else:
            if not isinstance(value, (int, float)):
                raise ParameterValidationError(f"invalid {key}")
            number = float(value)
            cap = MAX_TEMPERATURE if key == "temperature" else MAX_TOP_P
            if not math.isfinite(number) or not 0.0 <= number <= cap:
                raise ParameterValidationError(f"invalid {key}")
            normalized[key] = number
    return normalized


def model_profile_fingerprint(profile: ModelProfile) -> str:
    """Irreversible fingerprint of non-secret configuration identity."""
    canonical = {
        "id": str(profile.id),
        "owner_id": str(profile.owner_id) if profile.owner_id is not None else None,
        "purpose": str(profile.purpose),
        "protocol": str(profile.protocol),
        "base_url": profile.base_url,
        "model_name": profile.model_name,
        "parameters": normalize_parameters(profile.parameters),
    }
    payload = json.dumps(
        canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(b"zhiyi/model-profile-fingerprint/v1\x00" + payload).hexdigest()


def _recency_key(profile: ModelProfile) -> tuple[float, str]:
    updated = profile.updated_at or datetime.min.replace(tzinfo=UTC)
    return (updated.timestamp(), str(profile.id))


def select_learning_profile(
    profiles: list[ModelProfile], owner_id: UUID | None = None
) -> ModelProfile | None:
    """Prefer the newest active learning profile, then the default chat profile."""
    active = [
        profile
        for profile in profiles
        if profile.deleted_at is None
        and profile.owner_id is not None
        and (owner_id is None or profile.owner_id == owner_id)
        and profile.purpose != ModelPurpose.EMBEDDING
    ]
    learning = [
        profile for profile in active if profile.purpose == ModelPurpose.LEARNING
    ]
    if learning:
        return max(learning, key=_recency_key)
    defaults = [
        profile
        for profile in active
        if profile.purpose == ModelPurpose.CHAT and profile.is_default
    ]
    if defaults:
        return max(defaults, key=_recency_key)
    return None
