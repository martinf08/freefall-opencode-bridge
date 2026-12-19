from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from freefall_opencode_bridge.credentials import OpenCodeCredential

TEST_TOKEN = "st_test_secret_token_value"
TEST_TOKEN_2 = "st_test_refreshed_token_value"


def future_ms(seconds: float = 3600.0) -> int:
    return int(time.time() * 1000 + seconds * 1000)


def default_value(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "type": "oauth",
        "methodID": "device",
        "refresh": "rt_test_refresh",
        "access": TEST_TOKEN,
        "expires": future_ms(),
        "metadata": {
            "server": "https://opencode.ai/console",
            "accountID": "acc_test",
            "email": "tester@example.com",
            "orgID": "org_test",
            "orgName": "Default",
        },
    }
    value.update(overrides)
    return value


def create_db(path: Path, rows: list[dict[str, Any]] | None = None) -> Path:
    if rows is None:
        rows = [{}]
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """
            CREATE TABLE credential (
                id text PRIMARY KEY,
                integration_id text,
                label text NOT NULL,
                value text NOT NULL,
                connector_id text,
                method_id text,
                active integer,
                time_created integer NOT NULL,
                time_updated integer NOT NULL
            )
            """
        )
        for index, row in enumerate(rows):
            raw = row.get("value", default_value())
            value = raw if isinstance(raw, str) else json.dumps(raw)
            now = int(time.time() * 1000) + index
            connection.execute(
                """
                INSERT INTO credential
                    (id, integration_id, label, value, connector_id, method_id, active,
                     time_created, time_updated)
                VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?)
                """,
                (
                    row.get("id", f"cred_{index}"),
                    row.get("integration_id", "opencode"),
                    row.get("label", "Default"),
                    value,
                    row.get("method_id", "device"),
                    row.get("active", 1),
                    now,
                    row.get("time_updated", now),
                ),
            )
        connection.commit()
    finally:
        connection.close()
    return path


@pytest.fixture
def db_factory(tmp_path: Path) -> Callable[..., Path]:
    counter = {"n": 0}

    def make(rows: list[dict[str, Any]] | None = None, name: str | None = None) -> Path:
        counter["n"] += 1
        target = tmp_path / (name or f"opencode-{counter['n']}.db")
        return create_db(target, rows)

    return make


@pytest.fixture
def valid_db(db_factory: Callable[..., Path]) -> Path:
    return db_factory()


@pytest.fixture
def make_credential(tmp_path: Path) -> Callable[..., OpenCodeCredential]:
    def make(token: str = TEST_TOKEN, **overrides: Any) -> OpenCodeCredential:
        data: dict[str, Any] = {
            "access_token": token,
            "expires_at_ms": future_ms(),
            "db_path": tmp_path / "opencode.db",
            "label": "Default",
            "account_id": "acc_test",
            "email": "tester@example.com",
            "org_name": "Default",
        }
        data.update(overrides)
        return OpenCodeCredential(**data)

    return make
