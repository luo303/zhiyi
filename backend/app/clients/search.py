from typing import Any

from elasticsearch import Elasticsearch, helpers
from elasticsearch.exceptions import NotFoundError

from app.core.config import get_settings

SOURCE_FIELDS = [
    "course_id",
    "document_id",
    "document_title",
    "locator",
    "page",
    "slide",
    "content",
]
RRF_K = 60


class SearchError(RuntimeError):
    """Safe search/index error."""


def _client() -> Elasticsearch:
    settings = get_settings()
    return Elasticsearch(
        hosts=[settings.elasticsearch_url],
        basic_auth=(
            settings.elasticsearch_user,
            settings.elasticsearch_password.get_secret_value(),
        ),
        request_timeout=30,
    )


def ensure_index() -> None:
    settings = get_settings()
    index = settings.chunks_index
    client = _client()
    try:
        if client.indices.exists(index=index):
            mapping = client.indices.get_mapping(index=index)
            properties = mapping[index].get("mappings", {}).get("properties", {})
            embedding = properties.get("embedding", {})
            if embedding.get("dims") != settings.embedding_dimensions:
                raise SearchError("Elasticsearch 索引向量维度与当前配置不一致，需要重建索引")
            content = properties.get("content", {})
            if (
                content.get("analyzer") != "ik_max_word"
                or content.get("search_analyzer") != "ik_smart"
            ):
                raise SearchError("Elasticsearch 索引中文分词配置与当前 IK 配置不一致，需要重建索引")
            return
        client.indices.create(
            index=index,
            settings={"number_of_shards": 1, "number_of_replicas": 0},
            mappings={
                "properties": {
                    "course_id": {"type": "long"},
                    "document_id": {"type": "long"},
                    "document_title": {"type": "keyword"},
                    "locator": {"type": "keyword"},
                    "page": {"type": "integer"},
                    "slide": {"type": "integer"},
                    "content": {
                        "type": "text",
                        "analyzer": "ik_max_word",
                        "search_analyzer": "ik_smart",
                    },
                    "embedding": {
                        "type": "dense_vector",
                        "dims": settings.embedding_dimensions,
                        "index": True,
                        "similarity": "cosine",
                    },
                }
            },
        )
    except SearchError:
        raise
    except Exception as exc:
        raise SearchError("Elasticsearch 索引初始化失败") from exc


def delete_document_chunks(document_id: int) -> None:
    settings = get_settings()
    client = _client()
    try:
        result = client.delete_by_query(
            index=settings.chunks_index,
            query={"term": {"document_id": document_id}},
            refresh=True,
            conflicts="proceed",
        )
        if result.get("timed_out") or result.get("failures") or result.get("version_conflicts"):
            raise SearchError("Elasticsearch 索引清理未完成")
    except NotFoundError:
        return
    except Exception as exc:
        raise SearchError("清理 Elasticsearch 旧索引失败") from exc


def index_chunks(chunks: list[dict[str, Any]]) -> None:
    if not chunks:
        return
    settings = get_settings()
    client = _client()
    actions = []
    for chunk in chunks:
        actions.append(
            {
                "_index": settings.chunks_index,
                "_id": str(chunk["chunk_id"]),
                "_source": {
                    "course_id": chunk["course_id"],
                    "document_id": chunk["document_id"],
                    "document_title": chunk["document_title"],
                    "locator": chunk["locator"],
                    "page": chunk.get("page"),
                    "slide": chunk.get("slide"),
                    "content": chunk["content"],
                    "embedding": chunk["embedding"],
                },
            }
        )
    try:
        helpers.bulk(client, actions)
        client.indices.refresh(index=settings.chunks_index)
    except Exception as exc:
        raise SearchError("写入 Elasticsearch 索引失败") from exc


def _fused_hits(response: dict[str, Any]) -> list[dict[str, Any]]:
    hits = response.get("hits", {}).get("hits", [])
    return hits if isinstance(hits, list) else []


def search_hybrid(
    *,
    course_id: int,
    query_text: str,
    query_vector: list[float],
    document_ids: list[int],
    candidate_k: int,
    top_k: int,
) -> list[dict[str, Any]]:
    """BM25 + dense vector recall, fused with RRF; returns top_k contexts."""
    if not document_ids:
        return []
    settings = get_settings()
    client = _client()
    index = settings.chunks_index
    filters = [
        {"term": {"course_id": course_id}},
        {"terms": {"document_id": document_ids}},
    ]
    try:
        bm25_response = client.search(
            index=index,
            query={
                "bool": {
                    "filter": filters,
                    "must": [{"match": {"content": {"query": query_text}}}],
                }
            },
            size=candidate_k,
            source=SOURCE_FIELDS,
        )
        knn_response = client.search(
            index=index,
            knn={
                "field": "embedding",
                "query_vector": query_vector,
                "k": candidate_k,
                "num_candidates": max(50, candidate_k * 3),
                "filter": {"bool": {"filter": filters}},
            },
            size=candidate_k,
            source=SOURCE_FIELDS,
        )
    except NotFoundError:
        return []
    except Exception as exc:
        raise SearchError("Elasticsearch 检索失败") from exc

    fused: dict[str, dict[str, Any]] = {}
    for rank, hit in enumerate(_fused_hits(bm25_response), start=1):
        identifier = str(hit["_id"])
        entry = fused.setdefault(
            identifier,
            {"id": identifier, "source": hit.get("_source", {}), "rrf": 0.0, "vector_rank": None},
        )
        entry["rrf"] += 1.0 / (RRF_K + rank)
    for rank, hit in enumerate(_fused_hits(knn_response), start=1):
        identifier = str(hit["_id"])
        entry = fused.setdefault(
            identifier,
            {"id": identifier, "source": hit.get("_source", {}), "rrf": 0.0, "vector_rank": None},
        )
        entry["rrf"] += 1.0 / (RRF_K + rank)
        entry["vector_rank"] = rank
    ranked = sorted(fused.values(), key=lambda item: (-item["rrf"], item["id"]))[:top_k]
    contexts: list[dict[str, Any]] = []
    for item in ranked:
        source = item["source"]
        try:
            chunk_id = int(item["id"])
        except (TypeError, ValueError):
            continue
        contexts.append(
            {
                "chunk_id": chunk_id,
                "course_id": source.get("course_id"),
                "document_id": source.get("document_id"),
                "document_title": source.get("document_title") or "",
                "locator": source.get("locator") or "",
                "content": source.get("content") or "",
                "page": source.get("page"),
                "slide": source.get("slide"),
                "score": item["rrf"],
            }
        )
    return contexts
