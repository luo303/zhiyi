from datetime import UTC, datetime

import jwt.api_jwt as api_jwt
import pytest

from app.core import security
from app.core.config import Settings


def test_jwt_survives_subsecond_clock_step_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wall clock can step back sub-second across a second boundary on VMs (WSL2 NTP)."""
    settings = Settings(
        app_secret_key="x" * 32,
        postgres_password="p" * 16,
        elasticsearch_password="e" * 16,
        minio_access_key="m" * 16,
        minio_secret_key="m" * 16,
        embedding_api_key="k" * 16,
    )
    token = security.create_access_token(42, settings)
    import jwt as pyjwt

    issued_at = pyjwt.decode(
        token, settings.app_secret_key.get_secret_value(), algorithms=["HS256"]
    )["iat"]

    class SteppedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            # Wall time is 100ms earlier than the integer-second iat just written.
            return datetime.fromtimestamp(issued_at - 0.1, tz=tz)

    monkeypatch.setattr(api_jwt, "datetime", SteppedClock)
    assert security.decode_access_token(token, settings) == 42
