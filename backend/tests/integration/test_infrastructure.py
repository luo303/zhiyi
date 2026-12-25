from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[3]
EXPECTED_ELASTICSEARCH_IMAGE = (
    "${ELASTICSEARCH_IMAGE:-docker.elastic.co/elasticsearch/elasticsearch:8.15.3"
    "@sha256:01c1732062b4a846c5ca687b0094b89bad0bfed00c6d71626db32fb8f3131a78}"
)


def test_compose_uses_only_locked_isolated_infrastructure() -> None:
    document = yaml.safe_load((ROOT / "deploy/compose.infra.yml").read_text())
    assert document["name"] == "zhiyi-dev"
    services = document["services"]
    assert set(services) == {"postgres", "elasticsearch", "minio"}
    assert services["postgres"]["image"] == "pgvector/pgvector:pg16"
    assert services["elasticsearch"]["image"] == EXPECTED_ELASTICSEARCH_IMAGE
    assert services["minio"]["image"] == "pgsty/minio:RELEASE.2026-08-04T00-00-00Z"
    for name, service in services.items():
        assert service["container_name"] == f"zhiyi-{name}"
        assert service["pull_policy"] == "never"
        assert service["restart"] == "no"
    assert services["postgres"]["ports"] == ["127.0.0.1:${ZHIYI_PG_PORT:-15432}:5432"]
    assert services["elasticsearch"]["ports"] == ["127.0.0.1:${ZHIYI_ES_PORT:-19200}:9200"]
    assert services["minio"]["ports"] == [
        "127.0.0.1:${ZHIYI_MINIO_API_PORT:-19000}:9000",
        "127.0.0.1:${ZHIYI_MINIO_CONSOLE_PORT:-19001}:9001",
    ]
    assert set(document["volumes"]) == {"pg", "es", "minio"}
    assert all(volume["name"] == f"zhiyi-dev-{name}" for name, volume in document["volumes"].items())
    assert document["networks"]["default"]["name"] == "zhiyi-dev-net"
    serialized = yaml.safe_dump(document)
    assert "mindos-dev" not in serialized
    assert "mindos-postgres" not in serialized
    assert "mindos-elasticsearch" not in serialized


def test_all_infrastructure_capabilities_probe_real_dependencies(
    infrastructure_settings,
) -> None:
    pytest.importorskip("elasticsearch")
    from app.adapters.elasticsearch import probe_elasticsearch_capabilities
    from app.adapters.minio import probe_minio_capabilities
    from app.adapters.postgres import probe_postgres_capabilities

    postgres = probe_postgres_capabilities(infrastructure_settings)
    assert postgres["server_version"].startswith("16.")
    assert postgres["encoding"] == "UTF8"
    assert postgres["timezone"] == "UTC"
    assert postgres["skip_locked"] is True
    assert postgres["vector_dimensions"] == 3
    assert postgres["transaction_rollback"] is True
    assert postgres["rollback_observed"] is True

    elasticsearch = probe_elasticsearch_capabilities(infrastructure_settings)
    assert elasticsearch["version"] == "8.15.3"
    assert elasticsearch["dimensions"] == 1024
    assert elasticsearch["authenticated"] is True
    assert elasticsearch["bulk_alias_knn"] is True

    minio = probe_minio_capabilities(infrastructure_settings)
    assert minio["bucket"] == infrastructure_settings.minio_bucket
    assert minio["round_trip_hash"] is True
    assert minio["presigned_get"] is True
