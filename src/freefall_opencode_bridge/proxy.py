"""Loopback OpenAI-compatible proxy backed by OpenCode's stored credential.

Freefall's native DeepSeek provider already sends ``thinking: {"type":
"disabled"}`` and expects an OpenAI-compatible endpoint plus a non-empty API
key. This module exposes such an endpoint on loopback and swaps the dummy key
for the user's OpenCode OAuth token, adding the routing headers required by
the OpenCode Go gateway.

Security properties:
- binds loopback only by default (``BridgeSettings``); a non-loopback bind
  requires the explicit ``FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK=1`` container
  opt-in, and callers must then publish the port on loopback only;
- validates the ``Host`` header (DNS rebinding) on loopback binds and rejects
  browser origins;
- requires the local dummy bearer token on API routes, which also prevents
  cross-site form/fetch abuse (no CORS, no preflight handler);
- relays requests and streaming responses without logging bodies or tokens;
- never retries 429/5xx/timeouts;
- retries a 401 once only when OpenCode refreshed the token in its database.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import logging
import os
import socketserver
import time
from collections.abc import Callable, Iterable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import __version__
from .config import (
    DUMMY_API_KEY,
    USER_AGENT,
    BridgeSettings,
    bridge_root,
    is_loopback_host,
)
from .credentials import CredentialError, OpenCodeCredential, load_credential

SERVICE_NAME = "freefall-opencode-bridge"
LOGGER = logging.getLogger("freefall_opencode_bridge.proxy")
# Bounded drain of rejected request bodies so the client can read our error.
MAX_DRAIN_BYTES = 8 * 1024 * 1024
DRAIN_TIMEOUT_SECONDS = 2.0

CredentialLoader = Callable[[], OpenCodeCredential]
JSONValue = dict[str, Any]


class BridgeHTTPServer(ThreadingHTTPServer):
    """Threaded loopback server with an httpx client and credential loader."""

    daemon_threads = True

    def __init__(
        self,
        settings: BridgeSettings,
        *,
        transport: httpx.BaseTransport | None = None,
        credential_loader: CredentialLoader | None = None,
    ) -> None:
        # SO_REUSEADDR is only set on POSIX; on Windows it would let another
        # local process bind the same port.
        self.allow_reuse_address = os.name != "nt"
        self.settings = settings.validated()
        timeout = httpx.Timeout(
            connect=self.settings.connect_timeout,
            read=self.settings.read_timeout,
            write=self.settings.write_timeout,
            pool=self.settings.connect_timeout,
        )
        self.client = httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
            headers={"accept-encoding": "identity"},
        )
        self.credential_loader: CredentialLoader = credential_loader or (
            lambda: load_credential(self.settings.opencode_db)
        )
        super().__init__((self.settings.host, self.settings.port), BridgeRequestHandler)
        self.port = int(self.server_address[1])

    def server_bind(self) -> None:
        # Skip HTTPServer.server_bind's socket.getfqdn(host): a reverse DNS
        # lookup of 127.0.0.1 can hang for 30+ seconds on macOS CI runners
        # (and is slow on some Windows/WSL setups). server_name is only used
        # for CGI-style CGIHTTPRequestHandler features we do not serve.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)

    @property
    def base_url(self) -> str:
        return bridge_root(self.port, self.settings.host)

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            self.client.close()


def create_server(
    settings: BridgeSettings | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    credential_loader: CredentialLoader | None = None,
) -> BridgeHTTPServer:
    """Create (but do not start) a bridge server.

    Passing ``port=0`` asks the OS for an ephemeral port; inspect
    ``server.base_url`` after creation.
    """
    return BridgeHTTPServer(
        settings or BridgeSettings(),
        transport=transport,
        credential_loader=credential_loader,
    )


class BridgeRequestHandler(BaseHTTPRequestHandler):
    server: BridgeHTTPServer

    protocol_version = "HTTP/1.0"
    server_version = "freefall-opencode-bridge"
    sys_version = ""
    disable_nagle_algorithm = True
    _body_read: bool = False

    # -- logging: never include headers, bodies or query strings ------------
    def log_message(self, format: str, *args: Any) -> None:
        LOGGER.debug("http %s - %s", self.address_string(), format % args)

    def log_error(self, format: str, *args: Any) -> None:
        LOGGER.debug("http error %s - %s", self.address_string(), format % args)

    # -- entry points --------------------------------------------------------
    def do_GET(self) -> None:
        if not self._check_host():
            return
        path = urlsplit(self.path).path
        if path == "/livez":
            self._handle_liveness()
        elif path == "/healthz":
            self._handle_health()
        elif path in ("/v1/models", "/models"):
            if not self._check_local_auth():
                return
            self._proxy("GET", self.server.settings.models_url)
        else:
            self._send_error(404, "not_found", "unknown route")

    def do_POST(self) -> None:
        if not self._check_host():
            return
        path = urlsplit(self.path).path
        if path not in ("/v1/chat/completions", "/chat/completions"):
            self._send_error(404, "not_found", "unknown route")
            return
        if not self._check_local_auth():
            return
        origin = self.headers.get("Origin")
        if origin:
            self._send_error(403, "cross_origin_forbidden", "browser origins are not allowed")
            return
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self._send_error(
                415,
                "unsupported_media_type",
                "Content-Type must be application/json",
            )
            return
        body = self._read_body()
        if body is None:
            return
        self._proxy("POST", self.server.settings.chat_url, body=body)

    def do_OPTIONS(self) -> None:
        self._send_error(405, "method_not_allowed", "OPTIONS is not supported")

    def do_PUT(self) -> None:
        self._send_error(405, "method_not_allowed", "method not allowed")

    def do_DELETE(self) -> None:
        self._send_error(405, "method_not_allowed", "method not allowed")

    # -- request checks ------------------------------------------------------
    def _check_host(self) -> bool:
        header = (self.headers.get("Host") or "").strip()
        try:
            hostname = urlsplit("//" + header).hostname
        except ValueError:
            hostname = None
        if not is_loopback_host(self.server.settings.host):
            # Explicit container opt-in: the service is meant to be reached
            # through Docker's port publishing or a compose service name.
            if hostname is None:
                self._send_error(403, "forbidden_host", "Host header is required")
                return False
            return True
        if hostname is None or hostname.lower() not in ("127.0.0.1", "localhost"):
            self._send_error(403, "forbidden_host", "Host header must be loopback")
            return False
        return True

    def _check_local_auth(self) -> bool:
        header = self.headers.get("Authorization") or ""
        expected = "Bearer " + DUMMY_API_KEY
        if not hmac.compare_digest(header.encode("utf-8"), expected.encode("utf-8")):
            self._send_error(
                401,
                "invalid_local_token",
                "send Authorization: Bearer " + DUMMY_API_KEY,
            )
            return False
        return True

    def _read_body(self) -> bytes | None:
        if self.headers.get("Transfer-Encoding"):
            self._send_error(411, "length_required", "chunked request bodies are not supported")
            return None
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._send_error(411, "length_required", "Content-Length is required")
            return None
        try:
            length = int(raw_length)
        except ValueError:
            self._send_error(400, "invalid_request_error", "invalid Content-Length")
            return None
        if length <= 0:
            self._send_error(400, "invalid_request_error", "request body must not be empty")
            return None
        if length > self.server.settings.max_body_bytes:
            self._send_error(
                413,
                "payload_too_large",
                f"request body exceeds {self.server.settings.max_body_bytes} bytes",
            )
            return None
        body = self.rfile.read(length)
        self._body_read = True
        if len(body) != length:
            self._send_error(400, "invalid_request_error", "incomplete request body")
            return None
        try:
            decoded = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_error(400, "invalid_request_error", "request body is not valid JSON")
            return None
        if not isinstance(decoded, dict):
            self._send_error(400, "invalid_request_error", "request body must be a JSON object")
            return None
        return body

    # -- responses -----------------------------------------------------------
    def _send_json(
        self,
        status: int,
        payload: JSONValue,
        *,
        extra_headers: Iterable[tuple[str, str]] = (),
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for name, value in extra_headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()
        self._drain_request_body()

    def _drain_request_body(self) -> None:
        """Consume an unread request body after an early error response.

        Closing a socket that still has unread receive data sends a TCP RST on
        Windows, which can make the client lose the error response we just
        wrote (a 401 or 413 on a request that carried a body). Draining the
        declared body, bounded, keeps the response readable. Proxied requests
        have already read their body, so this is a no-op for them.
        """
        if self._body_read:
            return
        self._body_read = True
        if self.headers.get("Expect"):
            # A 100-continue client does not send the body after a final reply.
            return
        if (self.headers.get("Transfer-Encoding") or "").strip():
            return
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return
        try:
            remaining = int(raw_length)
        except ValueError:
            return
        remaining = min(remaining, MAX_DRAIN_BYTES)
        if remaining <= 0:
            return
        try:
            previous_timeout = self.connection.gettimeout()
            self.connection.settimeout(DRAIN_TIMEOUT_SECONDS)
        except OSError:
            return
        try:
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 65536))
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                self.connection.settimeout(previous_timeout)

    def _send_error(
        self,
        status: int,
        code: str,
        message: str,
        *,
        extra_headers: Iterable[tuple[str, str]] = (),
    ) -> None:
        self._send_json(
            status,
            {"error": {"message": message, "type": code, "code": code}},
            extra_headers=extra_headers,
        )

    def _handle_liveness(self) -> None:
        """Process liveness for containers; never touches the credential."""
        self._send_json(
            200,
            {"status": "ok", "service": SERVICE_NAME, "version": __version__},
        )

    def _handle_health(self) -> None:
        settings = self.server.settings
        payload: JSONValue = {
            "status": "ok",
            "service": SERVICE_NAME,
            "version": __version__,
            "model": settings.model,
            "upstream": settings.upstream,
            "session_id": settings.session_id,
        }
        try:
            credential = self.server.credential_loader()
            payload["credential"] = credential.summary()
        except CredentialError as exc:
            payload["status"] = "degraded"
            payload["credential_error"] = {"code": exc.code, "message": str(exc)}
            self._send_json(503, payload)
            return
        except Exception as exc:  # pragma: no cover - defensive
            LOGGER.exception("credential loader failed unexpectedly")
            payload["status"] = "degraded"
            payload["credential_error"] = {
                "code": "credential_error",
                "message": type(exc).__name__,
            }
            self._send_json(503, payload)
            return
        self._send_json(200, payload)

    # -- proxy ---------------------------------------------------------------
    def _upstream_headers(
        self,
        credential: OpenCodeCredential,
        *,
        content_type: str | None = None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {
            "Authorization": "Bearer " + credential.access_token,
            "x-opencode-session": self.server.settings.session_id or "",
            "User-Agent": USER_AGENT,
            "Accept": self.headers.get("Accept") or "application/json",
            "Accept-Encoding": "identity",
        }
        if content_type is not None:
            headers["Content-Type"] = content_type
        return headers

    def _reload_credential(self, previous: OpenCodeCredential) -> OpenCodeCredential | None:
        try:
            candidate = self.server.credential_loader()
        except CredentialError:
            return None
        if hmac.compare_digest(
            candidate.access_token.encode("utf-8"), previous.access_token.encode("utf-8")
        ):
            return None
        return candidate

    def _proxy(self, method: str, url: str, *, body: bytes | None = None) -> None:
        started = time.perf_counter()
        try:
            credential = self.server.credential_loader()
        except CredentialError as exc:
            self._send_error(503, exc.code, str(exc))
            return
        content_type = "application/json" if method == "POST" else None
        attempts = 0
        while True:
            attempts += 1
            headers = self._upstream_headers(credential, content_type=content_type)
            request = self.server.client.build_request(method, url, headers=headers, content=body)
            try:
                upstream = self.server.client.send(request, stream=True)
            except httpx.TimeoutException:
                self._send_error(504, "upstream_timeout", "OpenCode Go did not answer in time")
                return
            except httpx.HTTPError as exc:
                LOGGER.warning("upstream transport error: %s", type(exc).__name__)
                self._send_error(502, "upstream_unreachable", "could not reach OpenCode Go")
                return
            if upstream.status_code == 401 and attempts == 1:
                refreshed = self._reload_credential(credential)
                if refreshed is not None:
                    upstream.close()
                    credential = refreshed
                    continue
            break

        elapsed = time.perf_counter() - started
        LOGGER.info(
            "%s %s -> %d in %.2fs",
            method,
            "/chat/completions" if method == "POST" else "/models",
            upstream.status_code,
            elapsed,
        )
        try:
            self._relay(upstream)
        finally:
            upstream.close()

    def _relay(self, upstream: httpx.Response) -> None:
        self.send_response(upstream.status_code)
        response_type = upstream.headers.get("content-type", "application/json")
        self.send_header("Content-Type", response_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        retry_after = upstream.headers.get("retry-after")
        if retry_after is not None:
            self.send_header("Retry-After", retry_after)
        self.end_headers()
        try:
            for chunk in upstream.iter_bytes():
                if chunk:
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            LOGGER.debug("client disconnected while relaying response")
        except httpx.HTTPError as exc:
            LOGGER.warning("upstream stream interrupted: %s", type(exc).__name__)
        except OSError:
            LOGGER.debug("socket closed while relaying response")

    def handle_one_request(self) -> None:
        self._body_read = False
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True


__all__ = [
    "SERVICE_NAME",
    "BridgeHTTPServer",
    "BridgeRequestHandler",
    "create_server",
]
