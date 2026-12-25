from uuid import uuid4

import pytest

PROFILES = "/api/v1/model-profiles"
SECRET = "sk-contract-secret-canary-0123456789"


def _payload(**extra):
    return {
        "display_name": "我的模型",
        "purpose": "chat",
        "protocol": "openai_chat_completions",
        "base_url": "https://provider.example/v1",
        "api_key": SECRET,
        "model_name": "user-supplied-model",
        "parameters": {"temperature": 0.2, "max_tokens": 512},
    } | extra


def test_profile_session_required(client):
    assert client.get(PROFILES).status_code == 401
    assert client.post(PROFILES, json=_payload()).status_code == 401
    profile_id = uuid4()
    assert client.get(f"{PROFILES}/{profile_id}").status_code == 401
    assert client.post(f"{PROFILES}/test", json=_payload()).status_code == 401
    assert client.post(f"{PROFILES}/{profile_id}/test").status_code == 401


@pytest.fixture
def writer(client):
    from app.api.v1.identity import verified
    from app.schemas.common import AuthenticatedUser

    user = AuthenticatedUser(user_id=uuid4(), session_id=uuid4(), csrf_verified=True)
    client.app.dependency_overrides[verified] = lambda: user
    return client


@pytest.mark.parametrize(
    "extra",
    [
        {"owner_id": str(uuid4())},
        {"id": str(uuid4())},
        {"status": "AVAILABLE"},
        {"fingerprint": "f" * 64},
        {"purpose": "embedding"},
        {"protocol": "siliconflow_embedding"},
        {"purpose": "learning", "is_default": True},
        {"display_name": " "},
        {"display_name": "x" * 101},
        {"model_name": "x" * 201},
        {"base_url": "https://provider.example/v1 with-space"},
        {"parameters": []},
        {"parameters": {"temperature": 2.1}},
        {"parameters": {"temperature": -0.1}},
        {"parameters": {"temperature": True}},
        {"parameters": {"max_tokens": 0}},
        {"parameters": {"max_tokens": 8193}},
        {"parameters": {"max_tokens": 1.5}},
        {"parameters": {"max_tokens": True}},
        {"parameters": {"top_p": 1.1}},
        {"parameters": {"top_p": -0.1}},
        {"parameters": {"presence_penalty": 0.1}},
        {"is_default": "true"},
    ],
)
def test_create_schema_rejects_invalid_or_extra_fields(writer, extra):
    response = writer.post(PROFILES, json=_payload(**extra))
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert SECRET not in response.text


@pytest.mark.parametrize(
    "api_key",
    ["", "has space", "line\nbreak", "x" * 4097, 123],
)
def test_api_key_is_write_only_and_validation_does_not_echo(writer, api_key):
    response = writer.post(PROFILES, json=_payload(api_key=api_key))
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert "api_key" not in response.text
    assert SECRET not in response.text


@pytest.mark.parametrize(
    "extra",
    [
        {"owner_id": str(uuid4())},
        {"purpose": "embedding"},
        {"protocol": "siliconflow_embedding"},
        {"parameters": {"max_tokens": 0}},
        {"base_url": "http://provider.example/v1"},
    ],
)
def test_unsaved_test_schema(writer, extra):
    response = writer.post(f"{PROFILES}/test", json=_payload(**extra))
    assert response.status_code == 422
    assert SECRET not in response.text


def test_unsaved_test_without_probe_fails_safely(writer):
    response = writer.post(f"{PROFILES}/test", json=_payload())
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "FAILED"
    assert body["last_error_code"] == "MODEL_UNAVAILABLE"
    assert body["capabilities"] == {"text": False, "streaming": False, "structured": False}
    assert len(body["fingerprint"]) == 64
    assert "api_key" not in body
    assert SECRET not in response.text


def test_update_schema_rejects_extra_null_or_missing_changes(writer):
    url = f"{PROFILES}/{uuid4()}"
    for payload in [
        {"version": 1},
        {"version": 1, "display_name": None},
        {"version": 1, "api_key": None},
        {"version": 1, "parameters": None},
        {"version": 1, "display_name": " "},
        {"version": 1, "parameters": {"temperature": 3}},
        {"version": 1, "purpose": "learning"},
        {"version": 1, "owner_id": str(uuid4())},
        {"version": 0, "display_name": "x"},
        {"version": "1", "display_name": "x"},
        {"display_name": "x"},
    ]:
        response = writer.patch(url, params={"confirm": "true"}, json=payload)
        assert response.status_code == 422, payload
        assert response.json()["code"] == "VALIDATION_ERROR"


def test_openapi_response_schemas_never_expose_api_key(settings_env):
    from app.main import create_app

    schema = create_app().openapi()
    assert PROFILES in schema["paths"]
    operations = schema["paths"][PROFILES]
    assert set(operations) >= {"get", "post"}
    assert f"{PROFILES}/{{profile_id}}" in schema["paths"]
    assert f"{PROFILES}/test" in schema["paths"]
    assert f"{PROFILES}/{{profile_id}}/test" in schema["paths"]
    create_schema = schema["components"]["schemas"]["ModelProfileCreate"]
    api_key = create_schema["properties"]["api_key"]
    assert api_key.get("writeOnly") is True
    assert api_key.get("format") == "password"
    assert api_key["type"] == "string"
    response_refs = [
        schema["paths"][PROFILES]["get"]["responses"]["200"]["content"]["application/json"]["schema"],
        schema["paths"][PROFILES]["post"]["responses"]["201"]["content"]["application/json"]["schema"],
        schema["paths"][f"{PROFILES}/{{profile_id}}"]["get"]["responses"]["200"]["content"]["application/json"]["schema"],
        schema["paths"][f"{PROFILES}/{{profile_id}}"]["patch"]["responses"]["200"]["content"]["application/json"]["schema"],
        schema["paths"][f"{PROFILES}/test"]["post"]["responses"]["200"]["content"]["application/json"]["schema"],
        schema["paths"][f"{PROFILES}/{{profile_id}}/test"]["post"]["responses"]["200"]["content"]["application/json"]["schema"],
    ]
    seen: set[str] = set()

    def walk(node):
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
                name = ref.rsplit("/", 1)[-1]
                if name not in seen:
                    seen.add(name)
                    walk(schema["components"]["schemas"][name])
            for key, value in node.items():
                if key == "properties" and isinstance(value, dict):
                    assert "api_key" not in value
                    assert "encrypted_secret" not in value
                    assert "wrapped_dek" not in value
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for ref in response_refs:
        walk(ref)
    assert "ModelProfileView" in seen
    assert "ModelTestResult" in seen
    assert "api_key" not in schema["components"]["schemas"]["ModelProfileView"]["properties"]
    assert "api_key" not in schema["components"]["schemas"]["ModelTestResult"]["properties"]
