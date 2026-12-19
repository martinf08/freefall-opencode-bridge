from __future__ import annotations

from pathlib import Path

import pytest

from freefall_opencode_bridge import jsonc
from freefall_opencode_bridge.config import DUMMY_API_KEY, PROVIDER_SPEC
from freefall_opencode_bridge.opencode import (
    OPENCODE_SCHEMA,
    OpenCodeConfigError,
    _backup_path,
    check_mcp_entry,
    default_entry,
    install_mcp,
    uninstall_mcp,
)

FREEFALL = Path("/opt/freefall/bin/freefall")

EXISTING_CONFIG = """{
  "$schema": "https://opencode.ai/config.json",

  // Modele par defaut.
  "model": "opencode-go/deepseek-v4.1-flash#max",
  "plugins": [
    "./plugins/web-search",
    "@plannotator/opencode@0.28.31"
  ],
  "mcp": {
    "servers": {
      // GitHub MCP server.
      "github": {
        "type": "remote",
        "url": "https://api.githubcopilot.com/mcp/",
        "headers": {
          "Authorization": "Bearer {file:~/.config/opencode/mcp/github/token}"
        }
      },
      "todoist": {
        "type": "remote",
        "url": "https://ai.todoist.net/mcp",
        "disabled": false
      }
    }
  }
}
"""


class TestDefaultEntry:
    def test_entry_shape(self) -> None:
        entry = default_entry(FREEFALL)
        assert entry["type"] == "local"
        assert entry["command"] == [str(FREEFALL), "mcp"]
        assert entry["protocol"] == "legacy"
        assert entry["codemode"] is False
        assert entry["disabled"] is False
        env = entry["environment"]
        assert env["FREEFALL_PROVIDER"] == PROVIDER_SPEC
        assert env["FREEFALL_DECIDER"] == "local"
        assert env["FREEFALL_STT"] == "off"
        assert env["FREEFALL_DEEPSEEK_BASE_URL"] == "http://127.0.0.1:18765/v1"
        assert env["DEEPSEEK_API_KEY"] == DUMMY_API_KEY

    def test_custom_port_and_host(self) -> None:
        entry = default_entry(FREEFALL, port=19000, host="localhost")
        assert entry["environment"]["FREEFALL_DEEPSEEK_BASE_URL"] == "http://127.0.0.1:19000/v1"


