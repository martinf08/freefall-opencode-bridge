from __future__ import annotations

import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

from freefall_opencode_bridge import runner
from freefall_opencode_bridge.config import DUMMY_API_KEY, PROVIDER_SPEC, BridgeSettings
from freefall_opencode_bridge.runner import (
    FreefallNotFound,
    bridge_child_env,
    find_freefall,
    freefall_env,
    freefall_version,
    print_env,
    run_freefall,
)

FAKE_SCRIPT = """
import json, os, sys
keys = (
    "FREEFALL_PROVIDER",
    "FREEFALL_DECIDER",
    "FREEFALL_STT",
    "FREEFALL_DEEPSEEK_BASE_URL",
    "DEEPSEEK_API_KEY",
    "FREEFALL_BRIDGE_OPENCODE_DB",
    "KEEP_ME",
)
print(json.dumps({"argv": sys.argv[1:], "env": {k: os.environ.get(k) for k in keys}}))
"""


class TestEnvironment:
    def test_freefall_env(self) -> None:
        env = freefall_env(19000, "localhost")
        assert env == {
            "FREEFALL_PROVIDER": PROVIDER_SPEC,
            "FREEFALL_DECIDER": "local",
            "FREEFALL_STT": "off",
            "FREEFALL_DEEPSEEK_BASE_URL": "http://127.0.0.1:19000/v1",
            "DEEPSEEK_API_KEY": DUMMY_API_KEY,
        }

    def test_bridge_child_env_forces_provider_and_keeps_user_extras(self) -> None:
        base = {"PATH": "/bin", "FREEFALL_DECIDER": "openai:gpt-x", "KEEP_ME": "1"}
        env = bridge_child_env("http://127.0.0.1:5555/v1", base)
        assert env["FREEFALL_PROVIDER"] == PROVIDER_SPEC
        assert env["FREEFALL_DEEPSEEK_BASE_URL"] == "http://127.0.0.1:5555/v1"
        assert env["DEEPSEEK_API_KEY"] == DUMMY_API_KEY
        assert env["FREEFALL_DECIDER"] == "openai:gpt-x"
        assert env["FREEFALL_STT"] == "off"
        assert env["PATH"] == "/bin"
        assert env["KEEP_ME"] == "1"
        assert "FREEFALL_PROVIDER" not in base  # input is not mutated

    def test_bridge_child_env_defaults(self) -> None:
        env = bridge_child_env("http://127.0.0.1:5555/v1", {})
        assert env["FREEFALL_DECIDER"] == "local"
        assert env["FREEFALL_STT"] == "off"
        assert env["FREEFALL_PROVIDER"] == PROVIDER_SPEC

    def test_print_env_formats(self) -> None:
        powershell = print_env("powershell", 18765)
        assert '$env:FREEFALL_PROVIDER = "deepseek:deepseek-v4.1-flash"' in powershell
        assert '$env:FREEFALL_DEEPSEEK_BASE_URL = "http://127.0.0.1:18765/v1"' in powershell
        bash = print_env("bash", 18765)
        assert 'export FREEFALL_PROVIDER="deepseek:deepseek-v4.1-flash"' in bash
        cmd = print_env("cmd", 18765)
        assert "set FREEFALL_STT=off" in cmd
        data = json.loads(print_env("json", 18765))
        assert data["FREEFALL_PROVIDER"] == PROVIDER_SPEC
        assert data["FREEFALL_DEEPSEEK_BASE_URL"] == "http://127.0.0.1:18765/v1"


