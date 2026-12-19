from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from conftest import TEST_TOKEN, default_value, future_ms
from freefall_opencode_bridge import paths
from freefall_opencode_bridge.credentials import (
    CredentialExpired,
    CredentialNotFound,
    CredentialReadError,
    load_credential,
    resolve_opencode_db,
)


class TestLoadCredential:
    def test_reads_active_opencode_credential(self, valid_db: Path) -> None:
        credential = load_credential(valid_db)
        assert credential.access_token == TEST_TOKEN
        assert credential.label == "Default"
        assert credential.account_id == "acc_test"
        assert credential.email == "tester@example.com"
        assert credential.org_name == "Default"
        assert credential.db_path == valid_db
        assert credential.is_expired() is False
        assert credential.expires_at is not None

    def test_token_never_in_repr_or_summary(self, valid_db: Path) -> None:
        credential = load_credential(valid_db)
        assert TEST_TOKEN not in repr(credential)
        summary = credential.summary()
        assert TEST_TOKEN not in json.dumps(summary)
        assert "access_token" not in summary
        assert summary["source"] == "opencode-db"
        assert summary["account"] == "tester@example.com"
        assert summary["org"] == "Default"
        assert summary["expired"] is False
        assert summary["expires_in_seconds"] > 3000
        assert summary["expires_at"].endswith("+00:00")

    def test_explicit_path_wins_over_environment(
        self, valid_db: Path, db_factory: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        other = db_factory([{"value": default_value(access="st_other")}])
        monkeypatch.setenv("FREEFALL_BRIDGE_OPENCODE_DB", str(other))
        assert resolve_opencode_db(valid_db) == valid_db
        assert resolve_opencode_db() == other
        assert load_credential(valid_db).access_token == TEST_TOKEN

    def test_env_override_is_first_candidate(
        self, valid_db: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FREEFALL_BRIDGE_OPENCODE_DB", str(valid_db))
        candidates = paths.opencode_db_candidates()
        assert candidates[0] == valid_db
        assert len(candidates) == len(set(candidates))

    def test_chooses_most_recent_active_opencode_row(self, db_factory: Callable[..., Path]) -> None:
        older = future_ms() + 1
        newer = older + 10_000
        db = db_factory(
            [
                {
                    "id": "old",
                    "value": default_value(access="st_old"),
                    "time_updated": older,
                },
                {
                    "id": "new",
                    "value": default_value(access="st_new"),
                    "time_updated": newer,
                },
                {
                    "id": "other-integration",
                    "integration_id": "groq",
                    "value": {"type": "api", "key": "gsk_x"},
                    "time_updated": newer + 50_000,
                },
                {
                    "id": "inactive",
                    "value": default_value(access="st_inactive"),
                    "active": 0,
                    "time_updated": newer + 90_000,
                },
            ]
        )
        assert load_credential(db).access_token == "st_new"

    def test_metadata_optional(self, db_factory: Callable[..., Path]) -> None:
        value = default_value()
        del value["metadata"]
        db = db_factory([{"value": value}])
        credential = load_credential(db)
        assert credential.account_id is None
        assert credential.email is None
        assert credential.summary()["account"] is None

        value = default_value()
        value["metadata"] = "not-a-dict"
        db2 = db_factory([{"value": value}])
        assert load_credential(db2).email is None

        value = default_value()
        value["metadata"] = {"email": 123, "accountID": None}
        db3 = db_factory([{"value": value}])
        assert load_credential(db3).email is None

    def test_no_expiry_means_not_expired(self, db_factory: Callable[..., Path]) -> None:
        value = default_value()
        value["expires"] = None
        db = db_factory([{"value": value}])
        credential = load_credential(db)
        assert credential.expires_at is None
        assert credential.is_expired() is False
        assert credential.summary()["expires_at"] is None
        assert credential.summary()["expires_in_seconds"] is None

    def test_database_is_opened_read_only(
        self, valid_db: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before = valid_db.read_bytes()
        stat_before = valid_db.stat().st_mtime_ns
        credential = load_credential(valid_db)
        assert credential.access_token == TEST_TOKEN
        assert valid_db.read_bytes() == before
        assert valid_db.stat().st_mtime_ns == stat_before
        # No journal/wal side files may be created by the read-only open.
        assert sorted(p.name for p in valid_db.parent.iterdir()) == [valid_db.name]


class TestCredentialErrors:
    def test_missing_database(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("FREEFALL_BRIDGE_OPENCODE_DB", raising=False)
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
        missing = tmp_path / "does-not-exist.db"
        with pytest.raises(CredentialNotFound) as info:
            load_credential(missing)
        assert "not found" in str(info.value)
        assert info.value.code == "credential_not_found"

    def test_no_rows_or_only_inactive_rows(self, db_factory: Callable[..., Path]) -> None:
        empty = db_factory([])
        with pytest.raises(CredentialNotFound):
            load_credential(empty)
        inactive = db_factory([{"active": 0}])
        with pytest.raises(CredentialNotFound):
            load_credential(inactive)
        other_integration = db_factory([{"integration_id": "groq", "value": {"key": "x"}}])
        with pytest.raises(CredentialNotFound):
            load_credential(other_integration)

    def test_invalid_database_file(self, tmp_path: Path) -> None:
        garbage = tmp_path / "garbage.db"
        garbage.write_bytes(b"this is not a sqlite database at all, just random bytes" * 10)
        with pytest.raises(CredentialReadError) as info:
            load_credential(garbage)
        assert "Could not read OpenCode credentials" in str(info.value)
        assert info.value.code == "credential_read_error"

    def test_database_without_credential_table(self, tmp_path: Path) -> None:
        import sqlite3

        path = tmp_path / "empty.db"
        sqlite3.connect(path).close()
        with pytest.raises(CredentialReadError):
            load_credential(path)

    @pytest.mark.parametrize(
        "raw_value",
        [
            "not json",
            "[]",
            "42",
            json.dumps({"type": "oauth"}),
            json.dumps({"access": ""}),
            json.dumps({"access": 123}),
        ],
    )
    def test_malformed_credential_values(
        self, db_factory: Callable[..., Path], raw_value: str
    ) -> None:
        db = db_factory([{"value": raw_value}])
        with pytest.raises(CredentialReadError):
            load_credential(db)

    @pytest.mark.parametrize("expires", ["tomorrow", True, {}, []])
    def test_invalid_expiry_type(self, db_factory: Callable[..., Path], expires: object) -> None:
        value = default_value()
        value["expires"] = expires
        db = db_factory([{"value": value}])
        with pytest.raises(CredentialReadError):
            load_credential(db)

    def test_expired_credential(self, db_factory: Callable[..., Path]) -> None:
        value = default_value(expires=int(time.time() * 1000) - 60_000)
        db = db_factory([{"value": value}])
        with pytest.raises(CredentialExpired) as info:
            load_credential(db)
        message = str(info.value)
        assert "expired at" in message
        assert "OpenCode" in message
        assert info.value.code == "credential_expired"

    def test_expiry_boundary_and_now_override(self, valid_db: Path) -> None:
        credential = load_credential(valid_db)
        assert credential.expires_at_ms is not None
        assert credential.is_expired(float(credential.expires_at_ms)) is True
        assert credential.is_expired(float(credential.expires_at_ms) - 1) is False
        summary = credential.summary(float(credential.expires_at_ms) - 60_000)
        assert summary["expired"] is False
        assert 59 <= summary["expires_in_seconds"] <= 60

    def test_now_ms_override_raises_expired(self, db_factory: Callable[..., Path]) -> None:
        db = db_factory([{"value": default_value(expires=1_700_000_000_000)}])
        with pytest.raises(CredentialExpired):
            load_credential(db, now_ms=1_700_000_000_001)
        credential = load_credential(db, now_ms=1_600_000_000_000)
        assert credential.access_token == TEST_TOKEN
