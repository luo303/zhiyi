from collections.abc import Callable
from dataclasses import dataclass

from app.schemas.api_models import DependencyStatus


@dataclass(frozen=True)
class DependencyReport:
    dependencies: dict[str, DependencyStatus]

    @property
    def ready(self) -> bool:
        return all(item.status == "ok" for item in self.dependencies.values())


DependencyProbe = Callable[[], DependencyReport]


def unavailable_dependencies() -> DependencyReport:
    return DependencyReport(
        {
            name: DependencyStatus(
                status="unavailable", error_code="DEPENDENCY_UNAVAILABLE"
            )
            for name in ("postgresql", "elasticsearch", "minio")
        }
    )