class TestInstall:
    def test_creates_missing_config(self, tmp_path: Path) -> None:
        config = tmp_path / "opencode.jsonc"
        result = install_mcp(config, FREEFALL)
        assert result.changed is True
        assert result.backup_path is None
        assert result.dry_run is False
        text = config.read_text(encoding="utf-8")
        assert jsonc.get_value(text, ["$schema"]) == OPENCODE_SCHEMA
        assert jsonc.get_value(text, ["mcp", "servers", "freefall"]) == default_entry(FREEFALL)
        assert check_mcp_entry(config, FREEFALL) == []

    def test_installs_into_existing_jsonc_preserving_everything_else(self, tmp_path: Path) -> None:
        config = tmp_path / "opencode.jsonc"
        config.write_text(EXISTING_CONFIG, encoding="utf-8")
        result = install_mcp(config, FREEFALL)

        assert result.changed is True
        assert result.backup_path is not None and result.backup_path.is_file()
        assert result.backup_path.read_text(encoding="utf-8") == EXISTING_CONFIG
        assert result.backup_path.name.startswith("opencode.jsonc.before-freefall-bridge-")
        updated = config.read_text(encoding="utf-8")
        for comment in ("// Modele par defaut.", "// GitHub MCP server."):
            assert comment in updated
        data = jsonc.loads_jsonc(updated)
        assert data["model"] == "opencode-go/deepseek-v4.1-flash#max"
        assert data["plugins"] == ["./plugins/web-search", "@plannotator/opencode@0.28.31"]
        assert data["mcp"]["servers"]["github"]["headers"]["Authorization"].startswith("Bearer ")
        assert data["mcp"]["servers"]["todoist"]["disabled"] is False
        assert data["mcp"]["servers"]["freefall"] == default_entry(FREEFALL)
        assert list(data["mcp"]["servers"]) == ["github", "todoist", "freefall"]
        assert check_mcp_entry(config, FREEFALL) == []
        assert check_mcp_entry(config, Path("/different/freefall")) != []

    def test_reinstall_is_idempotent_and_makes_no_backup(self, tmp_path: Path) -> None:
        config = tmp_path / "opencode.jsonc"
        config.write_text(EXISTING_CONFIG, encoding="utf-8")
        first = install_mcp(config, FREEFALL)
        before = config.read_text(encoding="utf-8")
        after_first = sorted(p.name for p in tmp_path.iterdir())
        second = install_mcp(config, FREEFALL)
        assert first.changed is True
        assert second.changed is False
        assert second.backup_path is None
        assert config.read_text(encoding="utf-8") == before
        assert sorted(p.name for p in tmp_path.iterdir()) == after_first

    def test_dry_run_writes_nothing(self, tmp_path: Path) -> None:
        config = tmp_path / "opencode.jsonc"
        config.write_text(EXISTING_CONFIG, encoding="utf-8")
        result = install_mcp(config, FREEFALL, dry_run=True)
        assert result.changed is True
        assert result.dry_run is True
        assert result.backup_path is None
        assert result.preview is not None
        assert "freefall" in result.preview
        assert config.read_text(encoding="utf-8") == EXISTING_CONFIG
        assert sorted(p.name for p in tmp_path.iterdir()) == [config.name]

        missing = tmp_path / "fresh.jsonc"
        dry = install_mcp(missing, FREEFALL, dry_run=True)
        assert dry.changed is True and dry.preview is not None
        assert not missing.exists()

    def test_updates_an_existing_entry(self, tmp_path: Path) -> None:
        config = tmp_path / "opencode.jsonc"
        old = {
            "type": "local",
            "command": ["C:\\old\\freefall.exe", "mcp"],
            "protocol": "auto",
            "codemode": True,
            "extra_unknown_key": "kept?",
        }
        config.write_text(
            jsonc.patch_set(EXISTING_CONFIG, ["mcp", "servers", "freefall"], old), encoding="utf-8"
        )
        result = install_mcp(config, FREEFALL, port=19001)
        assert result.changed is True
        assert jsonc.get_value(
            config.read_text(encoding="utf-8"), ["mcp", "servers", "freefall"]
        ) == (default_entry(FREEFALL, port=19001))

    def test_bom_and_crlf_are_preserved(self, tmp_path: Path) -> None:
        config = tmp_path / "opencode.jsonc"
        original = '{\r\n  // config windows\r\n  "model": "x"\r\n}\r\n'
        config.write_bytes(b"\xef\xbb\xbf" + original.encode("utf-8"))
        install_mcp(config, FREEFALL)
        raw = config.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf")
        text = raw.decode("utf-8-sig")
        assert text.replace("\r\n", "").find("\n") == -1
        assert "// config windows" in text
        assert jsonc.get_value(text, ["mcp", "servers", "freefall", "type"]) == "local"

    def test_invalid_jsonc_is_left_untouched(self, tmp_path: Path) -> None:
        config = tmp_path / "opencode.jsonc"
        broken = '{ "model": "x", '
        config.write_text(broken, encoding="utf-8")
        with pytest.raises(OpenCodeConfigError):
            install_mcp(config, FREEFALL)
        assert config.read_text(encoding="utf-8") == broken
        assert sorted(p.name for p in tmp_path.iterdir()) == [config.name]

    def test_non_object_root_is_rejected(self, tmp_path: Path) -> None:
        config = tmp_path / "opencode.jsonc"
        config.write_text("[1, 2, 3]", encoding="utf-8")
        with pytest.raises(OpenCodeConfigError):
            install_mcp(config, FREEFALL)
        assert config.read_text(encoding="utf-8") == "[1, 2, 3]"

    def test_requires_freefall_path(self, tmp_path: Path) -> None:
        with pytest.raises(OpenCodeConfigError):
            install_mcp(tmp_path / "x.jsonc", None)

    def test_default_path_comes_from_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = tmp_path / "custom.jsonc"
        monkeypatch.setenv("FREEFALL_BRIDGE_OPENCODE_CONFIG", str(config))
        result = install_mcp(None, FREEFALL)
        assert result.config_path == config
        assert config.exists()

    def test_backup_names_do_not_collide(self, tmp_path: Path) -> None:
        config = tmp_path / "opencode.jsonc"
        first = _backup_path(config, "20260101-000000")
        first.write_text("a", encoding="utf-8")
        second = _backup_path(config, "20260101-000000")
        assert second != first
        second.write_text("b", encoding="utf-8")
        third = _backup_path(config, "20260101-000000")
        assert third not in (first, second)


