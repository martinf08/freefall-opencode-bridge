# AGENTS.md

Guidance for AI coding agents working in this repository.

## What this project is

`freefall-opencode-bridge` has two parts:

1. A loopback OpenAI-compatible proxy (`fob serve`, `fob up`) that lets
   [Freefall](https://github.com/walidboulanouar/freefall) use the user's
   OpenCode Go credentials without copying tokens. It reads the active OpenCode
   OAuth credential read-only from OpenCode's SQLite database on every request,
   injects `Authorization`, a stable `x-opencode-session` header and an honest
   `User-Agent`, and forwards the request body verbatim (streaming included).
2. An installer (`fob install`) that adds Freefall's MCP server to OpenCode's
   `opencode.jsonc` while preserving comments, trailing commas, line endings
   and BOM, plus a `fob freefall ...` wrapper that embeds the bridge on an
   ephemeral port and injects Freefall's environment variables.

A Docker image and Compose file package the bridge/CLI for Linux, macOS and
Windows containers. See `docs/architecture.md` and `docs/docker.md`.

## Setup and checks

```bash
python -m venv .venv
# Windows: .venv\Scripts\python -m pip install -e ".[dev]"
# POSIX:   .venv/bin/python -m pip install -e ".[dev]"
ruff check src tests
ruff format --check src tests
mypy
pytest -q
```

CI runs those on Ubuntu, Windows and macOS with Python 3.11–3.13, plus a
Docker build/smoke job. Unit tests must never make real network calls; the only
real upstream call is the explicit `fob test` command or `-m integration` tests.

## Layout

- `src/freefall_opencode_bridge/config.py` — constants, settings, URL/host validation.
- `credentials.py` — read-only SQLite credential loader (never logs tokens).
- `paths.py` — XDG/platform paths and state dir.
- `jsonc.py` — comment-preserving JSONC parser and span patcher.
- `proxy.py` — loopback HTTP server, `/livez`, `/healthz`, Chat Completions proxy.
- `opencode.py` — install/uninstall/check the OpenCode MCP entry.
- `runner.py` — find Freefall, env injection, embedded bridge wrapper.
- `daemon.py` — `up`/`down`/`status`, state file, health polling.
- `cli.py` — argparse CLI (`fob` / `freefall-opencode-bridge`).
- `tests/` — pytest suite (fake tokens, temp SQLite DBs, mock transports).
- `Dockerfile`, `docker/entrypoint.sh`, `docker-compose.yml`, `.env.example`.
- `docs/` — architecture, Docker, troubleshooting.

## Invariants (do not break)

- **Secrets**: never print, log or return access tokens, refresh tokens, DSNs
  or full environment dumps. Token-bearing fields use `repr=False`; logs carry
  only method/path/status/timing and non-secret account metadata. Test tokens
  are fake (`st_test_...`).
- **Read-only database**: open `opencode.db` with `mode=ro`, never write to it
  or copy it. Database and schema failures must surface as actionable
  `CredentialError` messages without leaking data.
- **Loopback by default**: `127.0.0.1`/`localhost` only unless
  `FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK=1`; non-loopback hosts accept IP literals
  only (no hostnames), and cleartext upstream HTTP only on loopback. The local
  bearer token is a public placeholder and not an auth boundary.
- **No retry storms**: never retry `429`, `5xx`, timeouts or connection errors.
  Only a `401` may be retried once, and only if reloading the stored credential
  yields a different token.
- **Honest identity**: never spoof OpenCode's User-Agent or fake a session
  header; one stable `ses_<32 hex>` per bridge process is enough.
- **Forward verbatim**: do not rewrite request JSON or streaming chunks. JSON
  responses and SSE pass through unchanged. Errors use OpenAI-shaped JSON.
- **Preserve user config**: JSONC edits must keep comments, trailing commas,
  CRLF/LF, BOM and unrelated keys; always back up before writing; `--dry-run`
  writes nothing; validate the result by reparsing before replacing the file.
- **CLI output is ASCII** so Windows consoles (cp1252) never crash. Avoid em
  dashes and checkmarks in runtime strings.
- **Cross-platform**: Python 3.11+, Windows/macOS/Linux. Windows-specific code
  paths (detached daemon flags, `taskkill`, PID checks) need POSIX equivalents.
- Keep `src/` pure ASCII-compatible Python; ruff and strict mypy must stay green.

## When changing behavior

- Update the CLI help, README/INSTALL, `docs/docker.md` and `CHANGELOG.md`.
- Add or adjust tests in `tests/`; prefer temp dirs (`tmp_path`), fake DBs and
  mock transports. On Windows pass `env` carefully (child sockets need
  `SystemRoot`).
- Do not commit runtime state (`bridge.json`, logs, `.venv`, `.env`, real
  `opencode.db`, tokens). `.gitignore` and `.dockerignore` cover these.
- The public repo is intended to be usable by other AI agents: keep `INSTALL.md`
  deterministic and update `AGENTS.md` if commands or invariants change.
