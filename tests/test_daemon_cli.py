from __future__ import annotations

import json
import socket
from pathlib import Path

import httpx
import pytest

from freefall_opencode_bridge import cli
from freefall_opencode_bridge.config import DUMMY_API_KEY, BridgeSettings
from freefall_opencode_bridge.daemon import (
    daemon_status,
    fetch_health,
    pid_alive,
    read_state,
    remove_state,
    start_daemon,
    stop_daemon,
)
from freefall_opencode_bridge.opencode import install_mcp


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def isolated_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.setenv("FREEFALL_BRIDGE_STATE_DIR", str(state))
    return state


class TestPidHelpers:
    def test_pid_alive_for_current_process(self) -> None:
        import os

        assert pid_alive(os.getpid()) is True
        assert pid_alive(999_999_999) is False

    def test_state_cleanup_helpers(self, isolated_state: Path) -> None:
        assert read_state() is None
        assert remove_state() is None
        isolated_state.mkdir(parents=True)
        (isolated_state / "bridge.json").write_text('{"pid": 1}', encoding="utf-8")
        assert read_state() == {"pid": 1}
        remove_state(expected_pid=2)
        assert read_state() == {"pid": 1}
        remove_state(expected_pid=1)
        assert read_state() is None

    def test_corrupt_state_file_is_ignored(self, isolated_state: Path) -> None:
        isolated_state.mkdir(parents=True)
        (isolated_state / "bridge.json").write_text("{not json", encoding="utf-8")
        assert read_state() is None


class TestDaemonLifecycle:
    def test_start_status_stop(self, isolated_state: Path, valid_db: Path) -> None:
        port = free_port()
        settings = BridgeSettings(port=port, opencode_db=valid_db, log_level="DEBUG").validated()
        try:
            result = start_daemon(settings, wait_seconds=30.0)
            assert result["already_running"] is False
            assert result["port"] == port
            assert result["pid"] > 0
            assert result["health"]["status"] == "ok"
            assert result["health"]["credential"]["account"] == "tester@example.com"

            state = read_state()
            assert state is not None
            assert state["pid"] == result["pid"]
            assert state["host"] == "127.0.0.1"
            assert state["port"] == port
            assert state["session_id"].startswith("ses_")
            assert pid_alive(result["pid"]) is True

            health = fetch_health("127.0.0.1", port)
            assert health is not None and health["status"] == "ok"

            second = start_daemon(settings, wait_seconds=5.0)
            assert second["already_running"] is True
            assert second["pid"] == result["pid"]

            status = daemon_status()
            assert status["running"] is True
            assert status["state"]["pid"] == result["pid"]
        finally:
            stop_daemon()

        assert read_state() is None
        assert daemon_status()["running"] is False
        assert fetch_health("127.0.0.1", port) is None

    def test_stop_when_not_running(self, isolated_state: Path) -> None:
        result = stop_daemon()
        assert result == {"stopped": False, "reason": "not_running"}

    def test_stale_state_is_reported_and_cleaned_up(
        self, isolated_state: Path, valid_db: Path
    ) -> None:
        isolated_state.mkdir(parents=True)
        stale_port = free_port()
        (isolated_state / "bridge.json").write_text(
            json.dumps({"pid": 999_999_999, "host": "127.0.0.1", "port": stale_port}),
            encoding="utf-8",
        )
        status = daemon_status()
        assert status["running"] is False
        assert status["state"] is None
        assert not (isolated_state / "bridge.json").exists()

    def test_start_rejects_port_zero(self, isolated_state: Path) -> None:
        from freefall_opencode_bridge.daemon import DaemonError

        with pytest.raises(DaemonError):
            start_daemon(BridgeSettings(port=0).validated())


