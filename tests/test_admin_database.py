import sqlite3
from datetime import datetime, timedelta, timezone

import database


def test_admin_queries_are_paginated_sanitized_and_operational(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE users (
            user_id INTEGER PRIMARY KEY, username TEXT, granted INTEGER,
            sub_expiry TEXT, trial_used INTEGER, trial_started_at TEXT,
            exchange TEXT, created_at TEXT, api_key TEXT
        );
        CREATE TABLE user_settings (
            user_id INTEGER PRIMARY KEY, symbol TEXT, trade_mode TEXT,
            trade_amount REAL, trading_on INTEGER, confirm_trades INTEGER,
            trading_kill_switch INTEGER, max_total_exposure_usdt REAL,
            max_symbol_exposure_usdt REAL
        );
        CREATE TABLE trades (
            id INTEGER PRIMARY KEY, user_id INTEGER, symbol TEXT, side TEXT,
            entry_price REAL, exit_price REAL, amount REAL, pnl REAL, pnl_pct REAL,
            status TEXT, exchange TEXT, opened_at TEXT, closed_at TEXT
        );
        CREATE TABLE crypto_payments (
            tx_hash TEXT, user_id INTEGER, amount_usdt REAL, months INTEGER,
            status TEXT, created_at TEXT, confirmed_at TEXT, expiry TEXT
        );
        CREATE TABLE referrals (referrer_id INTEGER);
        CREATE TABLE app_settings (
            setting_key TEXT PRIMARY KEY, setting_value TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE audit_log (
            user_id INTEGER, event_type TEXT, details TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    conn.execute(
        "INSERT INTO users VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            42, "safe_user", 0, (now + timedelta(days=30)).isoformat(),
            1, None, "binance", (now - timedelta(days=1)).isoformat(),
            "must-never-return-this-key",
        ),
    )
    conn.execute(
        "INSERT INTO user_settings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (42, "BTC/USDT", "auto", 25, 1, 0, 0, 100, 50),
    )
    conn.execute(
        "INSERT INTO trades VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            1, 42, "BTC/USDT", "buy", 100, 101, 25, 1, 1,
            "closed", "binance", (now - timedelta(hours=2)).isoformat(),
            now.isoformat(),
        ),
    )
    conn.execute(
        "INSERT INTO trades VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            2, 42, "ETH/USDT", "buy", 200, None, 10, None, None,
            "open", "binance", now.isoformat(), None,
        ),
    )
    conn.execute(
        "INSERT INTO crypto_payments VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("pending-hash", 42, 12, 1, "pending", now.isoformat(), None, None),
    )
    conn.execute(
        "INSERT INTO crypto_payments VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("confirmed-hash", 42, 24, 3, "confirmed", now.isoformat(), now.isoformat(), None),
    )
    conn.execute("INSERT INTO referrals VALUES (?)", (42,))
    conn.commit()
    monkeypatch.setattr(database, "get_conn", lambda: conn)

    overview = database.get_admin_overview_stats()
    users = database.list_admin_users(search="safe_user", limit=1)
    profile = database.get_admin_user_profile(42)
    pending = database.list_admin_payments("pending")
    open_trades = database.list_admin_open_trades()
    recent_trades = database.list_admin_recent_trades()
    recipients = database.list_admin_broadcast_user_ids()

    assert overview["total_users"] == 1
    assert overview["active_subscribers"] == 1
    assert overview["active_traders"] == 1
    assert overview["open_trades"] == 1
    assert overview["pending_payments"] == 1
    assert overview["confirmed_payment_total"] == 24
    assert users["total"] == 1
    assert users["users"][0]["has_exchange"] == 1
    assert "api_key" not in profile["user"]
    assert "must-never-return-this-key" not in str(profile)
    assert profile["trade_stats"]["total"] == 1
    assert len(profile["open_trades"]) == 1
    assert pending[0]["tx_hash"] == "pending-hash"
    assert len(open_trades) == 1
    assert len(recent_trades) == 2
    assert recipients == [42]

    database.set_global_trading_paused(True)
    assert database.get_global_trading_paused() is True
    assert database.revoke_user_access(42) is True
    assert database.get_global_trading_paused() is True
    assert conn.execute("SELECT trading_on FROM user_settings WHERE user_id=42").fetchone()[0] == 0
    assert conn.execute("SELECT sub_expiry FROM users WHERE user_id=42").fetchone()[0] is None

    database.write_admin_audit(99, "test_admin_event", {"target_user_id": 42})
    audit = database.get_audit_log(limit=1)
    assert audit[0]["user_id"] == 99
