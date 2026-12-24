"""Delete only exact resources for a supplied isolated ZhiYi test run ID."""

import argparse
import sys
from pathlib import Path

from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.adapters.cleanup import reset_test_resources  # noqa: E402
from app.adapters.elasticsearch import elasticsearch_client  # noqa: E402
from app.adapters.minio import minio_client  # noqa: E402
from app.core.config import Settings  # noqa: E402


class InfrastructureCleanup:
    def __init__(self, settings: Settings):
        self.settings = settings

    def drop_database(self, name: str) -> None:
        # The guard fixes this name to an exact lowercase run ID before this call.
        engine = create_engine(self.settings.admin_database_url, isolation_level="AUTOCOMMIT")
        with engine.connect() as connection:
            connection.execute(text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :name"), {"name": name})
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        engine.dispose()

    def delete_index_prefix(self, prefix: str) -> None:
        with elasticsearch_client(self.settings) as client:
            client.options(ignore_status=[404]).indices.delete(index=f"{prefix}-*")

    def delete_bucket(self, name: str) -> None:
        client = minio_client(self.settings)
        if client.bucket_exists(name):
            for obj in client.list_objects(name, recursive=True):
                client.remove_object(name, obj.object_name)
            client.remove_bucket(name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-run-id", required=True)
    args = parser.parse_args()
    settings = Settings()
    reset_test_resources(settings, args.expected_run_id, InfrastructureCleanup(settings))
    print("Deleted only exact resources belonging to the supplied ZhiYi test run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
