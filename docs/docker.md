# Docker / Podman / Linux guide

The image packages `freefall-opencode-bridge` (the loopback OpenAI-compatible
bridge and CLI). It runs the same on Linux, macOS and Windows with Docker,
Podman or any OCI runtime, and is the easiest way to use the bridge on Linux
or inside WSL.

> **What the container is not:** it is not a desktop and does not contain
> Freefall's GUI or a browser. Freefall's live desktop control on Linux uses the
> native Freefall Linux preview (X11/Wayland) on the host, or a VM with a
> desktop; this container supplies the OpenCode Go planner path for it.

## TL;DR (Docker Compose)

```bash
git clone https://github.com/martinf08/freefall-opencode-bridge.git
cd freefall-opencode-bridge
cp .env.example .env
# Edit OPENCODE_DATA_DIR in .env to the folder containing opencode.db
docker compose up -d --build
docker compose run --rm --no-deps bridge doctor
docker compose run --rm --no-deps bridge test    # one tiny real Go request
curl -fsS http://127.0.0.1:18765/livez
curl -fsS http://127.0.0.1:18765/healthz
```

Point Freefall on the host at the published loopback port:

```bash
fob env --shell powershell   # (or bash/cmd/json) prints the variables below
# FREEFALL_PROVIDER=deepseek:deepseek-v4.1-flash
# FREEFALL_DECIDER=local
# FREEFALL_STT=off
# FREEFALL_DEEPSEEK_BASE_URL=http://127.0.0.1:18765/v1
# DEEPSEEK_API_KEY=freefall-opencode-bridge-local
```

Then run Freefall with those variables exported, for example on Windows
PowerShell:

```powershell
$env:FREEFALL_PROVIDER = "deepseek:deepseek-v4.1-flash"
$env:FREEFALL_DECIDER = "local"
$env:FREEFALL_STT = "off"
$env:FREEFALL_DEEPSEEK_BASE_URL = "http://127.0.0.1:18765/v1"
$env:DEEPSEEK_API_KEY = "freefall-opencode-bridge-local"
freefall run --dry-run --text "Open Chrome and summarize the top news on news.google.com"
```

Stop everything with `docker compose down` (state volume is kept; add `-v` to
delete it).

## Where is `OPENCODE_DATA_DIR`?

The container mounts the folder that contains `opencode.db` (read-only) at
`/data/opencode`. Default Compose value is `${HOME}/.local/share/opencode`.

| Host | Typical path |
| --- | --- |
| Linux | `/home/you/.local/share/opencode` |
| macOS (OpenCode CLI) | `/Users/you/Library/Application Support/opencode` or `/Users/you/.local/share/opencode` |
| macOS (Docker Desktop) | `/Users/you/...` is shared with the VM by default |
| Windows + Docker Desktop | `C:/Users/you/AppData/Local/opencode` (forward slashes recommended in `.env`) |
| Windows + Podman (WSL machine) | A path inside the WSL VM, or a Windows path mounted via `podman machine set --rootful` / volume sharing; test with `podman run --rm -v C:\folder:/data:ro alpine ls /data` first |

If you are unsure, locate the DB on the host:

```bash
# Linux
find ~/.local/share ~/.config -name opencode.db 2>/dev/null
# macOS
find ~/Library/Application\ Support ~/.local/share -name opencode.db 2>/dev/null
```

```powershell
# Windows
Get-ChildItem $env:LOCALAPPDATA,$env:APPDATA,"$env:USERPROFILE\.local\share\opencode" -Filter opencode.db -Recurse -ErrorAction SilentlyContinue
```

Set `OPENCODE_DATA_DIR` to the **directory** containing it. The DB has
companion `-wal`/`-shm` files while OpenCode runs; mounting the folder is why
the mount is at directory level. The bridge opens SQLite read-only and never
writes to it.

If you prefer to mount a single file, set `FREEFALL_BRIDGE_DB_PATH` to the
in-container file path and mount that file at `/data/opencode/opencode.db`.

## Plain Docker

Build:

