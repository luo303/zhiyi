import re
from typing import Protocol

from app.core.config import Settings


class TestResourceGuardError(ValueError):
    """Refuse destructive operations unless every resource is test-owned."""


class TestResourceCleanup(Protocol):
    def drop_database(self, name: str) -> None: ...
    def delete_index_prefix(self, prefix: str) -> None: ...
    def delete_bucket(self, name: str) -> None: ...


def reset_test_resources(
    settings: Settings, expected_run_id: str, cleanup: TestResourceCleanup
) -> None:
    if settings.app_env != "test" or settings.compose_project != "zhiyi-test":
        raise TestResourceGuardError("Only the isolated zhiyi-test project may be cleaned.")
    if not re.fullmatch(r"[1-9a-f][0-9a-f]{31}", expected_run_id):
        raise TestResourceGuardError("A nonzero lowercase 32-character test run ID is required.")
    database = f"zhiyi_test_{expected_run_id}"
    resource = f"zhiyi-test-{expected_run_id}"
    expected = (settings.postgres_db, settings.minio_bucket, settings.elasticsearch_index_prefix)
    if expected != (database, resource, resource):
        raise TestResourceGuardError("Database, bucket and index prefix must match the exact test run ID.")
    cleanup.drop_database(database)
    cleanup.delete_index_prefix(resource)
    cleanup.delete_bucket(resource)
