# Security policy

## Reporting a vulnerability

This is a small personal open-source project. Please report security issues
privately through GitHub's **Security advisory** ("Report a vulnerability") on
this repository rather than opening a public issue with exploit details. Do not
include real tokens, `opencode.db` files or account identifiers in reports.

## Design and threat model

### Assets

- The user's OpenCode OAuth access token stored in OpenCode's local
  `opencode.db` (SQLite, `credential` table, `integration_id = 'opencode'`).
- The user's OpenCode Go quota, billed to their OpenCode account.
- The user's screen content, which Freefall captures and sends to OpenCode Go
  when a task runs.

### Trust boundaries

- **The bridge is a local-only service.** By default it binds `127.0.0.1`
  only. Binding a non-loopback IP requires the explicit environment opt-in
  `FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK=1` (used inside the Docker image). Even
  then only IP literals are accepted, not arbitrary hostnames.
- **The local bearer token is not a secret.** Every bridge and Freefall MCP
  client sends `Authorization: Bearer freefall-opencode-bridge-local`. It is a
  public placeholder. The security boundary is loopback reachability plus
  cross-origin protections, not the token. The server rejects requests with a
  foreign `Origin` header and, when bound to loopback, requests with a
  non-loopback `Host` header. A local user who can make loopback HTTP requests
  can spend the signed-in user's quota.
- **Docker:** inside the container the bridge listens on `0.0.0.0:18765` and its
  token stays public. The Compose file publishes the port on
  `127.0.0.1:18765` by default and speaks plain HTTP (no TLS). Do not change the
  bind address to a non-loopback interface or expose the port to an untrusted
  network without putting an authenticating proxy in front. Anyone who can
  reach the port can spend the Go quota of the account whose `opencode.db` is
  mounted.
- **Upstream is fixed and validated.** The only proxied upstream is an
  OpenAI-compatible base URL validated at startup: `https://` (cleartext
  `http://` only on loopback), no embedded credentials, no fragment. Only
  `/v1/chat/completions`, `/v1/models` and health endpoints are served.
- **Credentials:** the bridge opens `opencode.db` read-only (`mode=ro`) per
  request, keeps the access token in memory for the outbound request, never
  logs headers or bodies, never copies tokens to its state directory, and never
  returns the token in health output (account label/email metadata and expiry
  only). The stdout/state/log content is safe to share when troubleshooting.
- **Token freshness:** the bridge does not write to the database or refresh
  OAuth tokens itself; OpenCode does. If the token is expired at read time the
  request fails with `503 credential_expired` and an actionable message. A
  single `401` is retried only if re-reading the database yields a different
  token (for example OpenCode just refreshed it).
- **No retry storms:** `429`, `5xx`, timeouts and transport errors are never
  retried, to respect upstream rate limits and avoid duplicate billing.
- **Honest client identity:** the bridge identifies itself with its own
  `User-Agent: freefall-opencode-bridge/<version> (+https://github.com/martinf08/freefall-opencode-bridge)`
  and a stable per-process `x-opencode-session: ses_<32 hex>`. It does not
  impersonate OpenCode, Claude Code or other validated clients.
- **Request handling:** request bodies are limited to 64 MiB by default, must
  be valid JSON objects, and only JSON content-type is accepted. The server
  never executes request content; it forwards it over HTTPS. Errors are
  OpenAI-shaped JSON without upstream bodies beyond a bounded error excerpt.
  Upstream redirects are not followed.
- **OpenCode config edits:** `fob install`/`uninstall` operate on the local
  config file, preserve unrelated content and comments, validate the result by
  reparsing, write a timestamped backup first, support `--dry-run`, and write
  atomically (temp file + replace).
- **Wrapper environment:** `fob freefall` starts an embedded bridge on an
  ephemeral loopback port and passes Freefall a placeholder `DEEPSEEK_API_KEY`
  and a loopback `FREEFALL_DEEPSEEK_BASE_URL`. It never passes the OpenCode
  token to Freefall.

### Out of scope

- Network security of the OpenCode Go gateway itself, and whether a given
  client or usage pattern complies with OpenCode's terms. The Go documentation
  states that traffic is monitored and lists validated clients; this bridge is
  not affiliated with OpenCode and does not claim to be an endorsed client. Use
  it at your own discretion and keep usage typical of an interactive coding
  agent.
- Screen content captured by Freefall and sent to OpenCode Go during tasks.
- Malicious code already running as the same local user.

## Fair use

OpenCode Go is a subscription service with abuse monitoring. This bridge only
forwards what Freefall sends; avoid automating high-volume loops, share the
subscription responsibly, and prefer `--dry-run` while preparing tasks.

## Supported versions

Only the latest release on `main` (currently 0.1.x) receives fixes.
