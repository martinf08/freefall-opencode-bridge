"""Command-line interface for freefall-opencode-bridge (``fob``)."""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from . import __version__
from .config import (
    DEFAULT_HOST,
    DEFAULT_MAX_BODY_BYTES,
    DEFAULT_MODEL,
    DEFAULT_PORT,
    DEFAULT_UPSTREAM,
    DUMMY_API_KEY,
    BridgeSettings,
    ConfigError,
)
from .credentials import CredentialError, load_credential, resolve_opencode_db
from .daemon import (
    DaemonError,
    daemon_status,
    serve_forever,
    start_daemon,
    stop_daemon,
)
from .opencode import (
    OpenCodeConfigError,
    check_mcp_entry,
    install_mcp,
    uninstall_mcp,
)
from .paths import default_opencode_config, log_file
from .proxy import create_server
from .runner import (
    FreefallNotFound,
    find_freefall,
    freefall_version,
    print_env,
    run_freefall,
)

LOGGER = logging.getLogger("freefall_opencode_bridge.cli")


def _positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an integer: {value!r}") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


def _env(name: str, fallback: str) -> str:
    """Read a non-empty environment override, else return ``fallback``."""
    return os.environ.get(name, "").strip() or fallback


def _env_port(fallback: int = DEFAULT_PORT) -> int:
    raw = _env("FREEFALL_BRIDGE_PORT", str(fallback))
    try:
        return _port(raw)
    except argparse.ArgumentTypeError as exc:
        raise ConfigError(f"FREEFALL_BRIDGE_PORT: {exc}") from exc


def _add_bridge_options(
    parser: argparse.ArgumentParser, *, port_default: int | None = None
) -> None:
    if port_default is None:
        port_default = _env_port()
    parser.add_argument(
        "--host",
        default=_env("FREEFALL_BRIDGE_HOST", DEFAULT_HOST),
        help="bind host (default: 127.0.0.1, or FREEFALL_BRIDGE_HOST)",
    )
    parser.add_argument(
        "--port",
        type=_port,
        default=port_default,
        help=f"listen port (default: {port_default}, or FREEFALL_BRIDGE_PORT)",
    )
    parser.add_argument(
        "--upstream",
        default=_env("FREEFALL_BRIDGE_UPSTREAM", DEFAULT_UPSTREAM),
        help="OpenAI-compatible upstream base URL (or FREEFALL_BRIDGE_UPSTREAM)",
    )
    parser.add_argument(
        "--model",
        default=_env("FREEFALL_BRIDGE_MODEL", DEFAULT_MODEL),
        help="informational model label shown in health output (or FREEFALL_BRIDGE_MODEL)",
    )
    parser.add_argument(
        "--opencode-db", help="path to OpenCode's opencode.db (auto-detected by default)"
    )
    parser.add_argument("--log-level", default="INFO", help="DEBUG, INFO, WARNING or ERROR")


def _settings_from_args(
    args: argparse.Namespace, *, port_override: int | None = None
) -> BridgeSettings:
    db = Path(args.opencode_db).expanduser() if args.opencode_db else None
    return BridgeSettings(
        host=args.host,
        port=args.port if port_override is None else port_override,
        upstream=args.upstream,
        model=args.model,
        max_body_bytes=DEFAULT_MAX_BODY_BYTES,
        opencode_db=db,
        log_level=args.log_level,
    ).validated()


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def _cmd_serve(args: argparse.Namespace) -> int:
    settings = _settings_from_args(args)
    return serve_forever(settings, write_state=bool(args.write_state))


def _cmd_up(args: argparse.Namespace) -> int:
    settings = _settings_from_args(args)
    result = start_daemon(settings)
    state = {key: value for key, value in result.items() if key != "health"}
    health = result.get("health") or {}
    if args.json:
        _print_json(result)
        return 0
    if result.get("already_running"):
        print(
            f"Bridge already running (pid {state.get('pid')}) at http://{state.get('host')}:{state.get('port')}"
        )
    else:
        print(
            f"Bridge started (pid {state.get('pid')}) at http://{state.get('host')}:{state.get('port')}"
        )
    print(f"Health: {health.get('status', 'unknown')}  log: {state.get('log_path', log_file())}")
    return 0


