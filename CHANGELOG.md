# Changelog

All notable changes to this project are documented in this file. The format is
based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this
project adheres to [Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-19

First public-ready release.

### Added

- Loopback OpenAI-compatible bridge (`fob serve`, default `127.0.0.1:18765`)
  that reads the active OpenCode credential read-only from `opencode.db` on
  every request, adds `Authorization`, a stable `x-opencode-session` and an
  honest `User-Agent`, and forwards Chat Completions requests verbatim,
  including SSE streaming.
- Endpoints `/v1/chat/completions`, `/chat/completions`, `/v1/models`,
  `/models`, `/healthz` (credential-aware) and `/livez` (liveness).
- Daemon lifecycle: `fob up`, `fob down`, `fob status` with state file, log
  file, health polling and platform-specific detached process handling.
- OpenCode MCP config installer: `fob install` / `fob uninstall` update
  `mcp.servers.freefall` in `opencode.jsonc` while preserving comments,
  trailing commas, line endings, BOM and unrelated keys; timestamped backups,
  `--dry-run`, atomic writes, and `fob doctor` validation.
- `fob freefall ...` wrapper: starts an embedded bridge on an ephemeral loopback
  port, injects Freefall environment variables (`FREEFALL_PROVIDER`,
  `FREEFALL_DEEPSEEK_BASE_URL`, placeholder `DEEPSEEK_API_KEY`,
  `FREEFALL_DECIDER=local`, `FREEFALL_STT=off`), forwards Freefall arguments
  and exit code, and cleanly stops the child and bridge.
- `fob doctor` diagnostics, `fob test` minimal real request check, and
  `fob env --shell powershell|bash|cmd|json` output.
- Container support: multi-stage `Dockerfile` (non-root, health check,
  multi-Python build arg), `docker/entrypoint.sh`, `docker-compose.yml`,
  `.env.example`, `.dockerignore`, explicit non-loopback opt-in
  (`FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK=1`) with `/livez`, and documentation for
  Docker, Compose and Podman across Linux, macOS and Windows.
- Documentation: README, INSTALL runbook for humans/AI agents, AGENTS.md,
  SECURITY.md, CONTRIBUTING.md, architecture, Docker and troubleshooting guides.
- Test suite (pytest, ~200 tests) covering JSONC parsing/patching, credentials,
  proxy streaming/retries/errors, installer, runner, daemon, CLI and container
  behavior; strict mypy and ruff checks.
- CI workflow matrix (Ubuntu, Windows, macOS; Python 3.11–3.13) and Docker
  build/smoke job; Dependabot configuration.

### Known limitations

- Does not refresh OpenCode OAuth tokens itself; relies on OpenCode's stored
  session being current.
- Docker image is the bridge/CLI only; Freefall desktop control runs on the
  host (Windows standalone or Linux preview client).
- OpenCode's database location/schema is auto-detected for common installs and
  can be overridden with `FREEFALL_BRIDGE_OPENCODE_DB`.
