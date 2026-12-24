from typing import Any
from uuid import uuid4

from elasticsearch import Elasticsearch

from app.core.config import Settings


def elasticsearch_client(settings: Settings) -> Elasticsearch:
    return Elasticsearch(
        settings.elasticsearch_url,
        basic_auth=(
            settings.elasticsearch_user,
            settings.elasticsearch_password.get_secret_value(),
        ),
        request_timeout=3,
        max_retries=0,
        verify_certs=False,
    )


def probe_elasticsearch(settings: Settings) -> None:
    with elasticsearch_client(settings) as client:
        client.info()


def probe_elasticsearch_capabilities(settings: Settings) -> dict[str, Any]:
    name = f"{settings.elasticsearch_index_prefix}-probe-{uuid4().hex}"
    alias = f"{name}-alias"
    with elasticsearch_client(settings) as client:
        version = client.info()["version"]["number"]
        client.indices.create(
            index=name,
            mappings={
                "properties": {
                    "content": {"type": "text"},
                    "embedding": {
                        "type": "dense_vector", "dims": 1024,
                        "index": True, "similarity": "cosine",
                    },
                }
            },
        )
        try:
            operations = []
            for number in range(2):
                vector = [0.0] * 1024
                vector[number] = 1.0
                operations.extend([
                    {"index": {"_index": name, "_id": str(number)}},
                    {"content": "probe", "embedding": vector},
                ])
            result = client.bulk(operations=operations, refresh=True)
            if result["errors"]:
                raise RuntimeError("Elasticsearch capability bulk failed.")
            client.indices.put_alias(index=name, name=alias)
            hits = client.search(
                index=alias,
                knn={
                    "field": "embedding",
                    "query_vector": [1.0] + [0.0] * 1023,
                    "k": 1, "num_candidates": 10,
                },
            )["hits"]["hits"]
        finally:
            # Deleting the concrete index also removes its alias, even on failure.
            client.options(ignore_status=[404]).indices.delete(index=name)
        return {
            "version": version, "authenticated": True, "dimensions": 1024,
            "bulk_alias_knn": len(hits) == 1 and hits[0]["_id"] == "0",
        }
