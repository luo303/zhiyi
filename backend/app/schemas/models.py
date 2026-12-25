"""Public DTOs for user BYOK model profiles; secrets exist only in write requests."""

from datetime import datetime
from typing import Annotated, Any, Self
from uuid import UUID

from pydantic import Field, SecretStr, StringConstraints, field_validator, model_validator

from app.domain.models import (
    ModelProfileStatus,
    ModelProtocol,
    ModelPurpose,
    ParameterValidationError,
    normalize_parameters,
)
from app.schemas.common import CamelModel

DisplayName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=100,
        pattern=r"^[^\x00-\x1f\x7f]+$",
    ),
]
ModelName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=200,
        pattern=r"^[^\x00-\x1f\x7f]+$",
    ),
]
BaseUrl = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=2048,
        pattern=r"^[^\x00-\x1f\x7f\s]+$",
    ),
]
ApiKey = Annotated[SecretStr, Field(min_length=1, max_length=4096)]


def _validate_secret(value: SecretStr) -> SecretStr:
    raw = value.get_secret_value()
    if not raw or len(raw) > 4096:
        raise ValueError("invalid api_key length")
    if any(ord(char) < 33 or ord(char) == 127 for char in raw):
        raise ValueError("invalid api_key characters")
    return value


def _validate_parameters(raw: dict[str, Any]) -> dict[str, Any]:
    try:
        return normalize_parameters(raw)
    except ParameterValidationError as error:
        raise ValueError(str(error)) from None


class ModelProfileCreate(CamelModel):
    display_name: DisplayName
    purpose: Annotated[ModelPurpose, Field(strict=False)] = ModelPurpose.CHAT
    protocol: Annotated[ModelProtocol, Field(strict=False)] = (
        ModelProtocol.OPENAI_CHAT_COMPLETIONS
    )
    base_url: BaseUrl
    api_key: ApiKey
    model_name: ModelName
    parameters: dict[str, Any] = Field(default_factory=dict)
    is_default: bool = False

    _check_secret = field_validator("api_key")(_validate_secret)
    _check_parameters = field_validator("parameters")(_validate_parameters)

    @model_validator(mode="after")
    def check_profile_kind(self) -> Self:
        if self.purpose not in {ModelPurpose.CHAT, ModelPurpose.LEARNING}:
            raise ValueError("unsupported user profile purpose")
        if self.protocol != ModelProtocol.OPENAI_CHAT_COMPLETIONS:
            raise ValueError("unsupported user profile protocol")
        if self.is_default and self.purpose != ModelPurpose.CHAT:
            raise ValueError("only chat profiles can be default")
        return self


class ModelTestRequest(CamelModel):
    display_name: DisplayName | None = None
    purpose: Annotated[ModelPurpose, Field(strict=False)] = ModelPurpose.CHAT
    protocol: Annotated[ModelProtocol, Field(strict=False)] = (
        ModelProtocol.OPENAI_CHAT_COMPLETIONS
    )
    base_url: BaseUrl
    api_key: ApiKey
    model_name: ModelName
    parameters: dict[str, Any] = Field(default_factory=dict)

    _check_secret = field_validator("api_key")(_validate_secret)
    _check_parameters = field_validator("parameters")(_validate_parameters)

    @model_validator(mode="after")
    def check_profile_kind(self) -> Self:
        if self.purpose not in {ModelPurpose.CHAT, ModelPurpose.LEARNING}:
            raise ValueError("unsupported user profile purpose")
        if self.protocol != ModelProtocol.OPENAI_CHAT_COMPLETIONS:
            raise ValueError("unsupported user profile protocol")
        return self


class ModelProfileUpdate(CamelModel):
    version: int = Field(ge=1, le=2147483647)
    display_name: DisplayName | None = None
    base_url: BaseUrl | None = None
    api_key: ApiKey | None = None
    model_name: ModelName | None = None
    parameters: dict[str, Any] | None = None
    is_default: bool | None = None

    @field_validator("parameters")
    @classmethod
    def check_parameters(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None:
            return _validate_parameters(value)
        return value

    @field_validator("api_key")
    @classmethod
    def check_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            return _validate_secret(value)
        return value

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        supplied = self.model_fields_set - {"version"}
        if not supplied:
            raise ValueError("missing changes")
        for field in supplied:
            if getattr(self, field) is None:
                raise ValueError("update field cannot be null")
        return self


class ModelCapabilities(CamelModel):
    text: bool = False
    streaming: bool = False
    structured: bool = False


class ModelProfileView(CamelModel):
    id: UUID
    purpose: ModelPurpose
    display_name: str
    protocol: ModelProtocol
    base_url: str
    model_name: str
    parameters: dict[str, Any]
    status: ModelProfileStatus
    is_default: bool
    capabilities: ModelCapabilities
    credential_configured: bool
    fingerprint: str
    last_verified_at: datetime | None
    last_error_code: str | None
    version: int
    created_at: datetime
    updated_at: datetime


class ModelTestResult(CamelModel):
    status: ModelProfileStatus
    capabilities: ModelCapabilities
    fingerprint: str
    last_verified_at: datetime | None
    last_error_code: str | None