```bash
docker build -t freefall-opencode-bridge:local .

# Optional build knobs:
docker build --build-arg PYTHON_VERSION=3.13 --build-arg UID=$(id -u) --build-arg GID=$(id -g) \
  -t freefall-opencode-bridge:local .

# Multi-arch build for a registry (buildx):
docker buildx build --platform linux/amd64,linux/arm64 -t your-registry/freefall-opencode-bridge:0.1.0 --push .
```

Run the bridge:

```bash
docker run -d --name fob \
  --restart unless-stopped \
  -p 127.0.0.1:18765:18765 \
  -v /home/you/.local/share/opencode:/data/opencode:ro \
  -v fob-state:/state \
  freefall-opencode-bridge:local
```

The entrypoint runs `fob serve` by default (`0.0.0.0:18765` inside the
container). Other commands:

```bash
docker run --rm freefall-opencode-bridge:local version
docker run --rm freefall-opencode-bridge:local env --shell bash
docker run --rm -v /home/you/.local/share/opencode:/data/opencode:ro \
  freefall-opencode-bridge:local test
docker run --rm -v /home/you/.local/share/opencode:/data/opencode:ro \
  freefall-opencode-bridge:local doctor
docker run --rm freefall-opencode-bridge:local sh     # debug shell
docker rm -f fob
```

`doctor` inside a bridge-only container reports Freefall/OpenCode config/CLI as
missing — that is expected; credential and bridge-daemon checks still run. Use
`fob test` or `/healthz` to validate the container.

## Compose details

`docker-compose.yml` defines one service, `bridge`:

- Build context `.`, target `runtime`, image `freefall-opencode-bridge:${FOB_IMAGE_TAG:-local}`.
- Environment defaults: `FREEFALL_BRIDGE_HOST=0.0.0.0`,
  `FREEFALL_BRIDGE_PORT=18765`, `FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK=1`,
  `FREEFALL_BRIDGE_STATE_DIR=/state`,
  `FREEFALL_BRIDGE_OPENCODE_DB=/data/opencode/opencode.db`. The CLI also reads
  `FREEFALL_BRIDGE_UPSTREAM` and `FREEFALL_BRIDGE_MODEL`.
- Volumes: `${OPENCODE_DATA_DIR}:/data/opencode:ro` and named volume
  `bridge-state:/state`.
- Ports: `${FREEFALL_BRIDGE_BIND:-127.0.0.1}:${FREEFALL_BRIDGE_PUBLISH_PORT:-18765}:18765`.
- Healthcheck: `GET /livez` inside the container every 15 s.

Useful overrides in `.env` (see `.env.example`):

| Variable | Default | Purpose |
| --- | --- | --- |
| `OPENCODE_DATA_DIR` | `${HOME}/.local/share/opencode` | Host folder holding `opencode.db`. |
| `FREEFALL_BRIDGE_DB_PATH` | `/data/opencode/opencode.db` | In-container DB path when mounting the file directly. |
| `FREEFALL_BRIDGE_BIND` | `127.0.0.1` | Host bind address for the published port. **Keep loopback.** |
| `FREEFALL_BRIDGE_PUBLISH_PORT` | `18765` | Host port; update `FREEFALL_DEEPSEEK_BASE_URL` passed to Freefall if changed. |
| `FREEFALL_BRIDGE_HOST` | `0.0.0.0` | Listen address inside the container. |
| `FREEFALL_BRIDGE_UPSTREAM` | `https://opencode.ai/inference/go/openai/v1` | Upstream gateway base URL. |
| `FREEFALL_BRIDGE_MODEL` | `deepseek-v4.1-flash` | Informational model label in health output. |
| `PYTHON_VERSION` | `3.12` | Base image Python version (`3.11`, `3.12`, `3.13`). |
| `FOB_UID` / `FOB_GID` | `10001` | Container user; match your host UID/GID on Linux if needed. |

## Podman

Podman works with the same image (rootless):

```bash
podman machine start          # Windows/macOS
podman build -t freefall-opencode-bridge:local .
podman run --rm freefall-opencode-bridge:local version
podman run -d --name fob \
  -p 127.0.0.1:18765:18765 \
  -v /path/visible/in/vm/opencode:/data/opencode:ro \
  freefall-opencode-bridge:local
curl -fsS http://127.0.0.1:18765/livez
podman rm -f fob
```

