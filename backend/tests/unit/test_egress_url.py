import pytest


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://api.example/v1", "https://api.example/v1"),
        ("https://api.example/v1/", "https://api.example/v1"),
        ("HTTPS://API.EXAMPLE/v1///", "https://api.example/v1"),
        ("https://api.example:443/v1", "https://api.example/v1"),
        ("https://api.example", "https://api.example"),
        ("https://api.example/", "https://api.example"),
        ("https://8.8.8.8/v1", "https://8.8.8.8/v1"),
        ("https://[2606:4700:4700::1111]:443/openai/v1", "https://[2606:4700:4700::1111]/openai/v1"),
    ],
)
def test_normalize_provider_base_url_valid_public(raw: str, expected: str) -> None:
    from app.adapters.network.egress import normalize_provider_base_url

    assert normalize_provider_base_url(raw, False) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        " http://api.example/v1",
        "https://api.example/v1 ",
        "http://api.example/v1",
        "ftp://api.example/v1",
        "file:///etc/passwd",
        "https://user:pass@api.example/v1",
        "https://api.example/v1?x=1",
        "https://api.example/v1?",
        "https://api.example/v1#frag",
        "https://api.example/v1/chat/completions",
        "https://api.example/v1/embeddings/",
        "https://api.example/v1/../admin",
        "https://api.example//v1",
        "https://api.example/v1\\evil",
        "https://api.example/v1\n",
        "https://api.example:0/v1",
        "https://api.example:65536/v1",
        "https://api.example:8443/v1",
        "https://api.example:/v1",
        "https:///v1",
        "https://api.example/%2e%2e/admin",
        "https://api.example/v1?redirect=https://evil.example",
    ],
)
def test_normalize_provider_base_url_rejects_unsafe_or_malformed(raw: str) -> None:
    from app.adapters.network.egress import EgressError, normalize_provider_base_url

    with pytest.raises(EgressError) as error:
        normalize_provider_base_url(raw, False)
    assert error.value.code == "INVALID_URL"
    if raw:
        assert raw not in str(error.value)


@pytest.mark.parametrize(
    "raw",
    [
        "https://127.0.0.1/v1",
        "https://10.0.0.5/v1",
        "https://172.16.4.2/v1",
        "https://192.168.1.5/v1",
        "https://169.254.169.254/latest",
        "https://[::1]/v1",
        "https://[fe80::1]/v1",
        "https://[fc00::1]/v1",
        "https://0.0.0.0/v1",
        "https://224.0.0.1/v1",
        "https://240.0.0.1/v1",
        "https://2130706433/v1",
        "https://0x7f000001/v1",
        "https://127.1/v1",
        "https://0177.0.0.1/v1",
        "https://[::ffff:127.0.0.1]/v1",
        "https://[::ffff:8.8.8.8]/v1",
    ],
)
def test_normalize_provider_base_url_blocks_private_and_obfuscated_addresses(raw: str) -> None:
    from app.adapters.network.egress import EgressError, normalize_provider_base_url

    with pytest.raises(EgressError) as error:
        normalize_provider_base_url(raw, False)
    assert error.value.code in {"INVALID_URL", "BLOCKED_TARGET"}


def test_allow_private_only_permits_controlled_local_or_private_endpoints() -> None:
    from app.adapters.network.egress import EgressError, normalize_provider_base_url

    assert (
        normalize_provider_base_url("http://127.0.0.1:8765/v1/", True)
        == "http://127.0.0.1:8765/v1"
    )
    assert (
        normalize_provider_base_url("https://10.0.0.5:9443/v1", True)
        == "https://10.0.0.5:9443/v1"
    )
    for raw in ("http://8.8.8.8/v1", "https://169.254.169.254/latest", "http://0.0.0.0/v1"):
        with pytest.raises(EgressError):
            normalize_provider_base_url(raw, True)


def test_join_chat_completions_only_appends_fixed_endpoint() -> None:
    from app.adapters.network.egress import (
        EgressError,
        join_chat_completions,
        join_embeddings,
    )

    assert (
        join_chat_completions("https://api.example/v1/")
        == "https://api.example/v1/chat/completions"
    )
    assert join_embeddings("https://api.example/v1") == "https://api.example/v1/embeddings"
    assert (
        join_chat_completions("http://127.0.0.1:8765/v1", allow_private=True)
        == "http://127.0.0.1:8765/v1/chat/completions"
    )
    for raw in ("https://api.example/v1/chat/completions", "https://api.example/v1?x=1"):
        with pytest.raises(EgressError):
            join_chat_completions(raw)
