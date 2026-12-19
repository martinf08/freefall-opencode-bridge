# freefall-opencode-bridge

[![CI](https://github.com/martinf08/freefall-opencode-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/martinf08/freefall-opencode-bridge/actions/workflows/ci.yml)

A small, auditable local bridge that lets [Freefall](https://github.com/walidboulanouar/freefall)
use **OpenCode Go** as its planner without copying your OpenCode login into
Freefall, and a one-command installer that wires **Freefall's MCP server** into
**OpenCode**.

- **Bridge**: an OpenAI-compatible HTTP server on loopback (`127.0.0.1:18765`).
  For every request it reads OpenCode's stored OAuth session *read-only* from
  OpenCode's SQLite database, adds the OpenCode Go headers, forwards the body
  verbatim (including streaming), and never logs prompts or tokens.
- **Installer**: `fob install` adds the `freefall` MCP server to OpenCode's
  `opencode.jsonc` while preserving comments, trailing commas, formatting and
  all your other servers/settings. A timestamped backup is written first.
- **Wrapper**: `fob freefall run ...` starts an embedded bridge on an ephemeral
  port, injects the Freefall environment variables, runs Freefall, and cleans
  both up afterwards.
- **Docker**: a small headless, non-root image plus `docker-compose.yml` and
  Podman instructions. See [docs/docker.md](docs/docker.md).

It is designed for the scenario "OpenCode (with your Go model) thinks,
Freefall executes / observes", and for letting Freefall's own planner use
OpenCode Go's `deepseek-v4.1-flash` (DeepSeek V4.1 Flash 1214) when you have an
OpenCode Go subscription.

> Status: **0.1.0, early beta**. The Go gateway is a moving target; read
> [Security and fair use](#security-and-fair-use) and
> [Limitations](#limitations) before relying on it.

## How it works

```text
┌──────────────────────────┐        ┌──────────────────────────────┐
│ Freefall                 │        │ freefall-opencode-bridge     │
│  freefall run / serve   │        │  fob serve / fob freefall    │
│  provider deepseek:...  │──HTTP──▶│  127.0.0.1:18765 (loopback)  │
│  captures screen, plans  │  /v1/  │  adds Authorization,         │
│  through safety gate     │        │  x-opencode-session, UA      │
└──────────────────────────┘        └──────────────┬───────────────┘
                                                    │ read-only (SQLite)
                                     ┌──────────────▼───────────────┐
                                     │ OpenCode opencode.db          │
                                     │ credential(integration_id=    │
                                     │   'opencode', active=1)      │
                                     └──────────────┬───────────────┘
                                                    │ HTTPS
                                     ┌──────────────▼───────────────┐
                                     │ https://opencode.ai/          │
                                     │   inference/go/openai/v1      │
                                     └───────────────────────────────┘

┌──────────────────────────┐        ┌──────────────────────────────┐
│ OpenCode                 │──stdio─▶│ freefall mcp (Python)        │
│ mcp.servers.freefall     │  MCP   │ 9 freefall_* tools           │
└──────────────────────────┘        └──────────────────────────────┘
   `fob install` wires the second diagram; `fob up` powers the first.
```

More detail: [docs/architecture.md](docs/architecture.md).

## Quick start (native)

Prerequisites:

- OpenCode is installed and you are signed in to an account that has an
  OpenCode Go subscription (the bridge reads `~/.local/share/opencode/opencode.db`).
- [Freefall](https://github.com/walidboulanouar/freefall) is installed
  (`freefall --version` on `PATH`; v0.3.0 tested). On Windows/Linux v0.3.0 is
  a preview; see [Freefall releases](https://github.com/walidboulanouar/freefall/releases/latest).
- Python 3.11+ and [uv](https://docs.astral.sh/uv/) (or plain `pip`).

Install:

```bash
uv tool install "git+https://github.com/martinf08/freefall-opencode-bridge.git"
# or, from a local checkout:
# uv tool install --force .
```

Then:

```bash
fob install          # add Freefall MCP server to OpenCode config (backup first)
fob up               # start the bridge daemon on 127.0.0.1:18765
fob doctor           # check credential, Freefall, MCP wiring, daemon
fob test             # one tiny real OpenCode Go request through the bridge
```

`fob test` consumes a tiny amount of Go quota; it is the only command in the
quick start that talks to the network upstream.

Run Freefall through the embedded bridge:

```bash
# Dry run: Freefall plans from screenshots, no input is injected.
fob freefall run --dry-run --text "Open Chrome and summarize the top news on news.google.com"

# Live run: Freefall can really click and type through its Windows input backend.
# Review the flags first: --no-confirm disables interactive confirmations.
fob freefall run --live --yes-live --no-confirm --max-turns 8 \
  --text "Open Google Chrome, go to https://news.google.com/ and read the top 3 headlines."
```

`fob freefall` always starts its own embedded bridge on an ephemeral loopback
port, so it does not require (or conflict with) the background daemon.

To run the daemon separately instead (for example for the OpenCode MCP server
wired by `fob install`), start it and load the matching environment variables
in the shell that launches plain `freefall`:

```bash
fob up
fob env --shell powershell   # prints exports to load; or: bash, cmd, json
# Then in that shell: freefall run --dry-run --text "..." uses the daemon.
```

For the MCP scenario ("OpenCode observes/plans, Freefall executes"), restart
OpenCode after `fob install` and check:

```bash
opencode mcp list   # should show: freefall connected
```

## Quick start (Docker)

The image runs the bridge and CLI; it is the flexible way to run the bridge on
Linux, macOS or Windows with Docker/Podman.

```bash
cp .env.example .env        # set OPENCODE_DATA_DIR to the folder holding opencode.db
docker compose up -d --build
docker compose run --rm --no-deps bridge test
```

Publish the port on `127.0.0.1` only. Full instructions, Podman notes, path
recipes per OS and security caveats: [docs/docker.md](docs/docker.md).

## Commands

| Command | What it does |
| --- | --- |
| `fob install [--config PATH] [--freefall PATH] [--port N] [--host H] [--dry-run] [--json]` | Adds/updates `mcp.servers.freefall` in OpenCode's JSONC config, with a timestamped backup. |
| `fob uninstall [--config PATH] [--dry-run] [--json]` | Removes `mcp.servers.freefall` (backup first). |
| `fob serve [--host H] [--port N] [--upstream URL] [--model M] [--opencode-db PATH] [--log-level L]` | Foreground bridge. |
| `fob up [--json]` / `fob down [--json]` / `fob status [--json]` | Manage the background bridge daemon (state: `bridge.json`, log: `bridge.log`). |
| `fob doctor [--json]` | Checks Python, OpenCode credential, Freefall executable, MCP config entry and daemon. |
| `fob test [--timeout N] [--json]` | Starts an embedded bridge and makes one minimal streaming request to OpenCode Go (`max_tokens: 16`, thinking disabled). Uses a little Go quota. |
| `fob env [--shell powershell\|bash\|cmd\|json]` | Prints the environment variables Freefall needs for a separately running bridge. |
| `fob freefall [--freefall-bin PATH] [--opencode-db PATH] <freefall args...>` | Starts an embedded bridge, runs the Freefall executable with the right environment, forwards its exit code. |

### HTTP endpoints

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/livez` | Always `200` while the process is alive. Does not read credentials. Used by container health checks. |
| `GET` | `/healthz` | `200` with non-secret metadata when the OpenCode credential is usable, `503` with an error code otherwise. |
| `POST` | `/v1/chat/completions`, `/chat/completions` | OpenAI-compatible Chat Completions proxy (JSON and SSE streaming). Requires `Authorization: Bearer freefall-opencode-bridge-local`. |
| `GET` | `/v1/models`, `/models` | Proxied to the upstream with the OpenCode credential. |

The local bearer value is a fixed public placeholder, not a real secret: the
bridge is protected by binding to loopback, and the token only prevents random
web pages from using it via cross-origin requests. It is not an authentication
boundary.

## Configuration

Environment variables read by the CLI and server:

| Variable | Default | Meaning |
| --- | --- | --- |
| `FREEFALL_BRIDGE_HOST` | `127.0.0.1` | Bind host. Only loopback (`127.0.0.1`, `localhost`) unless `FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK` is set. |
| `FREEFALL_BRIDGE_PORT` | `18765` | Listen port. |
| `FREEFALL_BRIDGE_UPSTREAM` | `https://opencode.ai/inference/go/openai/v1` | OpenAI-compatible upstream base URL. Cleartext `http://` is allowed only on loopback. |
| `FREEFALL_BRIDGE_MODEL` | `deepseek-v4.1-flash` | Informational label shown in health output (`/v1/models` is proxied to upstream). |
| `FREEFALL_BRIDGE_OPENCODE_DB` | auto-detected (`~/.local/share/opencode/opencode.db` etc.) | Path to OpenCode's `opencode.db`. |
| `FREEFALL_BRIDGE_OPENCODE_CONFIG` | auto-detected `~/.config/opencode/opencode.jsonc` | Config file edited by `fob install`/`uninstall`/`doctor`. |
| `FREEFALL_BRIDGE_STATE_DIR` | `%LOCALAPPDATA%\freefall-opencode-bridge`, `~/Library/Application Support/freefall-opencode-bridge`, or `~/.local/state/freefall-opencode-bridge` | Daemon state (`bridge.json`) and log (`bridge.log`). |
| `FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK` | unset | Opt-in for non-loopback IP binds (containers). Allows IP literals such as `0.0.0.0`; arbitrary hostnames are refused. |
| `FREEFALL_BIN` | auto-detected | Freefall executable used by `fob install`, `fob doctor` and `fob freefall`. |

Variables injected into the Freefall MCP server entry and the `fob freefall`
child process:

| Variable | Value |
| --- | --- |
| `FREEFALL_PROVIDER` | `deepseek:deepseek-v4.1-flash` |
| `FREEFALL_DEEPSEEK_BASE_URL` | `http://127.0.0.1:<port>/v1` |
| `DEEPSEEK_API_KEY` | `freefall-opencode-bridge-local` (placeholder; the real credential never leaves the bridge) |
| `FREEFALL_DECIDER` | `local` (offline heuristics; override before running if you want another decider) |
| `FREEFALL_STT` | `off` |

Freefall's native `deepseek:<model>` provider is used because it already reads
images, sends `thinking: {"type": "disabled"}` (supported by the Go DeepSeek
endpoint and important for latency), and uses Freefall's NORM1000 click grid.

### Why not point Freefall directly at OpenCode Go?

You can, with an `openai-compatible` provider and a Console API key in the
environment, but you lose the things this bridge handles for you:

- OpenCode Go requires a stable `x-opencode-session` header on every request;
  the bridge sends one per process (`ses_` + 32 hex chars).
- The bridge uses an honest, descriptive `User-Agent`
  (`freefall-opencode-bridge/0.1.0 (+https://github.com/martinf08/...)`); it
  does **not** impersonate OpenCode or another validated client.
- It reuses your already-configured OpenCode OAuth login, opened read-only from
  OpenCode's database, with no key to paste and no token stored by the bridge.
- It forwards Freefall's `thinking: {"type": "disabled"}` payload unchanged;
  a generic `openai-compatible` configuration may leave thinking on by default.

Traffic on OpenCode Go is monitored and the provider documents validated
clients. Keep your use light and typical of an interactive agent; see
[Security and fair use](#security-and-fair-use).

## Security and fair use

- **Loopback only by default.** Binding any non-loopback address requires the
  explicit `FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK=1` opt-in (used inside the
  Docker image, where the host should publish `127.0.0.1:18765:18765` only).
- **No token copying or logging.** The bridge opens `opencode.db` read-only
  (`mode=ro`) for each request, keeps the access token in memory only for the
  outbound request, never logs headers/bodies, and never writes tokens to disk.
- **No proxy for arbitrary hosts.** Only `/v1/chat/completions`,
  `/v1/models` and health endpoints exist; the upstream URL is validated.
- **No retry storms.** `429`, `5xx` and timeouts are relayed/returned without
  retries. The single retry is for a `401` when OpenCode has refreshed the
  stored token in the meantime.
- **Honest client identity.** The bridge never spoofs the OpenCode User-Agent;
  see OpenCode Go docs for the client expectations and usage limits.
- **Docker caveat.** The bridge speaks plain HTTP and its local token is a
  public placeholder. Inside a container the listen address is non-loopback;
  only publish the port on the host's loopback interface, or put it behind
  something that authenticates.

Full threat model and reporting: [SECURITY.md](SECURITY.md).

## Limitations

- OpenCode Go credentials are read from OpenCode's local database. You must
  sign in with OpenCode and keep it around to refresh the OAuth session; if the
  stored token is expired, run OpenCode or sign in again. The bridge refuses
  expired credentials with a clear `credential_expired` error instead of
  sending them.
- The bridge does not refresh OAuth tokens itself; it relies on OpenCode doing
  that. The database location/schema is auto-detected for common installs and
  can be overridden.
- Freefall v0.3.0 standalone `freefall run --live` injects input on Windows
  (UIPI: elevated windows need elevation). Its standalone executor cannot use
  the `open "App"` command (`open needs the Freefall app client`); the planner
  launches apps via the Windows Start menu / keyboard shortcuts instead. On
  Linux use the native Freefall Linux preview client (X11/Wayland) on the host;
  the Docker image is the bridge, not a desktop.
- The Freefall Windows/Linux previews are unsigned/preview quality. Screen
  frames go to OpenCode Go when you run a task: only run tasks you are
  comfortable sharing your screen with. Use `--dry-run` first.
- MCP wiring only adds the `freefall` entry to OpenCode's config; restart
  OpenCode to pick it up. Without a connected Freefall client or brain, the
  MCP server runs in dry-run local mode (it still captures the screen locally
  and simulates commands).
- The Go gateway, its model IDs and OpenCode's SQLite schema can change. This
  project is unaffiliated with OpenCode and Freefall.

## Prior art and alternatives

Checked while building this; none is a drop-in equivalent of the Go-credential
bridge:

- [martinf08/oplire](https://github.com/martinf08/oplire): Rust OpenCode API
  bridge/diagnostics/proxy management, not computer-use or Freefall related.
- [pandejesal/wingsuit](https://github.com/pandejesal/wingsuit): hardened
  Freefall fork with a desktop brain and its own safety-gated MCP tools
  (`ws_*`); installs its own brain/MCP wiring rather than bridging OpenCode Go
  credentials into Freefall.
- [gulijushi-svg/freefall-mcp-live](https://github.com/gulijushi-svg/freefall-mcp-live):
  patches Freefall 0.3.0 MCP local sessions to allow live background/guide
  modes on Windows without a native client; complementary to this bridge.
- [alien177122/opencode-deepfall](https://github.com/alien177122/opencode-deepfall):
  macOS OpenCode plugin inspired by Freefall.
- Freefall issue #1059 (testing Freefall on Windows through OpenCode) and
  [OpenCode MCP docs](https://opencode.ai/docs/mcp-servers).

## Documentation

- [INSTALL.md](INSTALL.md) — step-by-step install and AI-agent runbook.
- [AGENTS.md](AGENTS.md) — instructions for AI coding agents working on this repo.
- [docs/docker.md](docs/docker.md) — Docker, Compose and Podman.
- [docs/architecture.md](docs/architecture.md) — request lifecycle and design.
- [docs/troubleshooting.md](docs/troubleshooting.md) — common errors and fixes.
- [SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) ·
  [CHANGELOG.md](CHANGELOG.md).

## Development

```bash
python -m venv .venv
# Windows: .venv\Scripts\pip install -e ".[dev]"   POSIX: .venv/bin/pip install -e ".[dev]"
ruff check src tests
ruff format --check src tests
mypy
pytest --cov
```

Unit tests use fake credentials and a mock/local transport; they never call
OpenCode Go.

## License

MIT — see [LICENSE](LICENSE).
