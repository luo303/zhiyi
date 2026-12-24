from dataclasses import dataclass, field

import pytest

from app.core.config import Settings


RUN_ID = "123e4567e89b42d8a123456789abcdef"


def settings_for(**overrides) -> Settings:
    values = {
        "_env_file": None,
        "app_env": "test",
        "cursor_hmac_secret": "test-only-local-contract-key-not-a-credential",
        "postgres_password": "test-only-not-a-real-password",
        "elasticsearch_password": "test-only-not-a-real-password",
        "minio_access_key": "test-only-access-key",
        "minio_secret_key": "test-only-not-a-real-password",
        "compose_project": "zhiyi-test",
        "postgres_db": f"zhiyi_test_{RUN_ID}",
        "minio_bucket": f"zhiyi-test-{RUN_ID}",
        "elasticsearch_index_prefix": f"zhiyi-test-{RUN_ID}",
    } | overrides
    return Settings(**values)


@dataclass
class CleanupSpy:
    databases: list[str] = field(default_factory=list)
    indices: list[str] = field(default_factory=list)
    buckets: list[str] = field(default_factory=list)

    def drop_database(self, name: str) -> None:
        self.databases.append(name)

    def delete_index_prefix(self, prefix: str) -> None:
        self.indices.append(prefix)

    def delete_bucket(self, name: str) -> None:
        self.buckets.append(name)


@pytest.mark.parametrize(
    "overrides",
    [
        {"compose_project": "mindos-dev"},
        {"compose_project": "zhiyi-dev"},
        {"postgres_db": "mindos"},
        {"postgres_db": f"zhiyi_test_{'0' * 32}"},
        {"minio_bucket": "mindos-documents"},
        {"minio_bucket": f"zhiyi-test-{'0' * 32}"},
        {"elasticsearch_index_prefix": "mindos"},
        {"elasticsearch_index_prefix": f"zhiyi-test-{'0' * 32}"},
    ],
)
def test_cleanup_rejects_non_owned_resources_before_any_delete(overrides) -> None:
    from app.adapters.cleanup import TestResourceGuardError, reset_test_resources

    spy = CleanupSpy()
    with pytest.raises(TestResourceGuardError):
        reset_test_resources(
            settings_for(**overrides), expected_run_id=RUN_ID, cleanup=spy
        )
    assert (spy.databases, spy.indices, spy.buckets) == ([], [], [])


@pytest.mark.parametrize("run_id", ["", "wrong", "0" * 32, "../other", RUN_ID.upper()])
def test_cleanup_rejects_mismatched_or_ambiguous_run_id(run_id: str) -> None:
    from app.adapters.cleanup import TestResourceGuardError, reset_test_resources

    spy = CleanupSpy()
    with pytest.raises(TestResourceGuardError):
        reset_test_resources(settings_for(), expected_run_id=run_id, cleanup=spy)
    assert (spy.databases, spy.indices, spy.buckets) == ([], [], [])


def test_cleanup_allows_only_exact_owned_run_resources() -> None:
    from app.adapters.cleanup import reset_test_resources

    spy = CleanupSpy()
    reset_test_resources(settings_for(), expected_run_id=RUN_ID, cleanup=spy)
    assert spy.databases == [f"zhiyi_test_{RUN_ID}"]
    assert spy.indices == [f"zhiyi-test-{RUN_ID}"]
    assert spy.buckets == [f"zhiyi-test-{RUN_ID}"]
