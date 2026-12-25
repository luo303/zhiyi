import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class _Server:
    def __init__(self):
        self.requests = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("content-length", "0"))
                raw = self.rfile.read(length)
                try:
                    payload = json.loads(raw.decode("utf-8") or "{}")
                except ValueError:
                    payload = {}
                server.requests.append(
                    {"path": self.path, "headers": dict(self.headers), "body": payload}
                )
                mode = payload.get("mode", "echo")
                if mode == "redirect":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/redirected")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif mode == "slow":
                    time.sleep(0.4)
                    body = b'{"ok":true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif mode == "large":
                    body = b"x" * 4096
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except OSError:
                        pass
                elif mode == "drip":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for _ in range(20):
                        chunk = b"data: x\n\n"
                        try:
                            self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                            self.wfile.flush()
                        except OSError:
                            return
                        time.sleep(0.04)
                else:
                    body = json.dumps(
                        {"ok": True, "path": self.path, "auth": self.headers.get("authorization")}
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def port(self):
        return self.httpd.server_port

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


def _settings(settings_env, **updates):
    from app.core.config import Settings

    return Settings().model_copy(update=updates)


def _client(server, settings_env, **setting_updates):
    from app.adapters.network.egress import ProviderHttpClient

    settings = _settings(
        settings_env,
        allow_private_model_endpoints=True,
        **setting_updates,
    )
    return ProviderHttpClient(
        f"http://127.0.0.1:{server.port}/v1",
        settings,
        owner_id="integration-user",
    )


def test_bounded_client_posts_json_to_private_test_server_only_when_allowed(settings_env) -> None:
    from app.adapters.network.egress import EgressError, ProviderHttpClient

    with _Server() as server:
        settings = _settings(settings_env, allow_private_model_endpoints=False)
        with pytest.raises(EgressError) as denied:
            ProviderHttpClient(f"http://127.0.0.1:{server.port}/v1", settings, owner_id="u")
        assert denied.value.code == "INVALID_URL"

        client = _client(server, settings_env)
        response = asyncio.run(
            client.post_json(
                "/chat/completions",
                payload={"mode": "echo", "messages": []},
                headers={"Authorization": "Bearer test-only-key"},
            )
        )
    assert response.status_code == 200
    body = json.loads(response.body)
    assert body == {
        "ok": True,
        "path": "/v1/chat/completions",
        "auth": "Bearer test-only-key",
    }
    assert server.requests[0]["headers"]["Authorization"] == "Bearer test-only-key"


def test_client_rejects_redirects_without_contacting_new_target(settings_env) -> None:
    from app.adapters.network.egress import EgressError

    with _Server() as server:
        client = _client(server, settings_env)
        with pytest.raises(EgressError) as error:
            asyncio.run(
                client.post_json(
                    "/chat/completions", payload={"mode": "redirect"}, headers={}
                )
            )
    assert error.value.code == "REDIRECT_BLOCKED"
    assert [item["path"] for item in server.requests] == ["/v1/chat/completions"]


def test_response_body_and_stream_limits_are_enforced_while_reading(settings_env) -> None:
    from app.adapters.network.egress import EgressError

    with _Server() as server:
        client = _client(
            server,
            settings_env,
            model_max_response_bytes=128,
            model_max_stream_bytes=128,
        )
        with pytest.raises(EgressError) as error:
            asyncio.run(
                client.post_json(
                    "/chat/completions", payload={"mode": "large"}, headers={}
                )
            )
        assert error.value.code == "RESPONSE_TOO_LARGE"

        async def read_stream():
            async with client.stream(
                "/chat/completions", payload={"mode": "large"}, headers={}
            ) as stream:
                chunks = []
                async for chunk in stream.aiter_bytes():
                    chunks.append(chunk)
                return b"".join(chunks)

        with pytest.raises(EgressError) as error:
            asyncio.run(read_stream())
        assert error.value.code == "RESPONSE_TOO_LARGE"


def test_read_and_total_timeouts_are_safe_errors(settings_env) -> None:
    from app.adapters.network.egress import EgressError

    with _Server() as server:
        read_limited = _client(
            server,
            settings_env,
            model_connect_timeout_seconds=0.2,
            model_read_timeout_seconds=0.05,
            model_total_timeout_seconds=1.0,
        )
        with pytest.raises(EgressError) as error:
            asyncio.run(
                read_limited.post_json(
                    "/chat/completions", payload={"mode": "slow"}, headers={}
                )
            )
        assert error.value.code == "TIMEOUT"

        total_limited = _client(
            server,
            settings_env,
            model_connect_timeout_seconds=0.2,
            model_read_timeout_seconds=1.0,
            model_total_timeout_seconds=0.12,
        )

        async def stream_drip():
            async with total_limited.stream(
                "/chat/completions", payload={"mode": "drip"}, headers={}
            ) as stream:
                async for _ in stream.aiter_bytes():
                    pass

        with pytest.raises(EgressError) as error:
            asyncio.run(stream_drip())
        assert error.value.code == "TIMEOUT"


def test_invalid_tls_is_rejected_without_plaintext_detail(settings_env) -> None:
    from app.adapters.network.egress import EgressError, ProviderHttpClient

    with _Server() as server:
        settings = _settings(
            settings_env,
            allow_private_model_endpoints=True,
            model_connect_timeout_seconds=0.5,
            model_read_timeout_seconds=0.5,
            model_total_timeout_seconds=2.0,
        )
        client = ProviderHttpClient(
            f"https://127.0.0.1:{server.port}/v1", settings, owner_id="tls-user"
        )
        with pytest.raises(EgressError) as error:
            asyncio.run(
                client.post_json(
                    "/chat/completions", payload={"mode": "echo"}, headers={}
                )
            )
    assert error.value.code in {"TLS_ERROR", "UNAVAILABLE"}
    assert str(server.port) not in str(error.value)


def test_per_user_rate_limit_and_concurrency_are_enforced(settings_env) -> None:
    from app.adapters.network.egress import EgressError, ProviderRateLimiter

    clock = [100.0]
    limiter = ProviderRateLimiter(
        max_concurrency=1,
        max_requests=2,
        window_seconds=60.0,
        clock=lambda: clock[0],
    )

    async def scenario():
        async with limiter.slot("user-a"):
            with pytest.raises(EgressError) as error:
                async with limiter.slot("user-a"):
                    pass
            assert error.value.code == "RATE_LIMITED"
            async with limiter.slot("user-b"):
                pass
            await asyncio.sleep(0)
        async with limiter.slot("user-a"):
            pass
        with pytest.raises(EgressError) as error:
            async with limiter.slot("user-a"):
                pass
        assert error.value.code == "RATE_LIMITED"
        clock[0] += 61.0
        async with limiter.slot("user-a"):
            pass

    asyncio.run(scenario())

    with _Server() as server:
        client = _client(server, settings_env, model_max_concurrent_per_user=1)

        async def concurrent():
            return await asyncio.gather(
                client.post_json("/chat/completions", payload={"mode": "slow"}, headers={}),
                client.post_json("/chat/completions", payload={"mode": "slow"}, headers={}),
                return_exceptions=True,
            )

        results = asyncio.run(concurrent())
        assert any(isinstance(item, EgressError) and item.code == "RATE_LIMITED" for item in results)
        assert len(server.requests) == 1
