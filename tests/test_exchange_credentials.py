import sqlite3

import database


def _credential_database():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            exchange TEXT DEFAULT '',
            api_key TEXT DEFAULT '',
            api_secret TEXT DEFAULT '',
            api_pass TEXT DEFAULT ''
        );
        CREATE TABLE exchange_creds (
            user_id INTEGER,
            exchange TEXT,
            api_key TEXT,
            api_secret TEXT,
            api_pass TEXT,
            saved_at TEXT,
            UNIQUE(user_id, exchange)
        );
    """)
    return conn


def test_save_exchange_creds_creates_missing_active_user(monkeypatch):
    conn = _credential_database()
    monkeypatch.setattr(database, "get_conn", lambda: conn)

    database.save_exchange_creds(42, "bybit", "key", "secret")

    row = conn.execute(
        "SELECT exchange, api_key, api_secret FROM users WHERE user_id=?",
        (42,),
    ).fetchone()
    assert row is not None
    assert row[0] == "bybit"
    assert database.get_user(42)["api_key"] == "key"


def test_switch_exchange_creates_missing_active_user(monkeypatch):
    conn = _credential_database()
    monkeypatch.setattr(database, "get_conn", lambda: conn)
    database.save_exchange_creds(42, "bybit", "key", "secret")
    conn.execute("DELETE FROM users WHERE user_id=?", (42,))
    conn.commit()

    assert database.switch_exchange(42, "bybit")

    row = conn.execute(
        "SELECT exchange, api_key FROM users WHERE user_id=?",
        (42,),
    ).fetchone()
    assert row is not None
    assert row[0] == "bybit"
    assert database.get_user(42)["api_key"] == "key"
