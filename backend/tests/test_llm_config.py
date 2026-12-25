import pytest

from app.clients import llm
from app.clients.llm import (
    ChatConfigurationError,
    chat_completions_url,
    validate_chat_base_url,
)


@pytest.mark.parametrize(
    "value",
    [
        "https://api.example.com/v1",
        "https://api.example.com/v2/chat/completions",
        "http://127.0.0.1:9000/v1",
    ],
)
def test_valid_base_urls(value: str) -> None:
    assert validate_chat_base_url(value) == value


@pytest.mark.parametrize(
    "value",
    [
        "",
        "ftp://api.example.com/v1",
        "api.example.com/v1",
        "https://user:pass@api.example.com/v1",
        "https://api.example.com/v1?x=1",
        "https://api.example.com/v1/responses",
    ],
)
def test_invalid_base_urls(value: str) -> None:
    with pytest.raises(ChatConfigurationError):
        validate_chat_base_url(value)


def test_chat_completions_url_normalization() -> None:
    assert chat_completions_url("https://api.example.com/v1") == (
        "https://api.example.com/v1/chat/completions"
    )
    assert chat_completions_url("https://api.example.com/v2/chat/completions") == (
        "https://api.example.com/v2/chat/completions"
    )


def test_complete_chat_completion_returns_message_content(monkeypatch) -> None:
    captured: dict = {}

    class FakeResponse:
        status_code = 200
        content = b"{}"

        def json(self):
            return {
                "choices": [
                    {"message": {"role": "assistant", "content": '[{"source_id": 1}]'}}
                ]
            }

    class FakeClient:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            captured["url"] = url
            captured["headers"] = headers
            captured["payload"] = json
            return FakeResponse()

    monkeypatch.setattr(llm.httpx2, "Client", FakeClient)
    content = llm.complete_chat_completion(
        base_url="https://api.example.com/v1",
        api_key="sk-test",
        model="test-model",
        messages=[{"role": "user", "content": "hello"}],
        max_tokens=256,
    )
    assert content == '[{"source_id": 1}]'
    assert captured["url"] == "https://api.example.com/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer sk-test"
    assert captured["payload"]["stream"] is False
    assert captured["payload"]["model"] == "test-model"
