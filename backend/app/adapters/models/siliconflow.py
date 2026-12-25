"""SiliconFlow deployment Embedding adapter with strict response validation."""

import json
import math
from collections.abc import Mapping
from typing import Any

from app.adapters.models.base import EmbeddingBatch
from app.adapters.models.errors import ModelProviderError, from_egress, from_http_status
from app.adapters.network.egress import EgressError, ProviderHttpClient
from app.core.config import Settings

MAX_EMBEDDING_BATCH = 16
MAX_EMBEDDING_INPUT_CHARS = 4096


def _invalid() -> ModelProviderError:
    return ModelProviderError("MODEL_INVALID_RESPONSE")


def _request_id(headers: Mapping[str, Any], payload: Mapping[str, Any]) -> str | None:
    for name, value in headers.items():
        if str(name).lower() in {"x-request-id", "request-id"} and isinstance(value, str):
            return value
    identifier = payload.get("id")
    return identifier if isinstance(identifier, str) else None


class SiliconFlowEmbeddingProvider:
    def __init__(self, settings: Settings, *, client: Any | None = None) -> None:
        self.settings = settings
        self._client = client

    def _client_for(self) -> Any:
        if self._client is not None:
            return self._client
        return ProviderHttpClient(
            self.settings.embedding_base_url,
            self.settings,
            owner_id="embedding",
        )

    def _validate_texts(self, texts: Any) -> list[str]:
        if not isinstance(texts, list) or not texts or len(texts) > MAX_EMBEDDING_BATCH:
            raise _invalid()
        cleaned: list[str] = []
        for text in texts:
            if not isinstance(text, str) or not text.strip():
                raise _invalid()
            if len(text) > MAX_EMBEDDING_INPUT_CHARS:
                raise ModelProviderError("MODEL_CONTEXT_TOO_LONG")
            cleaned.append(text)
        return cleaned

    def _validate_vector(self, value: Any) -> list[float]:
        dimensions = self.settings.embedding_dimensions
        if not isinstance(value, list) or len(value) != dimensions:
            raise _invalid()
        vector: list[float] = []
        for item in value:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise _invalid()
            number = float(item)
            if not math.isfinite(number):
                raise _invalid()
            vector.append(number)
        norm = math.sqrt(sum(item * item for item in vector))
        if not math.isfinite(norm) or norm <= 0.0:
            raise _invalid()
        return [item / norm for item in vector]

    def _parse_response(self, response: Any, expected_count: int) -> EmbeddingBatch:
        if response.status_code != 200:
            raise from_http_status(response.status_code, response.body)
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise _invalid() from None
        if not isinstance(payload, Mapping):
            raise _invalid()
        expected_model = self.settings.embedding_model
        model = payload.get("model")
        if not isinstance(model, str) or model != expected_model:
            raise _invalid()
        items = payload.get("data")
        if not isinstance(items, list) or len(items) != expected_count:
            raise _invalid()
        vectors: list[list[float]] = []
        for expected_index, item in enumerate(items):
            if not isinstance(item, Mapping):
                raise _invalid()
            index = item.get("index")
            if isinstance(index, bool) or not isinstance(index, int) or index != expected_index:
                raise _invalid()
            if "model" in item and item["model"] != expected_model:
                raise _invalid()
            vectors.append(self._validate_vector(item.get("embedding")))
        usage = payload.get("usage")
        usage_map = (
            {str(key): value for key, value in usage.items()}
            if isinstance(usage, Mapping)
            else {}
        )
        model_version = payload.get("model_version")
        return EmbeddingBatch(
            vectors=vectors,
            actual_model=model,
            dimensions=self.settings.embedding_dimensions,
            usage=usage_map,
            provider_request_id=_request_id(response.headers, payload),
            model_version=model_version if isinstance(model_version, str) else None,
        )

    async def embed(self, texts: list[str], *, purpose: str) -> EmbeddingBatch:
        if not isinstance(purpose, str) or not purpose:
            raise _invalid()
        cleaned = self._validate_texts(texts)
        api_key = self.settings.siliconflow_api_key
        if api_key is None or not api_key.get_secret_value():
            raise ModelProviderError("MODEL_AUTH_FAILED")
        headers = {
            "Authorization": f"Bearer {api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        body = {"model": self.settings.embedding_model, "input": cleaned}
        try:
            response = await self._client_for().post_json(
                "/embeddings", payload=body, headers=headers
            )
        except EgressError as error:
            raise from_egress(error) from None
        return self._parse_response(response, len(cleaned))
