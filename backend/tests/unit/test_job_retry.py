from datetime import UTC, datetime, timedelta

import pytest


class FixedRandom:
    def __init__(self, value: float):
        self.value = value
        self.calls: list[tuple[float, float]] = []

    def __call__(self, low: float, high: float) -> float:
        self.calls.append((low, high))
        return self.value


def test_backoff_uses_bounded_base_plus_injected_jitter() -> None:
    from app.domain.jobs import compute_backoff_delay

    rng = FixedRandom(2.5)
    assert compute_backoff_delay(1, rng) == 3.5
    assert compute_backoff_delay(3, rng) == 6.5
    assert compute_backoff_delay(10, rng) == 300.0 + 2.5
    assert compute_backoff_delay(20, rng) == 300.0 + 2.5
    assert rng.calls == [(0, 5), (0, 5), (0, 5), (0, 5)]


def test_backoff_caps_base_and_validates_attempts() -> None:
    from app.domain.jobs import compute_backoff_delay

    rng = FixedRandom(4.0)
    assert compute_backoff_delay(10, rng, cap=12, jitter=5) == 16.0
    with pytest.raises(ValueError):
        compute_backoff_delay(0, rng)


def test_failure_classification_and_retry_limit() -> None:
    from app.domain.jobs import FailureKind, decide_failure

    zero = FixedRandom(0.0)
    retry = decide_failure(1, 5, FailureKind.RETRYABLE, rng=zero)
    assert retry.status == "RETRY_WAIT"
    assert retry.retry_delay_seconds == 1.0
    exhausted = decide_failure(5, 5, FailureKind.RETRYABLE, rng=zero)
    assert exhausted.status == "DEAD_LETTER"
    assert exhausted.retry_delay_seconds is None
    assert decide_failure(1, 5, FailureKind.PERMANENT, rng=zero).status == "FAILED"
    assert decide_failure(1, 5, FailureKind.CANCELLED, rng=zero).status == "CANCELLED"
    assert decide_failure(2, 5, FailureKind.PERMANENT, rng=zero).retry_delay_seconds is None


def test_retry_delay_grows_and_dead_letter_state_is_not_retryable() -> None:
    from app.domain.jobs import FailureKind, decide_failure

    zero = FixedRandom(0.0)
    assert decide_failure(2, 5, FailureKind.RETRYABLE, rng=zero).retry_delay_seconds == 2.0
    assert decide_failure(3, 5, FailureKind.RETRYABLE, rng=zero).retry_delay_seconds == 4.0
    dead = decide_failure(3, 3, FailureKind.RETRYABLE, rng=zero)
    assert (dead.status, dead.retry_delay_seconds) == ("DEAD_LETTER", None)


def test_safe_error_codes_and_exception_boundaries() -> None:
    from app.domain.jobs import (
        JobCancelledError,
        JobPermanentError,
        JobRetryableError,
        safe_error_code,
    )

    assert safe_error_code("parse_failed") == "PARSE_FAILED"
    assert safe_error_code("x" * 200) == "JOB_ERROR"
    assert safe_error_code("secret value with spaces") == "JOB_ERROR"
    assert JobPermanentError("unsupported_format").code == "UNSUPPORTED_FORMAT"
    assert JobRetryableError("rate_limited").code == "RATE_LIMITED"
    assert JobCancelledError("cancelled_by_user").code == "CANCELLED_BY_USER"
    # Exception text is never copied into the stored code.
    error = JobRetryableError("RATE_LIMITED")
    assert "RATE_LIMITED" in str(error)
    assert "token" not in error.code.lower()


def test_worker_settings_require_heartbeat_shorter_than_lease(
    settings_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.config import ConfigurationError, Settings

    defaults = Settings(_env_file=None)
    assert defaults.job_lease_seconds == 60
    assert defaults.job_heartbeat_seconds == 20
    assert defaults.job_max_attempts == 5
    monkeypatch.setenv("JOB_LEASE_SECONDS", "30")
    monkeypatch.setenv("JOB_HEARTBEAT_SECONDS", "30")
    with pytest.raises(ConfigurationError):
        Settings(_env_file=None)


def test_failure_decision_accepts_custom_cap_and_jitter() -> None:
    from app.domain.jobs import FailureKind, decide_failure

    rng = FixedRandom(1.0)
    decision = decide_failure(
        4, 10, FailureKind.RETRYABLE, rng=rng, cap=6, jitter=2
    )
    assert decision.status == "RETRY_WAIT"
    assert decision.retry_delay_seconds == 7.0
    assert rng.calls == [(0, 2)]
    assert datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=decision.retry_delay_seconds) == datetime(
        2026, 1, 1, 0, 0, 7, tzinfo=UTC
    )