class TestUninstall:
    def test_removes_entry_and_keeps_other_servers(self, tmp_path: Path) -> None:
        config = tmp_path / "opencode.jsonc"
        config.write_text(EXISTING_CONFIG, encoding="utf-8")
        install_mcp(config, FREEFALL)
        installed = config.read_text(encoding="utf-8")
        result = uninstall_mcp(config)
        assert result.changed is True
        assert result.backup_path is not None
        assert result.backup_path.read_text(encoding="utf-8") == installed
        updated = config.read_text(encoding="utf-8")
        assert jsonc.get_value(updated, ["mcp", "servers", "freefall"]) is None
        data = jsonc.loads_jsonc(updated)
        assert list(data["mcp"]["servers"]) == ["github", "todoist"]
        assert "// GitHub MCP server." in updated
        assert "// Modele par defaut." in updated

    def test_dry_run_and_second_uninstall(self, tmp_path: Path) -> None:
        config = tmp_path / "opencode.jsonc"
        config.write_text(EXISTING_CONFIG, encoding="utf-8")
        install_mcp(config, FREEFALL)
        installed = config.read_text(encoding="utf-8")
        dry = uninstall_mcp(config, dry_run=True)
        assert dry.changed is True and dry.preview is not None
        assert config.read_text(encoding="utf-8") == installed
        real = uninstall_mcp(config)
        assert real.changed is True
        emptied = config.read_text(encoding="utf-8")
        again = uninstall_mcp(config)
        assert again.changed is False
        assert again.backup_path is None
        assert config.read_text(encoding="utf-8") == emptied

    def test_missing_config_raises(self, tmp_path: Path) -> None:
        with pytest.raises(OpenCodeConfigError):
            uninstall_mcp(tmp_path / "nope.jsonc")


class TestCheckMcpEntry:
    def test_missing_file_and_missing_entry(self, tmp_path: Path) -> None:
        missing = tmp_path / "opencode.jsonc"
        issues = check_mcp_entry(missing, FREEFALL)
        assert len(issues) == 1 and "fob install" in issues[0]

        config = tmp_path / "opencode.jsonc"
        config.write_text(EXISTING_CONFIG, encoding="utf-8")
        issues = check_mcp_entry(config, FREEFALL)
        assert len(issues) == 1 and "not registered" in issues[0]

    def test_unreadable_configs(self, tmp_path: Path) -> None:
        config = tmp_path / "opencode.jsonc"
        config.write_text("{ broken", encoding="utf-8")
        issues = check_mcp_entry(config, FREEFALL)
        assert len(issues) == 1 and "cannot read" in issues[0]
        config.write_text('["array"]', encoding="utf-8")
        issues = check_mcp_entry(config, FREEFALL)
        assert len(issues) == 1 and "cannot read" in issues[0]

    def _installed(self, tmp_path: Path) -> Path:
        config = tmp_path / "opencode.jsonc"
        config.write_text(EXISTING_CONFIG, encoding="utf-8")
        install_mcp(config, FREEFALL)
        return config

    def _mutate(self, config: Path, change: object) -> list[str]:
        text = config.read_text(encoding="utf-8")
        data = jsonc.loads_jsonc(text)
        change(data["mcp"]["servers"]["freefall"])
        updated = jsonc.patch_set(text, ["mcp"], data["mcp"])
        config.write_text(updated, encoding="utf-8")
        return check_mcp_entry(config, FREEFALL)

    @pytest.mark.parametrize(
        ("mutate", "fragment"),
        [
            (lambda entry: entry.update(type="remote"), "type should be 'local'"),
            (lambda entry: entry.update(command=["freefall.exe", "serve"]), "end with 'mcp'"),
            (lambda entry: entry.update(command="freefall mcp"), "end with 'mcp'"),
            (lambda entry: entry.update(command=["/other/freefall", "mcp"]), "instead of"),
            (lambda entry: entry.update(protocol="auto"), "protocol='legacy'"),
            (lambda entry: entry.update(codemode=True), "codemode=false"),
            (lambda entry: entry.update(disabled=True), "disabled"),
            (lambda entry: entry.update(environment=None), "no environment block"),
            (
                lambda entry: entry["environment"].update(
                    FREEFALL_DEEPSEEK_BASE_URL="http://127.0.0.1:1/v1"
                ),
                "FREEFALL_DEEPSEEK_BASE_URL",
            ),
            (lambda entry: entry["environment"].pop("DEEPSEEK_API_KEY"), "DEEPSEEK_API_KEY"),
        ],
    )
    def test_reports_individual_problems(
        self, tmp_path: Path, mutate: object, fragment: str
    ) -> None:
        config = self._installed(tmp_path)
        issues = self._mutate(config, mutate)
        assert len(issues) == 1
        assert fragment in issues[0]

    def test_custom_port_is_checked(self, tmp_path: Path) -> None:
        config = self._installed(tmp_path)
        assert check_mcp_entry(config, FREEFALL, port=18765) == []
        issues = check_mcp_entry(config, FREEFALL, port=19002)
        assert any("19002" in issue for issue in issues)
