from __future__ import annotations

import json
import logging
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest

from conftest import TEST_TOKEN, TEST_TOKEN_2
from freefall_opencode_bridge.config import (
    DUMMY_API_KEY,
    USER_AGENT,
    BridgeSettings,
    ConfigError,
)
from freefall_opencode_bridge.credentials import (
    CredentialExpired,
    CredentialNotFound,
    CredentialReadError,
    OpenCodeCredential,
)
from freefall_opencode_bridge.proxy import SERVICE_NAME, create_server

AUTH = {"Authorization": f"Bearer {DUMMY_API_KEY}"}
CHAT_BODY = (
    b'{"model":"deepseek-v4.1-flash","messages":[{"role":"user",'
    b'"content":"caf\xc3\xa9"}],"stream":true,"thinking":{"type":"disabled"}}'
)


class ChunkStream(httpx.SyncByteStream):
    """Deterministic streaming body for MockTransport responses."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        yield from self._chunks

    def close(self) -> None:
        self.closed = True


def sse_response(chunks: list[bytes]) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream; charset=utf-8"},
        stream=ChunkStream(chunks),
    )


def json_response(
    status: int, payload: Any, headers: dict[str, str] | None = None
) -> httpx.Response:
    merged = {"content-type": "application/json"}
    if headers:
        merged.update(headers)
    return httpx.Response(status, headers=merged, content=json.dumps(payload).encode("utf-8"))


@contextmanager
def running_server(
    handler: Callable[[httpx.Request], httpx.Response] | None = None,
    *,
    loader: Callable[[], OpenCodeCredential] | None = None,
    **settings_kwargs: Any,
) -> Iterator[tuple[Any, str]]:
    make_cred: Callable[[], OpenCodeCredential] = _default_loader
    settings = BridgeSettings(host="127.0.0.1", port=0, **settings_kwargs).validated()
    transport = httpx.MockTransport(handler) if handler is not None else None
    server = create_server(settings, transport=transport, credential_loader=loader or make_cred)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        yield server, f"http://127.0.0.1:{server.port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def _default_loader() -> OpenCodeCredential:
    from pathlib import Path

    return OpenCodeCredential(
        access_token=TEST_TOKEN,
        expires_at_ms=int(time.time() * 1000) + 3_600_000,
        db_path=Path("opencode.db"),
        label="Default",
        account_id="acc_test",
        email="tester@example.com",
        org_name="Default",
    )


def make_client() -> httpx.Client:
    return httpx.Client(trust_env=False, timeout=5.0)


def raw_http(port: int, payload: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(payload)
        chunks: list[bytes] = []
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
    return b"".join(chunks)


def test_healthz_reports_metadata_without_secret() -> None:
    with running_server() as (server, base_url):
        with make_client() as client:
            response = client.get(f"{base_url}/healthz")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "ok"
        assert payload["service"] == SERVICE_NAME
        assert payload["version"] == "0.1.0"
        assert payload["model"] == "deepseek-v4.1-flash"
        assert payload["upstream"] == "https://opencode.ai/inference/go/openai/v1"
        assert payload["session_id"] == server.settings.session_id
        assert payload["credential"]["source"] == "opencode-db"
        assert payload["credential"]["account"] == "tester@example.com"
        assert "access_token" not in payload["credential"]
        assert TEST_TOKEN not in response.text
        assert server.base_url == base_url


def test_healthz_degraded_when_credential_expired() -> None:
    def loader() -> OpenCodeCredential:
        raise CredentialExpired("OpenCode credential expired at 2020-01-01T00:00:00+00:00")

    with running_server(loader=loader) as (_, base_url):
        with make_client() as client:
            response = client.get(f"{base_url}/healthz")
        assert response.status_code == 503
        payload = response.json()
        assert payload["status"] == "degraded"
        assert payload["credential_error"]["code"] == "credential_expired"
        assert "expired" in payload["credential_error"]["message"]


def test_host_header_must_be_loopback() -> None:
    with running_server() as (server, _):
        raw = raw_http(
            server.port,
            b"GET /healthz HTTP/1.1\r\nHost: evil.example\r\nConnection: close\r\n\r\n",
        )
    assert raw.startswith(b"HTTP/1.0 403")
    assert b"forbidden_host" in raw


def test_localhost_host_header_is_allowed() -> None:
    with running_server() as (server, base_url):
        with make_client() as client:
            response = client.get(
                f"{base_url}/healthz", headers={"Host": f"localhost:{server.port}"}
            )
        assert response.status_code == 200


def test_api_requires_local_bearer_token() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return json_response(200, {"ok": True})

    with running_server(handler) as (_, base_url):
        with make_client() as client:
            missing = client.post(f"{base_url}/v1/chat/completions", content=CHAT_BODY)
            wrong = client.post(
                f"{base_url}/v1/chat/completions",
                content=CHAT_BODY,
                headers={"Authorization": "Bearer nope"},
            )
            models = client.get(f"{base_url}/v1/models")
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "invalid_local_token"
    assert wrong.status_code == 401
    assert models.status_code == 401
    assert calls == []


def test_post_proxies_verbatim_and_injects_headers(caplog: pytest.LogCaptureFixture) -> None:
    seen: list[httpx.Request] = []
    received: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        received.append(request.content)
        return json_response(
            200,
            {
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "bonjour"}}],
            },
        )

    caplog.set_level(logging.DEBUG, logger="freefall_opencode_bridge")
    secret_marker = "SECRET_PROMPT_MARKER"
    body = CHAT_BODY + b" "  # keep valid JSON; marker checked separately below
    with running_server(handler) as (server, base_url):
        with make_client() as client:
            response = client.post(
                f"{base_url}/v1/chat/completions",
                content=body,
                headers={**AUTH, "Content-Type": "application/json; charset=utf-8"},
            )
            second = client.post(
                f"{base_url}/chat/completions",
                content=body,
                headers={**AUTH, "Content-Type": "application/json"},
            )
        # Now a request whose body contains a marker that must never be logged.
        marked = json.dumps(
            {"model": "m", "messages": [{"role": "user", "content": secret_marker}]}
        ).encode()
        with make_client() as client:
            third = client.post(
                f"{base_url}/v1/chat/completions",
                content=marked,
                headers={**AUTH, "Content-Type": "application/json"},
            )

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "bonjour"
    assert response.headers["content-type"] == "application/json"
    assert response.headers["cache-control"] == "no-store"
    assert second.status_code == 200 and third.status_code == 200
    assert len(seen) == 3
    assert seen[0].method == "POST"
    assert str(seen[0].url) == "https://opencode.ai/inference/go/openai/v1/chat/completions"
    assert seen[0].headers["authorization"] == f"Bearer {TEST_TOKEN}"
    assert seen[0].headers["user-agent"] == USER_AGENT
    assert seen[0].headers["x-opencode-session"] == server.settings.session_id
    assert seen[0].headers["content-type"] == "application/json"
    assert seen[0].headers.get("origin") is None
    assert DUMMY_API_KEY not in seen[0].headers["authorization"]
    # Body is passed through byte for byte, including the thinking switch.
    assert received[0] == body
    assert b'"thinking":{"type":"disabled"}' in received[0]
    assert received[2] == marked
    # The routing session id is stable across requests of one bridge process.
    assert seen[0].headers["x-opencode-session"] == seen[1].headers["x-opencode-session"]
    assert seen[1].headers["x-opencode-session"] == seen[2].headers["x-opencode-session"]
    # Neither the OAuth token nor request bodies are logged.
    assert TEST_TOKEN not in caplog.text
    assert secret_marker not in caplog.text
    assert "bonjour" not in caplog.text


def test_generated_session_id_is_used_when_not_configured() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return json_response(200, {"ok": True})

    with running_server(handler) as (server, base_url):
        with make_client() as client:
            client.post(
                f"{base_url}/v1/chat/completions",
                content=CHAT_BODY,
                headers={**AUTH, "Content-Type": "application/json"},
            )
        session_id = seen[0].headers["x-opencode-session"]
        assert session_id
        assert session_id == server.settings.session_id
        assert session_id.startswith("ses_")


def test_sse_stream_is_relayed_chunk_by_chunk() -> None:
    chunks = [
        b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":"Bona"}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":"nit"},"finish_reason":"stop"}]}\n\n',
        b"data: [DONE]\n\n",
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(chunks)

    with running_server(handler) as (_, base_url):
        with make_client() as client:
            with client.stream(
                "POST",
                f"{base_url}/v1/chat/completions",
                content=CHAT_BODY,
                headers={**AUTH, "Content-Type": "application/json"},
            ) as response:
                assert response.status_code == 200
                assert response.headers["content-type"].startswith("text/event-stream")
                raw_chunks = list(response.iter_raw())
                lines = [line for line in b"".join(raw_chunks).split(b"\n") if line]

    assert raw_chunks
    assert b"".join(raw_chunks) == b"".join(chunks)
    assert lines[-1] == b"data: [DONE]"
    assert any(b"Bona" in line for line in lines)


def test_get_models_proxies_with_auth() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return json_response(200, {"data": [{"id": "deepseek-v4.1-flash"}]})

    with running_server(handler) as (_, base_url):
        with make_client() as client:
            response = client.get(
                f"{base_url}/v1/models", headers={**AUTH, "Accept": "application/json"}
            )
            response_v1 = client.get(f"{base_url}/v1/models", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["data"][0]["id"] == "deepseek-v4.1-flash"
    assert response_v1.status_code == 200
    assert seen[0].method == "GET"
    assert str(seen[0].url) == "https://opencode.ai/inference/go/openai/v1/models"
    assert seen[0].headers["authorization"] == f"Bearer {TEST_TOKEN}"
    assert seen[0].headers["x-opencode-session"] == seen[1].headers["x-opencode-session"]


def test_upstream_429_is_relayed_without_retry() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return json_response(
            429,
            {"type": "error", "error": {"type": "RateLimitError", "message": "slow down"}},
            headers={"retry-after": "17", "x-request-id": "req_123"},
        )

    with running_server(handler) as (_, base_url):
        with make_client() as client:
            response = client.post(
                f"{base_url}/v1/chat/completions",
                content=CHAT_BODY,
                headers={**AUTH, "Content-Type": "application/json"},
            )
    assert response.status_code == 429
    assert response.headers["retry-after"] == "17"
    assert response.json()["error"]["type"] == "RateLimitError"
    assert len(calls) == 1


def test_upstream_5xx_and_4xx_are_relayed_without_retry() -> None:
    statuses = iter([500, 400, 403])
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        status = next(statuses)
        return json_response(status, {"error": {"message": f"upstream {status}"}})

    with running_server(handler) as (_, base_url):
        with make_client() as client:
            results = [
                client.post(
                    f"{base_url}/v1/chat/completions",
                    content=CHAT_BODY,
                    headers={**AUTH, "Content-Type": "application/json"},
                )
                for _ in range(3)
            ]
    assert [response.status_code for response in results] == [500, 400, 403]
    assert len(calls) == 3


def test_upstream_401_with_same_token_is_relayed_once() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return json_response(401, {"error": {"message": "unauthorized"}})

    with running_server(handler) as (_, base_url):
        with make_client() as client:
            response = client.post(
                f"{base_url}/v1/chat/completions",
                content=CHAT_BODY,
                headers={**AUTH, "Content-Type": "application/json"},
            )
    assert response.status_code == 401
    assert len(calls) == 1


def test_upstream_401_retries_once_when_opencode_refreshed_token(
    make_credential: Callable[..., OpenCodeCredential],
) -> None:
    credentials = iter([make_credential(TEST_TOKEN), make_credential(TEST_TOKEN_2)])
    calls: list[httpx.Request] = []
    bodies: list[bytes] = []

    def loader() -> OpenCodeCredential:
        return next(credentials)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        bodies.append(request.content)
        if request.headers["authorization"] == f"Bearer {TEST_TOKEN}":
            return json_response(401, {"error": {"message": "token revoked"}})
        return json_response(200, {"choices": [{"message": {"content": "ok"}}]})

    with running_server(handler, loader=loader) as (_, base_url):
        with make_client() as client:
            response = client.post(
                f"{base_url}/v1/chat/completions",
                content=CHAT_BODY,
                headers={**AUTH, "Content-Type": "application/json"},
            )
    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "ok"
    assert [request.headers["authorization"] for request in calls] == [
        f"Bearer {TEST_TOKEN}",
        f"Bearer {TEST_TOKEN_2}",
    ]
    assert bodies == [CHAT_BODY, CHAT_BODY]


def test_upstream_error_body_is_relayed_verbatim() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(401, {"error": {"message": "sensitive upstream detail"}})

    with running_server(handler) as (_, base_url):
        with make_client() as client:
            response = client.post(
                f"{base_url}/v1/chat/completions",
                content=CHAT_BODY,
                headers={**AUTH, "Content-Type": "application/json"},
            )
    assert response.status_code == 401
    assert response.json()["error"]["message"] == "sensitive upstream detail"


def test_upstream_timeout_and_connection_errors() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    with running_server(timeout_handler) as (_, base_url):
        with make_client() as client:
            response = client.post(
                f"{base_url}/v1/chat/completions",
                content=CHAT_BODY,
                headers={**AUTH, "Content-Type": "application/json"},
            )
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "upstream_timeout"

    def connect_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with running_server(connect_handler) as (_, base_url):
        with make_client() as client:
            response = client.post(
                f"{base_url}/v1/chat/completions",
                content=CHAT_BODY,
                headers={**AUTH, "Content-Type": "application/json"},
            )
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_unreachable"


def test_credential_errors_return_503() -> None:
    def expired() -> OpenCodeCredential:
        raise CredentialExpired("OpenCode credential expired")

    with running_server(loader=expired) as (_, base_url):
        with make_client() as client:
            response = client.post(
                f"{base_url}/v1/chat/completions",
                content=CHAT_BODY,
                headers={**AUTH, "Content-Type": "application/json"},
            )
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "credential_expired"
    assert "expired" in error["message"]

    def missing() -> OpenCodeCredential:
        raise CredentialNotFound("no database")

    with running_server(loader=missing) as (_, base_url):
        with make_client() as client:
            response = client.get(f"{base_url}/v1/models", headers=AUTH)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "credential_not_found"

    def unreadable() -> OpenCodeCredential:
        raise CredentialReadError("bad schema")

    with running_server(loader=unreadable) as (_, base_url):
        with make_client() as client:
            response = client.get(f"{base_url}/healthz")
    assert response.status_code == 503
    assert response.json()["credential_error"]["code"] == "credential_read_error"


class TestRequestValidation:
    def test_wrong_or_missing_content_type(self) -> None:
        with running_server(lambda request: json_response(200, {})) as (_, base_url):
            with make_client() as client:
                missing = client.post(
                    f"{base_url}/v1/chat/completions", content=b"{}", headers=AUTH
                )
                wrong = client.post(
                    f"{base_url}/v1/chat/completions",
                    content=b"{}",
                    headers={**AUTH, "Content-Type": "text/plain"},
                )
        assert missing.status_code == 415
        assert wrong.status_code == 415

    def test_cross_origin_request_is_rejected(self) -> None:
        with running_server(lambda request: json_response(200, {})) as (_, base_url):
            with make_client() as client:
                response = client.post(
                    f"{base_url}/v1/chat/completions",
                    content=b"{}",
                    headers={
                        **AUTH,
                        "Content-Type": "application/json",
                        "Origin": "https://evil.example",
                    },
                )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "cross_origin_forbidden"

    @pytest.mark.parametrize("body", [b"[1,2,3]", b'"text"', b"null", b"{not json", b""])
    def test_invalid_bodies(self, body: bytes) -> None:
        with running_server(lambda request: json_response(200, {})) as (_, base_url):
            with make_client() as client:
                response = client.post(
                    f"{base_url}/v1/chat/completions",
                    content=body,
                    headers={**AUTH, "Content-Type": "application/json"},
                )
        assert response.status_code == 400

    def test_oversized_body_is_rejected(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return json_response(200, {})

        with running_server(handler, max_body_bytes=32) as (_, base_url):
            with make_client() as client:
                too_big = client.post(
                    f"{base_url}/v1/chat/completions",
                    content=b'{"message":"' + b"x" * 64 + b'"}',
                    headers={**AUTH, "Content-Type": "application/json"},
                )
                small = client.post(
                    f"{base_url}/v1/chat/completions",
                    content=b'{"a":1}',
                    headers={**AUTH, "Content-Type": "application/json"},
                )
        assert too_big.status_code == 413
        assert too_big.json()["error"]["code"] == "payload_too_large"
        assert small.status_code == 200
        assert len(calls) == 1

    def test_missing_or_chunked_content_length_is_rejected(self) -> None:
        with running_server(lambda request: json_response(200, {})) as (server, _):
            no_length = raw_http(
                server.port,
                (
                    "POST /v1/chat/completions HTTP/1.1\r\n"
                    "Host: 127.0.0.1\r\n"
                    f"Authorization: Bearer {DUMMY_API_KEY}\r\n"
                    "Content-Type: application/json\r\n"
                    "Connection: close\r\n\r\n"
                ).encode(),
            )
            chunked = raw_http(
                server.port,
                (
                    "POST /v1/chat/completions HTTP/1.1\r\n"
                    "Host: 127.0.0.1\r\n"
                    f"Authorization: Bearer {DUMMY_API_KEY}\r\n"
                    "Content-Type: application/json\r\n"
                    "Transfer-Encoding: chunked\r\n"
                    "Connection: close\r\n\r\n"
                    "2\r\n{}\r\n0\r\n\r\n"
                ).encode(),
            )
            bad_length = raw_http(
                server.port,
                (
                    "POST /v1/chat/completions HTTP/1.1\r\n"
                    "Host: 127.0.0.1\r\n"
                    f"Authorization: Bearer {DUMMY_API_KEY}\r\n"
                    "Content-Type: application/json\r\n"
                    "Content-Length: nope\r\n"
                    "Connection: close\r\n\r\n"
                ).encode(),
            )
        assert no_length.startswith(b"HTTP/1.0 411")
        assert b"length_required" in no_length
        assert chunked.startswith(b"HTTP/1.0 411")
        assert bad_length.startswith(b"HTTP/1.0 400")

    def test_unknown_routes_and_methods(self) -> None:
        with running_server(lambda request: json_response(200, {})) as (_, base_url):
            with make_client() as client:
                unknown_get = client.get(f"{base_url}/nope")
                unknown_post = client.post(
                    f"{base_url}/v1/nope",
                    content=b"{}",
                    headers={**AUTH, "Content-Type": "application/json"},
                )
                options = client.options(f"{base_url}/v1/chat/completions")
                put = client.put(f"{base_url}/v1/chat/completions")
                delete = client.delete(f"{base_url}/v1/chat/completions")
        assert unknown_get.status_code == 404
        assert unknown_get.json()["error"]["code"] == "not_found"
        assert unknown_post.status_code == 404
        assert options.status_code == 405
        assert put.status_code == 405
        assert delete.status_code == 405

    def test_server_route_with_query_string_still_matches(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return json_response(200, {"ok": True})

        with running_server(handler) as (_, base_url):
            with make_client() as client:
                response = client.post(
                    f"{base_url}/v1/chat/completions?trace=1",
                    content=b"{}",
                    headers={**AUTH, "Content-Type": "application/json"},
                )
        assert response.status_code == 200
        assert len(seen) == 1
        # The client's query string is not forwarded upstream.
        assert str(seen[0].url) == "https://opencode.ai/inference/go/openai/v1/chat/completions"

    def test_create_server_refuses_non_loopback_bind(self) -> None:
        with pytest.raises(ConfigError):
            create_server(BridgeSettings(host="0.0.0.0", port=0))
