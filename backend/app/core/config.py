from functools import lru_cache
from typing import Any

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "知忆 API"
    log_level: str = "INFO"
    app_secret_key: SecretStr = Field(min_length=32)
    access_token_expire_minutes: int = Field(default=7 * 24 * 60, ge=1)
    max_upload_bytes: int = Field(default=50 * 1024 * 1024, ge=1)

    postgres_host: str = "127.0.0.1"
    zhiyi_pg_port: int = 15432
    postgres_db: str = "zhiyi"
    postgres_user: str = "zhiyi"
    postgres_password: SecretStr

    elasticsearch_host: str = "127.0.0.1"
    zhiyi_es_port: int = 19200
    elasticsearch_user: str = "elastic"
    elasticsearch_password: SecretStr
    elasticsearch_index_prefix: str = "zhiyi"

    minio_host: str = "127.0.0.1"
    zhiyi_minio_api_port: int = 19000
    minio_access_key: SecretStr
    minio_secret_key: SecretStr
    minio_bucket: str = "zhiyi-dev-documents"

    embedding_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_model: str = "BAAI/bge-m3"
    embedding_dimensions: int = Field(default=1024, ge=1)
    embedding_api_key: SecretStr
    embedding_batch_size: int = Field(default=16, ge=1, le=128)

    vision_enabled: bool = True
    vision_max_concurrency: int = Field(default=2, ge=1, le=8)
    vision_timeout_seconds: int = Field(default=90, ge=1, le=600)
    vision_max_retries: int = Field(default=1, ge=0, le=3)
    vision_max_tokens: int = Field(default=4096, ge=128, le=32768)
    vision_max_calls_per_document: int = Field(default=100, ge=1, le=2000)
    vision_image_max_edge: int = Field(default=2048, ge=512, le=4096)
    pdf_render_dpi: int = Field(default=180, ge=72, le=300)
    libreoffice_path: str = ""

    retrieval_candidate_k: int = Field(default=20, ge=1, le=100)
    retrieval_top_k: int = Field(default=8, ge=1, le=50)
    chat_history_messages: int = Field(default=10, ge=0, le=50)
    llm_max_tokens: int = Field(default=8192, ge=64, le=32768)
    llm_max_continuations: int = Field(default=3, ge=0, le=8)

    # Course agent tool loop budgets.
    agent_native_tools: bool = True
    agent_max_tool_rounds: int = Field(default=12, ge=1, le=50)
    agent_max_tool_calls: int = Field(default=40, ge=1, le=200)
    agent_tool_context_chars: int = Field(default=90000, ge=8000, le=400000)
    agent_max_registry_size: int = Field(default=200, ge=10, le=1000)

    @property
    def postgres_conninfo(self) -> dict[str, Any]:
        return {
            "host": self.postgres_host,
            "port": self.zhiyi_pg_port,
            "dbname": self.postgres_db,
            "user": self.postgres_user,
            "password": self.postgres_password.get_secret_value(),
        }

    @property
    def postgres_admin_conninfo(self) -> dict[str, Any]:
        info = self.postgres_conninfo
        info["dbname"] = "postgres"
        return info

    @property
    def elasticsearch_url(self) -> str:
        return f"http://{self.elasticsearch_host}:{self.zhiyi_es_port}"

    @property
    def minio_endpoint(self) -> str:
        return f"{self.minio_host}:{self.zhiyi_minio_api_port}"

    @property
    def chunks_index(self) -> str:
        prefix = self.elasticsearch_index_prefix.strip() or "zhiyi"
        return f"{prefix}_chunks"

    @property
    def embedding_endpoint(self) -> str:
        return self.embedding_base_url.rstrip("/") + "/embeddings"


@lru_cache
def get_settings() -> Settings:
    return Settings()
