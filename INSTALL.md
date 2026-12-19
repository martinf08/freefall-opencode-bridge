# Installation runbook (for humans and AI agents)

This file is the canonical, deterministic procedure to install
`freefall-opencode-bridge`. An AI agent can follow it step by step. Every
command is safe to inspect; nothing here prints, copies or transmits secrets.

## 0. Rules for AI agents

- **Never print OpenCode's `opencode.db` contents, OAuth tokens, `oc_sk_...`
  keys or environment dumps containing secrets.** The bridge prints only
  non-secret metadata (account label/expiry).
- Do not edit `opencode.db`; the bridge opens it read-only. Let OpenCode refresh
  its own token.
- Back up any config file before editing. `fob install` does this automatically
  (`opencode.jsonc.before-freefall-bridge-YYYYMMDD-HHMMSS.bak`).
- Do not start live desktop control without asking the user. Use `--dry-run`
  first; live runs (`--live`) click and type for real.
- Do not run `fob test` in public CI; it makes one tiny real OpenCode Go
  request and needs the user's stored OpenCode credential.
- The repository is public: `git+https://...` installs need no GitHub
  credential, and installing from a local clone works too.

## 1. Preflight

Check requirements:

```bash
python --version            # 3.11 or newer (uv tool can also fetch a Python)
uv --version                # optional but recommended
opencode --version          # OpenCode installed
freefall --version          # Freefall 0.3.0+ on PATH (or set FREEFALL_BIN)
```

Confirm OpenCode is signed in: `opencode auth list` should list the OpenCode
account ("OpenCode ... stored"), or simply check that the database exists:

- Linux: `~/.local/share/opencode/opencode.db`
- macOS: `~/Library/Application Support/opencode/opencode.db` or
  `~/.local/share/opencode/opencode.db`
- Windows: `%LOCALAPPDATA%\opencode\opencode.db` or
  `%USERPROFILE%\.local\share\opencode\opencode.db`

Override with `FREEFALL_BRIDGE_OPENCODE_DB=/path/to/opencode.db` if needed.

Freefall itself is a separate project:
<https://github.com/walidboulanouar/freefall/releases/latest>. On Windows the
preview MSI is unsigned; allow SmartScreen or build from source at your own
risk. With uv:

```bash
uv tool install "git+https://github.com/walidboulanouar/freefall@v0.3.0"
# ensures `freefall` is on PATH (~/.local/bin)
```

## 2. Install the bridge (native)

Option A — tool install (recommended, gives `fob` and
`freefall-opencode-bridge` on PATH):

```bash
uv tool install "git+https://github.com/martinf08/freefall-opencode-bridge.git"
# from a local checkout instead:
# uv tool install --force /absolute/path/to/freefall-opencode-bridge
```

Option B — isolated venv without touching global tools:

```bash
python -m venv ~/.venvs/fob
# Windows: %USERPROFILE%\.venvs\fob\Scripts\python -m pip install ...
~/.venvs/fob/bin/pip install "git+https://github.com/martinf08/freefall-opencode-bridge.git"
~/.venvs/fob/bin/fob --version
```

Verify: `fob version` prints `freefall-opencode-bridge 0.1.0`.

## 3. Wire Freefall MCP into OpenCode

Preview first (writes nothing):

```bash
fob install --dry-run
```

Apply:

```bash
fob install
```

This creates or updates `mcp.servers.freefall` in OpenCode's `opencode.jsonc`
(default `~/.config/opencode/opencode.jsonc`, or `opencode.json` if that is the
existing file; override with `--config PATH`). It preserves comments, trailing
commas, CRLF/LF, BOM, indentation and every other key in the file, and writes a
timestamped backup. The entry:

