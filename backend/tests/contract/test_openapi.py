import json
import re
from pathlib import Path


ROOT = Path(__file__).parents[3]


def test_openapi_is_frozen_and_has_health_contract(settings_env: dict[str, str]) -> None:
    from app.main import create_app

    schema = create_app().openapi()
    frozen = json.loads((ROOT / "contracts" / "openapi.json").read_text(encoding="utf-8"))

    assert schema == frozen
    assert set(schema["paths"]) >= {"/health/live", "/health/ready"}
    error = schema["components"]["schemas"]["ErrorResponse"]
    assert set(error["required"]) == {"code", "message", "request_id"}
    assert error["additionalProperties"] is False


def test_request_models_reject_unknown_fields(settings_env: dict[str, str]) -> None:
    from app.main import create_app

    schemas = create_app().openapi()["components"]["schemas"]
    for name, schema in schemas.items():
        if name.endswith(("Request", "Create", "Update", "Query")):
            assert schema.get("additionalProperties") is False, name


def test_json_fields_are_snake_case(settings_env: dict[str, str]) -> None:
    from app.main import create_app

    schemas = create_app().openapi()["components"]["schemas"]
    for schema in schemas.values():
        for name in schema.get("properties", {}):
            assert re.fullmatch(r"[a-z][a-z0-9_]*", name), name