def _cmd_down(args: argparse.Namespace) -> int:
    result = stop_daemon()
    if args.json:
        _print_json(result)
        return 0
    if result.get("stopped"):
        print(f"Bridge stopped (pid {result.get('pid')}).")
    elif result.get("still_running"):
        print(f"Bridge process {result.get('pid')} is still running.", file=sys.stderr)
        return 1
    else:
        print("Bridge is not running.")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    result = daemon_status()
    if args.json:
        _print_json(result)
        return 0
    state = result.get("state")
    if not state:
        print("Bridge is not running.")
        return 1
    health = result.get("health") or {}
    print(f"Running: {'yes' if result.get('running') else 'no'}")
    print(f"PID:     {state.get('pid')}")
    print(f"URL:     http://{state.get('host')}:{state.get('port')}/v1")
    print(f"Model:   {state.get('model')}")
    print(f"Session: {state.get('session_id')}")
    print(f"Health:  {health.get('status', 'unreachable')}")
    if isinstance(health.get("credential"), dict):
        credential = health["credential"]
        print(
            "Account: "
            f"{credential.get('account') or 'unknown'} "
            f"(token expires {credential.get('expires_at') or 'unknown'})"
        )
    if not result.get("running"):
        print(
            f"Process {state.get('pid')} exists but /healthz is not answering. Check {log_file()}."
        )
        return 1
    return 0


def _cmd_install(args: argparse.Namespace) -> int:
    config = Path(args.config).expanduser() if args.config else None
    freefall = find_freefall(args.freefall)
    result = install_mcp(
        config_path=config,
        freefall_path=freefall,
        port=args.port,
        host=args.host,
        dry_run=bool(args.dry_run),
    )
    if args.json:
        _print_json(
            {
                "config_path": str(result.config_path),
                "changed": result.changed,
                "dry_run": result.dry_run,
                "backup_path": str(result.backup_path) if result.backup_path else None,
                "freefall_path": str(result.freefall_path),
                "entry": result.entry,
            }
        )
        return 0
    if not result.changed:
        print(f"MCP server 'freefall' is already up to date in {result.config_path}")
        return 0
    verb = "Would update" if result.dry_run else "Updated"
    print(f"{verb} {result.config_path}")
    print(f"Freefall: {result.freefall_path}")
    print(
        "Environment: FREEFALL_PROVIDER=deepseek:deepseek-v4.1-flash, "
        "FREEFALL_DECIDER=local, FREEFALL_STT=off, "
        f"FREEFALL_DEEPSEEK_BASE_URL=http://{args.host}:{args.port}/v1"
    )
    if result.backup_path:
        print(f"Backup: {result.backup_path}")
    if result.dry_run and result.preview is not None:
        print("--- preview ---")
        print(result.preview)
    if not result.dry_run:
        print("Next: start the bridge with `fob up`, then restart OpenCode or start a new session.")
    return 0


