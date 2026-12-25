"""SSRF-resistant URL/DNS validation and a bounded outbound HTTP client."""

import asyncio
import ipaddress
import re
import socket
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpcore2
import httpx2

from app.core.config import Settings

MAX_URL_LENGTH = 2048
MAX_PATH_LENGTH = 512
MAX_HOST_LENGTH = 253
ALLOWED_ENDPOINTS = frozenset({"/chat/completions", "/embeddings"})
_FORBIDDEN_PATH_SUFFIXES = tuple(ALLOWED_ENDPOINTS)
_PATH_RE = re.compile(r"^/[A-Za-z0-9._~/-]*$")
_LEGACY_NUMERIC_HOST = re.compile(r"^[0-9a-fx.]+$", re.IGNORECASE)
_HOST_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class EgressError(Exception):
    """Safe outbound-network error: only a stable code, never URLs or keys."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _default_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for info in infos:
        address = info[4][0]
        if isinstance(address, str) and address not in addresses:
            addresses.append(address)
    return addresses


def _is_ipv4_literal(host: str) -> ipaddress.IPv4Address | None:
    try:
        return ipaddress.IPv4Address(host)
    except ValueError:
        return None


def _is_ipv6_literal(host: str) -> ipaddress.IPv6Address | None:
    try:
        return ipaddress.IPv6Address(host)
    except ValueError:
        return None


def _is_private_or_loopback(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(ip.is_loopback or ip.is_private)


def _ip_allowed(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address, allow_private: bool
) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        # Reject embedded IPv4 and transition mechanisms to avoid bypasses.
        if ip.ipv4_mapped is not None or ip.sixtofour is not None or ip.teredo is not None:
            return False
    if ip.is_unspecified or ip.is_multicast or ip.is_link_local or ip.is_reserved:
        return False
    if ip.is_loopback or ip.is_private:
        return allow_private
    return bool(ip.is_global)


def _normalize_host(host: str, *, allow_private: bool) -> tuple[str, bool]:
    """Return (host text for URL, is_literal_ip)."""
    if not host or len(host) > MAX_HOST_LENGTH or "%" in host:
        raise EgressError("INVALID_URL")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if ":" in host:
        ip6 = _is_ipv6_literal(host)
        if ip6 is None or not _ip_allowed(ip6, allow_private):
            raise EgressError("BLOCKED_TARGET")
        return f"[{ip6.compressed}]", True
    ip4 = _is_ipv4_literal(host)
    if ip4 is not None:
        if not _ip_allowed(ip4, allow_private):
            raise EgressError("BLOCKED_TARGET")
        return str(ip4), True
    candidate = host.rstrip(".")
    if not candidate or candidate != host and not host.endswith("."):
        raise EgressError("INVALID_URL")
    if candidate.endswith(".."):
        raise EgressError("INVALID_URL")
    if _LEGACY_NUMERIC_HOST.fullmatch(candidate) and any(char.isdigit() for char in candidate):
        raise EgressError("INVALID_URL")
    try:
        ascii_host = candidate.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise EgressError("INVALID_URL") from None
    if len(ascii_host) > MAX_HOST_LENGTH:
        raise EgressError("INVALID_URL")
    labels = ascii_host.split(".")
    if not labels or any(not _HOST_LABEL.fullmatch(label) for label in labels):
        raise EgressError("INVALID_URL")
    return ascii_host, False


def _normalize_path(path: str) -> str:
    if not path:
        return ""
    stripped = path.rstrip("/")
    if stripped == "":
        return ""
    if len(stripped) > MAX_PATH_LENGTH or "//" in stripped or not _PATH_RE.fullmatch(stripped):
        raise EgressError("INVALID_URL")
    if any(segment in {".", ".."} for segment in stripped.split("/")):
        raise EgressError("INVALID_URL")
    lowered = stripped.lower()
    if lowered.endswith(_FORBIDDEN_PATH_SUFFIXES):
        raise EgressError("INVALID_URL")
    return stripped


def normalize_provider_base_url(raw_url: str, allow_private: bool) -> str:
    if (
        not isinstance(raw_url, str)
        or not raw_url
        or len(raw_url) > MAX_URL_LENGTH
        or any(ord(char) < 33 or ord(char) == 127 for char in raw_url)
        or "\\" in raw_url
        or "?" in raw_url
        or "#" in raw_url
    ):
        raise EgressError("INVALID_URL")
    try:
        parsed = urlsplit(raw_url)
    except ValueError:
        raise EgressError("INVALID_URL") from None
    scheme = parsed.scheme.lower()
    if scheme not in {"https", "http"}:
        raise EgressError("INVALID_URL")
    if scheme == "http" and not allow_private:
        raise EgressError("INVALID_URL")
    netloc = parsed.netloc
    if (
        not netloc
        or "@" in netloc
        or netloc.endswith(":")
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise EgressError("INVALID_URL")
    host = parsed.hostname
    if host is None:
        raise EgressError("INVALID_URL")
    normalized_host, is_literal = _normalize_host(host, allow_private=allow_private)
    try:
        port = parsed.port
    except ValueError:
        raise EgressError("INVALID_URL") from None
    default_port = 443 if scheme == "https" else 80
    if port is not None:
        if not 1 <= port <= 65535:
            raise EgressError("INVALID_URL")
        if port != default_port and not allow_private:
            raise EgressError("INVALID_URL")
    if scheme == "http" and is_literal:
        literal = ipaddress.ip_address(host)
        if not _is_private_or_loopback(literal):
            raise EgressError("BLOCKED_TARGET")
    path = _normalize_path(parsed.path)
    host_part = normalized_host
    if port is not None and port != default_port:
        host_part = f"{host_part}:{port}"
    return f"{scheme}://{host_part}{path}"


def _extract_peer_ip(peer: Any) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if isinstance(peer, (tuple, list)) and peer:
        raw = str(peer[0])
    elif isinstance(peer, str):
        raw = peer
    else:
        return None
    raw = raw.split("%", 1)[0]
    try:
        return ipaddress.ip_address(raw)
    except ValueError:
        return None


def resolve_checked_targets(
    url: str,
    resolver: Callable[[str, int], Iterable[str | ipaddress.IPv4Address | ipaddress.IPv6Address]],
    allow_private: bool,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    normalized = normalize_provider_base_url(url, allow_private)
    parsed = urlsplit(normalized)
    host = parsed.hostname or ""
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    literal = _is_ipv4_literal(host) or _is_ipv6_literal(host)
    if literal is not None:
        raw_addresses: Iterable[Any] = [literal]
    else:
        try:
            raw_addresses = list(resolver(host, port))
        except Exception:
            raise EgressError("DNS_UNRESOLVED") from None
    if not raw_addresses:
        raise EgressError("DNS_UNRESOLVED")
    results: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for value in raw_addresses:
        try:
            address = value if isinstance(value, (ipaddress.IPv4Address, ipaddress.IPv6Address)) else ipaddress.ip_address(str(value))
        except ValueError:
            raise EgressError("DNS_UNRESOLVED") from None
        if isinstance(address, ipaddress.IPv6Address) and "%" in str(value):
            raise EgressError("BLOCKED_TARGET")
        if not _ip_allowed(address, allow_private):
            raise EgressError("BLOCKED_TARGET")
        if parsed.scheme == "http" and not _is_private_or_loopback(address):
            raise EgressError("BLOCKED_TARGET")
        if address not in results:
            results.append(address)
    if not results:
        raise EgressError("DNS_UNRESOLVED")
    return results


def join_provider_endpoint(
    base_url: str, endpoint: str, *, allow_private: bool = False
) -> str:
    if endpoint not in ALLOWED_ENDPOINTS:
        raise EgressError("INVALID_URL")
    normalized = normalize_provider_base_url(base_url, allow_private)
    return normalized + endpoint


def join_chat_completions(base_url: str, *, allow_private: bool = False) -> str:
    return join_provider_endpoint(base_url, "/chat/completions", allow_private=allow_private)


def join_embeddings(base_url: str, *, allow_private: bool = False) -> str:
    return join_provider_endpoint(base_url, "/embeddings", allow_private=allow_private)


class PinnedNetworkBackend(httpcore2.AsyncNetworkBackend):
    """Connect only to pre-validated IPs and re-check the actual peer address."""

    def __init__(
        self,
        approved: Iterable[ipaddress.IPv4Address | ipaddress.IPv6Address],
        *,
        allow_private: bool,
        backend: httpcore2.AsyncNetworkBackend | None = None,
    ):
        self._approved = tuple(approved)
        self._approved_text = {str(ip) for ip in self._approved}
        self._allow_private = allow_private
        self._backend = backend or httpcore2.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore2.AsyncNetworkStream:
        if not self._approved:
            raise EgressError("BLOCKED_TARGET")
        last_error: Exception | None = None
        for address in self._approved:
            try:
                stream = await self._backend.connect_tcp(
                    str(address),
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as error:
                last_error = error
                continue
            peer = _extract_peer_ip(stream.get_extra_info("server_addr"))
            if peer is None or str(peer) not in self._approved_text:
                await stream.aclose()
                raise EgressError("PEER_MISMATCH")
            if not _ip_allowed(peer, self._allow_private):
                await stream.aclose()
                raise EgressError("BLOCKED_TARGET")
            return stream
        if isinstance(last_error, TimeoutError):
            raise EgressError("TIMEOUT") from None
        raise EgressError("UNAVAILABLE") from None

    async def connect_unix_socket(self, *args: Any, **kwargs: Any) -> httpcore2.AsyncNetworkStream:
        raise EgressError("INVALID_URL")

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


class _HttpcoreResponseStream(httpx2.AsyncByteStream):
    def __init__(self, stream: Any):
        self._stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self._stream:
                yield chunk
        except httpcore2.TimeoutException:
            raise httpx2.TimeoutException("upstream timeout") from None
        except httpcore2.NetworkError:
            raise httpx2.NetworkError("upstream network error") from None

    async def aclose(self) -> None:
        if hasattr(self._stream, "aclose"):
            await self._stream.aclose()


class _PinnedTransport(httpx2.AsyncBaseTransport):
    def __init__(
        self,
        approved: Iterable[ipaddress.IPv4Address | ipaddress.IPv6Address],
        *,
        allow_private: bool,
    ):
        ssl_context = httpx2.create_ssl_context(verify=True, trust_env=False)
        self._pool = httpcore2.AsyncConnectionPool(
            ssl_context=ssl_context,
            max_connections=2,
            max_keepalive_connections=0,
            keepalive_expiry=0.1,
            http1=True,
            http2=False,
            retries=0,
            network_backend=PinnedNetworkBackend(approved, allow_private=allow_private),
        )

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        core_request = httpcore2.Request(
            method=request.method,
            url=httpcore2.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        try:
            response = await self._pool.handle_async_request(core_request)
        except EgressError:
            raise
        except httpcore2.TimeoutException:
            raise httpx2.TimeoutException("upstream timeout") from None
        except httpcore2.ConnectError:
            raise httpx2.ConnectError("upstream connection failed") from None
        except httpcore2.NetworkError:
            raise httpx2.NetworkError("upstream network error") from None
        except Exception:
            raise httpx2.NetworkError("upstream request failed") from None
        return httpx2.Response(
            status_code=response.status,
            headers=response.headers,
            stream=_HttpcoreResponseStream(response.stream),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()


@dataclass(frozen=True)
class ProviderResponse:
    status_code: int
    headers: dict[str, str]
    body: bytes


class ProviderRateLimiter:
    """In-memory per-user concurrency and request-window bounds."""

    def __init__(
        self,
        *,
        max_concurrency: int,
        max_requests: int,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._max_concurrency = max_concurrency
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._active: dict[str, int] = {}
        self._history: dict[str, list[float]] = {}

    def _acquire(self, key: str) -> None:
        with self._lock:
            now = self._clock()
            history = [
                stamp
                for stamp in self._history.get(key, [])
                if now - stamp < self._window_seconds
            ]
            self._history[key] = history
            active = self._active.get(key, 0)
            if active >= self._max_concurrency or len(history) >= self._max_requests:
                raise EgressError("RATE_LIMITED")
            history.append(now)
            self._active[key] = active + 1

    def _release(self, key: str) -> None:
        with self._lock:
            self._active[key] = max(0, self._active.get(key, 0) - 1)

    @asynccontextmanager
    async def slot(self, owner_key: object) -> AsyncIterator[None]:
        key = str(owner_key)
        self._acquire(key)
        try:
            yield
        finally:
            self._release(key)


class ProviderStream:
    def __init__(
        self,
        response: httpx2.Response,
        *,
        deadline: float,
        max_bytes: int,
    ):
        self._response = response
        self._deadline = deadline
        self._max_bytes = max_bytes

    @property
    def status_code(self) -> int:
        return self._response.status_code

    @property
    def headers(self) -> dict[str, str]:
        return dict(self._response.headers)

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        total = 0
        try:
            async for chunk in self._response.aiter_bytes():
                if time.monotonic() > self._deadline:
                    raise EgressError("TIMEOUT")
                total += len(chunk)
                if total > self._max_bytes:
                    raise EgressError("RESPONSE_TOO_LARGE")
                yield chunk
            if time.monotonic() > self._deadline:
                raise EgressError("TIMEOUT")
        except EgressError:
            raise
        except (TimeoutError, httpx2.TimeoutException):
            raise EgressError("TIMEOUT") from None
        except httpx2.HTTPError:
            raise EgressError("UNAVAILABLE") from None


class ProviderHttpClient:
    """Fixed-base, pinned-IP, non-redirecting client with per-call bounds."""

    def __init__(
        self,
        base_url: str,
        settings: Settings,
        *,
        owner_id: object | None = None,
        limiter: ProviderRateLimiter | None = None,
        resolver: Callable[..., Iterable[Any]] = _default_resolver,
        approved_targets: Iterable[ipaddress.IPv4Address | ipaddress.IPv6Address] | None = None,
    ):
        self.settings = settings
        self._allow_private = settings.allow_private_model_endpoints
        self.base_url = normalize_provider_base_url(base_url, self._allow_private)
        self._owner_id = owner_id
        self._limiter = limiter or ProviderRateLimiter(
            max_concurrency=settings.model_max_concurrent_per_user,
            max_requests=settings.model_max_requests_per_minute,
        )
        if approved_targets is None:
            self._approved = tuple(
                resolve_checked_targets(self.base_url, resolver, self._allow_private)
            )
        else:
            self._approved = tuple(approved_targets)
            if not self._approved:
                raise EgressError("BLOCKED_TARGET")
        parsed = urlsplit(self.base_url)
        self._host = parsed.hostname or ""
        if parsed.scheme == "http" and any(
            not _is_private_or_loopback(ip) for ip in self._approved
        ):
            raise EgressError("BLOCKED_TARGET")

    def _slot(self):
        return self._limiter.slot(self._owner_id or "deployment")

    def _validate_path(self, relative_path: str) -> None:
        if relative_path not in ALLOWED_ENDPOINTS:
            raise EgressError("INVALID_URL")

    def _new_client(self) -> httpx2.AsyncClient:
        transport = _PinnedTransport(self._approved, allow_private=self._allow_private)
        timeout = httpx2.Timeout(
            connect=self.settings.model_connect_timeout_seconds,
            read=self.settings.model_read_timeout_seconds,
            write=self.settings.model_connect_timeout_seconds,
            pool=self.settings.model_connect_timeout_seconds,
        )
        return httpx2.AsyncClient(
            transport=transport,
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        )

    async def post_json(
        self,
        relative_path: str,
        *,
        payload: Mapping[str, Any],
        headers: Mapping[str, str],
        max_response_bytes: int | None = None,
    ) -> ProviderResponse:
        self._validate_path(relative_path)
        limit = max_response_bytes or self.settings.model_max_response_bytes
        url = self.base_url + relative_path
        async with self._slot():
            try:
                async with asyncio.timeout(self.settings.model_total_timeout_seconds):
                    async with self._new_client() as client:
                        request = client.build_request(
                            "POST", url, json=dict(payload), headers=dict(headers)
                        )
                        response = await client.send(request, stream=True)
                        try:
                            if 300 <= response.status_code < 400:
                                raise EgressError("REDIRECT_BLOCKED")
                            body = bytearray()
                            async for chunk in response.aiter_bytes():
                                body.extend(chunk)
                                if len(body) > limit:
                                    raise EgressError("RESPONSE_TOO_LARGE")
                            return ProviderResponse(
                                status_code=response.status_code,
                                headers=dict(response.headers),
                                body=bytes(body),
                            )
                        finally:
                            await response.aclose()
            except EgressError:
                raise
            except (TimeoutError, httpx2.TimeoutException):
                raise EgressError("TIMEOUT") from None
            except ssl_errors():
                raise EgressError("TLS_ERROR") from None
            except httpx2.HTTPError:
                raise EgressError("UNAVAILABLE") from None
            except OSError:
                raise EgressError("UNAVAILABLE") from None

    @asynccontextmanager
    async def stream(
        self,
        relative_path: str,
        *,
        payload: Mapping[str, Any],
        headers: Mapping[str, str],
        max_stream_bytes: int | None = None,
    ) -> AsyncIterator[ProviderStream]:
        self._validate_path(relative_path)
        limit = max_stream_bytes or self.settings.model_max_stream_bytes
        url = self.base_url + relative_path
        deadline = time.monotonic() + self.settings.model_total_timeout_seconds
        async with self._slot():
            client = self._new_client()
            try:
                request = client.build_request(
                    "POST", url, json=dict(payload), headers=dict(headers)
                )
                try:
                    response = await asyncio.wait_for(
                        client.send(request, stream=True),
                        timeout=max(deadline - time.monotonic(), 0.001),
                    )
                except (TimeoutError, httpx2.TimeoutException):
                    raise EgressError("TIMEOUT") from None
                except ssl_errors():
                    raise EgressError("TLS_ERROR") from None
                except httpx2.HTTPError:
                    raise EgressError("UNAVAILABLE") from None
                except OSError:
                    raise EgressError("UNAVAILABLE") from None
                try:
                    if 300 <= response.status_code < 400:
                        raise EgressError("REDIRECT_BLOCKED")
                    yield ProviderStream(response, deadline=deadline, max_bytes=limit)
                finally:
                    await response.aclose()
            finally:
                await client.aclose()


def ssl_errors() -> tuple[type[BaseException], ...]:
    import ssl

    return (ssl.SSLError, ssl.CertificateError)
