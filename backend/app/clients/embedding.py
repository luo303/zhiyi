import json
import math
from collections.abc import Sequence

import httpx2

from app.core.config import get_settings


class EmbeddingError(RuntimeError):
    """Safe embedding provider/configuration error."""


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
    prefix = f"Embedding 服务返回错误（HTTP {status_code}）"
    return f"{prefix}：{detail}" if detail else prefix


def embed_texts(texts: Sequence[str]) -> list[list[float]]:
    settings = get_settings()
    if not texts:
        return []
    if any(not isinstance(text, str) or not text.strip() for text in texts):
        raise EmbeddingError("待向量化文本不能为空")
    if not settings.embedding_api_key.get_secret_value().strip():
        raise EmbeddingError("平台未配置 EMBEDDING_API_KEY")
    headers = {
        "Authorization": f"Bearer {settings.embedding_api_key.get_secret_value()}",
        "Content-Type": "application/json",
    }
    timeout = httpx2.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
    vectors: list[list[float]] = []
    try:
        with httpx2.Client(timeout=timeout) as client:
            for start in range(0, len(texts), settings.embedding_batch_size):
                batch = list(texts[start : start + settings.embedding_batch_size])
                try:
                    response = client.post(
                        settings.embedding_endpoint,
                        headers=headers,
                        json={
                            "model": settings.embedding_model,
                            "input": batch,
                            "encoding_format": "float",
                        },
                    )
                except httpx2.HTTPError as exc:
                    raise EmbeddingError("无法连接 Embedding 服务") from exc
                if response.status_code >= 400:
                    raise EmbeddingError(_provider_error(response.status_code, response.content))
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise EmbeddingError("Embedding 服务返回了无法解析的数据") from exc
                if payload.get("model") and payload.get("model") != settings.embedding_model:
                    raise EmbeddingError("Embedding 服务返回的模型与配置不一致")
                items = payload.get("data")
                if not isinstance(items, list) or len(items) != len(batch):
                    raise EmbeddingError("Embedding 服务返回的数据数量不正确")
                try:
                    items = sorted(items, key=lambda item: int(item.get("index", 0)))
                except (AttributeError, TypeError, ValueError) as exc:
                    raise EmbeddingError("Embedding 服务返回的数据结构不正确") from exc
                for item in items:
                    vector = item.get("embedding") if isinstance(item, dict) else None
                    if not isinstance(vector, list) or len(vector) != settings.embedding_dimensions:
                        raise EmbeddingError(
                            f"Embedding 维度不符合预期（期望 {settings.embedding_dimensions} 维）"
                        )
                    try:
                        cleaned = [float(value) for value in vector]
                    except (TypeError, ValueError) as exc:
                        raise EmbeddingError("Embedding 返回了非数值向量") from exc
                    if any(not math.isfinite(value) for value in cleaned):
                        raise EmbeddingError("Embedding 返回了非法数值")
                    vectors.append(cleaned)
    except EmbeddingError:
        raise
    if len(vectors) != len(texts):
        raise EmbeddingError("Embedding 返回数量与输入不一致")
    return vectors


def embed_query(text: str) -> list[float]:
    return embed_texts([text])[0]
