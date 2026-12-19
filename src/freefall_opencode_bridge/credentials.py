"""Read-only access to OpenCode's stored OAuth credential.

The bridge never copies, prints or logs the token. It opens OpenCode's
SQLite database read-only for every request, so a token refreshed by OpenCode
is picked up immediately without restarting the bridge.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import OPENCODE_INTEGRATION_ID
from .paths import default_opencode_db, opencode_db_candidates


class CredentialError(RuntimeError):
    """Base class for credential lookup failures (never contains secrets)."""

    code = "credential_error"


class CredentialNotFound(CredentialError):
    code = "credential_not_found"


class CredentialExpired(CredentialError):
    code = "credential_expired"


class CredentialReadError(CredentialError):
    code = "credential_read_error"


@dataclass(frozen=True)
class OpenCodeCredential:
    access_token: str = field(repr=False)
    expires_at_ms: int | float | None
    db_path: Path
    label: str = ""
    account_id: str | None = None
    email: str | None = None
    org_name: str | None = None

    @property
    def expires_at(self) -> datetime | None:
        if self.expires_at_ms is None:
            return None
        return datetime.fromtimestamp(self.expires_at_ms / 1000, tz=UTC)

    def is_expired(self, now_ms: float | None = None) -> bool:
        if self.expires_at_ms is None:
            return False
        current = time.time() * 1000 if now_ms is None else now_ms
        return self.expires_at_ms <= current

    def summary(self, now_ms: float | None = None) -> dict[str, Any]:
        """Non-secret metadata suitable for logs, JSON output and health checks."""
        expires = self.expires_at
        return {
            "source": "opencode-db",
            "db_path": str(self.db_path),
            "label": self.label,
            "account": self.email or self.account_id,
            "org": self.org_name,
            "expires_at": expires.isoformat() if expires else None,
            "expires_in_seconds": (
                int(
                    (self.expires_at_ms - (time.time() * 1000 if now_ms is None else now_ms)) / 1000
                )
                if self.expires_at_ms is not None
                else None
            ),
            "expired": self.is_expired(now_ms),
        }


def resolve_opencode_db(explicit: Path | None = None) -> Path:
    """Return the OpenCode database path to use.

    Explicit path wins, then ``FREEFALL_BRIDGE_OPENCODE_DB`` (handled by
    :func:`opencode_db_candidates`), then the first existing well-known file.
    """
    if explicit is not None:
        return explicit.expanduser()
    candidates = opencode_db_candidates()
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return default_opencode_db()


def load_credential(
    db_path: Path | None = None,
    *,
    now_ms: float | None = None,
) -> OpenCodeCredential:
    """Load and validate the active OpenCode credential from SQLite."""
    path = resolve_opencode_db(db_path)
    if not path.is_file():
        checked = ", ".join(str(item) for item in opencode_db_candidates())
        raise CredentialNotFound(
            f"OpenCode database not found at {path}. Sign in with OpenCode first "
            f"(or set FREEFALL_BRIDGE_OPENCODE_DB). Checked: {checked}"
        )

    try:
        uri = f"{path.resolve().as_uri()}?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=5.0) as connection:
            row = connection.execute(
                """
                SELECT value, label, time_updated
                FROM credential
                WHERE integration_id = ? AND active = 1
                ORDER BY time_updated DESC
                LIMIT 1
                """,
                (OPENCODE_INTEGRATION_ID,),
            ).fetchone()
    except sqlite3.Error as exc:
        raise CredentialReadError(
            f"Could not read OpenCode credentials from {path}: {exc}. "
            "Update OpenCode if its database schema changed."
        ) from exc

    if row is None:
        raise CredentialNotFound(
            f"No active OpenCode credential in {path}. "
            "Open OpenCode and sign in to your OpenCode account, then retry."
        )

    raw_value, label, _updated = row
    try:
        value = json.loads(raw_value)
    except (TypeError, json.JSONDecodeError) as exc:
        raise CredentialReadError("OpenCode credential entry is not valid JSON.") from exc
    if not isinstance(value, dict):
        raise CredentialReadError("OpenCode credential entry has an unexpected shape.")

    access = value.get("access")
    if not isinstance(access, str) or not access.strip():
        raise CredentialReadError(
            "OpenCode credential has no access token. Sign in again from OpenCode."
        )

    expires = value.get("expires")
    expires_ms: int | float | None = None
    if isinstance(expires, (int, float)) and not isinstance(expires, bool):
        expires_ms = expires
    elif expires is not None:
        raise CredentialReadError("OpenCode credential has an invalid expiry timestamp.")

    metadata = value.get("metadata")
    meta: dict[str, Any] = metadata if isinstance(metadata, dict) else {}

    def _text(key: str) -> str | None:
        item = meta.get(key)
        return item if isinstance(item, str) and item else None

    credential = OpenCodeCredential(
        access_token=access,
        expires_at_ms=expires_ms,
        db_path=path,
        label=label if isinstance(label, str) else "",
        account_id=_text("accountID"),
        email=_text("email"),
        org_name=_text("orgName"),
    )

    current = time.time() * 1000 if now_ms is None else now_ms
    if credential.is_expired(current):
        expired_at = credential.expires_at
        when = expired_at.isoformat() if expired_at else "an unknown time"
        raise CredentialExpired(
            f"OpenCode credential expired at {when}. Open OpenCode or sign in again "
            "so it refreshes the stored token, then retry."
        )
    return credential
