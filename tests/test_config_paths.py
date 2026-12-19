from __future__ import annotations

import sys
from pathlib import Path

import pytest

from freefall_opencode_bridge import paths
from freefall_opencode_bridge.config import (
    DEFAULT_HOST,
    DEFAULT_MODEL,
    DEFAULT_PORT,
    DEFAULT_UPSTREAM,
    DUMMY_API_KEY,
    PROVIDER_SPEC,
    USER_AGENT,
    BridgeSettings,
    ConfigError,
    bridge_api_base,
    bridge_root,
    new_session_id,
    validate_host,
    validate_port,
    validate_upstream,
)


class TestValidation:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("127.0.0.1", "127.0.0.1"), ("LOCALHOST", "localhost"), (" 127.0.0.1 ", "127.0.0.1")],
    )
    def test_validate_host_accepts_loopback(self, raw: str, expected: str) -> None:
        assert validate_host(raw) == expected

    @pytest.mark.parametrize(
        "raw", ["0.0.0.0", "::", "::1", "192.168.1.4", "example.com", "localhost.evil.com", ""]
    )
    def test_validate_host_rejects_anything_else(self, raw: str) -> None:
        with pytest.raises(ConfigError):
            validate_host(raw)

    def test_validate_upstream(self) -> None:
        assert validate_upstream("https://opencode.ai/inference/go/openai/v1/") == DEFAULT_UPSTREAM
        assert validate_upstream("http://127.0.0.1:8080/v1") == "http://127.0.0.1:8080/v1"
        assert validate_upstream("http://localhost:8080/v1") == "http://localhost:8080/v1"
        assert validate_upstream("http://[::1]:8080/v1") == "http://[::1]:8080/v1"

    @pytest.mark.parametrize(
        "raw",
        [
            "ftp://example.com/v1",
            "opencode.ai/v1",
            "https://",
            "http://example.com/v1",
            "https://user:pass@opencode.ai/v1",
            "https://opencode.ai/v1#fragment",
            "file:///etc/passwd",
        ],
    )
    def test_validate_upstream_rejects_bad_urls(self, raw: str) -> None:
        with pytest.raises(ConfigError):
            validate_upstream(raw)

    def test_validate_port(self) -> None:
        assert validate_port(1) == 1
        assert validate_port(65535) == 65535
        assert validate_port(0, allow_ephemeral=True) == 0
        with pytest.raises(ConfigError):
            validate_port(0)
        with pytest.raises(ConfigError):
            validate_port(70000)
        with pytest.raises(ConfigError):
            validate_port(-1, allow_ephemeral=True)

    def test_session_id_format(self) -> None:
        first = new_session_id()
        second = new_session_id()
        assert first.startswith("ses_")
        assert len(first) == 4 + 32
        assert first != second
        assert all(char in "0123456789abcdef" for char in first[4:])

    def test_bridge_urls(self) -> None:
        assert bridge_api_base(18765) == "http://127.0.0.1:18765/v1"
        assert bridge_api_base(18765, "localhost") == "http://127.0.0.1:18765/v1"
        assert bridge_root(18765) == "http://127.0.0.1:18765"
        assert bridge_root(18765, "localhost") == "http://127.0.0.1:18765"

    def test_constants_are_consistent(self) -> None:
        assert PROVIDER_SPEC == "deepseek:deepseek-v4.1-flash"
        assert DEFAULT_MODEL == "deepseek-v4.1-flash"
        assert DEFAULT_UPSTREAM == "https://opencode.ai/inference/go/openai/v1"
        assert DUMMY_API_KEY == "freefall-opencode-bridge-local"
        assert "freefall-opencode-bridge/" in USER_AGENT


class TestBridgeSettings:
    def test_defaults_validate(self) -> None:
        settings = BridgeSettings().validated()
        assert settings.host == DEFAULT_HOST
        assert settings.port == DEFAULT_PORT
        assert settings.session_id is not None and settings.session_id.startswith("ses_")
        assert settings.chat_url == DEFAULT_UPSTREAM + "/chat/completions"
        assert settings.models_url == DEFAULT_UPSTREAM + "/models"

    def test_provided_session_id_is_kept(self) -> None:
        settings = BridgeSettings(session_id="ses_custom").validated()
        assert settings.session_id == "ses_custom"

    def test_normalizes_fields(self) -> None:
        settings = BridgeSettings(
            host="LOCALHOST",
            upstream="https://opencode.ai/inference/go/openai/v1/",
            model="  ",
            log_level="debug",
            opencode_db=Path("~/custom.db"),
        ).validated()
        assert settings.host == "localhost"
        assert settings.upstream == DEFAULT_UPSTREAM
        assert settings.model == DEFAULT_MODEL
        assert settings.log_level == "DEBUG"
        assert settings.opencode_db == Path("~/custom.db").expanduser()

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"host": "0.0.0.0"},
            {"port": -1},
            {"port": 65536},
            {"upstream": "http://example.com/v1"},
            {"connect_timeout": 0},
            {"read_timeout": -5},
            {"write_timeout": 0},
            {"max_body_bytes": 0},
        ],
    )
    def test_rejects_invalid_settings(self, kwargs: dict[str, object]) -> None:
        with pytest.raises(ConfigError):
            BridgeSettings(**kwargs).validated()  # type: ignore[arg-type]

    def test_ephemeral_port_allowed_for_settings(self) -> None:
        assert BridgeSettings(port=0).validated().port == 0


class TestPaths:
    def test_state_dir_override(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("FREEFALL_BRIDGE_STATE_DIR", str(tmp_path / "state"))
        assert paths.state_dir() == tmp_path / "state"
        assert paths.state_file() == tmp_path / "state" / "bridge.json"
        assert paths.log_file() == tmp_path / "state" / "bridge.log"

    def test_state_dir_default_uses_platform_location(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.delenv("FREEFALL_BRIDGE_STATE_DIR", raising=False)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
        directory = paths.state_dir()
        assert directory.name == paths.APP_DIR_NAME
        if sys.platform == "win32":
            expected = tmp_path / "local" / paths.APP_DIR_NAME
        elif sys.platform == "darwin":
            expected = Path.home() / "Library" / "Application Support" / paths.APP_DIR_NAME
        else:
            expected = tmp_path / "xdg" / paths.APP_DIR_NAME
        assert directory == expected

    def test_default_opencode_config_prefers_jsonc(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config_root = tmp_path / "xdg-config"
        directory = config_root / "opencode"
        directory.mkdir(parents=True)
        monkeypatch.delenv("FREEFALL_BRIDGE_OPENCODE_CONFIG", raising=False)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(config_root))
        assert paths.default_opencode_config() == directory / "opencode.jsonc"
        (directory / "opencode.json").write_text("{}", encoding="utf-8")
        assert paths.default_opencode_config() == directory / "opencode.json"
        (directory / "opencode.jsonc").write_text("{}", encoding="utf-8")
        assert paths.default_opencode_config() == directory / "opencode.jsonc"

    def test_explicit_config_override(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = tmp_path / "custom.jsonc"
        monkeypatch.setenv("FREEFALL_BRIDGE_OPENCODE_CONFIG", str(target))
        assert paths.default_opencode_config() == target

    def test_db_candidates_respect_env_first(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        explicit = tmp_path / "explicit.db"
        monkeypatch.setenv("FREEFALL_BRIDGE_OPENCODE_DB", str(explicit))
        candidates = paths.opencode_db_candidates()
        assert candidates[0] == explicit
        assert len(candidates) == len(set(candidates))
        assert paths.default_opencode_db() in candidates
