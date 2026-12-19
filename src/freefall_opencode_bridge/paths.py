"""Well-known paths for OpenCode, Freefall and this bridge's runtime files."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR_NAME = "freefall-opencode-bridge"


def _home() -> Path:
    return Path.home()


def state_dir() -> Path:
    """Directory for daemon state, pid file and logs.

    Overridable with ``FREEFALL_BRIDGE_STATE_DIR`` (mainly for tests and
    portable installs).
    """
    override = os.environ.get("FREEFALL_BRIDGE_STATE_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else _home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        root = _home() / "Library" / "Application Support"
    else:
        base = os.environ.get("XDG_STATE_HOME")
        root = Path(base) if base else _home() / ".local" / "state"
    return root / APP_DIR_NAME


def state_file() -> Path:
    return state_dir() / "bridge.json"


def log_file() -> Path:
    return state_dir() / "bridge.log"


def opencode_db_candidates() -> list[Path]:
    """Candidate locations of OpenCode's SQLite database, most specific first."""
    candidates: list[Path] = []

    override = os.environ.get("FREEFALL_BRIDGE_OPENCODE_DB")
    if override:
        candidates.append(Path(override).expanduser())

    xdg_data = os.environ.get("XDG_DATA_HOME")
    if xdg_data:
        candidates.append(Path(xdg_data) / "opencode" / "opencode.db")

    home = _home()
    candidates.append(home / ".local" / "share" / "opencode" / "opencode.db")

    if sys.platform == "win32":
        for var in ("LOCALAPPDATA", "APPDATA"):
            base = os.environ.get(var)
            if base:
                candidates.append(Path(base) / "opencode" / "opencode.db")
    elif sys.platform == "darwin":
        candidates.append(home / "Library" / "Application Support" / "opencode" / "opencode.db")

    seen: set[Path] = set()
    unique: list[Path] = []
    for path in candidates:
        if path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


def default_opencode_db() -> Path:
    """First existing OpenCode database, else the primary candidate."""
    candidates = opencode_db_candidates()
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]


def opencode_config_dir() -> Path:
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    if xdg_config:
        return Path(xdg_config) / "opencode"
    return _home() / ".config" / "opencode"


def default_opencode_config() -> Path:
    """OpenCode's user configuration file.

    Prefers an existing ``opencode.jsonc``, then ``opencode.json``; otherwise
    returns the ``.jsonc`` path to create.
    """
    override = os.environ.get("FREEFALL_BRIDGE_OPENCODE_CONFIG")
    if override:
        return Path(override).expanduser()
    directory = opencode_config_dir()
    for name in ("opencode.jsonc", "opencode.json"):
        candidate = directory / name
        if candidate.is_file():
            return candidate
    return directory / "opencode.jsonc"
