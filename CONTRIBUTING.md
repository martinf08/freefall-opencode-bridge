# Contributing

Thanks for helping improve `freefall-opencode-bridge`.

## Development setup

```bash
python -m venv .venv
# Windows: .venv\Scripts\python -m pip install -e ".[dev]"
# POSIX:   .venv/bin/python -m pip install -e ".[dev]"
```

Run the checks that CI runs:

```bash
ruff check src tests
ruff format --check src tests
mypy
pytest -q
pytest --cov=freefall_opencode_bridge --cov-report=term-missing
```

Optional integration checks (these make real OpenCode Go calls and require a
signed-in OpenCode install):

```bash
fob test
# or: pytest -m integration
```

## Guidelines

- Read [AGENTS.md](AGENTS.md) first; it lists the invariants (no secret
  logging, read-only DB, loopback default, no retry storms, honest UA, JSONC
  preservation, ASCII CLI output).
- Keep dependencies minimal: the runtime depends only on `httpx` and the Python
  standard library. Prefer not to add a runtime dependency for something the
  standard library can do.
- Add tests for every behavior change. Use temp SQLite databases, fake tokens
  and mock or local transports; never make tests hit the real network.
- Keep cross-platform support: Windows, macOS and Linux, Python 3.11–3.13.
  Test paths, line endings and daemon behavior with `tmp_path` and env
  overrides.
- Update docs (`README.md`, `INSTALL.md`, `docs/`, `CHANGELOG.md`) with
  user-visible changes, especially CLI flags, endpoints, environment variables
  and Docker files.
- Do not commit secrets, real `opencode.db`, logs, `.env` files, virtualenvs or
  daemon state. The `.gitignore` covers the usual suspects; double-check
  `git diff --cached`.
- Keep commits focused and use clear messages (imperative mood is fine).

## Reporting bugs

Open an issue with:

- OS, Python version, `fob version`, Freefall version (`freefall --version`).
- The failing command and the output of `fob doctor --json` if relevant.
- Never paste tokens, `opencode.db` contents, Authorization headers or raw
  environment dumps. Redact account email if you prefer.

Security issues: follow [SECURITY.md](SECURITY.md) instead of opening a public
issue.

## Docker changes

If you touch `Dockerfile`, `docker-compose.yml` or `docker/entrypoint.sh`,
verify at least:

```bash
docker build -t freefall-opencode-bridge:dev .
docker run --rm freefall-opencode-bridge:dev version
docker run -d --name fob-dev -p 127.0.0.1:18765:18765 freefall-opencode-bridge:dev
curl -fsS http://127.0.0.1:18765/livez
docker rm -f fob-dev
```

Podman users can substitute `podman` for `docker`. Compose validation is also
part of CI when a Compose provider is available.

## License

By contributing you agree that your contributions are licensed under the MIT
License (see [LICENSE](LICENSE)).