Notes:

- On Windows/macOS, `podman machine` runs a Linux VM: bind mounts must be paths
  visible inside that VM (or Windows paths shared with the machine). When in
  doubt, copy `opencode.db` into a VM folder, or run Podman from WSL with a
  WSL path. The database is a local file; do not copy it to untrusted places.
- Podman's default OCI image format ignores Dockerfile `HEALTHCHECK` (a warning
  appears at build time); the server is unaffected. Build with `--format
  docker` if you want Podman to use the image healthcheck.
- With `podman-compose` installed (`pip install podman-compose`), run
  `podman-compose up -d --build` and `podman-compose run --rm bridge test`.
  `podman compose` delegates to an external provider that must be installed;
  plain `podman build`/`podman run` needs neither.

## Security in containers

- Inside the image the bridge listens on `0.0.0.0` and the local bearer is a
  **public placeholder**. There is no TLS. Publish the port on `127.0.0.1`
  only (the Compose default). Anyone reaching the port can spend the Go quota
  of the account whose `opencode.db` is mounted.
- Do not run with `--network host` on an untrusted network; if you must expose
  the port beyond loopback, put an authenticating TLS proxy in front and
  restrict access.
- The mounted database is read-only (`:ro`); the container never copies the
  token into `/state` or logs. Logs contain timestamps, status and non-secret
  account metadata only.
- The state volume `/state` only holds `bridge.json` (when the server is
  launched with `--write-state`, not used by the container entrypoint) and is
  writable by UID 10001; `serve` itself needs no persistent state.
- Health endpoints: `/livez` → 200 while alive; `/healthz` → 200 with credential
  metadata when usable, 503 otherwise. Neither returns the token.

## Linux recipes

### Bridge in a container, Freefall native on the host

This is the recommended Linux layout. Install the Freefall Linux preview
(release v0.3.0 AppImage; see the [Freefall repo](https://github.com/walidboulanouar/freefall))
natively, run the bridge with Docker/Podman, export the five variables above
and run Freefall:

```bash
# 1) Bridge
docker compose up -d --build
# 2) Freefall on the host (example; review Freefall's own install guide)
#    ~/.local/bin/freefall ... or the AppImage: ./Freefall.AppImage [flags]
# 3) Point Freefall at the bridge
export FREEFALL_PROVIDER="deepseek:deepseek-v4.1-flash"
export FREEFALL_DECIDER="local"
export FREEFALL_STT="off"
export FREEFALL_DEEPSEEK_BASE_URL="http://127.0.0.1:18765/v1"
export DEEPSEEK_API_KEY="freefall-opencode-bridge-local"
freefall run --dry-run --text "Open the browser and open news.google.com"
```

### Native bridge on Linux (no container)

```bash
uv tool install "git+https://github.com/martinf08/freefall-opencode-bridge.git"
fob install
fob up
fob doctor
fob test
```

Both paths work; Docker is convenient when you do not want Python packages on
the host or want automatic restart.

## Environment variables reference

| Variable | Read by | Default |
| --- | --- | --- |
| `FREEFALL_BRIDGE_HOST` | CLI/server | `127.0.0.1` (image: `0.0.0.0`) |
| `FREEFALL_BRIDGE_PORT` | CLI/server | `18765` |
| `FREEFALL_BRIDGE_UPSTREAM` | CLI/server | `https://opencode.ai/inference/go/openai/v1` |
| `FREEFALL_BRIDGE_MODEL` | CLI/server | `deepseek-v4.1-flash` |
| `FREEFALL_BRIDGE_OPENCODE_DB` | CLI/server | auto-detected; image: `/data/opencode/opencode.db` |
| `FREEFALL_BRIDGE_STATE_DIR` | CLI/daemon | OS state dir; image: `/state` |
| `FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK` | settings validation | unset; image: `1` |
| `FREEFALL_BRIDGE_OPENCODE_CONFIG` | `fob install`/`doctor` | `~/.config/opencode/opencode.jsonc` |
| `FREEFALL_BIN` | `fob freefall`/`doctor` | auto-detected |
