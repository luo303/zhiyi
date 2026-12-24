from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from app.adapters.elasticsearch import probe_elasticsearch
from app.adapters.minio import probe_minio
from app.adapters.postgres import probe_postgres
from app.core.config import Settings
from app.schemas.api_models import DependencyStatus


@dataclass(frozen=True)
class DependencyReport:
    dependencies: dict[str, DependencyStatus]

    @property
    def ready(self) -> bool:
        return all(item.status == "ok" for item in self.dependencies.values())


DependencyProbe = Callable[[], DependencyReport]


def probe_dependencies(settings: Settings) -> DependencyReport:
    probes = {
        "postgresql": probe_postgres,
        "elasticsearch": probe_elasticsearch,
        "minio": probe_minio,
    }
    statuses: dict[str, DependencyStatus] = {}
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="zhiyi-health") as executor:
        pending = {name: executor.submit(probe, settings) for name, probe in probes.items()}
        for name, future in pending.items():
            try:
                future.result()
                statuses[name] = DependencyStatus(status="ok")
            except Exception:
                statuses[name] = DependencyStatus(
                    status="unavailable", error_code="DEPENDENCY_UNAVAILABLE"
                )
    return DependencyReport(statuses)


def unavailable_dependencies() -> DependencyReport:
    return DependencyReport(
        {
            name: DependencyStatus(
                status="unavailable", error_code="DEPENDENCY_UNAVAILABLE"
            )
            for name in ("postgresql", "elasticsearch", "minio")
        }
    )
