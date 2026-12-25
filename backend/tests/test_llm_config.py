import pytest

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
