"""Read-modify-write helpers for OpenCode's JSONC configuration."""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from . import jsonc
from .config import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    DUMMY_API_KEY,
    MCP_SERVER_NAME,
    PROVIDER_SPEC,
    ConfigError,
    bridge_api_base,
)
from .paths import default_opencode_config

OPENCODE_SCHEMA = "https://opencode.ai/config.json"
_MCP_PATH = ("mcp", "servers", MCP_SERVER_NAME)


class OpenCodeConfigError(ConfigError):
    """OpenCode's configuration file could not be read or patched safely."""


@dataclass(frozen=True)
class InstallResult:
    config_path: Path
    changed: bool
    backup_path: Path | None
    freefall_path: Path
    entry: dict[str, Any]
    dry_run: bool = False
    preview: str | None = None


def default_entry(
    freefall_path: Path,
    *,
    port: int = DEFAULT_PORT,
    host: str = DEFAULT_HOST,
) -> dict[str, Any]:
    """The OpenCode MCP server entry that connects it to Freefall."""
    return {
        "type": "local",
        "command": [str(freefall_path), "mcp"],
        "protocol": "legacy",
        "codemode": False,
        "disabled": False,
        "environment": {
            "FREEFALL_PROVIDER": PROVIDER_SPEC,
            "FREEFALL_DECIDER": "local",
            "FREEFALL_STT": "off",
            "FREEFALL_DEEPSEEK_BASE_URL": bridge_api_base(port, host),
            "DEEPSEEK_API_KEY": DUMMY_API_KEY,
        },
    }


def _read_config(path: Path) -> tuple[str, bool]:
    raw = path.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise OpenCodeConfigError(f"{path} is not valid UTF-8: {exc}") from exc
    return text, has_bom


def _atomic_write(path: Path, text: str, *, bom: bool) -> None:
    data = text.encode("utf-8")
    if bom:
        data = b"\xef\xbb\xbf" + data
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temp_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            with contextlib.suppress(OSError):
                shutil.copymode(path, temp_path)
        os.replace(temp_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            temp_path.unlink()
        raise


def _backup_path(path: Path, timestamp: str | None) -> Path:
    stamp = timestamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = path.with_name(f"{path.name}.before-freefall-bridge-{stamp}.bak")
    counter = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}.before-freefall-bridge-{stamp}-{counter}.bak")
        counter += 1
    return candidate


def _make_backup(path: Path) -> Path:
    backup = _backup_path(path, None)
    shutil.copy2(path, backup)
    return backup


def _parse_root(text: str, path: Path) -> jsonc.JsonObject:
    try:
        root = jsonc.parse_jsonc(text)
    except jsonc.JsoncError as exc:
        raise OpenCodeConfigError(f"{path} is not valid JSONC: {exc}") from exc
    if not isinstance(root, jsonc.JsonObject):
        raise OpenCodeConfigError(f"{path}: top-level JSON value must be an object")
    return root


def install_mcp(
    config_path: Path | None = None,
    freefall_path: Path | None = None,
    *,
    port: int = DEFAULT_PORT,
    host: str = DEFAULT_HOST,
    dry_run: bool = False,
) -> InstallResult:
    """Register the Freefall MCP server in OpenCode's user configuration."""
    path = (config_path or default_opencode_config()).expanduser()
    if freefall_path is None:
        raise OpenCodeConfigError("a Freefall executable path is required")
    entry = default_entry(freefall_path, port=port, host=host)

    if path.exists():
        original, has_bom = _read_config(path)
    else:
        original = '{\n  "$schema": "' + OPENCODE_SCHEMA + '"\n}\n'
        has_bom = False

    _parse_root(original, path)
    try:
        updated = jsonc.patch_set(original, _MCP_PATH, entry)
    except jsonc.JsoncError as exc:
        raise OpenCodeConfigError(f"could not patch {path}: {exc}") from exc
    stored = jsonc.get_value(updated, _MCP_PATH)
    if stored != entry:
        raise OpenCodeConfigError("patched configuration did not contain the expected entry")

    changed = not path.exists() or updated != original
    if dry_run:
        return InstallResult(
            config_path=path,
            changed=changed,
            backup_path=None,
            freefall_path=freefall_path,
            entry=entry,
            dry_run=True,
            preview=updated,
        )
    if not changed:
        return InstallResult(
            config_path=path,
            changed=False,
            backup_path=None,
            freefall_path=freefall_path,
            entry=entry,
        )

    backup = _make_backup(path) if path.exists() else None
    _atomic_write(path, updated, bom=has_bom)
    return InstallResult(
        config_path=path,
        changed=True,
        backup_path=backup,
        freefall_path=freefall_path,
        entry=entry,
    )


