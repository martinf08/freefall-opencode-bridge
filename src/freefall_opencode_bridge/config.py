"""Constants, settings and validation helpers."""

from __future__ import annotations

import ipaddress
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from . import __version__

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18765
DEFAULT_UPSTREAM = "https://opencode.ai/inference/go/openai/v1"
DEFAULT_MODEL = "deepseek-v4.1-flash"
PROVIDER_SPEC = f"deepseek:{DEFAULT_MODEL}"
DUMMY_API_KEY = "freefall-opencode-bridge-local"
USER_AGENT = (
    f"freefall-opencode-bridge/{__version__} "
    "(+https://github.com/martinf08/freefall-opencode-bridge)"
)
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
LOOPBACK_UPSTREAM_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
ALLOW_NON_LOOPBACK_ENV = "FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK"
_WILDCARD_HOSTS = frozenset({"0.0.0.0", "::", "[::]"})

DEFAULT_MAX_BODY_BYTES = 64 * 1024 * 1024
OPENCODE_INTEGRATION_ID = "opencode"
MCP_SERVER_NAME = "freefall"


class ConfigError(ValueError):
    """Invalid bridge or OpenCode configuration value."""


def non_loopback_allowed() -> bool:
    """True when the operator explicitly opted into a non-loopback bind."""
    return os.environ.get(ALLOW_NON_LOOPBACK_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def is_loopback_host(host: str) -> bool:
    """True for a loopback bind name or address."""
    return host.strip().lower() in LOOPBACK_HOSTS


def validate_host(host: str, *, allow_non_loopback: bool = False) -> str:
    """Return a normalized bind host or raise ``ConfigError``.

    Loopback is always allowed. Any other listen address must be an IP literal
    and requires the explicit ``FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK=1`` opt-in
    (used by the container image, where the server listens on 0.0.0.0 behind
    Docker's port publishing).
    """
    value = host.strip().lower()
    if value in LOOPBACK_HOSTS:
        return value
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    if allow_non_loopback:
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            pass
    raise ConfigError(
        "the bridge only binds to loopback (127.0.0.1 or localhost) by default; "
        f"refusing host {host!r}. For containers set "
        f"{ALLOW_NON_LOOPBACK_ENV}=1 and use an IP literal such as 0.0.0.0."
    )


def validate_upstream(url: str) -> str:
    """Validate and normalize the OpenAI-compatible upstream base URL."""
    value = url.strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme not in ("https", "http"):
        raise ConfigError(f"upstream URL must use https or http: {url!r}")
    if not parsed.hostname:
        raise ConfigError(f"upstream URL has no host: {url!r}")
    if parsed.username or parsed.password:
        raise ConfigError("upstream URL must not embed credentials")
    if parsed.scheme == "http" and parsed.hostname.lower() not in LOOPBACK_UPSTREAM_HOSTS:
        raise ConfigError("cleartext http upstream is only allowed on loopback")
    if parsed.fragment:
        raise ConfigError("upstream URL must not contain a fragment")
    return value


def validate_port(port: int, *, allow_ephemeral: bool = False) -> int:
    low = 0 if allow_ephemeral else 1
    if not low <= port <= 65535:
        raise ConfigError(f"port must be between {low} and 65535")
    return port


def new_session_id() -> str:
    """Stable OpenCode routing id for one bridge process/conversation."""
    return "ses_" + uuid.uuid4().hex


def client_host(host: str) -> str:
    """Address a local client should connect to for a given bind host."""
    value = host.strip().lower()
    if value in LOOPBACK_HOSTS or value in _WILDCARD_HOSTS:
        return "127.0.0.1"
    if ":" in value and not value.startswith("["):
        return f"[{value}]"
    return value


def bridge_api_base(port: int, host: str = DEFAULT_HOST) -> str:
    return f"http://{client_host(host)}:{port}/v1"


def bridge_root(port: int, host: str = DEFAULT_HOST) -> str:
    return bridge_api_base(port, host).removesuffix("/v1")


@dataclass(frozen=True)
class BridgeSettings:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    upstream: str = DEFAULT_UPSTREAM
    model: str = DEFAULT_MODEL
    connect_timeout: float = 15.0
    read_timeout: float = 300.0
    write_timeout: float = 30.0
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    opencode_db: Path | None = None
    session_id: str | None = None
    log_level: str = "INFO"

    def validated(self) -> BridgeSettings:
        host = validate_host(self.host, allow_non_loopback=non_loopback_allowed())
        upstream = validate_upstream(self.upstream)
        validate_port(self.port, allow_ephemeral=True)
        session_id = new_session_id() if not self.session_id else self.session_id
        return BridgeSettings(
            host=host,
            port=self.port,
            upstream=upstream,
            model=self.model.strip() or DEFAULT_MODEL,
            connect_timeout=_positive(self.connect_timeout, "connect_timeout"),
            read_timeout=_positive(self.read_timeout, "read_timeout"),
            write_timeout=_positive(self.write_timeout, "write_timeout"),
            max_body_bytes=int(_positive(self.max_body_bytes, "max_body_bytes")),
            opencode_db=self.opencode_db.expanduser() if self.opencode_db else None,
            session_id=session_id,
            log_level=self.log_level.upper(),
        )

    @property
    def chat_url(self) -> str:
        return f"{self.upstream}/chat/completions"

    @property
    def models_url(self) -> str:
        return f"{self.upstream}/models"


def _positive(value: float, name: str) -> float:
    if value <= 0:
        raise ConfigError(f"{name} must be positive")
    return value
