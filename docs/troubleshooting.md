# Troubleshooting

Run `fob doctor` first; it reports credential, Freefall, MCP config and daemon
issues separately.

## Credential errors returned by the bridge (`503`, OpenAI error `code`)

| Code | Cause | Fix |
| --- | --- | --- |
| `credential_not_found` | `opencode.db` not found, or it has no active row with `integration_id = 'opencode'`. | Open OpenCode and sign in. If the DB is in a non-standard location, set `FREEFALL_BRIDGE_OPENCODE_DB` or pass `--opencode-db`. |
| `credential_expired` | The stored OAuth access token's `expires` timestamp is in the past. The bridge refuses to send expired tokens. | Open OpenCode (it refreshes the session) or sign in again, then retry. |
| `credential_read_error` | The DB could not be opened, the `credential` table/schema differs, or the row's JSON is malformed. | Update OpenCode; check file permissions (the bridge opens it read-only); never edit the DB by hand. |

The bridge never refreshes tokens itself and never writes to `opencode.db`.

## `fob test` failures

- **`401` / `403` from upstream**: the OpenCode account is not entitled to
  OpenCode Go, the stored token is stale, or Go rejects the request. Open
  OpenCode / sign in again and check your Go subscription. The bridge relays
  `401`/`403` unchanged rather than hiding them.
- **`429`**: Go rate limit or subscription limit. The bridge does not retry
  `429`; wait and retry manually.
- **`502 upstream_unreachable` / `504 upstream_timeout`**: network, proxy or DNS
  issue reaching `opencode.ai`; the bridge does not retry. Check connectivity.
- **`thinking disabled: no`**: the model returned `reasoning_content` despite
  `thinking: {"type": "disabled"}`. Usually harmless for a real task; check
  whether upstream changed reasoning behavior.

## MCP / OpenCode issues

- **`opencode mcp list` does not show `freefall`**: you may be in a harness that
  sets its own `OPENCODE_CONFIG` (for example OpenChamber's managed config).
  Run `fob install --config <path to the config your OpenCode session uses>` or
  add the entry there manually. Restart OpenCode afterwards.
- **`freefall` shows as failed in OpenCode**: run `fob doctor`. Check that the
  configured executable path exists (`fob install` writes the absolute path
  found when it ran; re-run `fob install` if Freefall moved or was installed
  later). Freefall's MCP server must speak protocol `2025-11-25`, so
  `protocol: "legacy"` is expected.
- **Tools are not visible to the model**: `codemode: false` must be set on the
  entry and OpenCode restarted. Some models/providers hide MCP tools if the
  provider config disables tools; check OpenCode logs.
- **`fob install` refuses or reports an issue**: the existing
  `mcp.servers.freefall` entry has unexpected types. Run `fob uninstall
  --dry-run` / inspect the config, or fix the entry manually. Backups named
  `opencode.jsonc.before-freefall-bridge-*.bak` are written before every change.
- **Running `fob doctor` inside the Docker container** complains about missing
  Freefall/OpenCode CLI/config: expected. The bridge container does not include
  Freefall or your OpenCode config; use `fob test` or query `/healthz` there,
  and run `fob doctor` on the host.

## Freefall behavior

- **Freefall plans but never clicks**: in dry-run mode (default), or when
  Freefall MCP fell back to its local dry-run session because no Freefall brain
  or native client is connected. On Windows standalone `fob freefall run
  --live` injects real input; MCP control requires `freefall serve` with a
  connected client.
- **`open needs the Freefall app client`**: Freefall v0.3.0's standalone
  executor (and Windows preview client) cannot use the `open "App"` command.
  Ask for Start-menu/keyboard navigation (Windows) or use the native macOS app
  for `open`.
- **A live run types in a loop or misses the address bar**: weak planning models
  can repeat the same commands when the screen does not change as expected.
  Stop the run (Ctrl+C; Esc twice in a Freefall client), clean up leftover
  windows, simplify the task, and give explicit steps (for example "press
  ctrl+l, then type the URL, then press return"). `fob freefall` uses
  `deepseek:deepseek-v4.1-flash` on OpenCode Go by default; check the log under
  Freefall's `runs` directory if needed.
- **Live input does nothing on Windows**: the target window may be elevated
  (UIPI blocks non-elevated SendInput). Run Freefall at the same integrity level
  or target a non-elevated window.
- **`--mode drive` refused by the Freefall preview client**: expected in
  v0.3.0 headless clients; use `fob freefall run --live` on Windows or the
  native app.
- **`FREEFALL_PROVIDER` overridden**: `fob freefall` forces
  `deepseek:deepseek-v4.1-flash` and the loopback base URL; to use another model
  change the code or set the envs and run `freefall` directly against
  `fob serve`.

## Daemon issues

- **`fob up` says another daemon is running / port in use**: check `fob status`
  and `fob down`. Another process may own port 18765; choose `--port` (and pass
  the same port to `fob install`). On Windows, `netstat -ano | findstr :18765`
  shows the owner.
- **State exists but health fails**: the process may have been killed without
  cleanup; `fob down` cleans stale state, or delete `bridge.json` in the state
  directory. Logs are in `bridge.log` next to it.
- **Binding a non-loopback address fails**: set
  `FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK=1` and use an IP literal such as
  `0.0.0.0`; hostnames are refused. Only do this inside a container or trusted
  network; there is no TLS or real auth token.
- **Changed `--port` but MCP still uses 18765**: re-run `fob install --port N`
  (or edit the MCP entry's `FREEFALL_DEEPSEEK_BASE_URL`) and restart OpenCode.

## Docker issues

- **`/healthz` returns 503 `credential_not_found`**: the mounted directory does
  not contain `opencode.db` at `/data/opencode/opencode.db`, or the DB has no
  active OpenCode login. Mount the folder containing `opencode.db` read-only:
  `-v /path/to/opencode:/data/opencode:ro`. On Docker Desktop/Podman the path
  must be visible to the Linux VM; see [docker.md](docker.md).
- **`/livez` fails or port is closed**: the container is not running or the
  published bind address differs. Check `docker compose ps` / `docker logs`.
- **Permission denied reading `opencode.db`**: the container runs as UID/GID
  10001. Make the mounted directory readable (the file itself is usually
  readable if the directory is). On SELinux hosts add `:z` or an appropriate
  label; alternatively rebuild with `--build-arg UID=$(id -u) --build-arg
  GID=$(id -g)`.
- **Podman health shows "unhealthy"/ignored**: Podman's OCI image format
  ignores Dockerfile `HEALTHCHECK`; the image still works and `docker-compose.yml`
  defines a healthcheck for Compose. Test manually with `curl
  http://127.0.0.1:18765/livez` or `podman healthcheck run` when using Docker
  format (`podman build --format docker`).
- **`docker compose` cannot find `podman-compose`**: install `podman-compose`
  or use plain `podman build`/`podman run` commands from [docker.md](docker.md).

## Still stuck

Open an issue with the failing command, the last ~30 lines of the daemon log
(`bridge.log`) and `fob doctor --json`. Logs and doctor output never contain
tokens; still remove account email or paths you consider private.