def _cmd_uninstall(args: argparse.Namespace) -> int:
    config = Path(args.config).expanduser() if args.config else None
    result = uninstall_mcp(config_path=config, dry_run=bool(args.dry_run))
    if args.json:
        _print_json(
            {
                "config_path": str(result.config_path),
                "changed": result.changed,
                "dry_run": result.dry_run,
                "backup_path": str(result.backup_path) if result.backup_path else None,
            }
        )
        return 0
    if not result.changed:
        print(f"No 'freefall' MCP server entry in {result.config_path}")
        return 0
    verb = "Would remove" if result.dry_run else "Removed"
    print(f"{verb} MCP server 'freefall' from {result.config_path}")
    if result.backup_path:
        print(f"Backup: {result.backup_path}")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool | None, detail: str, *, required: bool = True) -> None:
        checks.append({"name": name, "ok": ok, "required": required, "detail": detail})

    py_ok = sys.version_info >= (3, 11)
    add("python", py_ok, f"{platform.python_version()} ({sys.executable})")

    try:
        db_path = resolve_opencode_db(
            Path(args.opencode_db).expanduser() if args.opencode_db else None
        )
        credential = load_credential(db_path)
        summary = credential.summary()
        add(
            "opencode-credential",
            True,
            f"account={summary.get('account') or 'unknown'} org={summary.get('org') or 'unknown'} "
            f"token_expires={summary.get('expires_at')} db={db_path}",
        )
    except CredentialError as exc:
        add("opencode-credential", False, str(exc))

    freefall_path: Path | None = None
    try:
        freefall_path = find_freefall(args.freefall)
        version = freefall_version(freefall_path)
        add("freefall", True, f"{freefall_path} ({version or 'version unknown'})")
    except FreefallNotFound as exc:
        add("freefall", False, str(exc))

    config_path = Path(args.config).expanduser() if args.config else default_opencode_config()
    try:
        issues = check_mcp_entry(config_path, freefall_path, port=args.port, host=args.host)
        if issues:
            add("opencode-mcp-config", False, "; ".join(issues) + " - run `fob install`")
        else:
            add("opencode-mcp-config", True, f"{config_path}: mcp.servers.freefall is wired")
    except (OpenCodeConfigError, ConfigError) as exc:
        add("opencode-mcp-config", False, str(exc))

    opencode_cli = shutil.which("opencode")
    add(
        "opencode-cli",
        bool(opencode_cli),
        str(opencode_cli)
        if opencode_cli
        else "not found on PATH (optional; needed only to use OpenCode)",
        required=False,
    )

    status = daemon_status()
    state = status.get("state")
    if state is None:
        add(
            "bridge-daemon",
            None,
            "not running - start it with `fob up` (required for OpenCode MCP; optional with `fob freefall`)",
            required=False,
        )
    elif status.get("running"):
        health = status.get("health") or {}
        add(
            "bridge-daemon",
            True,
            f"pid {state.get('pid')} {health.get('status', 'ok')} on http://{state.get('host')}:{state.get('port')}",
            required=False,
        )
    else:
        add(
            "bridge-daemon",
            False,
            f"state file points to pid {state.get('pid')} but /healthz is unreachable; run `fob down` then `fob up`",
            required=False,
        )

    failed = [item for item in checks if item["required"] and not item["ok"]]
    if args.json:
        _print_json({"ok": not failed, "checks": checks})
        return 1 if failed else 0
    for item in checks:
        mark = "OK  " if item["ok"] else ("--  " if item["ok"] is None else "FAIL")
        print(f"[{mark}] {item['name']}: {item['detail']}")
    print("Status:", "ready" if not failed else f"{len(failed)} required check(s) failed")
    return 1 if failed else 0


