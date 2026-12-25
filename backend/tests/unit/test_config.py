import logging

import pytest
from pydantic import ValidationError


def test_valid_settings_have_safe_defaults(settings_env: dict[str, str]) -> None:
    from app.core.config import Settings

    settings = Settings(_env_file=None)

    assert settings.app_env == "test"
    assert settings.zhi_yi_pg_port == 15432
    assert settings.zhi_yi_es_port == 19200
    assert settings.zhi_yi_minio_api_port == 19000
    assert settings.allow_private_model_endpoints is False
    assert settings.embedding_dimensions == 1024
    assert settings.idempotency_pending_ttl_seconds == 300
    assert settings.elasticsearch_image.startswith(
        "docker.elastic.co/elasticsearch/elasticsearch:8.15.3@sha256:"
    )


def test_documented_environment_values_parse(
    settings_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.config import Settings

    monkeypatch.setenv("EMBEDDING_DIMENSIONS", "1024")
    settings = Settings(_env_file=None)
    assert settings.embedding_dimensions == 1024


def test_missing_model_master_key_is_safe_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import ConfigurationError, Settings

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("MODEL_CREDENTIAL_MASTER_KEY", raising=False)
    monkeypatch.setenv("CURSOR_HMAC_SECRET", "test-only-cursor-secret-with-32-bytes")
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-only-not-a-real-password")
    monkeypatch.setenv("ELASTICSEARCH_PASSWORD", "test-only-not-a-real-password")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "test-only-access-key")
    monkeypatch.setenv("MINIO_SECRET_KEY", "test-only-not-a-real-password")

    with pytest.raises(ConfigurationError) as error:
        Settings(_env_file=None)

    assert "MODEL_CREDENTIAL_MASTER_KEY" in str(error.value)
    assert "input_value" not in str(error.value)


def test_config_validation_does_not_leak_secret(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from app.core.config import ConfigurationError, Settings, load_settings_or_raise

    secret = "do-not-leak-this-config-value"
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("CURSOR_HMAC_SECRET", secret)
    monkeypatch.setenv("MODEL_CREDENTIAL_MASTER_KEY", "{{SECRET_zisbadag}}")

    with caplog.at_level(logging.ERROR):
        with pytest.raises(ConfigurationError) as error:
            load_settings_or_raise()

    assert secret not in str(error.value)
    assert secret not in caplog.text
    assert not isinstance(error.value, ValidationError)


def test_invalid_port_is_rejected(settings_env: dict[str, str], monkeypatch) -> None:
    from app.core.config import ConfigurationError, Settings

    monkeypatch.setenv("ZHIYI_PG_PORT", "70000")
    with pytest.raises(ConfigurationError):
        Settings()
