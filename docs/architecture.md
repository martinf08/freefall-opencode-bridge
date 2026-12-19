# Architecture

## Overview

`freefall-opencode-bridge` is a single Python package with two integration
points:

1. **Freefall → OpenCode Go (planner path).** Freefall's native
   `deepseek:<model>` provider normally sends Chat Completions requests to
   DeepSeek with `DEEPSEEK_API_KEY`. The bridge instead listens on loopback and
   speaks the same OpenAI-compatible protocol, reading the OpenCode OAuth token
   from OpenCode's local SQLite database for each request.
2. **OpenCode → Freefall MCP (control path).** `fob install` wires
   `freefall mcp` into OpenCode's `mcp.servers`, so OpenCode can call
   Freefall's MCP tools (`freefall_observe`, `freefall_act`, `freefall_decide`,
   `freefall_run_task`, ...). The MCP entry's environment also points at the
   bridge, so a Freefall brain or MCP server launched by OpenCode can use
   OpenCode Go without any extra key.

```text
               planner path                               control path
 Freefall brain / CLI ──HTTP──▶ fob serve ──SQLite ro──▶ opencode.db
        ▲                            │                     (OpenCode OAuth)
        │                            └──HTTPS──▶ opencode.ai/inference/go/openai/v1
        │
        └── stdio MCP ── OpenCode ◀── config entry written by `fob install`
```

## Modules

| Module | Responsibility |
| --- | --- |
| `config.py` | Constants, `BridgeSettings`, validation of host/port/upstream, session IDs, loopback/non-loopback rules. |
| `paths.py` | OpenCode DB/config candidate paths and per-platform state directory. |
| `credentials.py` | Read-only SQLite loader for the active OpenCode credential; expiry checks; non-secret summaries. |
| `jsonc.py` | JSONC tokenizer/parser plus in-place span patcher preserving comments, trailing commas, layout and line endings. |
| `proxy.py` | `ThreadingHTTPServer` handler, `/livez`, `/healthz`, `/v1/chat/completions`, `/v1/models`, streaming relay, single 401 token-change retry. |
| `opencode.py` | Builds the MCP entry, installs/uninstalls it in `opencode.jsonc`, backs up, checks the entry. |
| `runner.py` | Finds the Freefall executable, builds its environment, starts the embedded bridge and runs Freefall as a child process. |
| `daemon.py` | State file, detached daemon launch (`up`), stop (`down`), health probing (`status`), foreground server (`serve`). |
| `cli.py` | argparse CLI, JSON output, human-readable diagnostics, `fob test`. |

## Request lifecycle (`POST /v1/chat/completions`)

1. **Host / auth / origin checks.** If bound to loopback, the `Host` header must
   be `127.0.0.1` or `localhost` (any port). `Origin`, if present, is rejected.
   The client must send `Authorization: Bearer freefall-opencode-bridge-local`
   (constant-time comparison). The local bearer is a public placeholder: the
   boundary is loopback binding, not the token.
2. **Body validation.** `Content-Length` is required (no chunked uploads),
   limited to 64 MiB by default, and must be a JSON object. Early error
   responses drain a bounded amount of the request body so the client receives
   the JSON error cleanly on Windows.
3. **Credential load.** `load_credential()` opens OpenCode's SQLite database
   read-only (`file:...?mode=ro`), selects the newest active row with
   `integration_id = 'opencode'`, parses its JSON and checks expiry. Failures
   return `503` with an OpenAI-shaped error whose code is
   `credential_not_found`, `credential_expired` or `credential_read_error`.
4. **Upstream request.** A persistent `httpx.Client` (trust_env off for
   redirects, `follow_redirects=False`, identity encoding) sends the body
   **verbatim** to `<upstream>/chat/completions` with:
   - `Authorization: Bearer <access token>`
   - `x-opencode-session: ses_<32 hex>` (stable for the bridge process)
   - `User-Agent: freefall-opencode-bridge/<version> (+https://github.com/martinf08/freefall-opencode-bridge)`
   - `Content-Type: application/json`, `Accept` from the client, `Accept-Encoding: identity`.
5. **Relay.** The upstream status and content type are copied; the response is
   streamed chunk by chunk to the client and flushed (SSE works unchanged).
   `Cache-Control: no-store` and `Connection: close` are added. Client
   disconnects are swallowed quietly.
6. **Errors and retry policy.** Transport errors → `502 upstream_unreachable`,
   timeouts → `504 upstream_timeout`. Only a `401` triggers a single reload of
   the credential and a retry if the token changed in the meantime (e.g.
   OpenCode refreshed it). `429`, `5xx` and all other upstream statuses are
   relayed as-is without retries.