def _collect_stream_reply(response: httpx.Response) -> dict[str, Any]:
    """Parse an OpenAI-style SSE or JSON response without logging raw bodies."""
    content_type = response.headers.get("content-type", "")
    if "text/event-stream" not in content_type:
        response.read()
        payload = response.json()
        choice = (payload.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        return {
            "text": str(message.get("content") or ""),
            "reasoning": bool(message.get("reasoning_content")),
            "finish_reason": choice.get("finish_reason"),
            "usage": payload.get("usage") or {},
        }

    text_parts: list[str] = []
    reasoning = False
    finish_reason: str | None = None
    usage: dict[str, Any] = {}
    for raw_line in response.iter_lines():
        line = raw_line.strip()
        if not line.startswith("data:"):
            continue
        data = line[len("data:") :].strip()
        if not data or data == "[DONE]":
            continue
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            continue
        if isinstance(event.get("usage"), dict):
            usage = event["usage"]
        for choice in event.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta") or {}
            if delta.get("reasoning_content"):
                reasoning = True
            if isinstance(delta.get("content"), str):
                text_parts.append(delta["content"])
            if choice.get("finish_reason"):
                finish_reason = str(choice["finish_reason"])
    return {
        "text": "".join(text_parts),
        "reasoning": reasoning,
        "finish_reason": finish_reason,
        "usage": usage,
    }


def _cmd_test(args: argparse.Namespace) -> int:
    settings = BridgeSettings(
        host="127.0.0.1",
        port=0,
        upstream=args.upstream,
        model=args.model,
        read_timeout=args.timeout,
        opencode_db=Path(args.opencode_db).expanduser() if args.opencode_db else None,
    ).validated()
    try:
        credential = load_credential(settings.opencode_db)
    except CredentialError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    server = create_server(settings)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
    )
    thread.start()
    started = time.perf_counter()
    try:
        payload = {
            "model": settings.model,
            "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
            "stream": True,
            "max_tokens": 16,
            "thinking": {"type": "disabled"},
        }
        with (
            httpx.Client(
                timeout=httpx.Timeout(args.timeout, connect=15.0), trust_env=False
            ) as client,
            client.stream(
                "POST",
                f"{server.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {DUMMY_API_KEY}"},
                json=payload,
            ) as response,
        ):
            elapsed = time.perf_counter() - started
            if response.status_code != 200:
                response.read()
                body = response.text[:500].replace("\n", " ")
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "status": response.status_code,
                            "elapsed_seconds": round(elapsed, 2),
                            "error": body,
                        },
                        indent=2,
                        ensure_ascii=False,
                    )
                )
                return 1
            parsed = _collect_stream_reply(response)
    except httpx.HTTPError as exc:
        print(
            json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, indent=2),
            file=sys.stderr,
        )
        return 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    elapsed = time.perf_counter() - started
    summary = {
        "ok": bool(parsed["text"].strip()) and not parsed["reasoning"],
        "reply": parsed["text"].strip()[:120],
        "finish_reason": parsed["finish_reason"],
        "reasoning_content_present": parsed["reasoning"],
        "usage": parsed["usage"],
        "elapsed_seconds": round(elapsed, 2),
        "upstream": settings.upstream,
        "model": settings.model,
        "account": credential.summary().get("account"),
    }
    if args.json:
        _print_json(summary)
    else:
        print(f"Bridge round-trip: {'OK' if summary['ok'] else 'FAILED'}")
        print(f"Model:   {summary['model']}")
        print(f"Reply:   {summary['reply']!r} ({summary['elapsed_seconds']} s)")
        print(
            f"Thinking disabled: {'yes' if not summary['reasoning_content_present'] else 'no (reasoning_content returned)'}"
        )
        if parsed["usage"]:
            print(f"Usage:   {json.dumps(parsed['usage'])}")
    return 0 if summary["ok"] else 1


def _cmd_env(args: argparse.Namespace) -> int:
    print(print_env(args.shell, args.port, args.host))
    return 0


def _cmd_freefall(args: argparse.Namespace) -> int:
    forwarded = list(args.freefall_args)
    if forwarded and forwarded[0] == "--":
        forwarded = forwarded[1:]
    if not forwarded:
        print(
            'error: missing Freefall arguments. Example: fob freefall run --dry-run --text "open Chrome"',
            file=sys.stderr,
        )
        return 2
    settings = BridgeSettings(
        opencode_db=Path(args.opencode_db).expanduser() if args.opencode_db else None,
    ).validated()
    return run_freefall(forwarded, settings, freefall_bin=args.freefall_bin)


