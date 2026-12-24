from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.health import DependencyReport, DependencyStatus, probe_dependencies


def test_live_does_not_call_dependencies(settings_env: dict[str, str]) -> None:
    from app.main import create_app

    app = create_app()
    app.state.readiness_probe = lambda: (_ for _ in ()).throw(AssertionError("dependency called"))
    with TestClient(app) as client:
        assert client.get("/health/live").json() == {"status": "ok"}


def test_ready_reports_safe_success_and_each_failure(settings_env: dict[str, str]) -> None:
    from app.main import create_app

    expected = {"postgresql", "elasticsearch", "minio"}
    report = probe_dependencies(Settings())
    assert set(report.dependencies) == expected
    for name, status in report.dependencies.items():
        assert status.status == "unavailable"
        assert status.error_code == "DEPENDENCY_UNAVAILABLE"
        assert "postgresql://" not in str(status)
        assert "zhiyi" not in str(status.error_code)

    app = create_app()
    app.state.readiness_probe = lambda: DependencyReport(
        {name: DependencyStatus(status="ok") for name in expected}
    )
    with TestClient(app) as client:
        assert client.get("/health/ready").json() == {
            "status": "ready",
            "dependencies": {name: {"status": "ok", "error_code": None} for name in expected}
        }
