import os
import sqlite3
from urllib.parse import quote

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")

import database
from web_app import app


def test_dca_status_update_is_scoped_to_the_owner(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE TABLE dca_plans (id INTEGER PRIMARY KEY, user_id INTEGER, status TEXT)"
    )
    connection.executemany(
        "INSERT INTO dca_plans (id, user_id, status) VALUES (?, ?, ?)",
        [(1, 101, "active"), (2, 202, "active")],
    )
    monkeypatch.setattr(database, "get_conn", lambda: connection)

    try:
        assert database.set_dca_status(101, 1, "paused")
        assert not database.set_dca_status(101, 2, "paused")
        statuses = dict(
            connection.execute("SELECT id, status FROM dca_plans").fetchall()
        )
    finally:
        connection.close()

    assert statuses == {1: "paused", 2: "active"}


def test_unresolved_order_intent_blocks_automated_retries(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE order_intents (
            id INTEGER PRIMARY KEY,
            intent_key TEXT UNIQUE,
            user_id INTEGER,
            symbol TEXT,
            side TEXT,
            amount REAL,
            exchange TEXT,
            status TEXT,
            exchange_order_id TEXT,
            error_text TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    monkeypatch.setattr(database, "get_conn", lambda: connection)

    try:
        first = database.create_order_intent(
            "first", 101, "BTC/USDT", "buy", 25, "bybit", "first-client-id"
        )
        assert first["exchange_order_id"] == "first-client-id"

        assert database.create_order_intent(
            "retry-while-pending", 101, "BTC/USDT", "buy", 25, "bybit"
        ) is None
        database.update_order_intent(
            "first", "ambiguous", "client-order-id", "response was lost"
        )
        pending = database.get_pending_order_intents()

        assert database.create_order_intent(
            "retry", 101, "BTC/USDT", "buy", 25, "bybit"
        ) is None
        assert [intent["intent_key"] for intent in pending] == ["first"]
        assert database.create_order_intent(
            "other-symbol", 101, "ETH/USDT", "buy", 25, "bybit"
        )
    finally:
        connection.close()


def test_invalid_dashboard_token_is_json_escaped(monkeypatch):
    monkeypatch.setattr(database, "get_webdash_token_user", lambda token: None)
    token = '<tag>&"'

    response = app.test_client().get(f"/dashboard/{quote(token, safe='')}")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert r'const TOKEN = "\u003ctag\u003e\u0026\"";' in html
    assert token not in html
