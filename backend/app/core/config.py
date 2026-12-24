from functools import lru_cache
from typing import Any, Literal

from pydantic import Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigurationError(RuntimeError):
    """A safe startup error that excludes submitted configuration values."""


def _safe_validation_error(error: ValidationError) -> ConfigurationError:
    fields = ", ".join(
        str(item.get("loc", ("configuration",))[-1]) for item in error.errors()
    )
    return ConfigurationError(f"Invalid deployment configuration: {fields}.")


class Settings(BaseSettings):
    """Deployment-only settings; user BYOK profiles are stored separately."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="forbid", frozen=True
    )

    app_env: Literal["development", "test", "production"] = "development"
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8000, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    zhi_yi_pg_port: int = Field(
        default=15432, ge=1, le=65535, alias="ZHIYI_PG_PORT"
    )
    zhi_yi_es_port: int = Field(
        default=19200, ge=1, le=65535, alias="ZHIYI_ES_PORT"
    )
    zhi_yi_minio_api_port: int = Field(
        default=19000, ge=1, le=65535, alias="ZHIYI_MINIO_API_PORT"
    )
    zhi_yi_minio_console_port: int = Field(
        default=19001, ge=1, le=65535, alias="ZHIYI_MINIO_CONSOLE_PORT"
    )

    cursor_hmac_secret: SecretStr = Field(min_length=32)
    model_credential_master_key: SecretStr | None = Field(default=None, min_length=32)
    siliconflow_api_key: SecretStr | None = None
    embedding_provider: Literal["siliconflow"] = "siliconflow"
    embedding_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_model: Literal["BAAI/bge-m3"] = "BAAI/bge-m3"
    embedding_dimensions: Literal[1024] = 1024
    allow_private_model_endpoints: bool = False

    def __init__(self, /, **values: Any) -> None:
        try:
            super().__init__(**values)
        except ValidationError as error:
            raise _safe_validation_error(error) from None

    @model_validator(mode="after")
    def validate_required_keys(self) -> "Settings":
        if self.app_env != "test" and self.model_credential_master_key is None:
            raise ConfigurationError("MODEL_CREDENTIAL_MASTER_KEY must be configured.")
        return self


@lru_cache
def get_settings() -> Settings:
    return load_settings_or_raise()


def load_settings_or_raise() -> Settings:
    return Settings()
