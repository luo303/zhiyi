import ipaddress

import pytest


def _resolve(url, addresses, allow_private=False):
    from app.adapters.network.egress import resolve_checked_targets

    calls = []

    def resolver(host, port):
        calls.append((host, port))
        if isinstance(addresses, Exception):
            raise addresses
        return addresses

    result = resolve_checked_targets(url, resolver, allow_private)
    return result, calls


def test_resolve_checks_all_public_a_and_aaaa_records() -> None:
    result, calls = _resolve(
        "https://models.example/v1",
        ["93.184.216.34", "2606:4700:4700::1111", "93.184.216.34"],
        False,
    )
    assert calls == [("models.example", 443)]
    assert result == [
        ipaddress.ip_address("93.184.216.34"),
        ipaddress.ip_address("2606:4700:4700::1111"),
    ]


def test_resolver_uses_explicit_port_and_skips_dns_for_literal_ip() -> None:
    result, calls = _resolve("https://models.example:9443/v1", ["93.184.216.34"], True)
    assert calls == [("models.example", 9443)]
    assert result == [ipaddress.ip_address("93.184.216.34")]

    def should_not_call(host, port):
        raise AssertionError("literal IP must not invoke resolver")

    from app.adapters.network.egress import resolve_checked_targets

    assert resolve_checked_targets("https://8.8.8.8/v1", should_not_call, False) == [
        ipaddress.ip_address("8.8.8.8")
    ]


@pytest.mark.parametrize(
    "addresses",
    [
        ["10.0.0.1"],
        ["172.16.0.1", "93.184.216.34"],
        ["192.168.1.10"],
        ["127.0.0.1"],
        ["169.254.169.254"],
        ["0.0.0.0"],
        ["224.0.0.1"],
        ["240.0.0.1"],
        ["100.100.100.200"],
        ["fc00::1"],
        ["fe80::1"],
        ["::"],
        ["::1"],
        ["ff02::1"],
        ["::ffff:127.0.0.1"],
        ["::ffff:8.8.8.8"],
        ["2002:7f00:0001::1"],
    ],
)
def test_resolve_rejects_any_private_reserved_or_obfuscated_answer(addresses) -> None:
    from app.adapters.network.egress import EgressError

    with pytest.raises(EgressError) as error:
        _resolve("https://models.example/v1", addresses, False)
    assert error.value.code == "BLOCKED_TARGET"


def test_allow_private_permits_loopback_and_private_but_not_metadata_or_multicast() -> None:
    result, _ = _resolve("http://127.0.0.1:8000/v1", ["127.0.0.1"], True)
    assert result == [ipaddress.ip_address("127.0.0.1")]
    result, _ = _resolve("https://models.internal/v1", ["10.1.2.3"], True)
    assert result == [ipaddress.ip_address("10.1.2.3")]
    for addresses in (["169.254.169.254"], ["224.0.0.1"], ["0.0.0.0"], ["fe80::1"]):
        with pytest.raises(Exception) as error:
            _resolve("https://models.internal/v1", addresses, True)
        from app.adapters.network.egress import EgressError

        assert isinstance(error.value, EgressError)


def test_empty_or_failed_dns_is_safe_unresolved_error_without_host_leak() -> None:
    from app.adapters.network.egress import EgressError

    for addresses in ([], OSError("dns failed for models.example"), ["not-an-ip"]):
        with pytest.raises(EgressError) as error:
            _resolve("https://models.example/v1", addresses, False)
        assert error.value.code == "DNS_UNRESOLVED"
        assert "models.example" not in str(error.value)


def test_pinned_backend_rejects_peer_that_differs_from_validated_target() -> None:
    import asyncio

    from app.adapters.network.egress import EgressError, PinnedNetworkBackend

    class FakeStream:
        def __init__(self, peer):
            self.peer = peer

        def get_extra_info(self, info):
            if info == "server_addr":
                return self.peer
            return None

        async def aclose(self):
            return None

    class FakeBackend:
        def __init__(self, peer):
            self.peer = peer
            self.connected_hosts = []

        async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            self.connected_hosts.append((host, port))
            return FakeStream(self.peer)

    approved = [ipaddress.ip_address("93.184.216.34")]
    fake = FakeBackend(("169.254.169.254", 443))
    backend = PinnedNetworkBackend(approved, allow_private=False, backend=fake)
    with pytest.raises(EgressError) as error:
        asyncio.run(backend.connect_tcp("models.example", 443))
    assert error.value.code == "PEER_MISMATCH"
    assert fake.connected_hosts == [("93.184.216.34", 443)]

    good = FakeBackend(("93.184.216.34", 443))
    stream = asyncio.run(
        PinnedNetworkBackend(approved, allow_private=False, backend=good).connect_tcp(
            "models.example", 443
        )
    )
    assert stream.get_extra_info("server_addr") == ("93.184.216.34", 443)


def test_pinned_backend_revalidates_actual_peer_against_policy() -> None:
    import asyncio

    from app.adapters.network.egress import EgressError, PinnedNetworkBackend

    class FakeStream:
        def __init__(self, peer):
            self.peer = peer

        def get_extra_info(self, info):
            return self.peer if info == "server_addr" else None

        async def aclose(self):
            return None

    class FakeBackend:
        async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            return FakeStream(("127.0.0.1", port))

    approved = [ipaddress.ip_address("127.0.0.1")]
    with pytest.raises(EgressError) as error:
        asyncio.run(
            PinnedNetworkBackend(approved, allow_private=False, backend=FakeBackend()).connect_tcp(
                "models.example", 443
            )
        )
    assert error.value.code == "BLOCKED_TARGET"