class TestFindFreefall:
    def test_explicit_path_wins(self, tmp_path: Path) -> None:
        fake = tmp_path / "freefall.exe"
        fake.write_bytes(b"")
        assert find_freefall(fake) == fake
        assert find_freefall(str(fake)) == fake

    def test_environment_variable(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = tmp_path / "custom-freefall"
        fake.write_bytes(b"")
        monkeypatch.setenv("FREEFALL_BIN", str(fake))
        assert find_freefall() == fake

    def test_not_found_has_actionable_message(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        missing = tmp_path / "missing-freefall"
        monkeypatch.setattr(runner, "_candidates", lambda explicit: [missing])
        with pytest.raises(FreefallNotFound) as info:
            find_freefall()
        message = str(info.value)
        assert "Freefall executable not found" in message
        assert "uv tool install" in message
        assert "walidboulanouar/freefall" in message
        assert str(missing) in message

    def test_freefall_version_parses_first_line(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fake_run(*args: object, **kwargs: object) -> types.SimpleNamespace:
            return types.SimpleNamespace(returncode=0, stdout="freefall 0.3.0\nnoise\n", stderr="")

        monkeypatch.setattr(runner.subprocess, "run", fake_run)
        assert freefall_version(Path("freefall")) == "freefall 0.3.0"

    def test_freefall_version_failures(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            runner.subprocess,
            "run",
            lambda *a, **k: types.SimpleNamespace(returncode=1, stdout="", stderr="boom"),
        )
        assert freefall_version(Path("freefall")) is None

        def raising(*args: object, **kwargs: object) -> object:
            raise OSError("not executable")

        monkeypatch.setattr(runner.subprocess, "run", raising)
        assert freefall_version(Path("freefall")) is None

        def timing_out(*args: object, **kwargs: object) -> object:
            raise subprocess.TimeoutExpired("freefall", 15)

        monkeypatch.setattr(runner.subprocess, "run", timing_out)
        assert freefall_version(Path("freefall")) is None

        monkeypatch.setattr(
            runner.subprocess,
            "run",
            lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="", stderr=""),
        )
        assert freefall_version(Path("freefall")) is None


class TestRunFreefall:
    def test_runs_child_with_ephemeral_bridge_environment(
        self, tmp_path: Path, capfd: pytest.CaptureFixture[str]
    ) -> None:
        script = tmp_path / "fake_freefall.py"
        script.write_text(FAKE_SCRIPT, encoding="utf-8")
        db = tmp_path / "opencode.db"
        db.write_bytes(b"placeholder")

        from freefall_opencode_bridge.config import BridgeSettings

        settings = BridgeSettings(opencode_db=db).validated()
        code = run_freefall(
            [str(script), "run", "--dry-run", "--text", "open Chrome"],
            settings,
            freefall_bin=sys.executable,
            base_env={"FREEFALL_DECIDER": "custom:decider", "KEEP_ME": "yes"},
        )
        assert code == 0
        out = capfd.readouterr().out.strip().splitlines()
        payload = json.loads(out[-1])
        assert payload["argv"] == ["run", "--dry-run", "--text", "open Chrome"]
        env = payload["env"]
        assert env["FREEFALL_PROVIDER"] == PROVIDER_SPEC
        assert env["FREEFALL_DECIDER"] == "custom:decider"
        assert env["FREEFALL_STT"] == "off"
        assert env["DEEPSEEK_API_KEY"] == DUMMY_API_KEY
        assert env["KEEP_ME"] == "yes"
        assert env["FREEFALL_BRIDGE_OPENCODE_DB"] == str(db)
        base_url = env["FREEFALL_DEEPSEEK_BASE_URL"]
        assert base_url.startswith("http://127.0.0.1:") and base_url.endswith("/v1")
        port = int(base_url.split(":")[2].split("/")[0])
        assert 1 <= port <= 65535

    def test_bridge_is_reachable_while_child_runs(
        self, tmp_path: Path, capfd: pytest.CaptureFixture[str], valid_db: Path
    ) -> None:
        # The child asks the embedded bridge for /healthz and prints the status.
        script = tmp_path / "probe_bridge.py"
        script.write_text(
            "import http.client, json, os\n"
            "base = os.environ['FREEFALL_DEEPSEEK_BASE_URL'].removesuffix('/v1')\n"
            "port = int(base.rsplit(':', 1)[1])\n"
            "conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)\n"
            "conn.request('GET', '/healthz')\n"
            "resp = conn.getresponse()\n"
            "body = json.loads(resp.read())\n"
            "print(json.dumps({'status': resp.status, 'body': body}))\n"
            "conn.close()\n",
            encoding="utf-8",
        )
        settings = BridgeSettings(opencode_db=valid_db).validated()
        code = run_freefall([str(script)], settings, freefall_bin=sys.executable)
        assert code == 0
        payload = json.loads(capfd.readouterr().out.strip().splitlines()[-1])
        assert payload["status"] == 200
        assert payload["body"]["status"] == "ok"
        assert payload["body"]["service"] == "freefall-opencode-bridge"
        assert payload["body"]["credential"]["account"] == "tester@example.com"

    def test_child_exit_code_is_forwarded(
        self, tmp_path: Path, capfd: pytest.CaptureFixture[str]
    ) -> None:
        script = tmp_path / "fail.py"
        script.write_text("import sys\nprint('failing')\nsys.exit(3)\n", encoding="utf-8")
        assert run_freefall([str(script)], freefall_bin=sys.executable, base_env={}) == 3

    def test_missing_executable_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        missing = tmp_path / "nope" / "freefall"
        monkeypatch.setattr(runner, "_candidates", lambda explicit: [missing])
        with pytest.raises(FreefallNotFound):
            run_freefall(["run"], freefall_bin=missing)
