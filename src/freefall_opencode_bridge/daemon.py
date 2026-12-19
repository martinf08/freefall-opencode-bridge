"""Background lifecycle for the loopback bridge (``up``/``down``/``status``)."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from . import __version__
from .config import BridgeSettings, client_host
from .paths import log_file, state_dir, state_file
from .proxy import BridgeHTTPServer, create_server

LOGGER = logging.getLogger("freefall_opencode_bridge.daemon")
_IS_WINDOWS = sys.platform == "win32"

HEALTH_TIMEOUT_SECONDS = 1.5
DEFAULT_START_TIMEOUT = 12.0

# On POSIX the daemon is launched through a tiny bootstrap that calls
# setsid() and execs the real command. Passing start_new_session=True to
# Popen would disable macOS's posix_spawn fast path and fall back to fork(),
# which can deadlock in a multi-threaded/pytest process before the child
# even starts; the bootstrap keeps posix_spawn and still detaches the daemon
# into its own session.
_POSIX_DETACH_BOOTSTRAP = "import os, sys; os.setsid(); os.execv(sys.argv[1], sys.argv[1:])"


class DaemonError(RuntimeError):
    """Raised when the background bridge cannot be started or stopped."""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _state_payload(server: BridgeHTTPServer) -> dict[str, Any]:
    settings = server.settings
    return {
        "pid": os.getpid(),
        "host": settings.host,
        "port": server.port,
        "upstream": settings.upstream,
        "model": settings.model,
        "session_id": settings.session_id,
        "version": __version__,
        "started_at": _utc_now(),
        "log_path": str(log_file()),
    }


def read_state() -> dict[str, Any] | None:
    path = state_file()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write_state(payload: dict[str, Any]) -> None:
    path = state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def remove_state(expected_pid: int | None = None) -> None:
    path = state_file()
    if not path.exists():
        return
    if expected_pid is not None:
        current = read_state()
        if current and current.get("pid") not in (None, expected_pid):
            return
    try:
        path.unlink()
    except OSError:
        LOGGER.debug("Could not remove state file %s", path)


def pid_alive(pid: int) -> bool:
    """Return True if a process with ``pid`` exists (no third-party deps)."""
    if pid <= 0:
        return False
    if _IS_WINDOWS:
        import ctypes
        from typing import Any as _Any

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        # getattr keeps this module importable and type-checkable off Windows.
        kernel32: _Any = getattr(ctypes, "windll").kernel32  # noqa: B009
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return int(code.value) == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    # On Linux a zombie still answers kill(pid, 0); treat it as dead by
    # reading its state from /proc (containers without an init reaper can
    # leave zombies behind for a while).
    proc_stat = f"/proc/{pid}/stat"
    if os.path.isdir("/proc"):
        try:
            with open(proc_stat, encoding="ascii", errors="replace") as handle:
                fields = handle.read()
        except OSError:
            pass
        else:
            closing = fields.rfind(")")
            if closing != -1 and fields[closing + 2 : closing + 3] in ("Z", "X"):
                return False
    # If the daemon is our direct child (for example when start_daemon and
    # stop_daemon run in the same process), reap it once it has exited so it
    # does not linger as a zombie on macOS, where kill(pid, 0) succeeds for
    # unreaped children. For non-children waitpid raises ChildProcessError.
    try:
        reaped, _ = os.waitpid(pid, getattr(os, "WNOHANG", 1))
    except (ChildProcessError, OSError):
        pass
    else:
        if reaped == pid:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def health_url(host: str, port: int) -> str:
    return f"http://{client_host(host)}:{port}/healthz"


def fetch_health(
    host: str, port: int, *, timeout: float = HEALTH_TIMEOUT_SECONDS
) -> dict[str, Any] | None:
    """Return the decoded ``/healthz`` payload, or None when unreachable."""
    try:
        response = httpx.get(
            health_url(host, port),
            timeout=timeout,
            headers={"Accept": "application/json"},
            trust_env=False,
        )
    except httpx.HTTPError:
        return None
    if response.status_code not in (200, 503):
        return None
    try:
        payload = response.json()
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _existing_daemon() -> dict[str, Any] | None:
    state = read_state()
    if not state:
        return None
    pid = state.get("pid")
    host = state.get("host")
    port = state.get("port")
    if not isinstance(pid, int) or not isinstance(host, str) or not isinstance(port, int):
        remove_state()
        return None
    if not pid_alive(pid):
        remove_state()
        return None
    return state


def _log_tail(log_path: Path, max_chars: int = 1200) -> str:
    """Last lines of the daemon log, appended to startup errors."""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    if not text:
        return ""
    return "\n--- bridge.log (tail) ---\n" + text[-max_chars:]


def start_daemon(
    settings: BridgeSettings,
    *,
    wait_seconds: float = DEFAULT_START_TIMEOUT,
) -> dict[str, Any]:
    """Start the bridge as a detached background process.

    Returns a dict with ``already_running`` and the state payload (plus
    ``health`` when reachable).
    """
    config = settings.validated()
    if config.port == 0:
        raise DaemonError("a fixed --port is required for the background daemon")
    if config.host == "localhost":
        config = replace(config, host="127.0.0.1")

    existing = _existing_daemon()
    if existing is not None:
        health = fetch_health(str(existing["host"]), int(existing["port"]))
        if health is not None:
            return {"already_running": True, **existing, "health": health}

    state_dir().mkdir(parents=True, exist_ok=True)
    log_path = log_file()
    command = [
        sys.executable,
        "-m",
        "freefall_opencode_bridge",
        "serve",
        "--host",
        config.host,
        "--port",
        str(config.port),
        "--upstream",
        config.upstream,
        "--model",
        config.model,
        "--log-level",
        config.log_level,
        "--write-state",
    ]
    if config.opencode_db is not None:
        command += ["--opencode-db", str(config.opencode_db)]

    creationflags = 0
    spawn_command = command
    if _IS_WINDOWS:
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        spawn_command = [sys.executable, "-c", _POSIX_DETACH_BOOTSTRAP, *command]
    env = os.environ.copy()
    env["FREEFALL_BRIDGE_STATE_DIR"] = str(state_dir())

    with open(log_path, "ab") as log_handle:
        try:
            process = subprocess.Popen(
                spawn_command,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                close_fds=True,
                creationflags=creationflags,
                env=env,
            )
        except OSError as exc:
            raise DaemonError(f"Could not launch the bridge process: {exc}") from exc

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        returncode = process.poll()
        if returncode is not None:
            raise DaemonError(
                f"The bridge exited during startup (code {returncode}). "
                f"Check the log at {log_path}.{_log_tail(log_path)}"
            )
        state = read_state()
        if state is not None:
            # Do not require state["pid"] == process.pid: on Windows some
            # Python launchers (including uv-managed venvs) start the real
            # interpreter in a child process, so the server PID can differ
            # from the Popen PID. Trust the state file the server wrote plus
            # a live health probe on the exact host and port we requested.
            state_pid = state.get("pid")
            if (
                isinstance(state_pid, int)
                and state.get("host") == config.host
                and state.get("port") == config.port
                and pid_alive(state_pid)
            ):
                health = fetch_health(config.host, config.port)
                if health is not None:
                    return {"already_running": False, **state, "health": health}
        time.sleep(0.15)

    raise DaemonError(
        f"The bridge did not become healthy within {wait_seconds:.0f}s. "
        f"Check the log at {log_path}.{_log_tail(log_path)}"
    )


def stop_daemon(*, wait_seconds: float = 6.0) -> dict[str, Any]:
    """Stop the background bridge. Never raises for an already-stopped daemon."""
    state = _existing_daemon()
    if state is None:
        return {"stopped": False, "reason": "not_running"}
    pid = int(state["pid"])
    if _IS_WINDOWS:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                check=False,
                capture_output=True,
                timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise DaemonError(f"Could not stop PID {pid}: {exc}") from exc
    else:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline and pid_alive(pid):
            time.sleep(0.1)
        if pid_alive(pid):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline and pid_alive(pid):
        time.sleep(0.1)
    alive = pid_alive(pid)
    if not alive:
        remove_state(expected_pid=pid)
    return {"stopped": not alive, "pid": pid, "still_running": alive}


def daemon_status() -> dict[str, Any]:
    """Describe the daemon from its state file and live health probe."""
    state = _existing_daemon()
    if state is None:
        return {"running": False, "state": None, "health": None}
    host = str(state["host"])
    port = int(state["port"])
    health = fetch_health(host, port)
    return {"running": health is not None, "state": state, "health": health}


def serve_forever(settings: BridgeSettings, *, write_state: bool = False) -> int:
    """Run the bridge HTTP server in the current process until interrupted."""
    config = settings.validated()
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        server = create_server(config)
    except OSError as exc:
        raise DaemonError(
            f"Could not bind {config.host}:{config.port}: {exc}. "
            "Is another bridge already running on this port?"
        ) from exc

    payload = _state_payload(server)
    if write_state:
        _write_state(payload)
    LOGGER.info(
        "listening on %s:%d (upstream=%s model=%s session=%s)",
        config.host,
        server.port,
        config.upstream,
        config.model,
        config.session_id,
    )
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if write_state:
            remove_state(expected_pid=os.getpid())
    return 0
