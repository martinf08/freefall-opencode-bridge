"""Tests for the container opt-in (non-loopback bind, /livez)."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest

from freefall_opencode_bridge.config import (
    ALLOW_NON_LOOPBACK_ENV,
    BridgeSettings,
    ConfigError,
    bridge_api_base,
    validate_host,
)
from freefall_opencode_bridge.daemon import health_url
from freefall_opencode_bridge.proxy import create_server


def test_non_loopback_is_refused_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ALLOW_NON_LOOPBACK_ENV, raising=False)
    with pytest.raises(ConfigError):
        validate_host("0.0.0.0")
    with pytest.raises(ConfigError):
        BridgeSettings(host="0.0.0.0", port=0).validated()


def test_non_loopback_opt_in_accepts_ip_literals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ALLOW_NON_LOOPBACK_ENV, "1")
    assert BridgeSettings(host="0.0.0.0", port=0).validated().host == "0.0.0.0"
    assert validate_host(" 192.168.1.20 ", allow_non_loopback=True) == "192.168.1.20"
    assert validate_host("::", allow_non_loopback=True) == "::"
    assert validate_host("localhost", allow_non_loopback=True) == "localhost"
    with pytest.raises(ConfigError):
        validate_host("bridge.example.com", allow_non_loopback=True)


def test_urls_display_loopback_for_wildcard_binds() -> None:
    assert bridge_api_base(18765, "0.0.0.0") == "http://127.0.0.1:18765/v1"
    assert bridge_api_base(18765, "localhost") == "http://127.0.0.1:18765/v1"
    assert bridge_api_base(18765, "::") == "http://127.0.0.1:18765/v1"
    assert bridge_api_base(18765, "::1") == "http://[::1]:18765/v1"
    assert health_url("0.0.0.0", 18765) == "http://127.0.0.1:18765/healthz"


@contextmanager
def running_container_server(
    monkeypatch: pytest.MonkeyPatch,
    make_credential: Callable[..., object],
) -> Iterator[int]:
    monkeypatch.setenv(ALLOW_NON_LOOPBACK_ENV, "1")
    calls = {"n": 0}

    def loader() -> object:
        calls["n"] += 1
        return make_credential()

    settings = BridgeSettings(host="0.0.0.0", port=0).validated()
    server = create_server(settings, credential_loader=loader)  # type: ignore[arg-type]
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        yield server.port, calls  # type: ignore[misc]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def _get(port: int, path: str, host_header: str | None = None) -> tuple[int, dict[str, str], bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        headers = {"Host": host_header} if host_header else {}
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def test_livez_answers_without_loading_credentials(
    monkeypatch: pytest.MonkeyPatch,
    make_credential: Callable[..., object],
) -> None:
    monkeypatch.setenv(ALLOW_NON_LOOPBACK_ENV, "1")
    settings = BridgeSettings(host="0.0.0.0", port=0).validated()

    def failing_loader() -> object:
        raise AssertionError("livez must not touch the credential")

    server = create_server(settings, credential_loader=failing_loader)  # type: ignore[arg-type]
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        status, headers, body = _get(server.port, "/livez")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
    assert status == 200
    payload = json.loads(body)
    assert payload["status"] == "ok"
    assert payload["service"] == "freefall-opencode-bridge"
    assert headers.get("Content-Type", "").startswith("application/json")


def test_non_loopback_bind_accepts_service_host_header(
    monkeypatch: pytest.MonkeyPatch,
    make_credential: Callable[..., object],
) -> None:
    with running_container_server(monkeypatch, make_credential) as (port, calls):
        status, _, body = _get(port, "/livez", host_header="bridge:18765")
        assert status == 200
        assert json.loads(body)["status"] == "ok"
        assert calls["n"] == 0
        status, _, body = _get(port, "/healthz")
        assert status == 200
        assert json.loads(body)["status"] == "ok"
        assert calls["n"] == 1


def test_loopback_bind_still_rejects_foreign_host_header(
    monkeypatch: pytest.MonkeyPatch,
    make_credential: Callable[..., object],
) -> None:
    monkeypatch.delenv(ALLOW_NON_LOOPBACK_ENV, raising=False)
    server = create_server(
        BridgeSettings(host="127.0.0.1", port=0).validated(),
        credential_loader=lambda: make_credential(),
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        status, _, _ = _get(server.port, "/livez", host_header="evil.example:18765")
        assert status == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
