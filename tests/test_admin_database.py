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
            exchange TEXT, created_at TEXT, api_key TEXT,
            api_secret TEXT DEFAULT '', api_pass TEXT DEFAULT ''
        );
        CREATE TABLE user_settings (
            user_id INTEGER PRIMARY KEY, symbol TEXT, trade_mode TEXT,
            trade_amount REAL, trading_on INTEGER, confirm_trades INTEGER,
            trading_kill_switch INTEGER, max_total_exposure_usdt REAL,
            max_symbol_exposure_usdt REAL, take_profit REAL DEFAULT 2,
            stop_loss REAL DEFAULT 1, tp_mode TEXT DEFAULT 'pct',
            sl_mode TEXT DEFAULT 'pct', trailing_stop INTEGER DEFAULT 0,
            trailing_stop_pct REAL DEFAULT 0.5,
            signal_suggestions INTEGER DEFAULT 1, multi_symbols TEXT
        );
        CREATE TABLE admin_user_controls (
            user_id INTEGER PRIMARY KEY, trading_paused INTEGER,
            updated_by INTEGER, updated_at TEXT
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
        CREATE TABLE support_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            username TEXT DEFAULT '', message TEXT, status TEXT DEFAULT 'open',
            replied_by INTEGER, replied_at TEXT, closed_at TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            sent_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE support_message_deliveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT, support_message_id INTEGER,
            admin_id INTEGER, status TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0,
            last_error TEXT, next_attempt_at TEXT DEFAULT CURRENT_TIMESTAMP,
            notified_at TEXT, UNIQUE(support_message_id, admin_id)
        );
        CREATE TABLE support_replies (
            id INTEGER PRIMARY KEY AUTOINCREMENT, support_message_id INTEGER,
            admin_id INTEGER, message TEXT, sent_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE admin_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, dedup_key TEXT UNIQUE,
            severity TEXT, title TEXT, description TEXT, source TEXT,
            status TEXT, created_at TEXT, updated_at TEXT, resolved_at TEXT,
            resolved_by INTEGER
        );
    """)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    conn.execute(
        "INSERT INTO users "
        "(user_id, username, granted, sub_expiry, trial_used, trial_started_at, "
        "exchange, created_at, api_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            42, "safe_user", 0, (now + timedelta(days=30)).isoformat(),
            1, None, "binance", (now - timedelta(days=1)).isoformat(),
            "must-never-return-this-key",
        ),
    )
    conn.execute(
        "INSERT INTO user_settings "
        "(user_id, symbol, trade_mode, trade_amount, trading_on, confirm_trades, "
        "trading_kill_switch, max_total_exposure_usdt, max_symbol_exposure_usdt) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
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

    assert database.set_admin_user_trading(42, False) is True
    conn.execute("UPDATE user_settings SET trading_on=1 WHERE user_id=42")
    settings = conn.execute(
        "SELECT trading_on, trading_kill_switch FROM user_settings WHERE user_id=42"
    ).fetchone()
    assert tuple(settings) == (1, 0)
    assert conn.execute(
        "SELECT trading_paused FROM admin_user_controls WHERE user_id=42"
    ).fetchone()[0] == 1
    assert database.get_all_trading_users() == []
    assert database.set_admin_user_trading(42, True) is True
    assert conn.execute(
        "SELECT trading_on, trading_kill_switch FROM user_settings WHERE user_id=42"
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT trading_paused FROM admin_user_controls WHERE user_id=42"
    ).fetchone()[0] == 0

    expiry = database.extend_admin_user_subscription(42, 1)
    assert datetime.fromisoformat(expiry) > now

    ticket_id = database.save_support_message(42, "Need help", "@safe_user")
    database.create_support_deliveries(ticket_id, [99, 99, 100])
    pending = database.get_pending_support_notifications()
    assert {row["admin_id"] for row in pending} == {99, 100}
    assert database.mark_support_delivery(ticket_id, 99) is True
    assert database.record_support_reply(ticket_id, 99, "We are looking into it.")
    ticket = database.get_admin_support_message(ticket_id)
    assert ticket["ticket"]["status"] == "replied"
    assert len(ticket["replies"]) == 1
    assert database.set_admin_support_status(ticket_id, "closed") is True
    assert database.list_admin_support_messages("closed")["total"] == 1

    alert_id = database.create_admin_alert(
        "support-test", "high", "Notification failure", "Retry pending", "support"
    )
    assert alert_id > 0
    assert database.list_admin_alerts("open")[0]["id"] == alert_id

    database.set_global_trading_paused(True)
    assert database.get_global_trading_paused() is True
    assert database.revoke_user_access(42) is True
    assert database.get_global_trading_paused() is True
    assert conn.execute("SELECT trading_on FROM user_settings WHERE user_id=42").fetchone()[0] == 0
    assert conn.execute("SELECT sub_expiry FROM users WHERE user_id=42").fetchone()[0] is None

    database.write_admin_audit(99, "test_admin_event", {"target_user_id": 42})
    audit = database.get_audit_log(limit=1)
    assert audit[0]["user_id"] == 99