def uninstall_mcp(
    config_path: Path | None = None,
    *,
    dry_run: bool = False,
) -> InstallResult:
    """Remove the Freefall MCP server entry from OpenCode's user configuration."""
    path = (config_path or default_opencode_config()).expanduser()
    if not path.exists():
        raise OpenCodeConfigError(f"OpenCode configuration not found at {path}")
    original, has_bom = _read_config(path)
    _parse_root(original, path)
    try:
        updated, changed = jsonc.patch_unset(original, _MCP_PATH)
    except jsonc.JsoncError as exc:
        raise OpenCodeConfigError(f"could not patch {path}: {exc}") from exc
    entry = jsonc.get_value(original, _MCP_PATH)
    if entry is None:
        entry = {}
    if dry_run:
        return InstallResult(
            config_path=path,
            changed=changed,
            backup_path=None,
            freefall_path=Path(""),
            entry=entry if isinstance(entry, dict) else {},
            dry_run=True,
            preview=updated if changed else None,
        )
    if not changed:
        return InstallResult(
            config_path=path,
            changed=False,
            backup_path=None,
            freefall_path=Path(""),
            entry=entry if isinstance(entry, dict) else {},
        )
    backup = _make_backup(path)
    _atomic_write(path, updated, bom=has_bom)
    return InstallResult(
        config_path=path,
        changed=True,
        backup_path=backup,
        freefall_path=Path(""),
        entry=entry if isinstance(entry, dict) else {},
    )


def _same_path(first: object, second: Path) -> bool:
    if not isinstance(first, str) or not first:
        return False
    try:
        return os.path.normcase(os.path.abspath(first)) == os.path.normcase(
            os.path.abspath(str(second))
        )
    except OSError:
        return False


def check_mcp_entry(
    config_path: Path | None = None,
    freefall_path: Path | None = None,
    *,
    port: int = DEFAULT_PORT,
    host: str = DEFAULT_HOST,
) -> list[str]:
    """Return human-readable issues with the installed MCP entry (empty is good)."""
    path = (config_path or default_opencode_config()).expanduser()
    if not path.exists():
        return [f"OpenCode configuration not found at {path} (run: fob install)"]
    try:
        text, _ = _read_config(path)
        _parse_root(text, path)
    except (OSError, OpenCodeConfigError) as exc:
        return [f"cannot read OpenCode configuration {path}: {exc}"]
    entry = jsonc.get_value(text, _MCP_PATH)
    if not isinstance(entry, dict):
        return [f"MCP server {MCP_SERVER_NAME!r} is not registered in {path} (run: fob install)"]

    issues: list[str] = []
    if entry.get("type") != "local":
        issues.append("MCP entry type should be 'local'")
    command = entry.get("command")
    if not isinstance(command, list) or len(command) < 2 or command[-1] != "mcp":
        issues.append("MCP entry command should end with 'mcp'")
    elif freefall_path is not None and not _same_path(command[0], freefall_path):
        issues.append(
            f"MCP entry points to {command[0]!r} instead of {str(freefall_path)!r} "
            "(run: fob install --force)"
        )
    if entry.get("protocol") != "legacy":
        issues.append("MCP entry should set protocol='legacy' for Freefall's 2025-11-25 server")
    if entry.get("codemode") is not False:
        issues.append("MCP entry should set codemode=false so freefall_* tools are native")
    if entry.get("disabled") is True:
        issues.append("MCP entry is disabled")

    expected_env = cast(
        dict[str, str],
        default_entry(freefall_path or Path("freefall"), port=port, host=host)["environment"],
    )
    environment = entry.get("environment")
    if not isinstance(environment, dict):
        issues.append("MCP entry has no environment block for Freefall's provider settings")
    else:
        for key, value in expected_env.items():
            if environment.get(key) != value:
                issues.append(f"MCP environment {key} should be {value!r}")
    return issues