7. **Logging.** Only method, path, status and elapsed milliseconds are logged;
   never headers, tokens, prompts, bodies or account identifiers.

## Freefall environment

`fob freefall <args...>` (and the `fob install` MCP entry) inject:

| Variable | Value | Why |
| --- | --- | --- |
| `FREEFALL_PROVIDER` | `deepseek:deepseek-v4.1-flash` | Freefall's native DeepSeek provider reads images, disables thinking, uses NORM1000 coordinates. |
| `FREEFALL_DEEPSEEK_BASE_URL` | `http://127.0.0.1:<port>/v1` | Point Freefall's DeepSeek provider at the loopback bridge (allowed as loopback HTTP). |
| `DEEPSEEK_API_KEY` | `freefall-opencode-bridge-local` | Freefall refuses an empty key; the bridge replaces it with the real OAuth token. |
| `FREEFALL_DECIDER` | `local` | Offline heuristic safety decider; no extra OpenAI key needed. |
| `FREEFALL_STT` | `off` | No speech-to-text unless the user configures one. |

`fob freefall` forces the first three in the child environment and sets the
last two only if not already present in the parent environment. It runs the
embedded bridge on an ephemeral loopback port, so it works alongside (or
without) the daemon on port 18765.

## Installer (JSONC preservation)

`jsonc.py` parses a JSONC document into a tree of nodes carrying character
spans (objects, arrays, properties, values). `patch_set` replaces the span of
an existing value or inserts a new property at the end of the target object,
inserting a comma after the previous last property when needed and rendering
new values with the document's detected indentation unit and newline style.
`patch_unset` removes the matching property and fixes commas around it. Both
validate that the resulting text reparses before it is returned. `opencode.py`
then re-parses the result and verifies the stored entry equals the expected
mapping, writes a timestamped backup beside the config, and atomically replaces
the file. A UTF-8 BOM, CRLF line endings and existing comments are preserved.

The default entry:

```json
{
  "type": "local",
  "command": ["<freefall>", "mcp"],
  "protocol": "legacy",
  "codemode": false,
  "disabled": false,
  "environment": {
    "FREEFALL_PROVIDER": "deepseek:deepseek-v4.1-flash",
    "FREEFALL_DECIDER": "local",
    "FREEFALL_STT": "off",
    "FREEFALL_DEEPSEEK_BASE_URL": "http://127.0.0.1:18765/v1",
    "DEEPSEEK_API_KEY": "freefall-opencode-bridge-local"
  }
}
```

`protocol: "legacy"` avoids OpenCode probing a newer MCP revision before
falling back; `codemode: false` exposes Freefall's tools directly on the
model's native tool list.

## Daemon lifecycle

- `fob up` validates settings (rejects port 0), checks for an existing healthy
  daemon, then launches `python -m freefall_opencode_bridge serve ...` with a
  hidden/detached process on Windows (`DETACHED_PROCESS`, new process group, no
  console) or a new session on POSIX. The server writes `bridge.json` with its
  PID and listening parameters. `up` polls `/healthz` and PID liveness until the
  daemon answers. On Windows a launcher process may exit while the real Python
  server continues, so readiness is confirmed via state + live PID + health
  rather than PID equality with the initial launcher.
- `fob down` checks PID liveness (Windows `OpenProcess`/exit code, POSIX
  `kill(pid, 0)`), stops the process tree (`taskkill /T /F` on Windows, SIGTERM
  then SIGKILL on POSIX), waits and removes `bridge.json`.
- `serve` logs to stderr; when launched by `up`, stderr is appended to
  `bridge.log`.

## Container design

The `runtime` image stage installs the built wheel into `/opt/venv` on
`python:<version>-slim-bookworm`, creates a non-root user (UID/GID 10001 by
default), and defaults to:

- `FREEFALL_BRIDGE_HOST=0.0.0.0`, `FREEFALL_BRIDGE_PORT=18765`,
  `FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK=1` — needed so a published port works
  inside the container;
- `FREEFALL_BRIDGE_OPENCODE_DB=/data/opencode/opencode.db` — mount the folder
  containing OpenCode's DB read-only at `/data/opencode`;
- `FREEFALL_BRIDGE_STATE_DIR=/state` — writable state volume.

`docker/entrypoint.sh` defaults to `fob serve`, prepends `fob` to known
subcommands (`doctor`, `test`, `env`, ...), and otherwise `exec`s the given
command. The image contains no OpenCode login and no token. `/livez` lets
health checks pass without a mounted database; `/healthz` reports `503` until a
usable credential is visible. See [docker.md](docker.md).