class TestCliDaemon:
    def test_up_status_down(
        self, isolated_state: Path, valid_db: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        port = free_port()
        try:
            assert (
                cli.main(["up", "--port", str(port), "--opencode-db", str(valid_db), "--json"]) == 0
            )
            started = json.loads(capsys.readouterr().out)
            assert started["already_running"] is False
            assert started["port"] == port
            assert started["health"]["status"] == "ok"

            assert cli.main(["up", "--port", str(port), "--opencode-db", str(valid_db)]) == 0
            out = capsys.readouterr().out
            assert "already running" in out
            assert "Health: ok" in out

            assert cli.main(["status"]) == 0
            out = capsys.readouterr().out
            assert "Running: yes" in out
            assert f"http://127.0.0.1:{port}/v1" in out
            assert "Health:  ok" in out or "Health: ok" in out
            assert "tester@example.com" in out

            assert cli.main(["status", "--json"]) == 0
            status = json.loads(capsys.readouterr().out)
            assert status["running"] is True
            assert status["health"]["status"] == "ok"

            assert cli.main(["down"]) == 0
            assert "Bridge stopped" in capsys.readouterr().out
            assert cli.main(["down"]) == 0
            assert "not running" in capsys.readouterr().out

            assert cli.main(["status"]) == 1
            assert "Bridge is not running." in capsys.readouterr().out
        finally:
            stop_daemon()


class TestCliBasics:
    def test_version_and_env(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["version"]) == 0
        assert capsys.readouterr().out.strip() == "freefall-opencode-bridge 0.1.0"
        assert cli.main(["env", "--shell", "json", "--port", "19000"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["FREEFALL_PROVIDER"] == "deepseek:deepseek-v4.1-flash"
        assert data["FREEFALL_DEEPSEEK_BASE_URL"] == "http://127.0.0.1:19000/v1"
        assert data["DEEPSEEK_API_KEY"] == DUMMY_API_KEY

    def test_freefall_requires_arguments(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["freefall"]) == 2
        assert "missing Freefall arguments" in capsys.readouterr().err

    def test_invalid_values_are_rejected(self) -> None:
        with pytest.raises(SystemExit) as info:
            cli.main(["env", "--port", "0"])
        assert info.value.code == 2
        with pytest.raises(SystemExit) as info:
            cli.main(["env", "--port", "not-a-number"])
        assert info.value.code == 2

    def test_config_error_returns_2(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["serve", "--host", "0.0.0.0"]) == 2
        assert "loopback" in capsys.readouterr().err


class TestCliInstallUninstall:
    def test_install_uninstall_flow(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        config = tmp_path / "opencode.jsonc"
        config.write_text('{\n  // keep me\n  "model": "x"\n}\n', encoding="utf-8")
        fake = tmp_path / "freefall.exe"
        fake.write_bytes(b"")

        assert (
            cli.main(["install", "--config", str(config), "--freefall", str(fake), "--dry-run"])
            == 0
        )
        out = capsys.readouterr().out
        assert "Would update" in out
        assert "--- preview ---" in out
        assert '"freefall"' in out
        assert "// keep me" in config.read_text(encoding="utf-8")

        assert (
            cli.main(["install", "--config", str(config), "--freefall", str(fake), "--json"]) == 0
        )
        payload = json.loads(capsys.readouterr().out)
        assert payload["changed"] is True
        assert payload["backup_path"] is not None
        assert payload["entry"]["command"] == [str(fake), "mcp"]

        assert cli.main(["install", "--config", str(config), "--freefall", str(fake)]) == 0
        assert "already up to date" in capsys.readouterr().out

        assert cli.main(["uninstall", "--config", str(config), "--dry-run"]) == 0
        assert "Would remove" in capsys.readouterr().out
        assert '"freefall"' in config.read_text(encoding="utf-8")

        assert cli.main(["uninstall", "--config", str(config), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["changed"] is True
        assert '"freefall"' not in config.read_text(encoding="utf-8")
        assert "// keep me" in config.read_text(encoding="utf-8")

        assert cli.main(["uninstall", "--config", str(config)]) == 0
        assert "No 'freefall' MCP server entry" in capsys.readouterr().out


class TestCliDoctor:
    def test_ready_when_everything_is_configured(
        self,
        tmp_path: Path,
        isolated_state: Path,
        valid_db: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        config = tmp_path / "opencode.jsonc"
        fake = tmp_path / "freefall.exe"
        fake.write_bytes(b"")
        install_mcp(config, fake)
        code = cli.main(
            [
                "doctor",
                "--config",
                str(config),
                "--freefall",
                str(fake),
                "--opencode-db",
                str(valid_db),
                "--json",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
        assert code == 0
        assert payload["ok"] is True
        checks = {item["name"]: item for item in payload["checks"]}
        assert checks["python"]["ok"] is True
        assert checks["opencode-credential"]["ok"] is True
        assert "tester@example.com" in checks["opencode-credential"]["detail"]
        assert checks["freefall"]["ok"] is True
        assert checks["opencode-mcp-config"]["ok"] is True
        assert checks["bridge-daemon"]["ok"] is None

    def test_reports_missing_config_entry_and_bad_db(
        self, tmp_path: Path, isolated_state: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        config = tmp_path / "opencode.jsonc"
        config.write_text('{\n  "model": "x"\n}\n', encoding="utf-8")
        fake = tmp_path / "freefall.exe"
        fake.write_bytes(b"")
        missing_db = tmp_path / "missing.db"
        code = cli.main(
            [
                "doctor",
                "--config",
                str(config),
                "--freefall",
                str(fake),
                "--opencode-db",
                str(missing_db),
            ]
        )
        out = capsys.readouterr().out
        assert code == 1
        assert "[FAIL] opencode-credential" in out
        assert "[FAIL] opencode-mcp-config" in out
        assert "Status: 2 required check(s) failed" in out
        assert "run `fob install`" in out


class TestCliTestCommand:
    def test_missing_database_fails_cleanly(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        missing = tmp_path / "missing.db"
        assert cli.main(["test", "--opencode-db", str(missing)]) == 1
        captured = capsys.readouterr()
        assert "error:" in captured.err
        assert "not found" in captured.err

    def test_collect_stream_reply_parses_sse(self) -> None:
        body = (
            b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"o"}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"k"},"finish_reason":"stop"}],'
            b'"usage":{"total_tokens":5}}\n\n'
            b"data: [DONE]\n\n"
        )
        response = httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)
        parsed = cli._collect_stream_reply(response)
        assert parsed == {
            "text": "ok",
            "reasoning": False,
            "finish_reason": "stop",
            "usage": {"total_tokens": 5},
        }

    def test_collect_stream_reply_flags_reasoning(self) -> None:
        body = (
            b'data: {"choices":[{"delta":{"reasoning_content":"thinking..."}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"done"},"finish_reason":"stop"}]}\n\n'
        )
        response = httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)
        parsed = cli._collect_stream_reply(response)
        assert parsed["reasoning"] is True
        assert parsed["text"] == "done"

    def test_collect_stream_reply_parses_json(self) -> None:
        payload = {
            "choices": [{"message": {"content": "bonjour"}, "finish_reason": "stop"}],
            "usage": {"total_tokens": 3},
        }
        response = httpx.Response(
            200, headers={"content-type": "application/json"}, content=json.dumps(payload).encode()
        )
        parsed = cli._collect_stream_reply(response)
        assert parsed["text"] == "bonjour"
        assert parsed["reasoning"] is False
        assert parsed["finish_reason"] == "stop"

        reasoning = {
            "choices": [
                {"message": {"content": "x", "reasoning_content": "hmm"}, "finish_reason": "stop"}
            ]
        }
        response = httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=json.dumps(reasoning).encode(),
        )
        assert cli._collect_stream_reply(response)["reasoning"] is True

    def test_unreachable_upstream_fails_cleanly(
        self, valid_db: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Bind a loopback port that nothing listens on to get a fast connection error.
        dead_port = free_port()
        code = cli.main(
            [
                "test",
                "--opencode-db",
                str(valid_db),
                "--upstream",
                f"http://127.0.0.1:{dead_port}/v1",
                "--timeout",
                "5",
                "--json",
            ]
        )
        captured = capsys.readouterr()
        assert code == 1
        payload = json.loads(captured.out)
        assert payload["ok"] is False
        assert payload["status"] == 502
        assert "upstream_unreachable" in payload["error"]
