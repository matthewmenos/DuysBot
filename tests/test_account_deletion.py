import sqlite3

import database


def test_delete_account_removes_referrals_and_related_rows(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE users (user_id INTEGER PRIMARY KEY);
        CREATE TABLE user_settings (user_id INTEGER);
        CREATE TABLE referrals (referrer_id INTEGER, referred_id INTEGER);
        CREATE TABLE support_messages (id INTEGER PRIMARY KEY, user_id INTEGER);
        CREATE TABLE support_replies (support_message_id INTEGER);
        CREATE TABLE support_message_deliveries (support_message_id INTEGER);
        CREATE TABLE smart_orders (id INTEGER PRIMARY KEY, user_id INTEGER);
        CREATE TABLE smart_order_legs (smart_order_id INTEGER);
        CREATE TABLE grid_plans (id INTEGER PRIMARY KEY, user_id INTEGER);
        CREATE TABLE grid_orders (plan_id INTEGER);
    """)
    tables = (
        "exchange_creds", "trades", "paper_trades", "price_alerts",
        "trade_confirmations", "crypto_payments", "subscriptions", "dca_plans",
        "strategy_subscriptions", "audit_log", "webdash_tokens", "signal_history",
        "onboarding_state", "referral_codes", "webhook_logs", "order_intents",
        "admin_user_controls",
    )
    for table in tables:
        column = "subscriber_id" if table == "strategy_subscriptions" else "user_id"
        conn.execute(f"CREATE TABLE {table} ({column} INTEGER)")

    conn.executemany("INSERT INTO users VALUES (?)", [(7,), (8,)])
    conn.executemany("INSERT INTO user_settings VALUES (?)", [(7,), (8,)])
    conn.executemany("INSERT INTO referrals VALUES (?, ?)", [(7, 9), (8, 7), (8, 9)])
    conn.executemany("INSERT INTO support_messages VALUES (?, ?)", [(1, 7), (2, 8)])
    conn.executemany("INSERT INTO support_replies VALUES (?)", [(1,), (2,)])
    conn.executemany("INSERT INTO support_message_deliveries VALUES (?)", [(1,), (2,)])
    conn.execute("INSERT INTO smart_orders VALUES (1, 7)")
    conn.execute("INSERT INTO smart_order_legs VALUES (1)")
    conn.execute("INSERT INTO grid_plans VALUES (1, 7)")
    conn.execute("INSERT INTO grid_orders VALUES (1)")
    conn.commit()
    monkeypatch.setattr(database, "get_conn", lambda: conn)

    database.delete_account_data(7)

    assert conn.execute("SELECT user_id FROM users").fetchall() == [(8,)]
    assert conn.execute("SELECT user_id FROM user_settings").fetchall() == [(8,)]
    assert conn.execute("SELECT * FROM referrals").fetchall() == [(8, 9)]
    assert conn.execute("SELECT * FROM support_messages").fetchall() == [(2, 8)]
    assert conn.execute("SELECT * FROM support_replies").fetchall() == [(2,)]
    assert conn.execute("SELECT * FROM support_message_deliveries").fetchall() == [(2,)]
    assert conn.execute("SELECT * FROM smart_order_legs").fetchall() == []
    assert conn.execute("SELECT * FROM grid_orders").fetchall() == []
