"""Probe actual ZhiYi PG/ES/MinIO capabilities without logging credentials."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.adapters.elasticsearch import probe_elasticsearch_capabilities  # noqa: E402
from app.adapters.minio import probe_minio_capabilities  # noqa: E402
from app.adapters.postgres import probe_postgres_capabilities  # noqa: E402
from app.core.config import Settings  # noqa: E402


def main() -> int:
    settings = Settings()
    failures = []
    for name, probe in (
        ("postgresql", probe_postgres_capabilities),
        ("elasticsearch", probe_elasticsearch_capabilities),
        ("minio", probe_minio_capabilities),
    ):
        try:
            print(json.dumps({name: probe(settings)}, ensure_ascii=False))
        except Exception as error:
            failures.append(name)
            print(json.dumps({name: {"status": "unavailable", "exception_type": type(error).__name__}}))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