def _cmd_version(_args: argparse.Namespace) -> int:
    print(f"freefall-opencode-bridge {__version__}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fob",
        description=(
            "Loopback bridge that lets Freefall use OpenCode Go credentials, "
            "and installer for Freefall's MCP server in OpenCode."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve = subparsers.add_parser("serve", help="run the bridge in the foreground")
    _add_bridge_options(serve)
    serve.add_argument("--write-state", action="store_true", help=argparse.SUPPRESS)
    serve.set_defaults(handler=_cmd_serve)

    up = subparsers.add_parser("up", help="start the bridge as a background daemon")
    _add_bridge_options(up)
    up.add_argument("--json", action="store_true")
    up.set_defaults(handler=_cmd_up)

    down = subparsers.add_parser("down", help="stop the background bridge daemon")
    down.add_argument("--json", action="store_true")
    down.set_defaults(handler=_cmd_down)

    status = subparsers.add_parser("status", help="show daemon status and health")
    status.add_argument("--json", action="store_true")
    status.set_defaults(handler=_cmd_status)

    install = subparsers.add_parser(
        "install", help="add the Freefall MCP server to OpenCode's config"
    )
    install.add_argument(
        "--config", help="OpenCode config path (default: auto-detected opencode.jsonc)"
    )
    install.add_argument(
        "--freefall", help="path to the freefall executable (default: auto-detected)"
    )
    install.add_argument(
        "--host", default=DEFAULT_HOST, help="bridge host written in the MCP environment"
    )
    install.add_argument(
        "--port",
        type=_port,
        default=DEFAULT_PORT,
        help="bridge port written in the MCP environment",
    )
    install.add_argument(
        "--dry-run", action="store_true", help="show changes without writing files"
    )
    install.add_argument("--json", action="store_true")
    install.set_defaults(handler=_cmd_install)

    uninstall = subparsers.add_parser(
        "uninstall", help="remove the Freefall MCP server from OpenCode's config"
    )
    uninstall.add_argument("--config", help="OpenCode config path (default: auto-detected)")
    uninstall.add_argument("--dry-run", action="store_true")
    uninstall.add_argument("--json", action="store_true")
    uninstall.set_defaults(handler=_cmd_uninstall)

    doctor = subparsers.add_parser(
        "doctor", help="check OpenCode credentials, Freefall, MCP wiring and daemon"
    )
    doctor.add_argument("--config", help="OpenCode config path (default: auto-detected)")
    doctor.add_argument("--freefall", help="path to the freefall executable")
    doctor.add_argument("--opencode-db", help="path to OpenCode's opencode.db")
    doctor.add_argument("--host", default=_env("FREEFALL_BRIDGE_HOST", DEFAULT_HOST))
    doctor.add_argument("--port", type=_port, default=_env_port())
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(handler=_cmd_doctor)

    test = subparsers.add_parser(
        "test",
        help="make one tiny real OpenCode Go request through the bridge (uses a little Go quota)",
    )
    test.add_argument("--model", default=_env("FREEFALL_BRIDGE_MODEL", DEFAULT_MODEL))
    test.add_argument("--upstream", default=_env("FREEFALL_BRIDGE_UPSTREAM", DEFAULT_UPSTREAM))
    test.add_argument("--opencode-db", help="path to OpenCode's opencode.db")
    test.add_argument(
        "--timeout", type=_positive_float, default=120.0, help="read timeout in seconds"
    )
    test.add_argument("--json", action="store_true")
    test.set_defaults(handler=_cmd_test)

    env = subparsers.add_parser(
        "env", help="print the Freefall environment variables for the bridge"
    )
    env.add_argument("--shell", choices=("powershell", "bash", "cmd", "json"), default="powershell")
    env.add_argument("--host", default=DEFAULT_HOST)
    env.add_argument("--port", type=_port, default=DEFAULT_PORT)
    env.set_defaults(handler=_cmd_env)

    freefall = subparsers.add_parser(
        "freefall",
        help="run Freefall with an embedded bridge (e.g. `fob freefall run --live --text ...`)",
    )
    freefall.add_argument("--freefall-bin", help="path to the freefall executable")
    freefall.add_argument("--opencode-db", help="path to OpenCode's opencode.db")
    freefall.add_argument("freefall_args", nargs=argparse.REMAINDER)
    freefall.set_defaults(handler=_cmd_freefall)

    subparsers.add_parser("version", help="print the version").set_defaults(handler=_cmd_version)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = args.handler
    try:
        return int(handler(args))
    except (
        ConfigError,
        OpenCodeConfigError,
        CredentialError,
        FreefallNotFound,
        DaemonError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
