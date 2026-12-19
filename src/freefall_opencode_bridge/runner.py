"""Locate Freefall, prepare its environment and run it behind the bridge."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

from .config import (
    DUMMY_API_KEY,
    PROVIDER_SPEC,
    BridgeSettings,
    bridge_api_base,
)
from .proxy import BridgeHTTPServer, create_server

FREEFALL_NOT_FOUND_MESSAGE = (
    "Freefall executable not found. Install it first, for example:\n"
    '  uv tool install "git+https://github.com/walidboulanouar/freefall"\n'
    "or pass --freefall-bin /path/to/freefall (or set FREEFALL_BIN)."
)


class FreefallNotFound(RuntimeError):
    """No usable Freefall executable could be located."""


def _candidates(explicit: str | Path | None) -> list[Path]:
    found: list[Path] = []
    if explicit:
        found.append(Path(explicit).expanduser())
    env_bin = os.environ.get("FREEFALL_BIN")
    if env_bin:
        found.append(Path(env_bin).expanduser())
    on_path = shutil.which("freefall")
    if on_path:
        found.append(Path(on_path))
    home = Path.home()
    names = ("freefall.exe", "freefall")
    if os.name == "nt":
        found.extend(home / ".local" / "bin" / name for name in names)
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            found.extend(Path(local_app_data) / "Microsoft" / "WinGet" / "Links" / n for n in names)
        app_data = os.environ.get("APPDATA")
        if app_data:
            found.extend(
                Path(app_data) / "uv" / "tools" / "freefall" / "Scripts" / name for name in names
            )
    else:
        found.extend(home / ".local" / "bin" / name for name in names)
        found.extend(
            home / ".local" / "share" / "uv" / "tools" / "freefall" / "bin" / n for n in names
        )
    return found


def find_freefall(explicit: str | Path | None = None) -> Path:
    """Locate the Freefall executable, raising :class:`FreefallNotFound`."""
    checked: list[str] = []
    for candidate in _candidates(explicit):
        checked.append(str(candidate))
        if candidate.is_file():
            return candidate
    details = "; ".join(checked) if checked else "nothing on PATH"
    raise FreefallNotFound(f"{FREEFALL_NOT_FOUND_MESSAGE} (checked: {details})")


def freefall_version(path: Path) -> str | None:
    """Return ``freefall --version`` output, or None if it cannot be queried."""
    try:
        completed = subprocess.run(
            [str(path), "--version"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    output = (completed.stdout or completed.stderr or "").strip()
    return output.splitlines()[0] if output else None


def freefall_env(port: int, host: str = "127.0.0.1") -> dict[str, str]:
    """Environment variables that point Freefall's DeepSeek provider at the bridge."""
    return {
        "FREEFALL_PROVIDER": PROVIDER_SPEC,
        "FREEFALL_DECIDER": "local",
        "FREEFALL_STT": "off",
        "FREEFALL_DEEPSEEK_BASE_URL": bridge_api_base(port, host),
        "DEEPSEEK_API_KEY": DUMMY_API_KEY,
    }


def bridge_child_env(base_url: str, base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build Freefall's child environment for one running bridge endpoint."""
    env = dict(os.environ if base_env is None else base_env)
    env.update(
        {
            "FREEFALL_PROVIDER": PROVIDER_SPEC,
            "FREEFALL_DEEPSEEK_BASE_URL": base_url,
            "DEEPSEEK_API_KEY": DUMMY_API_KEY,
        }
    )
    env.setdefault("FREEFALL_DECIDER", "local")
    env.setdefault("FREEFALL_STT", "off")
    return env


def run_freefall(
    args: Sequence[str],
    settings: BridgeSettings | None = None,
    *,
    freefall_bin: str | Path | None = None,
    base_env: dict[str, str] | None = None,
) -> int:
    """Run ``freefall <args>`` with a private ephemeral bridge on loopback."""
    executable = find_freefall(freefall_bin)
    effective = settings or BridgeSettings()
    effective = BridgeSettings(
        host="127.0.0.1",
        port=0,
        upstream=effective.upstream,
        model=effective.model,
        connect_timeout=effective.connect_timeout,
        read_timeout=effective.read_timeout,
        write_timeout=effective.write_timeout,
        max_body_bytes=effective.max_body_bytes,
        opencode_db=effective.opencode_db,
        session_id=effective.session_id,
        log_level=effective.log_level,
    ).validated()
    server: BridgeHTTPServer = create_server(effective)
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.2},
        name="freefall-opencode-bridge",
        daemon=True,
    )
    thread.start()
    base_url = f"http://127.0.0.1:{server.port}/v1"
    env = bridge_child_env(base_url, base_env)
    if effective.opencode_db is not None:
        env["FREEFALL_BRIDGE_OPENCODE_DB"] = str(effective.opencode_db)
    try:
        try:
            process = subprocess.Popen([str(executable), *args], env=env)
        except OSError as exc:
            raise FreefallNotFound(f"could not start Freefall ({executable}): {exc}") from exc
        try:
            return process.wait()
        except KeyboardInterrupt:
            with contextlib.suppress(OSError):
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    process.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=2)
            return 130
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def print_env(shell: str, port: int, host: str = "127.0.0.1") -> str:
    """Render environment exports for PowerShell, POSIX shells or JSON."""
    variables = freefall_env(port, host)
    if shell == "json":
        import json

        return json.dumps(variables, indent=2)
    lines: list[str] = []
    for key, value in variables.items():
        if shell == "powershell":
            lines.append(f'$env:{key} = "{value}"')
        elif shell == "cmd":
            lines.append(f"set {key}={value}")
        else:
            lines.append(f'export {key}="{value}"')
    return "\n".join(lines)


def python_executable() -> str:
    """Interpreter used to spawn the background bridge daemon."""
    return sys.executable
