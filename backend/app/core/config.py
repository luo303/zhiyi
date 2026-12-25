from functools import lru_cache
from typing import Any, Literal
from urllib.parse import urlsplit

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
    session_days: int = Field(default=7, ge=1, le=30)
    auth_origins: tuple[str, ...] = (
        "http://localhost:5173", "http://127.0.0.1:5173",
        "http://localhost:8000", "http://127.0.0.1:8000",
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # Durable job/worker policy; all retry and lease constants live in settings.
    job_lease_seconds: int = Field(default=60, ge=1, le=3600)
    job_heartbeat_seconds: int = Field(default=20, ge=1, le=3600)
    job_max_attempts: int = Field(default=5, ge=1, le=100)
    job_backoff_cap_seconds: int = Field(default=300, ge=1, le=3600)
    job_backoff_jitter_seconds: int = Field(default=5, ge=0, le=60)
    worker_poll_seconds: float = Field(default=1.0, gt=0, le=60)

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

    compose_project: str = "zhiyi-dev"
    postgres_host: str = "127.0.0.1"
    postgres_db: str = "zhiyi"
    postgres_user: str = "zhiyi"
    postgres_password: SecretStr
    postgres_admin_user: str = "zhiyi"
    postgres_admin_password: SecretStr | None = None
    elasticsearch_host: str = "127.0.0.1"
    elasticsearch_user: str = "elastic"
    elasticsearch_password: SecretStr
    elasticsearch_index_prefix: str = "zhiyi"
    # Shared with Compose for the ES image selector; the application does not
    # open a connection with this value, but accepts an ignored local override
    # in the same .env file.
    elasticsearch_image: str = (
        "docker.elastic.co/elasticsearch/elasticsearch:8.15.3"
        "@sha256:01c1732062b4a846c5ca687b0094b89bad0bfed00c6d71626db32fb8f3131a78"
    )
    minio_host: str = "127.0.0.1"
    minio_access_key: SecretStr
    minio_secret_key: SecretStr
    minio_bucket: str = "zhiyi-dev-documents"

    @property
    def sync_database_url(self) -> str:
        from sqlalchemy import URL

        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.zhi_yi_pg_port,
            database=self.postgres_db,
        ).render_as_string(hide_password=False)

    @property
    def admin_database_url(self) -> str:
        from sqlalchemy import URL

        password = self.postgres_admin_password or self.postgres_password
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_admin_user,
            password=password.get_secret_value(),
            host=self.postgres_host,
            port=self.zhi_yi_pg_port,
            database="postgres",
        ).render_as_string(hide_password=False)

    @property
    def elasticsearch_url(self) -> str:
        return f"http://{self.elasticsearch_host}:{self.zhi_yi_es_port}"

    @property
    def minio_endpoint(self) -> str:
        return f"{self.minio_host}:{self.zhi_yi_minio_api_port}"

    cursor_hmac_secret: SecretStr = Field(min_length=32)
    model_credential_master_key: SecretStr | None = Field(default=None, min_length=32)
    siliconflow_api_key: SecretStr | None = None
    embedding_provider: Literal["siliconflow"] = "siliconflow"
    embedding_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_model: Literal["BAAI/bge-m3"] = "BAAI/bge-m3"
    embedding_dimensions: int = Field(default=1024, ge=1024, le=1024)
    allow_private_model_endpoints: bool = False

    # Outbound model-provider limits and timeouts. Values are deployment-wide
    # bounds; per-user concurrency and request rate are enforced in memory.
    model_connect_timeout_seconds: float = Field(default=3.0, gt=0, le=30)
    model_read_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    model_total_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    model_max_response_bytes: int = Field(default=262144, ge=1024, le=4 * 1024 * 1024)
    model_max_stream_bytes: int = Field(default=1048576, ge=1024, le=8 * 1024 * 1024)
    model_max_concurrent_per_user: int = Field(default=2, ge=1, le=16)
    model_max_requests_per_minute: int = Field(default=30, ge=1, le=600)
    model_max_retries: int = Field(default=1, ge=0, le=3)

    # Document upload limits and staging policy (F05). Staging lives in a
    # controlled directory; raw file names are never used as object paths.
    document_max_bytes: int = Field(default=50 * 1024 * 1024, ge=1, le=50 * 1024 * 1024)
    document_max_files: int = Field(default=20, ge=1, le=20)
    document_temp_dir: str | None = None
    document_presign_seconds: int = Field(default=300, ge=30, le=3600)
    # Pending upload idempotency snapshot replay window before a stale request can
    # be taken over by a repeated idempotent request (F00/F05).
    idempotency_pending_ttl_seconds: int = Field(default=300, ge=30, le=3600)

    def __init__(self, /, **values: Any) -> None:
        try:
            super().__init__(**values)
        except ValidationError as error:
            raise _safe_validation_error(error) from None

    @model_validator(mode="after")
    def validate_required_keys(self) -> "Settings":
        if self.app_env != "test" and self.model_credential_master_key is None:
            raise ConfigurationError("MODEL_CREDENTIAL_MASTER_KEY must be configured.")
        if not self.auth_origins:
            raise ConfigurationError("AUTH_ORIGINS is required.")
        if self.job_heartbeat_seconds >= self.job_lease_seconds:
            raise ConfigurationError(
                "JOB_HEARTBEAT_SECONDS must be less than JOB_LEASE_SECONDS."
            )
        if self.model_total_timeout_seconds < max(
            self.model_connect_timeout_seconds, self.model_read_timeout_seconds
        ):
            raise ConfigurationError(
                "MODEL_TOTAL_TIMEOUT_SECONDS must be at least connect/read timeouts."
            )
        for origin in self.auth_origins:
            url = urlsplit(origin)
            if self.app_env == "production" and url.scheme != "https":
                raise ConfigurationError("Production AUTH_ORIGINS requires HTTPS.")
            if (url.scheme not in {"https", "http"} or not url.hostname or url.username is not None
                    or "*" in origin or origin != f"{url.scheme}://{url.netloc}"):
                raise ConfigurationError("Invalid AUTH_ORIGINS.")
        return self


@lru_cache
def get_settings() -> Settings:
    return load_settings_or_raise()


def load_settings_or_raise() -> Settings:
    return Settings()