```jsonc
"freefall": {
  "type": "local",
  "command": ["<path to freefall executable>", "mcp"],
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

- `protocol: "legacy"` because Freefall's MCP server speaks protocol
  `2025-11-25`, while OpenCode otherwise probes `2026-07-28` first.
- `codemode: false` exposes Freefall's tools directly on the model's native tool
  list (useful because `freefall_observe` returns an image), instead of behind
  Code Mode.
- The bridge host/port can be changed with `--host`/`--port`; keep them in sync
  with the daemon (`fob up --port ...`).
- `FREEFALL_DECIDER` and `FREEFALL_STT` are set in the entry; edit the entry if
  you use another decider or speech-to-text provider.

Restart OpenCode, then:

```bash
opencode mcp list      # expect: freefall connected
```

Note: some harnesses (e.g. OpenChamber) run OpenCode with their own managed
`OPENCODE_CONFIG`. The MCP server is launched from the config relevant to that
session; `fob install` edits the normal user config. If your session's config
lives elsewhere, pass `--config` to that file (with a backup first).

## 4. Start the bridge and verify

```bash
fob up
fob status
fob doctor
```

`fob doctor` checks:

- Python ≥ 3.11
- OpenCode credential present and not expired (non-secret summary only)
- Freefall executable and version
- OpenCode MCP config entry correctness
- `opencode` CLI presence (optional)
- bridge daemon health (optional if not running)

Then make one real minimal request through the bridge (uses a tiny amount of
Go quota, streams, thinking disabled):

```bash
fob test
```

Expected: `OK` with the reply `ok`, no reasoning content, and usage numbers.
If you get `401`/`403`, your OpenCode login lacks Go access or expired: open
OpenCode / sign in again, then retry.

The daemon stores its state and log in:

- Linux: `~/.local/state/freefall-opencode-bridge/` (or `$XDG_STATE_HOME`)
- macOS: `~/Library/Application Support/freefall-opencode-bridge/`
- Windows: `%LOCALAPPDATA%\freefall-opencode-bridge\`

`fob down` stops it.

## 5. Use Freefall through the bridge

Easiest (embedded bridge, no daemon needed), e.g. from Windows PowerShell:

```powershell
fob freefall run --dry-run --text "Open Chrome and summarize the news on news.google.com"
```

Live run on Windows (real clicks/typing; read the safety note first):

```powershell
fob freefall run --live --yes-live --no-confirm --decider local --max-turns 8 `
  --text "Open Google Chrome, go to https://news.google.com/ and read the top 3 headlines aloud."
```

- `--dry-run` is the default and injects no input.
- `--yes-live` skips the interactive live confirmation; `--no-confirm` disables
  the per-action confirmations (risky actions are still gated). Omit them to
  confirm each risky step interactively.
- Freefall streams the screen to OpenCode Go. Only run tasks whose screen
  content you accept sharing.
- On Windows standalone Freefall cannot `open` apps; it uses the Start menu and
  keyboard shortcuts. Linux live desktop control needs the native Freefall
  Linux preview client with X11/Wayland on the host.

Alternatively, use the daemon from another Freefall process:

```bash
fob up
fob env --shell powershell    # or bash / cmd / json
# then run freefall with those variables in its environment
```

## 6. Docker / Podman install

If OpenCode or Freefall lives in a container environment, or you want the
bridge on Linux without Python on the host:

```bash
cp .env.example .env
# edit OPENCODE_DATA_DIR to the folder containing opencode.db
docker compose up -d --build
docker compose run --rm --no-deps bridge doctor
docker compose run --rm --no-deps bridge test
```

Then run Freefall natively on the host and point it at the daemon:

```bash
fob env --shell powershell   # from a host install, or manually export:
# FREEFALL_PROVIDER=deepseek:deepseek-v4.1-flash
# FREEFALL_DECIDER=local
# FREEFALL_STT=off
# FREEFALL_DEEPSEEK_BASE_URL=http://127.0.0.1:18765/v1
# DEEPSEEK_API_KEY=freefall-opencode-bridge-local
```

On Docker Desktop/Podman (Linux VM), `OPENCODE_DATA_DIR` must be a path that
the VM can mount; see [docs/docker.md](docs/docker.md) for recipes per OS and
for the host-loopback security warning. The container is the bridge/CLI only;
Freefall desktop control stays on the host.

## 7. Rollback / uninstall

```bash
fob down
fob uninstall            # removes mcp.servers.freefall, writes a backup first
# keep the backups, or restore one (newest backup is listed first):
# ls -t ~/.config/opencode/opencode.jsonc.before-freefall-bridge-*.bak | head -n 1
# cp ~/.config/opencode/opencode.jsonc.before-freefall-bridge-<timestamp>.bak ~/.config/opencode/opencode.jsonc
uv tool uninstall freefall-opencode-bridge   # if installed as a uv tool
```

Removing the bridge does not touch OpenCode's login database, Freefall or your
other MCP servers. `fob uninstall --dry-run` previews the config change.

## 8. Verification checklist

- [ ] `fob version` prints `0.1.0`.
- [ ] `fob install --dry-run` shows the Freefall entry with the correct
      `freefall` executable path.
- [ ] `fob install` created a backup next to `opencode.jsonc`.
- [ ] `fob up` then `fob status` shows healthy.
- [ ] `fob doctor` has no failed required check.
- [ ] `fob test` returns `ok` with no reasoning content.
- [ ] `opencode mcp list` shows `freefall connected` after restarting OpenCode.
- [ ] `fob freefall run --dry-run --text "..."` produces a plan with no input
      injected.

If any step fails, see [docs/troubleshooting.md](docs/troubleshooting.md).
