"""
database.py - PostgreSQL persistence layer for users, trades, settings
"""

import json
from datetime import datetime, timedelta, timezone

# Lazy import encryption to avoid circular import at startup


def _enc(val: str) -> str:
    if not val:
        return val
    try:
        from encryption import encrypt, is_configured
        if is_configured():
            return encrypt(val)
    except Exception:
        pass
    return val

def _dec(val: str) -> str:
    if not val:
        return val
    # Plaintext value (never encrypted — e.g. legacy data, or written by an old
    # bug that stored decrypted credentials into a column that should hold
    # ciphertext). Pass it through unchanged; attempting to decrypt it would
    # only fail and blank out the user's credentials.
    if not str(val).startswith("gAAAAA"):
        return val
    try:
        from encryption import decrypt, is_configured
        if is_configured():
            return decrypt(val)
    except Exception:
        pass
    return val


def get_conn():
    """Return a connection to the PostgreSQL database."""
    from db import get_conn as _db_get_conn
    return _db_get_conn()


def init_db():
    """Create all tables if they don't exist and run pending migrations."""
    with get_conn() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id             BIGINT PRIMARY KEY,
            username            TEXT,
            granted             INTEGER DEFAULT 0,
            is_admin            INTEGER DEFAULT 0,
            exchange            TEXT DEFAULT '',  -- empty = not yet connected
            api_key             TEXT DEFAULT '',
            api_secret          TEXT DEFAULT '',
            api_pass            TEXT DEFAULT '',
            sub_expiry          TEXT DEFAULT NULL,
            trial_used          INTEGER DEFAULT 0,
            trial_started_at    TEXT DEFAULT NULL,
            mexc_key_saved_at   TEXT DEFAULT NULL,
            created_at          TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS app_settings (
            setting_key   TEXT PRIMARY KEY,
            setting_value TEXT NOT NULL,
            updated_at    TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS crypto_payments (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       BIGINT NOT NULL,
            tx_hash       TEXT UNIQUE,
            amount_usdt   REAL,
            months        INTEGER DEFAULT 1,
            wallet_from   TEXT,
            status        TEXT DEFAULT 'pending',
            confirmed_at  TEXT,
            expiry        TEXT,
            created_at    TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS subscriptions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     BIGINT,
            reference   TEXT UNIQUE,
            months      INTEGER DEFAULT 1,
            amount      REAL,
            currency    TEXT DEFAULT 'USD',
            status      TEXT DEFAULT 'pending',
            paid_at     TEXT,
            expiry      TEXT,
            created_at  TEXT DEFAULT CURRENT_TIMESTAMP
        );



        CREATE TABLE IF NOT EXISTS trades (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       BIGINT,
            symbol        TEXT,
            side          TEXT,
            entry_price   REAL,
            exit_price    REAL,
            amount        REAL,
            pnl           REAL,
            pnl_pct       REAL,
            status        TEXT DEFAULT 'open',
            exchange      TEXT,
            order_id      TEXT,
            signal        TEXT,
            close_reason  TEXT,
            opened_at     TEXT DEFAULT CURRENT_TIMESTAMP,
            closed_at     TEXT
        );

        CREATE TABLE IF NOT EXISTS support_messages (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    BIGINT,
            username   TEXT DEFAULT '',
            message    TEXT,
            status     TEXT DEFAULT 'open',
            replied_by BIGINT,
            replied_at TEXT,
            closed_at  TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            sent_at    TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS support_message_deliveries (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            support_message_id BIGINT NOT NULL,
            admin_id           BIGINT NOT NULL,
            status             TEXT DEFAULT 'pending',
            attempts           INTEGER DEFAULT 0,
            last_error         TEXT,
            next_attempt_at    TEXT DEFAULT CURRENT_TIMESTAMP,
            notified_at        TEXT,
            UNIQUE(support_message_id, admin_id)
        );

        CREATE TABLE IF NOT EXISTS support_replies (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            support_message_id BIGINT NOT NULL,
            admin_id           BIGINT NOT NULL,
            message            TEXT NOT NULL,
            sent_at            TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX IF NOT EXISTS idx_support_messages_status_sent_at
            ON support_messages(status, sent_at);
        CREATE INDEX IF NOT EXISTS idx_support_replies_ticket
            ON support_replies(support_message_id, sent_at);
        CREATE INDEX IF NOT EXISTS idx_support_delivery_retry
            ON support_message_deliveries(status, next_attempt_at);

        CREATE TABLE IF NOT EXISTS admin_alerts (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            dedup_key   TEXT UNIQUE,
            severity    TEXT DEFAULT 'medium',
            title       TEXT NOT NULL,
            description TEXT NOT NULL,
            source      TEXT DEFAULT '',
            status      TEXT DEFAULT 'open',
            created_at  TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at  TEXT DEFAULT CURRENT_TIMESTAMP,
            resolved_at TEXT,
            resolved_by BIGINT
        );
        CREATE INDEX IF NOT EXISTS idx_admin_alerts_status_severity
            ON admin_alerts(status, severity, created_at);

        CREATE TABLE IF NOT EXISTS admin_exchange_health (
            user_id    BIGINT PRIMARY KEY,
            exchange   TEXT,
            is_healthy INTEGER DEFAULT 0,
            detail     TEXT DEFAULT '',
            tested_by  BIGINT,
            tested_at  TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS trade_confirmations (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     BIGINT,
            symbol      TEXT,
            side        TEXT,
            price       REAL,
            amount      REAL,
            signal_data TEXT,
            status      TEXT DEFAULT 'pending',
            created_at  TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS referrals (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            referrer_id  BIGINT NOT NULL,
            referred_id  BIGINT NOT NULL UNIQUE,
            code         TEXT NOT NULL,
            rewarded     INTEGER DEFAULT 0,
            created_at   TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS referral_codes (
            user_id   BIGINT PRIMARY KEY,
            code      TEXT NOT NULL UNIQUE,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS user_settings (
            user_id              BIGINT PRIMARY KEY,
            take_profit          REAL    DEFAULT 2.0,
            stop_loss            REAL    DEFAULT 1.0,
            tp_mode              TEXT    DEFAULT 'pct',
            sl_mode              TEXT    DEFAULT 'pct',
            trade_amount         REAL    DEFAULT 10.0,
            symbol               TEXT    DEFAULT 'BTC/USDT',
            trading_on           INTEGER DEFAULT 0,
            live_trading_confirmed INTEGER DEFAULT 0,
            confirm_trades       INTEGER DEFAULT 1,
            trailing_stop        INTEGER DEFAULT 0,
            trailing_stop_pct    REAL    DEFAULT 0.5,
            report_hour          INTEGER DEFAULT 8,
            last_report_date     TEXT    DEFAULT NULL,
            signal_suggestions   INTEGER DEFAULT 1,
            multi_symbols        TEXT    DEFAULT NULL,
            trade_mode           TEXT    DEFAULT 'manual',
            trading_kill_switch  INTEGER DEFAULT 0,
            max_total_exposure_usdt REAL DEFAULT 0,
            max_symbol_exposure_usdt REAL DEFAULT 0,
            risk_pct_per_trade REAL DEFAULT 1.0,
            max_daily_drawdown_pct REAL DEFAULT 0,
            max_peak_drawdown_pct REAL DEFAULT 0,
            arb_alerts           INTEGER DEFAULT 1,
            arb_enabled          INTEGER DEFAULT 1,
            arb_symbols          TEXT    DEFAULT NULL,
            arb_paper_mode       INTEGER DEFAULT 1,
            arb_trade_amount_usdt REAL DEFAULT 1000,
            arb_min_profit_pct   REAL DEFAULT 0.3,
            arb_max_slippage_pct REAL DEFAULT 0.25,
            arb_max_notional_usdt REAL DEFAULT 1000,
            arb_daily_loss_limit_usdt REAL DEFAULT 0,
            arb_kill_switch      INTEGER DEFAULT 0,
            arb_max_concurrent   INTEGER DEFAULT 1,
            arb_live_confirmed   INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS admin_user_controls (
            user_id       BIGINT PRIMARY KEY,
            trading_paused INTEGER DEFAULT 0,
            updated_by    BIGINT,
            updated_at    TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS exchange_creds (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    BIGINT NOT NULL,
            exchange   TEXT NOT NULL,
            api_key    TEXT NOT NULL,
            api_secret TEXT NOT NULL,
            api_pass   TEXT DEFAULT '',
            saved_at   TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, exchange)
        );


        CREATE TABLE IF NOT EXISTS paper_trades (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       BIGINT,
            symbol        TEXT,
            side          TEXT,
            entry_price   REAL,
            exit_price    REAL,
            amount        REAL,
            pnl           REAL,
            pnl_pct       REAL,
            status        TEXT DEFAULT 'open',
            opened_at     TEXT DEFAULT CURRENT_TIMESTAMP,
            closed_at     TEXT,
            close_reason  TEXT
        );

        CREATE TABLE IF NOT EXISTS webhook_logs (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    BIGINT,
            token      TEXT,
            payload    TEXT,
            action     TEXT,
            symbol     TEXT,
            status     TEXT,
            message    TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS dca_plans (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id         BIGINT,
            exchange_id     TEXT,
            symbol          TEXT,
            amount_usdt     REAL,
            interval_sec    INTEGER,
            price_ceiling   REAL DEFAULT NULL,
            status          TEXT DEFAULT 'active',
            next_run_at     TEXT,
            total_invested  REAL DEFAULT 0.0,
            total_bought    REAL DEFAULT 0.0,
            runs_completed  INTEGER DEFAULT 0,
            created_at      TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS grid_plans (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id      BIGINT,
            exchange_id  TEXT,
            symbol       TEXT,
            lower_price  REAL,
            upper_price  REAL,
            grid_levels  INTEGER,
            total_usdt   REAL,
            grid_spacing REAL,
            status       TEXT DEFAULT 'active',
            total_profit REAL DEFAULT 0.0,
            created_at   TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS grid_orders (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            plan_id   INTEGER,
            order_id  TEXT,
            side      TEXT,
            price     REAL,
            amount    REAL,
            status    TEXT DEFAULT 'open',
            filled_at TEXT
        );

        CREATE TABLE IF NOT EXISTS smart_orders (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     BIGINT,
            exchange_id TEXT,
            type        TEXT,
            symbol      TEXT,
            side        TEXT,
            total_usdt  REAL,
            params      TEXT,
            status      TEXT DEFAULT 'active',
            slices_done INTEGER DEFAULT 0,
            created_at  TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS smart_order_legs (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            smart_order_id  INTEGER,
            order_id        TEXT,
            side            TEXT,
            price           REAL,
            amount          REAL,
            status          TEXT DEFAULT 'pending',
            executed_at     TEXT
        );

        CREATE TABLE IF NOT EXISTS strategies (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id          BIGINT,
            name             TEXT,
            description      TEXT,
            symbol           TEXT,
            multi_symbols    TEXT,
            take_profit      REAL,
            stop_loss        REAL,
            tp_mode          TEXT,
            sl_mode          TEXT,
            trailing_stop    INTEGER,
            trade_mode       TEXT,
            version              INTEGER DEFAULT 1,
            is_public        INTEGER DEFAULT 1,
            subscriber_count INTEGER DEFAULT 0,
            created_at       TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS strategy_subscriptions (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            subscriber_id   BIGINT,
            strategy_id     INTEGER,
            prev_settings   TEXT,
            subscribed_at   TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(subscriber_id, strategy_id)
        );

        CREATE TABLE IF NOT EXISTS audit_log (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    BIGINT,
            event_type TEXT,
            details    TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS arb_executions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id BIGINT NOT NULL,
            strategy TEXT NOT NULL,
            symbol TEXT,
            mode TEXT NOT NULL,
            status TEXT NOT NULL,
            estimated_profit_usdt REAL DEFAULT 0,
            actual_profit_usdt REAL DEFAULT 0,
            details TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS arb_alert_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id BIGINT NOT NULL,
            fingerprint TEXT NOT NULL,
            strategy TEXT NOT NULL,
            symbol TEXT,
            net_profit_pct REAL DEFAULT 0,
            details TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS arb_transfers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id BIGINT NOT NULL,
            asset TEXT NOT NULL,
            network TEXT,
            source_exchange TEXT NOT NULL,
            destination_exchange TEXT NOT NULL,
            amount REAL NOT NULL,
            status TEXT DEFAULT 'pending',
            tx_id TEXT,
            error TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS arb_inventory_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id BIGINT NOT NULL,
            exchange TEXT NOT NULL,
            balance_json TEXT NOT NULL,
            captured_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS arb_exchange_health (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exchange TEXT NOT NULL,
            healthy INTEGER DEFAULT 0,
            latency_ms REAL DEFAULT 0,
            detail TEXT,
            tested_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX IF NOT EXISTS idx_arb_executions_user_status
            ON arb_executions(user_id, status, created_at);
        CREATE INDEX IF NOT EXISTS idx_arb_alert_history_user_fingerprint
            ON arb_alert_history(user_id, fingerprint, created_at);

        CREATE TABLE IF NOT EXISTS webdash_tokens (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    BIGINT,
            token      TEXT UNIQUE,
            expires_at TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS price_alerts (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id      BIGINT,
            symbol       TEXT,
            target_price REAL,
            condition    TEXT DEFAULT 'above',  -- 'above' or 'below'
            note         TEXT DEFAULT '',
            triggered    INTEGER DEFAULT 0,
            created_at   TEXT DEFAULT CURRENT_TIMESTAMP,
            triggered_at TEXT DEFAULT NULL
        );

        -- PTB persistence state (bot_data: wizard state, signal cooldowns,
        -- arb fingerprints) stored in PostgreSQL so it survives Render
        -- redeploys.  Managed by persistence.PostgresPersistence.
        CREATE TABLE IF NOT EXISTS bot_state (
            key        TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS signal_history (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id           BIGINT NOT NULL,
            symbol            TEXT,
            action            TEXT,
            confidence        INTEGER,
            reason            TEXT,
            resulted_in_trade INTEGER DEFAULT 0,
            outcome_pnl       REAL DEFAULT NULL,
            created_at        TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS onboarding_state (
            user_id    BIGINT PRIMARY KEY,
            step       TEXT DEFAULT 'exchange',
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS order_intents (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            intent_key       TEXT UNIQUE,
            user_id          BIGINT,
            symbol           TEXT,
            side             TEXT,
            amount           REAL,
            exchange         TEXT,
            status           TEXT DEFAULT 'pending',
            exchange_order_id TEXT,
            error_text       TEXT,
            created_at       TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at       TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """)

                # ── Migrate existing databases — add columns added in later versions ──
        migrations = [
            # ── Type migration: change user_id / referrer_id / referred_id /
            #    subscriber_id columns from INTEGER (32-bit, max 2.1B) to BIGINT
            #    (64-bit) to accommodate Telegram user IDs that exceed 2,147,483,647.
            #    Each statement is wrapped in try/except by the migration loop below,
            #    so failures (e.g. table doesn't exist yet) are safely ignored. ──
            "ALTER TABLE users ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE crypto_payments ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE subscriptions ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE trades ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE support_messages ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE support_messages ADD COLUMN username TEXT DEFAULT ''",
            "ALTER TABLE support_messages ADD COLUMN status TEXT DEFAULT 'open'",
            "ALTER TABLE support_messages ADD COLUMN replied_by BIGINT",
            "ALTER TABLE support_messages ADD COLUMN replied_at TEXT",
            "ALTER TABLE support_messages ADD COLUMN closed_at TEXT",
            "ALTER TABLE support_messages ADD COLUMN updated_at TEXT DEFAULT CURRENT_TIMESTAMP",
            "ALTER TABLE trade_confirmations ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE referrals ALTER COLUMN referrer_id TYPE BIGINT",
            "ALTER TABLE referrals ALTER COLUMN referred_id TYPE BIGINT",
            "ALTER TABLE user_settings ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE exchange_creds ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE paper_trades ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE webhook_logs ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE dca_plans ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE grid_plans ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE smart_orders ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE strategies ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE strategy_subscriptions ALTER COLUMN subscriber_id TYPE BIGINT",
            "ALTER TABLE audit_log ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE webdash_tokens ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE price_alerts ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE signal_history ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE onboarding_state ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE referral_codes ALTER COLUMN user_id TYPE BIGINT",
            "ALTER TABLE users ADD COLUMN trial_used INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN trial_started_at TEXT DEFAULT NULL",
            "ALTER TABLE users ADD COLUMN mexc_key_saved_at TEXT DEFAULT NULL",
            "ALTER TABLE user_settings ADD COLUMN tp_mode TEXT DEFAULT 'pct'",
            "ALTER TABLE user_settings ADD COLUMN sl_mode TEXT DEFAULT 'pct'",
            "ALTER TABLE user_settings ADD COLUMN live_trading_confirmed INTEGER DEFAULT 0",
            "ALTER TABLE user_settings ADD COLUMN confirm_trades INTEGER DEFAULT 1",
            "ALTER TABLE user_settings ADD COLUMN trailing_stop INTEGER DEFAULT 0",
            "ALTER TABLE user_settings ADD COLUMN trailing_stop_pct REAL DEFAULT 0.5",
            "ALTER TABLE user_settings ADD COLUMN signal_suggestions INTEGER DEFAULT 1",
            "ALTER TABLE user_settings ADD COLUMN multi_symbols TEXT DEFAULT NULL",
            "ALTER TABLE user_settings ADD COLUMN report_hour INTEGER DEFAULT 8",
            "ALTER TABLE user_settings ADD COLUMN last_report_date TEXT DEFAULT NULL",
            "ALTER TABLE user_settings ADD COLUMN trade_mode TEXT DEFAULT 'manual'",
            "ALTER TABLE user_settings ADD COLUMN trading_kill_switch INTEGER DEFAULT 0",
            "ALTER TABLE user_settings ADD COLUMN max_total_exposure_usdt REAL DEFAULT 0",
            "ALTER TABLE user_settings ADD COLUMN max_symbol_exposure_usdt REAL DEFAULT 0",
            "ALTER TABLE user_settings ADD COLUMN risk_pct_per_trade REAL DEFAULT 1.0",
            "ALTER TABLE user_settings ADD COLUMN max_daily_drawdown_pct REAL DEFAULT 0",
            "ALTER TABLE user_settings ADD COLUMN max_peak_drawdown_pct REAL DEFAULT 0",
            "ALTER TABLE strategies ADD COLUMN version INTEGER DEFAULT 1",
            "ALTER TABLE users ADD COLUMN tz_offset INTEGER DEFAULT 0",
            # Reset exchange to '' ONLY for users who have no API key stored
            # and whose exchange is still the old 'binance' default
            # This preserves real exchange selections
            "UPDATE users SET exchange='' WHERE (api_key='' OR api_key IS NULL) AND exchange='binance'",
            "ALTER TABLE user_settings ADD COLUMN arb_alerts INTEGER DEFAULT 1",
            "ALTER TABLE user_settings ADD COLUMN arb_enabled INTEGER DEFAULT 1",
            "ALTER TABLE user_settings ADD COLUMN arb_symbols TEXT DEFAULT NULL",
            "ALTER TABLE user_settings ADD COLUMN arb_paper_mode INTEGER DEFAULT 1",
            "ALTER TABLE user_settings ADD COLUMN arb_trade_amount_usdt REAL DEFAULT 1000",
            "ALTER TABLE user_settings ADD COLUMN arb_min_profit_pct REAL DEFAULT 0.3",
            "ALTER TABLE user_settings ADD COLUMN arb_max_slippage_pct REAL DEFAULT 0.25",
            "ALTER TABLE user_settings ADD COLUMN arb_max_notional_usdt REAL DEFAULT 1000",
            "ALTER TABLE user_settings ADD COLUMN arb_daily_loss_limit_usdt REAL DEFAULT 0",
            "ALTER TABLE user_settings ADD COLUMN arb_kill_switch INTEGER DEFAULT 0",
            "ALTER TABLE user_settings ADD COLUMN arb_max_concurrent INTEGER DEFAULT 1",
            "ALTER TABLE user_settings ADD COLUMN arb_live_confirmed INTEGER DEFAULT 0",
            "ALTER TABLE user_settings ADD COLUMN paper_mode INTEGER DEFAULT 1",
            "ALTER TABLE user_settings ADD COLUMN paper_balance REAL DEFAULT 1000.0",
            "ALTER TABLE user_settings ADD COLUMN paper_start_balance REAL DEFAULT 1000.0",
            "ALTER TABLE users ADD COLUMN webhook_token TEXT",
            "ALTER TABLE trades ADD COLUMN close_reason TEXT",
            """CREATE TABLE IF NOT EXISTS signal_history (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id           BIGINT NOT NULL,
                symbol            TEXT,
                action            TEXT,
                confidence        INTEGER,
                reason            TEXT,
                resulted_in_trade INTEGER DEFAULT 0,
                outcome_pnl       REAL    DEFAULT NULL,
                created_at        TEXT    DEFAULT CURRENT_TIMESTAMP
            )""",
            """CREATE TABLE IF NOT EXISTS onboarding_state (
                user_id   BIGINT PRIMARY KEY,
                step      TEXT DEFAULT 'exchange',
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )""",
            """CREATE TABLE IF NOT EXISTS crypto_payments (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id       BIGINT NOT NULL,
                tx_hash       TEXT UNIQUE,
                amount_usdt   REAL,
                months        INTEGER DEFAULT 1,
                wallet_from   TEXT,
                status        TEXT DEFAULT 'pending',
                confirmed_at  TEXT,
                expiry        TEXT,
                created_at    TEXT DEFAULT CURRENT_TIMESTAMP
            )""",
        ]
        for sql in migrations:
            try:
                conn.execute(sql)
                conn.commit()  # isolate each migration so a failure can't abort the rest
            except Exception as exc:
                try:
                    conn.rollback()
                except Exception:
                    pass
                text = str(exc).lower()
                if any(marker in text for marker in (
                    "already exists",
                    "duplicate column",
                )):
                    continue
                raise RuntimeError(f"Schema migration failed: {sql}") from exc

    from migration_runner import run_migrations
    run_migrations()

    # Verify the schema actually bootstrapped (fail fast with a clear
    # error instead of silently running against an empty database).
    with get_conn() as conn:
        row = conn.execute(
            "SELECT to_regclass('public.users') AS t FROM (SELECT 1) x"
        ).fetchone()
    if not row or not row["t"]:
        raise RuntimeError(
            "PostgreSQL schema bootstrap FAILED - 'users' table is missing. "
            "Check the Runtime logs for 'pg executescript statement skipped' "
            "warnings, and confirm DATABASE_URL points at the intended database."
        )


# ── User helpers ──────────────────────────────────────────────────────────────

def get_user(user_id: int):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        return None
    # Decrypt API keys transparently
    row = dict(row)
    row["api_key"]    = _dec(row.get("api_key", ""))
    row["api_secret"] = _dec(row.get("api_secret", ""))
    row["api_pass"]   = _dec(row.get("api_pass", ""))
    return row


def upsert_user(user_id: int, username: str = "", granted: int = 0, is_admin: int = 0):
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO users (user_id, username, granted, is_admin)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT(user_id) DO UPDATE SET username=excluded.username
        """, (int(user_id), str(username), int(granted), int(is_admin)))


def grant_user(user_id: int):
    """Backward-compat alias for lifetime grant."""
    grant_user_lifetime(user_id)


def save_exchange_creds(user_id: int, exchange: str, api_key: str, api_secret: str, api_pass: str = ""):
    """Save credentials (encrypted) to the active user record and the exchange_creds vault."""
    e_key  = _enc(api_key)
    e_sec  = _enc(api_secret)
    e_pass = _enc(api_pass)
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO users (user_id) VALUES (?)",
            (int(user_id),),
        )
        conn.execute("""
            UPDATE users SET exchange=?, api_key=?, api_secret=?, api_pass=?
            WHERE user_id=?
        """, (exchange, e_key, e_sec, e_pass, user_id))
        conn.execute("""
            INSERT INTO exchange_creds (user_id, exchange, api_key, api_secret, api_pass)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id, exchange) DO UPDATE SET
                api_key=excluded.api_key,
                api_secret=excluded.api_secret,
                api_pass=excluded.api_pass,
                saved_at=CURRENT_TIMESTAMP
        """, (user_id, exchange, e_key, e_sec, e_pass))


def get_stored_exchanges(user_id: int) -> list:
    """Return list of exchanges for which this user has stored credentials."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT exchange FROM exchange_creds WHERE user_id=? ORDER BY saved_at DESC",
            (user_id,)
        ).fetchall()
        return [r["exchange"] for r in rows]


def get_exchange_creds(user_id: int, exchange: str) -> dict | None:
    """Retrieve and decrypt stored credentials for a specific exchange."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT api_key, api_secret, api_pass FROM exchange_creds WHERE user_id=? AND exchange=?",
            (user_id, exchange)
        ).fetchone()
        if row:
            return {
                "api_key":    _dec(row["api_key"]),
                "api_secret": _dec(row["api_secret"]),
                "api_pass":   _dec(row["api_pass"]),
            }
        return None


def switch_exchange(user_id: int, exchange: str) -> bool:
    """Switch active exchange using already-stored credentials. Returns True if successful."""
    creds = get_exchange_creds(user_id, exchange)
    if not creds:
        return False
    # NOTE: creds are already decrypted here. The users table stores ENCRYPTED
    # credentials (see get_user/_dec), so re-encrypt before writing — writing
    # plaintext here previously made get_user() return an empty key and broke
    # the "Use saved keys" flow with a bogus "No Exchange Connected" error.
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO users (user_id) VALUES (?)",
            (int(user_id),),
        )
        conn.execute("""
            UPDATE users SET exchange=?, api_key=?, api_secret=?, api_pass=?
            WHERE user_id=?
        """, (exchange,
              _enc(creds["api_key"]), _enc(creds["api_secret"]), _enc(creds["api_pass"]),
              user_id))
    return True


# ── Settings helpers ──────────────────────────────────────────────────────────

# Default values for every settings column — ensures .get() always works
_SETTINGS_DEFAULTS = {
    "take_profit":       2.0,
    "stop_loss":         1.0,
    "tp_mode":           "pct",
    "sl_mode":           "pct",
    "trade_amount":      10.0,
    "symbol":            "BTC/USDT",
    "trading_on":        0,
    "live_trading_confirmed": 0,
    "confirm_trades":    1,
    "trailing_stop":     0,
    "trailing_stop_pct": 0.5,
    "report_hour":       8,
    "last_report_date":  None,
    "signal_suggestions":1,
    "multi_symbols":     None,
    "trade_mode":        "manual",
    "trading_kill_switch": 0,
    "max_total_exposure_usdt": 0.0,
    "max_symbol_exposure_usdt": 0.0,
    "risk_pct_per_trade": 1.0,
    "max_daily_drawdown_pct": 0.0,
    "max_peak_drawdown_pct": 0.0,
    "arb_alerts":        1,    # 1 = background arb scan + auto-alerts ON
    "arb_enabled":       1,    # 1 = arbitrage feature enabled for this user
    "arb_symbols":       None, # JSON list of symbols user wants scanned, None = defaults,
    "arb_paper_mode":    1,
    "arb_trade_amount_usdt": 1000.0,
    "arb_min_profit_pct": 0.3,
    "arb_max_slippage_pct": 0.25,
    "arb_max_notional_usdt": 1000.0,
    "arb_daily_loss_limit_usdt": 0.0,
    "arb_kill_switch":   0,
    "arb_max_concurrent": 1,
    "arb_live_confirmed": 0,
    "paper_mode":        1,     # 1 = paper trading ON
    "paper_balance":     1000.0,# current paper USDT balance
    "paper_start_balance":1000.0,# starting paper balance
}


def get_settings(user_id: int) -> dict:
    """Return user settings as a plain dict with safe defaults for all columns."""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM user_settings WHERE user_id=?", (user_id,)).fetchone()
        if not row:
            # Insert with all defaults — never overwrites existing rows
            conn.execute(
                "INSERT OR IGNORE INTO user_settings "
                "(user_id, live_trading_confirmed, confirm_trades, trade_mode, paper_mode) "
                "VALUES (?, 0, 1, 'manual', 1)",
                (user_id,),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM user_settings WHERE user_id=?", (user_id,)).fetchone()
    # Return a full dict — existing values take priority, defaults fill in missing columns
    # Merge row into defaults so missing columns always have a safe value
    result = dict(_SETTINGS_DEFAULTS)
    if row:
        for key in row.keys():
            val = row[key]
            if val is not None:
                result[key] = val
    result["user_id"] = user_id
    return result


def update_setting(user_id: int, key: str, value):
    allowed = {
        "take_profit", "stop_loss", "tp_mode", "sl_mode",
        "trade_amount", "symbol", "trading_on",
        "live_trading_confirmed",
        "confirm_trades", "trailing_stop", "trailing_stop_pct",
        "report_hour", "last_report_date",
        "signal_suggestions", "multi_symbols", "trade_mode",
        "arb_alerts", "arb_enabled", "arb_symbols",
        "arb_paper_mode", "arb_trade_amount_usdt", "arb_min_profit_pct",
        "arb_max_slippage_pct", "arb_max_notional_usdt",
        "arb_daily_loss_limit_usdt", "arb_kill_switch",
        "arb_max_concurrent", "arb_live_confirmed",
        "paper_mode", "paper_balance", "paper_start_balance",
        "trading_kill_switch", "max_total_exposure_usdt",
        "max_symbol_exposure_usdt",
        "risk_pct_per_trade", "max_daily_drawdown_pct",
        "max_peak_drawdown_pct",
    }
    # Keys where auditing every write would be noisy (balances, timestamps)
    _no_audit = {"paper_balance", "last_report_date", "paper_start_balance"}
    if key not in allowed:
        raise ValueError(f"Unknown setting: {key}")

    # ── Financial value guards ─────────────────────────────────────────────────
    if key == "take_profit":
        v = float(value)
        if not (0.01 <= v <= 1000):
            raise ValueError(f"take_profit must be between 0.01 and 1000, got {v}")
        value = v
    elif key == "stop_loss":
        v = float(value)
        if not (0.01 <= v <= 100):
            raise ValueError(f"stop_loss must be between 0.01 and 100, got {v}")
        value = v
    elif key == "trade_amount":
        v = float(value)
        if not (1.0 <= v <= 1_000_000):
            raise ValueError(f"trade_amount must be between 1 and 1,000,000, got {v}")
        value = v
    elif key in {"max_total_exposure_usdt", "max_symbol_exposure_usdt"}:
        v = float(value)
        if not (0.0 <= v <= 100_000_000):
            raise ValueError(f"{key} must be between 0 and 100000000, got {v}")
        value = v
    elif key in {"risk_pct_per_trade", "max_daily_drawdown_pct", "max_peak_drawdown_pct"}:
        v = float(value)
        if not (0.0 <= v <= 100.0):
            raise ValueError(f"{key} must be between 0 and 100, got {v}")
        value = v
    elif key in {
        "arb_trade_amount_usdt", "arb_max_notional_usdt",
        "arb_daily_loss_limit_usdt",
    }:
        v = float(value)
        if not (1.0 <= v <= 100_000_000.0) and v != 0.0:
            raise ValueError(f"{key} must be between 0 and 100000000")
        value = v
    elif key in {"arb_min_profit_pct", "arb_max_slippage_pct"}:
        v = float(value)
        if not (0.0 <= v <= 100.0):
            raise ValueError(f"{key} must be between 0 and 100")
        value = v
    elif key == "arb_max_concurrent":
        v = int(value)
        if not (1 <= v <= 50):
            raise ValueError("arb_max_concurrent must be between 1 and 50")
        value = v
    elif key == "trailing_stop_pct":
        v = float(value)
        if not (0.01 <= v <= 50):
            raise ValueError(f"trailing_stop_pct must be between 0.01 and 50, got {v}")
        value = v
    with get_conn() as conn:
        conn.execute("INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)", (user_id,))
        # Capture old value before updating
        old_row = conn.execute(
            f"SELECT {key} FROM user_settings WHERE user_id=?", (user_id,)
        ).fetchone()
        old_val = old_row[0] if old_row else None
        conn.execute(f"UPDATE user_settings SET {key}=? WHERE user_id=?", (value, user_id))
    if key not in _no_audit:
        write_audit(user_id, "setting_change", {"key": key, "old": old_val, "new": value})


# ── Trade helpers ─────────────────────────────────────────────────────────────

def create_order_intent(intent_key: str, user_id: int, symbol: str, side: str,
                        amount: float, exchange: str,
                        client_order_id: str = "") -> dict | None:
    """Create a durable order intent, blocking symbols with unresolved submissions."""
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, status, exchange_order_id
            FROM order_intents
            WHERE intent_key=?
               OR (
                   user_id=? AND exchange=? AND symbol=?
                   AND status IN ('ambiguous','pending','placed')
               )
            """,
            (intent_key, user_id, exchange, symbol),
        ).fetchone()
        if row:
            return None
        conn.execute(
            """
            INSERT INTO order_intents
                (intent_key, user_id, symbol, side, amount, exchange, status, exchange_order_id)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (intent_key, user_id, symbol, side, amount, exchange, client_order_id or None),
        )
        row = conn.execute(
            "SELECT id, status, exchange_order_id FROM order_intents WHERE intent_key=?",
            (intent_key,),
        ).fetchone()
    return dict(row) if row else None


def update_order_intent(intent_key: str, status: str,
                        exchange_order_id: str = "", error_text: str = "") -> None:
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE order_intents
            SET status=?, exchange_order_id=?, error_text=?,
                updated_at=CURRENT_TIMESTAMP
            WHERE intent_key=?
            """,
            (status, exchange_order_id or None, error_text or None, intent_key),
        )


def get_pending_order_intents() -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM order_intents WHERE status IN ('pending','placed','ambiguous') "
            "ORDER BY created_at ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def open_trade(user_id, symbol, side, entry_price, amount, exchange, order_id, signal):
    with get_conn() as conn:
        trade_id = conn.execute("""
            INSERT INTO trades (user_id, symbol, side, entry_price, amount, exchange, order_id, signal)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
        """, (user_id, symbol, side, entry_price, amount, exchange, order_id, signal)).fetchone()["id"]
    write_audit(user_id, "trade_open", {
        "trade_id": trade_id, "symbol": symbol, "side": side,
        "entry_price": entry_price, "amount": amount, "signal": signal
    })
    return trade_id


def close_trade(trade_id, exit_price, pnl, pnl_pct, close_reason="tp"):
    with get_conn() as conn:
        row = conn.execute("SELECT user_id, symbol, entry_price, amount FROM trades WHERE id=?",
                           (trade_id,)).fetchone()
        conn.execute("""
            UPDATE trades
            SET exit_price=?, pnl=?, pnl_pct=?, status='closed',
                closed_at=CURRENT_TIMESTAMP, close_reason=?
            WHERE id=?
        """, (exit_price, pnl, pnl_pct, close_reason, trade_id))
    if row:
        write_audit(row["user_id"], "trade_close", {
            "trade_id": trade_id, "symbol": row["symbol"],
            "entry_price": row["entry_price"], "exit_price": exit_price,
            "pnl": pnl, "pnl_pct": pnl_pct, "reason": close_reason
        })


def get_open_trades(user_id=None):
    with get_conn() as conn:
        if user_id:
            return conn.execute(
                "SELECT * FROM trades WHERE status='open' AND user_id=?", (user_id,)
            ).fetchall()
        return conn.execute("SELECT * FROM trades WHERE status='open'").fetchall()


def get_trade_history(user_id: int, limit: int = 20):
    with get_conn() as conn:
        return conn.execute("""
            SELECT * FROM trades WHERE user_id=? ORDER BY opened_at DESC LIMIT ?
        """, (user_id, limit)).fetchall()


def get_all_trading_users():
    """Return users who have trading enabled, valid credentials, and active access."""
    now = datetime.utcnow().isoformat()
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT u.*, s.take_profit, s.stop_loss, s.trade_amount, s.symbol,
                   s.tp_mode, s.sl_mode, s.trade_mode, s.confirm_trades,
                   s.trailing_stop, s.trailing_stop_pct, s.signal_suggestions,
                   s.multi_symbols
            FROM users u
            JOIN user_settings s ON u.user_id = s.user_id
            WHERE s.trading_on=1
              AND u.api_key != ''
              AND NOT EXISTS (
                  SELECT 1 FROM admin_user_controls c
                  WHERE c.user_id=u.user_id AND c.trading_paused=1
              )
              AND (u.granted=1 OR (u.sub_expiry IS NOT NULL AND u.sub_expiry > ?))
        """, (now,)).fetchall()
    result = []
    for row in rows:
        d = dict(row)
        d["api_key"]    = _dec(d.get("api_key", ""))
        d["api_secret"] = _dec(d.get("api_secret", ""))
        d["api_pass"]   = _dec(d.get("api_pass", ""))
        result.append(d)
    return result


def save_support_message(user_id: int, message: str, username: str = "") -> int:
    with get_conn() as conn:
        row = conn.execute(
            "INSERT INTO support_messages (user_id, username, message) "
            "VALUES (?, ?, ?) RETURNING id",
            (user_id, str(username)[:128], str(message)[:4000]),
        ).fetchone()
    return int(row["id"])


def create_support_deliveries(support_message_id: int, admin_ids: list[int]) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    with get_conn() as conn:
        for admin_id in sorted(set(int(value) for value in admin_ids)):
            conn.execute("""
                INSERT OR IGNORE INTO support_message_deliveries
                    (support_message_id, admin_id, status, next_attempt_at)
                VALUES (?, ?, 'pending', ?)
            """, (support_message_id, admin_id, now))


def get_pending_support_notifications(limit: int = 50) -> list:
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    limit = max(1, min(int(limit), 200))
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT d.support_message_id, d.admin_id, d.attempts,
                   m.user_id, m.username, m.message
            FROM support_message_deliveries d
            JOIN support_messages m ON m.id=d.support_message_id
            WHERE d.status='pending' AND d.next_attempt_at <= ?
            ORDER BY d.next_attempt_at, d.id
            LIMIT ?
        """, (now, limit)).fetchall()
    return [dict(row) for row in rows]


def mark_support_delivery(
    support_message_id: int, admin_id: int, error: str | None = None
) -> bool:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with get_conn() as conn:
        row = conn.execute("""
            SELECT attempts FROM support_message_deliveries
            WHERE support_message_id=? AND admin_id=?
        """, (support_message_id, admin_id)).fetchone()
        if not row:
            return False
        if error is None:
            conn.execute("""
                UPDATE support_message_deliveries
                SET status='delivered', attempts=attempts+1, last_error=NULL,
                    notified_at=?, next_attempt_at=?
                WHERE support_message_id=? AND admin_id=?
            """, (
                now.isoformat(), now.isoformat(), support_message_id, admin_id,
            ))
        else:
            attempts = int(row["attempts"] or 0) + 1
            delay_seconds = min(60 * (2 ** min(attempts, 8)), 21600)
            retry_at = (now + timedelta(seconds=delay_seconds)).isoformat()
            conn.execute("""
                UPDATE support_message_deliveries
                SET status='pending', attempts=?, last_error=?, next_attempt_at=?
                WHERE support_message_id=? AND admin_id=?
            """, (
                attempts, str(error)[:500], retry_at, support_message_id, admin_id,
            ))
    return True


def list_admin_support_messages(
    status: str = "open", search: str = "", limit: int = 25, offset: int = 0
) -> dict:
    if status not in {"open", "replied", "closed", "all"}:
        raise ValueError("Unsupported support ticket status")
    limit = max(1, min(int(limit), 50))
    offset = max(0, int(offset))
    search = str(search or "").strip()[:100]
    pattern = f"%{search}%"
    with get_conn() as conn:
        total = conn.execute("""
            SELECT COUNT(*) AS total
            FROM support_messages m
            WHERE (?='all' OR m.status=?)
              AND (?='' OR CAST(m.user_id AS TEXT) LIKE ?
                   OR COALESCE(m.username, '') LIKE ? OR m.message LIKE ?)
        """, (status, status, search, pattern, pattern, pattern)).fetchone()["total"]
        rows = conn.execute("""
            SELECT m.id, m.user_id, COALESCE(m.username, '') AS username,
                   m.message, m.status, m.sent_at, m.updated_at,
                   (SELECT COUNT(*) FROM support_replies r
                    WHERE r.support_message_id=m.id) AS reply_count,
                   (SELECT COUNT(*) FROM support_message_deliveries d
                    WHERE d.support_message_id=m.id AND d.status='delivered')
                       AS notified_admins,
                   (SELECT COUNT(*) FROM support_message_deliveries d
                    WHERE d.support_message_id=m.id AND d.status='pending')
                       AS pending_admin_notifications
            FROM support_messages m
            WHERE (?='all' OR m.status=?)
              AND (?='' OR CAST(m.user_id AS TEXT) LIKE ?
                   OR COALESCE(m.username, '') LIKE ? OR m.message LIKE ?)
            ORDER BY m.sent_at DESC LIMIT ? OFFSET ?
        """, (
            status, status, search, pattern, pattern, pattern, limit, offset,
        )).fetchall()
    return {"total": int(total or 0), "tickets": [dict(row) for row in rows]}


def get_admin_support_message(support_message_id: int) -> dict | None:
    with get_conn() as conn:
        ticket = conn.execute("""
            SELECT m.id, m.user_id, COALESCE(m.username, '') AS username,
                   m.message, m.status, m.sent_at, m.updated_at, m.replied_by,
                   m.replied_at, m.closed_at, u.created_at AS user_created_at,
                   u.granted, u.sub_expiry, u.exchange,
                   CASE WHEN u.api_key IS NOT NULL AND u.api_key != ''
                       THEN 1 ELSE 0 END AS has_exchange
            FROM support_messages m
            LEFT JOIN users u ON u.user_id=m.user_id
            WHERE m.id=?
        """, (support_message_id,)).fetchone()
        if not ticket:
            return None
        replies = conn.execute("""
            SELECT id, admin_id, message, sent_at
            FROM support_replies
            WHERE support_message_id=? ORDER BY sent_at, id
        """, (support_message_id,)).fetchall()
        deliveries = conn.execute("""
            SELECT admin_id, status, attempts, last_error, notified_at
            FROM support_message_deliveries
            WHERE support_message_id=? ORDER BY admin_id
        """, (support_message_id,)).fetchall()
    return {
        "ticket": dict(ticket),
        "replies": [dict(row) for row in replies],
        "deliveries": [dict(row) for row in deliveries],
    }


def record_support_reply(
    support_message_id: int, admin_id: int, message: str
) -> bool:
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    with get_conn() as conn:
        exists = conn.execute(
            "SELECT id FROM support_messages WHERE id=?",
            (support_message_id,),
        ).fetchone()
        if not exists:
            return False
        conn.execute("""
            INSERT INTO support_replies (support_message_id, admin_id, message)
            VALUES (?, ?, ?)
        """, (support_message_id, admin_id, str(message)[:4000]))
        conn.execute("""
            UPDATE support_messages
            SET status='replied', replied_by=?, replied_at=?, updated_at=?
            WHERE id=?
        """, (admin_id, now, now, support_message_id))
    return True


def record_latest_support_reply(user_id: int, admin_id: int, message: str) -> bool:
    with get_conn() as conn:
        row = conn.execute("""
            SELECT id FROM support_messages
            WHERE user_id=? AND status IN ('open', 'replied')
            ORDER BY sent_at DESC, id DESC LIMIT 1
        """, (user_id,)).fetchone()
    return bool(row and record_support_reply(int(row["id"]), admin_id, message))


def set_admin_support_status(support_message_id: int, status: str) -> bool:
    if status not in {"open", "closed"}:
        raise ValueError("Unsupported support ticket status")
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    closed_at = now if status == "closed" else None
    with get_conn() as conn:
        cur = conn.execute("""
            UPDATE support_messages
            SET status=?, closed_at=?, updated_at=?
            WHERE id=?
        """, (status, closed_at, now, support_message_id))
        updated = cur.rowcount > 0
    return updated


def create_admin_alert(
    dedup_key: str, severity: str, title: str, description: str, source: str
) -> int:
    if severity not in {"low", "medium", "high", "critical"}:
        raise ValueError("Unsupported alert severity")
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    with get_conn() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO admin_alerts
                (dedup_key, severity, title, description, source, status,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'open', ?, ?)
        """, (dedup_key, severity, title, description[:2000], source, now, now))
        conn.execute("""
            UPDATE admin_alerts
            SET severity=?, title=?, description=?, source=?, status='open',
                updated_at=?, resolved_at=NULL, resolved_by=NULL
            WHERE dedup_key=?
        """, (severity, title, description[:2000], source, now, dedup_key))
        row = conn.execute(
            "SELECT id FROM admin_alerts WHERE dedup_key=?", (dedup_key,)
        ).fetchone()
    return int(row["id"])


def list_admin_alerts(status: str = "open", limit: int = 100) -> list:
    if status not in {"open", "resolved", "all"}:
        raise ValueError("Unsupported alert status")
    limit = max(1, min(int(limit), 200))
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT id, severity, title, description, source, status,
                   created_at, updated_at, resolved_at, resolved_by
            FROM admin_alerts
            WHERE (?='all' OR status=?)
            ORDER BY CASE severity
                WHEN 'critical' THEN 0 WHEN 'high' THEN 1
                WHEN 'medium' THEN 2 ELSE 3 END,
                created_at DESC
            LIMIT ?
        """, (status, status, limit)).fetchall()
    return [dict(row) for row in rows]


def resolve_admin_alert(alert_id: int, admin_id: int) -> bool:
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    with get_conn() as conn:
        cur = conn.execute("""
            UPDATE admin_alerts
            SET status='resolved', resolved_at=?, resolved_by=?, updated_at=?
            WHERE id=? AND status='open'
        """, (now, admin_id, now, alert_id))
        updated = cur.rowcount > 0
    return updated


def resolve_admin_alert_by_key(dedup_key: str) -> bool:
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    with get_conn() as conn:
        cur = conn.execute("""
            UPDATE admin_alerts SET status='resolved', resolved_at=?, updated_at=?
            WHERE dedup_key=? AND status='open'
        """, (now, now, dedup_key))
        updated = cur.rowcount > 0
    return updated


def record_admin_exchange_health(
    user_id: int, exchange: str, is_healthy: bool, detail: str, tested_by: int
) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO admin_exchange_health
                (user_id, exchange, is_healthy, detail, tested_by, tested_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                exchange=excluded.exchange, is_healthy=excluded.is_healthy,
                detail=excluded.detail, tested_by=excluded.tested_by,
                tested_at=excluded.tested_at
        """, (
            user_id, exchange, int(is_healthy), str(detail)[:500], tested_by, now,
        ))


def list_admin_exchange_health(limit: int = 100) -> list:
    limit = max(1, min(int(limit), 200))
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT u.user_id, u.username, u.exchange,
                   CASE WHEN u.api_key IS NOT NULL AND u.api_key != ''
                       THEN 1 ELSE 0 END AS has_exchange,
                   h.is_healthy, h.detail, h.tested_by, h.tested_at
            FROM users u
            LEFT JOIN admin_exchange_health h ON h.user_id=u.user_id
            WHERE u.api_key IS NOT NULL AND u.api_key != ''
            ORDER BY h.tested_at DESC, u.user_id
            LIMIT ?
        """, (limit,)).fetchall()
    return [dict(row) for row in rows]


def get_admin_revenue(days: int = 30) -> dict:
    days = max(7, min(int(days), 365))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    since = (now - timedelta(days=days - 1)).date().isoformat()
    with get_conn() as conn:
        totals = conn.execute("""
            SELECT COUNT(*) AS confirmed_count,
                   COUNT(DISTINCT user_id) AS paying_users,
                   COALESCE(SUM(amount_usdt), 0) AS revenue
            FROM crypto_payments
            WHERE status='confirmed' AND substr(created_at, 1, 10) >= ?
        """, (since,)).fetchone()
        user_total = conn.execute("SELECT COUNT(*) AS total FROM users").fetchone()["total"]
        pending = conn.execute("""
            SELECT COUNT(*) AS total FROM crypto_payments WHERE status='pending'
        """).fetchone()["total"]
        series = conn.execute("""
            SELECT substr(created_at, 1, 10) AS day, COUNT(*) AS payments,
                   COALESCE(SUM(amount_usdt), 0) AS revenue
            FROM crypto_payments
            WHERE status='confirmed' AND substr(created_at, 1, 10) >= ?
            GROUP BY substr(created_at, 1, 10) ORDER BY day
        """, (since,)).fetchall()
        expiring = conn.execute("""
            SELECT COUNT(*) AS total FROM users
            WHERE granted=0 AND sub_expiry IS NOT NULL
              AND sub_expiry >= ? AND sub_expiry <= ?
        """, (
            now.isoformat(),
            (now + timedelta(days=7)).isoformat(),
        )).fetchone()["total"]
    total_users = int(user_total or 0)
    paying_users = int(totals["paying_users"] or 0)
    return {
        "days": days,
        "confirmed_count": int(totals["confirmed_count"] or 0),
        "paying_users": paying_users,
        "total_users": total_users,
        "conversion_pct": round(paying_users / total_users * 100, 2) if total_users else 0,
        "revenue": round(float(totals["revenue"] or 0), 2),
        "pending_payments": int(pending or 0),
        "expiring_subscriptions_7d": int(expiring or 0),
        "daily": [
            {
                "day": row["day"],
                "payments": int(row["payments"] or 0),
                "revenue": round(float(row["revenue"] or 0), 2),
            }
            for row in series
        ],
    }


def get_admin_risk_overview() -> dict:
    with get_conn() as conn:
        summary = conn.execute("""
            SELECT COUNT(*) AS positions,
                   COUNT(DISTINCT user_id) AS users,
                   COALESCE(SUM(amount), 0) AS exposure
            FROM trades WHERE status='open'
        """).fetchone()
        by_symbol = conn.execute("""
            SELECT symbol, COUNT(*) AS positions,
                   COUNT(DISTINCT user_id) AS users,
                   COALESCE(SUM(amount), 0) AS exposure
            FROM trades WHERE status='open'
            GROUP BY symbol ORDER BY exposure DESC LIMIT 25
        """).fetchall()
        top_users = conn.execute("""
            SELECT t.user_id, u.username, COUNT(*) AS positions,
                   COALESCE(SUM(t.amount), 0) AS exposure,
                   COALESCE(s.max_total_exposure_usdt, 0) AS max_total_exposure,
                   COALESCE(s.max_daily_drawdown_pct, 0) AS daily_drawdown_limit
            FROM trades t
            LEFT JOIN users u ON u.user_id=t.user_id
            LEFT JOIN user_settings s ON s.user_id=t.user_id
            WHERE t.status='open'
            GROUP BY t.user_id, u.username, s.max_total_exposure_usdt,
                     s.max_daily_drawdown_pct
            ORDER BY exposure DESC LIMIT 25
        """).fetchall()
    return {
        "positions": int(summary["positions"] or 0),
        "users": int(summary["users"] or 0),
        "exposure": round(float(summary["exposure"] or 0), 4),
        "by_symbol": [
            {**dict(row), "exposure": round(float(row["exposure"] or 0), 4)}
            for row in by_symbol
        ],
        "top_users": [
            {**dict(row), "exposure": round(float(row["exposure"] or 0), 4)}
            for row in top_users
        ],
    }


def set_admin_user_trading(
    user_id: int, enabled: bool, admin_id: int | None = None
) -> bool:
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    with get_conn() as conn:
        exists = conn.execute(
            "SELECT user_id FROM users WHERE user_id=?", (user_id,)
        ).fetchone()
        if not exists:
            return False
        conn.execute(
            "INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)",
            (user_id,),
        )
        conn.execute("""
            UPDATE user_settings
            SET trading_on=?
            WHERE user_id=?
        """, (int(enabled), user_id))
        conn.execute("""
            INSERT INTO admin_user_controls
                (user_id, trading_paused, updated_by, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                trading_paused=excluded.trading_paused,
                updated_by=excluded.updated_by,
                updated_at=excluded.updated_at
        """, (user_id, int(not enabled), admin_id, now))
    return True


def extend_admin_user_subscription(user_id: int, months: int) -> str | None:
    months = int(months)
    if not 1 <= months <= 12:
        raise ValueError("Subscription extension must be between 1 and 12 months")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT granted, sub_expiry FROM users WHERE user_id=?",
            (user_id,),
        ).fetchone()
        if not row:
            return None
        if int(row["granted"] or 0) == 1 or row["sub_expiry"] == "lifetime":
            raise ValueError("Lifetime access cannot be extended")
        base = now
        if row["sub_expiry"]:
            try:
                current = datetime.fromisoformat(row["sub_expiry"])
                if current > now:
                    base = current
            except ValueError:
                pass
        expiry = (base + timedelta(days=30 * months)).isoformat()
        conn.execute(
            "UPDATE users SET sub_expiry=? WHERE user_id=?",
            (expiry, user_id),
        )
        conn.execute(
            "INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)",
            (user_id,),
        )
    return expiry


def list_admin_audit_events(
    user_id: int | None = None,
    event_type: str = "",
    limit: int = 100,
) -> list:
    limit = max(1, min(int(limit), 200))
    event_type = str(event_type or "").strip()[:100]
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM audit_log
            WHERE (?=0 OR user_id=?)
              AND (?='' OR event_type=?)
            ORDER BY created_at DESC LIMIT ?
        """, (int(user_id or 0), int(user_id or 0), event_type, event_type, limit)).fetchall()
    return [dict(row) for row in rows]


def get_pnl_summary(user_id: int):
    with get_conn() as conn:
        row = conn.execute("""
            SELECT
                COUNT(*) as total_trades,
                SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
                SUM(CASE WHEN pnl < 0 THEN 1 ELSE 0 END) as losses,
                COALESCE(SUM(pnl), 0) as total_pnl,
                COALESCE(AVG(pnl_pct), 0) as avg_pnl_pct
            FROM trades WHERE user_id=? AND status='closed'
        """, (user_id,)).fetchone()
        return row

# ── Subscription helpers ───────────────────────────────────────────────────────


def has_active_access(user_id: int) -> bool:
    """True if user has lifetime grant, active paid subscription, or active trial."""
    user = get_user(user_id)
    if not user:
        return False
    if user["granted"] == 1:
        return True
    expiry = user["sub_expiry"]
    if expiry and expiry != "lifetime":
        try:
            return datetime.fromisoformat(expiry) > datetime.utcnow()
        except ValueError:
            return False
    return False


def get_subscription_status(user_id: int) -> dict:
    """Return a dict describing the user's current access status."""
    user = get_user(user_id)
    if not user:
        return {"access": False, "type": "none", "expiry": None, "trial_used": False}
    if user["granted"] == 1:
        return {"access": True, "type": "lifetime", "expiry": "Never", "trial_used": True}
    expiry    = user["sub_expiry"]
    trial_used = bool(user["trial_used"] if "trial_used" in user.keys() else 0)
    if expiry and expiry != "lifetime":
        try:
            exp_dt    = datetime.fromisoformat(expiry)
            now       = datetime.utcnow()
            if exp_dt > now:
                days_left  = (exp_dt - now).days
                hours_left = int(((exp_dt - now).seconds) / 3600)
                # Distinguish trial from paid
                sub_type = "trial" if trial_used and days_left <= 7 and user["granted"] == 0 else "subscription"
                # More precise: check trial_started_at
                if user["trial_started_at"]:
                    try:
                        trial_start = datetime.fromisoformat(user["trial_started_at"])
                        if (now - trial_start).days < 7:
                            sub_type = "trial"
                    except ValueError:
                        pass
                return {
                    "access":     True,
                    "type":       sub_type,
                    "expiry":     expiry[:10],
                    "days_left":  days_left,
                    "hours_left": hours_left,
                    "trial_used": trial_used,
                }
        except ValueError:
            pass
    return {"access": False, "type": "expired", "expiry": expiry, "trial_used": trial_used}


def activate_subscription(user_id: int, months: int) -> str:
    """
    Extend (or start) a paid subscription by N months.
    Returns the new expiry date string.
    """
    with get_conn() as conn:
        row = conn.execute("SELECT sub_expiry FROM users WHERE user_id=?", (user_id,)).fetchone()
        now = datetime.utcnow()
        if row and row["sub_expiry"] and row["sub_expiry"] != "lifetime":
            try:
                current_expiry = datetime.fromisoformat(row["sub_expiry"])
                base = max(current_expiry, now)  # extend from current expiry if still valid
            except ValueError:
                base = now
        else:
            base = now
        new_expiry = base + timedelta(days=30 * months)
        expiry_str = new_expiry.isoformat()

        conn.execute("""
            UPDATE users SET sub_expiry=? WHERE user_id=?
        """, (expiry_str, user_id))
        conn.execute("""
            INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)
        """, (user_id,))
    return expiry_str[:10]


def get_subscription_history(user_id: int):
    with get_conn() as conn:
        return conn.execute("""
            SELECT * FROM subscriptions WHERE user_id=? ORDER BY created_at DESC
        """, (user_id,)).fetchall()


def grant_user_lifetime(user_id: int):
    """Admin grant — sets lifetime access, clears any paid sub expiry."""
    with get_conn() as conn:
        conn.execute("UPDATE users SET granted=1, sub_expiry='lifetime' WHERE user_id=?", (user_id,))
        conn.execute("INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)", (user_id,))


def get_all_subscribers():
    """Admin: list all users with active access."""
    with get_conn() as conn:
        return conn.execute("""
            SELECT user_id, username, granted, sub_expiry, created_at
            FROM users
            WHERE granted=1 OR (sub_expiry IS NOT NULL AND sub_expiry != '')
            ORDER BY created_at DESC
        """).fetchall()


# ── Free Trial helpers ────────────────────────────────────────────────────────

def has_used_trial(user_id: int) -> bool:
    """Check if user has already consumed their free trial."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT trial_used FROM users WHERE user_id=?", (user_id,)
        ).fetchone()
        return bool(row and row["trial_used"])


def activate_trial(user_id: int) -> str:
    """
    Activate a 7-day free trial for the user.
    Returns the expiry date string. Raises if already used.
    """
    if has_used_trial(user_id):
        raise ValueError("Trial already used for this account.")
    now    = datetime.utcnow()
    expiry = (now + timedelta(days=7)).isoformat()
    with get_conn() as conn:
        conn.execute("""
            UPDATE users
            SET trial_used=1, trial_started_at=?, sub_expiry=?
            WHERE user_id=?
        """, (now.isoformat(), expiry, user_id))
        conn.execute("INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)", (user_id,))
    return expiry[:10]


# ── Crypto Payment helpers ────────────────────────────────────────────────────

def record_crypto_payment(user_id: int, tx_hash: str, amount_usdt: float, months: int, wallet_from: str = ""):
    """Record a pending on-chain payment."""
    with get_conn() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO crypto_payments
                (user_id, tx_hash, amount_usdt, months, wallet_from, status)
            VALUES (?, ?, ?, ?, ?, 'pending')
        """, (user_id, tx_hash, amount_usdt, months, wallet_from))


def confirm_crypto_payment(tx_hash: str) -> str | None:
    """
    Mark a crypto payment as confirmed, activate the subscription.
    Returns new expiry string or None if tx not found.
    """
    with get_conn() as conn:
        row = conn.execute(
            "SELECT user_id, months FROM crypto_payments WHERE tx_hash=? AND status='pending'",
            (tx_hash,)
        ).fetchone()
        if not row:
            return None
        user_id = row["user_id"]
        months  = row["months"]

    expiry = activate_subscription(user_id, months)
    with get_conn() as conn:
        conn.execute("""
            UPDATE crypto_payments
            SET status='confirmed', confirmed_at=CURRENT_TIMESTAMP, expiry=?
            WHERE tx_hash=?
        """, (expiry, tx_hash))
    return expiry


def get_pending_crypto_payments():
    """Return all pending crypto payments (for the verification scheduler)."""
    with get_conn() as conn:
        return conn.execute("""
            SELECT * FROM crypto_payments
            WHERE status='pending'
            ORDER BY created_at ASC
        """).fetchall()


def reject_crypto_payment(tx_hash: str, reason: str = "") -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            """
            UPDATE crypto_payments
            SET status='rejected', confirmed_at=NULL, expiry=?
            WHERE tx_hash=? AND status='pending'
            """,
            (reason or None, tx_hash),
        )
    return cur.rowcount > 0


def get_crypto_payment_history(user_id: int):
    with get_conn() as conn:
        return conn.execute("""
            SELECT * FROM crypto_payments
            WHERE user_id=? ORDER BY created_at DESC
        """, (user_id,)).fetchall()


# ── MEXC Key expiry helpers ───────────────────────────────────────────────────

def record_mexc_key_saved(user_id: int):
    """Record the timestamp when the user saved MEXC API keys."""
    with get_conn() as conn:
        conn.execute("""
            UPDATE users SET mexc_key_saved_at=CURRENT_TIMESTAMP WHERE user_id=?
        """, (user_id,))


def get_mexc_key_age_days(user_id: int) -> int | None:
    """Return how many days ago the MEXC key was saved, or None if never."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT mexc_key_saved_at FROM users WHERE user_id=?", (user_id,)
        ).fetchone()
        if not row or not row["mexc_key_saved_at"]:
            return None
        try:
            saved = datetime.fromisoformat(row["mexc_key_saved_at"])
            return (datetime.utcnow() - saved).days
        except ValueError:
            return None


# ── Price Alert helpers ────────────────────────────────────────────────────────

def add_price_alert(user_id: int, symbol: str, target_price: float, condition: str, note: str = "") -> int:
    """Add a new price alert. condition = 'above' or 'below'. Returns alert id."""
    with get_conn() as conn:
        return conn.execute("""
            INSERT INTO price_alerts (user_id, symbol, target_price, condition, note)
            VALUES (?, ?, ?, ?, ?) RETURNING id
        """, (user_id, symbol.upper(), target_price, condition, note)).fetchone()["id"]


def get_active_alerts(user_id: int = None):
    """Return all untriggered alerts, optionally filtered by user."""
    with get_conn() as conn:
        if user_id:
            return conn.execute("""
                SELECT * FROM price_alerts
                WHERE triggered=0 AND user_id=?
                ORDER BY created_at DESC
            """, (user_id,)).fetchall()
        return conn.execute("""
            SELECT * FROM price_alerts WHERE triggered=0
            ORDER BY created_at DESC
        """).fetchall()


def mark_alert_triggered(alert_id: int):
    with get_conn() as conn:
        conn.execute("""
            UPDATE price_alerts
            SET triggered=1, triggered_at=CURRENT_TIMESTAMP
            WHERE id=?
        """, (alert_id,))


def delete_alert(alert_id: int, user_id: int) -> bool:
    """Delete an alert — only if it belongs to user_id. Returns True on success."""
    with get_conn() as conn:
        cur = conn.execute("""
            DELETE FROM price_alerts WHERE id=? AND user_id=?
        """, (alert_id, user_id))
        return cur.rowcount > 0


def get_all_alert_users():
    """Return distinct user_ids that have active alerts, joined with exchange credentials."""
    with get_conn() as conn:
        return conn.execute("""
            SELECT DISTINCT u.user_id, u.exchange, u.api_key, u.api_secret, u.api_pass
            FROM price_alerts pa
            JOIN users u ON pa.user_id = u.user_id
            WHERE pa.triggered=0 AND u.api_key != ''
        """).fetchall()


def get_all_subscribed_users():
    """
    Return all users with active access and exchange credentials
    as plain dicts with decrypted keys.
    """
    now = datetime.utcnow().isoformat()
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT u.user_id, u.exchange, u.api_key, u.api_secret, u.api_pass,
                   s.symbol, s.take_profit, s.stop_loss, s.trade_amount,
                   s.signal_suggestions, s.trade_mode, s.arb_alerts
            FROM users u
            LEFT JOIN user_settings s ON u.user_id = s.user_id
            WHERE u.api_key != ''
              AND (u.granted = 1 OR (u.sub_expiry IS NOT NULL AND u.sub_expiry > ?))
        """, (now,)).fetchall()
    result = []
    for row in rows:
        d = dict(row)
        d["api_key"]    = _dec(d.get("api_key", ""))
        d["api_secret"] = _dec(d.get("api_secret", ""))
        d["api_pass"]   = _dec(d.get("api_pass", ""))
        result.append(d)
    return result



# ── Trade Confirmation helpers ────────────────────────────────────────────────

def create_trade_confirmation(user_id: int, symbol: str, side: str, price: float, amount: float, signal_data: str) -> int:
    import json as _json
    with get_conn() as conn:
        return conn.execute("""
            INSERT INTO trade_confirmations (user_id, symbol, side, price, amount, signal_data, status)
            VALUES (?, ?, ?, ?, ?, ?, 'pending') RETURNING id
        """, (user_id, symbol, side, price, amount, signal_data)).fetchone()["id"]


def resolve_trade_confirmation(confirm_id: int, status: str):
    with get_conn() as conn:
        conn.execute("UPDATE trade_confirmations SET status=? WHERE id=?", (status, confirm_id))


def get_pending_confirmation(confirm_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM trade_confirmations WHERE id=? AND status='pending'", (confirm_id,)
        ).fetchone()


# ── Daily PnL Report helpers ──────────────────────────────────────────────────

def get_users_due_for_report() -> list:
    """Return users who have not received a report today and whose report_hour has arrived."""
    now   = datetime.utcnow()
    today = now.date().isoformat()
    with get_conn() as conn:
        return conn.execute("""
            SELECT u.user_id, u.username, s.report_hour, s.last_report_date
            FROM users u
            JOIN user_settings s ON u.user_id = s.user_id
            WHERE u.api_key != ''
              AND (u.granted=1 OR (u.sub_expiry IS NOT NULL AND u.sub_expiry > ?))
              AND (s.last_report_date IS NULL OR s.last_report_date < ?)
              AND ? >= s.report_hour
        """, (now.isoformat(), today, now.hour)).fetchall()


def mark_report_sent(user_id: int):
    today = datetime.utcnow().date().isoformat()
    with get_conn() as conn:
        conn.execute("UPDATE user_settings SET last_report_date=? WHERE user_id=?", (today, user_id))


def get_daily_pnl(user_id: int) -> dict:
    """Return PnL stats for trades closed today (UTC)."""
    today = datetime.utcnow().date().isoformat()
    with get_conn() as conn:
        row = conn.execute("""
            SELECT
                COUNT(*) as total,
                SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
                SUM(CASE WHEN pnl < 0 THEN 1 ELSE 0 END) as losses,
                COALESCE(SUM(pnl), 0) as total_pnl,
                COALESCE(MAX(pnl), 0) as best_trade,
                COALESCE(MIN(pnl), 0) as worst_trade
            FROM trades
            WHERE user_id=? AND status='closed' AND closed_at LIKE ?
        """, (user_id, f"{today}%")).fetchone()
    return dict(row) if row else {}


def get_weekly_pnl(user_id: int) -> dict:
    """Return PnL stats for the last 7 days."""
    since = (datetime.utcnow().date() - timedelta(days=7)).isoformat()
    with get_conn() as conn:
        row = conn.execute("""
            SELECT
                COUNT(*) as total,
                SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
                SUM(CASE WHEN pnl < 0 THEN 1 ELSE 0 END) as losses,
                COALESCE(SUM(pnl), 0) as total_pnl
            FROM trades
            WHERE user_id=? AND status='closed' AND closed_at >= ?
        """, (user_id, since)).fetchone()
    return dict(row) if row else {}


# ── Multi-symbol helpers ──────────────────────────────────────────────────────

def get_multi_symbols(user_id: int) -> list:
    """Return list of symbols user is trading (up to 3)."""
    with get_conn() as conn:
        row = conn.execute("SELECT symbol, multi_symbols FROM user_settings WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        return []
    extras = []
    if row["multi_symbols"]:
        try:
            extras = json.loads(row["multi_symbols"])
        except Exception:
            extras = []
    primary = row["symbol"] or "BTC/USDT"
    symbols = [primary] + [s for s in extras if s != primary]
    return symbols[:3]


def set_multi_symbols(user_id: int, symbols: list):
    """Set up to 3 symbols for multi-symbol trading."""
    symbols = list(dict.fromkeys(symbols))[:3]  # deduplicate, max 3
    primary = symbols[0] if symbols else "BTC/USDT"
    extras  = json.dumps(symbols[1:]) if len(symbols) > 1 else None
    with get_conn() as conn:
        conn.execute("""
            UPDATE user_settings SET symbol=?, multi_symbols=? WHERE user_id=?
        """, (primary, extras, user_id))


# ── API Key expiry check ──────────────────────────────────────────────────────

def get_all_users_for_key_check() -> list:
    """Return users with MEXC keys for expiry checking."""
    with get_conn() as conn:
        return conn.execute("""
            SELECT user_id, exchange, mexc_key_saved_at
            FROM users
            WHERE exchange='mexc' AND api_key != '' AND mexc_key_saved_at IS NOT NULL
        """).fetchall()


# ── Subscription renewal reminder helpers ─────────────────────────────────────

def get_users_expiring_soon(days: int) -> list:
    """Return users whose subscription expires in exactly `days` days."""
    from datetime import date, timedelta
    target      = (datetime.utcnow().date() + timedelta(days=days)).isoformat()
    target_next = (datetime.utcnow().date() + timedelta(days=days + 1)).isoformat()
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT user_id, username, sub_expiry
            FROM users
            WHERE granted = 0
              AND sub_expiry IS NOT NULL
              AND sub_expiry >= ?
              AND sub_expiry < ?
        """, (target, target_next)).fetchall()
    return [dict(r) for r in rows]


# ── Trade deduplication guard ─────────────────────────────────────────────────

def has_open_trade_for_symbol(user_id: int, symbol: str) -> bool:
    """Return True if there is already an open trade for this user+symbol."""
    with get_conn() as conn:
        row = conn.execute("""
            SELECT id FROM trades
            WHERE user_id=? AND symbol=? AND status='open'
            LIMIT 1
        """, (user_id, symbol)).fetchone()
    return row is not None


# ── API key submission rate limiting ─────────────────────────────────────────
# In-memory only; resets on restart (intentional — legitimate users just retry).
import time as _time
_api_key_failures: dict = {}   # user_id → [timestamp, ...]
_MAX_KEY_FAILURES  = 5
_KEY_FAILURE_WINDOW = 300      # 5 minutes
_KEY_COOLDOWN_SECS  = 600      # 10 minute lockout after too many failures


def record_api_key_failure(user_id: int) -> None:
    """Record a failed API key validation attempt."""
    now = _time.time()
    hits = _api_key_failures.get(user_id, [])
    hits = [t for t in hits if now - t < _KEY_FAILURE_WINDOW]
    hits.append(now)
    _api_key_failures[user_id] = hits


def is_api_key_rate_limited(user_id: int) -> tuple[bool, int]:
    """
    Return (is_limited, seconds_remaining).
    Limited if the user has >= _MAX_KEY_FAILURES attempts in _KEY_FAILURE_WINDOW.
    """
    now = _time.time()
    hits = _api_key_failures.get(user_id, [])
    hits = [t for t in hits if now - t < _KEY_FAILURE_WINDOW]
    _api_key_failures[user_id] = hits
    if len(hits) >= _MAX_KEY_FAILURES:
        oldest = min(hits)
        remaining = int(_KEY_COOLDOWN_SECS - (now - oldest))
        return True, max(0, remaining)
    return False, 0


def clear_api_key_failures(user_id: int) -> None:
    """Clear failure history after a successful key submission."""
    _api_key_failures.pop(user_id, None)


# ── Rate limiting state stored in DB for cross-restart persistence ────────────

def get_user_timezone(user_id: int) -> str:
    """Return user timezone string (default UTC)."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT timezone FROM users WHERE user_id=?", (user_id,)
        ).fetchone()
    return (row["timezone"] if row and row["timezone"] else "UTC") if row else "UTC"


def set_user_timezone(user_id: int, tz: str):
    with get_conn() as conn:
        conn.execute("UPDATE users SET timezone=? WHERE user_id=?", (tz, user_id))


# ── Admin user lookup ─────────────────────────────────────────────────────────

def get_user_full_profile(user_id: int) -> dict | None:
    """Return complete user profile for admin lookup."""
    user = get_user(user_id)
    if not user:
        return None
    s       = get_settings(user_id)
    status  = get_subscription_status(user_id)
    pnl_row = get_pnl_summary(user_id)
    open_t  = get_open_trades(user_id)

    return {
        "user":        user,
        "settings":    s,
        "status":      status,
        "pnl":         dict(pnl_row) if pnl_row else {},
        "open_trades": len(open_t),
        "referral_stats": None,  # filled by referral.py if needed
    }


# ── Bot status / platform stats ───────────────────────────────────────────────

def get_platform_stats() -> dict:
    """Return platform-wide statistics for /status command."""
    now   = datetime.utcnow().isoformat()
    today = datetime.utcnow().date().isoformat()
    with get_conn() as conn:
        total_users = conn.execute("SELECT COUNT(*) as c FROM users").fetchone()["c"]
        active_subs = conn.execute("""
            SELECT COUNT(*) as c FROM users
            WHERE granted=1 OR (sub_expiry IS NOT NULL AND sub_expiry > ?)
        """, (now,)).fetchone()["c"]
        active_traders = conn.execute("""
            SELECT COUNT(*) as c FROM user_settings WHERE trading_on=1
        """).fetchone()["c"]
        open_trades = conn.execute("""
            SELECT COUNT(*) as c FROM trades WHERE status='open'
        """).fetchone()["c"]
        today_trades = conn.execute("""
            SELECT COUNT(*) as c FROM trades
            WHERE status='closed' AND closed_at LIKE ?
        """, (f"{today}%",)).fetchone()["c"]
        today_pnl = conn.execute("""
            SELECT COALESCE(SUM(pnl),0) as p FROM trades
            WHERE status='closed' AND closed_at LIKE ?
        """, (f"{today}%",)).fetchone()["p"]
        total_pnl = conn.execute("""
            SELECT COALESCE(SUM(pnl),0) as p FROM trades WHERE status='closed'
        """).fetchone()["p"]
    return {
        "total_users":    total_users,
        "active_subs":    active_subs,
        "active_traders": active_traders,
        "open_trades":    open_trades,
        "today_trades":   today_trades,
        "today_pnl":      round(today_pnl, 4),
        "total_pnl":      round(total_pnl, 4),
    }


# ── Signal history ────────────────────────────────────────────────────────────

def log_signal_history(user_id: int, symbol: str, action: str, confidence: int, resulted_in_trade: bool = False):
    with get_conn() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO signal_history
                (user_id, symbol, action, confidence, resulted_in_trade)
            VALUES (?, ?, ?, ?, ?)
        """, (user_id, symbol, action, confidence, int(resulted_in_trade)))


def get_signal_history(user_id: int, limit: int = 10) -> list:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM signal_history
            WHERE user_id=?
            ORDER BY created_at DESC LIMIT ?
        """, (user_id, limit)).fetchall()
    return [dict(r) for r in rows]


# ── SL proximity check ────────────────────────────────────────────────────────

def get_open_trades_near_sl(threshold_pct: float = 0.80) -> list:
    """
    Return open trades that are within threshold_pct of their stop loss.
    e.g. threshold=0.80 means the price has moved 80% of the way to SL.
    Returns a list of dicts with trade info + user settings.
    """
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT t.*, s.stop_loss, s.sl_mode, u.exchange, u.api_key, u.api_secret, u.api_pass
            FROM trades t
            JOIN user_settings s ON t.user_id = s.user_id
            JOIN users u ON t.user_id = u.user_id
            WHERE t.status = 'open'
              AND u.api_key != ''
        """).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["api_key"]    = _dec(d.get("api_key", ""))
        d["api_secret"] = _dec(d.get("api_secret", ""))
        d["api_pass"]   = _dec(d.get("api_pass", ""))
        result.append(d)
    return result



# ── Subscription Renewal helpers ──────────────────────────────────────────────

def get_users_expiring_soon(days: int) -> list:
    """Return users whose subscription expires in exactly N days (for renewal reminders)."""
    from_dt = (datetime.utcnow() + timedelta(days=days)).date().isoformat()
    to_dt   = (datetime.utcnow() + timedelta(days=days+1)).date().isoformat()
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT user_id, username, sub_expiry
            FROM users
            WHERE granted=0
              AND sub_expiry IS NOT NULL
              AND sub_expiry >= ?
              AND sub_expiry < ?
        """, (from_dt, to_dt)).fetchall()
    return [dict(r) for r in rows]


# ── Trade deduplication ───────────────────────────────────────────────────────

def has_open_trade_for_symbol(user_id: int, symbol: str) -> bool:
    """Return True if user already has an open trade for this symbol."""
    with get_conn() as conn:
        row = conn.execute("""
            SELECT id FROM trades
            WHERE user_id=? AND symbol=? AND status='open'
            LIMIT 1
        """, (user_id, symbol)).fetchone()
    return row is not None


# ── Signal history ────────────────────────────────────────────────────────────

def log_signal_to_db(user_id: int, symbol: str, action: str, confidence: int,
                     reason: str, resulted_in_trade: bool = False):
    """Store signal in signal_history table."""
    with get_conn() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO signal_history
                (user_id, symbol, action, confidence, reason, resulted_in_trade)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (user_id, symbol, action, confidence, reason[:300], int(resulted_in_trade)))


def get_signal_history(user_id: int, limit: int = 10) -> list:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM signal_history
            WHERE user_id=?
            ORDER BY created_at DESC LIMIT ?
        """, (user_id, limit)).fetchall()
    return [dict(r) for r in rows]


# ── Platform stats (for /status command) ─────────────────────────────────────

def get_platform_stats() -> dict:
    now   = datetime.utcnow()
    today = now.date().isoformat()
    with get_conn() as conn:
        total_users = conn.execute("SELECT COUNT(*) as c FROM users WHERE api_key != ''").fetchone()["c"]
        active_subs = conn.execute("""
            SELECT COUNT(*) as c FROM users
            WHERE granted=1 OR (sub_expiry IS NOT NULL AND sub_expiry > ?)
        """, (now.isoformat(),)).fetchone()["c"]
        active_traders = conn.execute("""
            SELECT COUNT(*) as c FROM user_settings WHERE trading_on=1
        """).fetchone()["c"]
        open_trades = conn.execute("SELECT COUNT(*) as c FROM trades WHERE status='open'").fetchone()["c"]
        today_trades = conn.execute("""
            SELECT COUNT(*) as c FROM trades
            WHERE status='closed' AND closed_at LIKE ?
        """, (f"{today}%",)).fetchone()["c"]
        today_pnl = conn.execute("""
            SELECT COALESCE(SUM(pnl), 0) as p FROM trades
            WHERE status='closed' AND closed_at LIKE ?
        """, (f"{today}%",)).fetchone()["p"]
    return {
        "total_users":    total_users,
        "active_subs":    active_subs,
        "active_traders": active_traders,
        "open_trades":    open_trades,
        "today_trades":   today_trades,
        "today_pnl":      round(today_pnl, 4),
    }


# ── User lookup (for admin /user command) ────────────────────────────────────

def get_user_full_profile(user_id: int) -> dict | None:
    user = get_user(user_id)
    if not user:
        return None
    s     = get_settings(user_id)
    stats = None
    with get_conn() as conn:
        stats = conn.execute("""
            SELECT COUNT(*) as total,
                   SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
                   COALESCE(SUM(pnl), 0) as total_pnl
            FROM trades WHERE user_id=? AND status='closed'
        """, (user_id,)).fetchone()
        ref_count = conn.execute(
            "SELECT COUNT(*) as c FROM referrals WHERE referrer_id=?", (user_id,)
        ).fetchone()["c"]
    sub = get_subscription_status(user_id)
    return {
        "user":      user,
        "settings":  s,
        "sub":       sub,
        "trades":    dict(stats) if stats else {},
        "referrals": ref_count,
    }


# ── Timezone helpers ──────────────────────────────────────────────────────────

def set_user_timezone(user_id: int, tz_offset: int):
    """Store UTC offset in hours (-12 to +14)."""
    try:
        tz_offset = int(tz_offset)
    except (TypeError, ValueError):
        raise ValueError("Timezone offset must be an integer")
    if not (-12 <= tz_offset <= 14):
        raise ValueError(f"Timezone offset must be between -12 and +14, got {tz_offset}")
    with get_conn() as conn:
        conn.execute("UPDATE users SET tz_offset=? WHERE user_id=?", (tz_offset, user_id))


def get_user_tz_offset(user_id: int) -> int:
    """Return stored UTC offset or 0."""
    with get_conn() as conn:
        row = conn.execute("SELECT tz_offset FROM users WHERE user_id=?", (user_id,)).fetchone()
    if row:
        try:
            return int(row["tz_offset"] or 0)
        except (TypeError, ValueError):
            return 0
    return 0


# ── Paper Trading helpers ─────────────────────────────────────────────────────

def get_paper_balance(user_id: int) -> float:
    s = get_settings(user_id)
    return float(s.get("paper_balance", 1000.0))

def update_paper_balance(user_id: int, new_balance: float):
    update_setting(user_id, "paper_balance", round(new_balance, 6))

def open_paper_trade(user_id: int, symbol: str, side: str, entry_price: float, amount: float) -> int:
    with get_conn() as conn:
        return conn.execute("""
            INSERT INTO paper_trades (user_id, symbol, side, entry_price, amount)
            VALUES (?, ?, ?, ?, ?) RETURNING id
        """, (user_id, symbol, side, entry_price, amount)).fetchone()["id"]


def open_paper_trade_atomic(user_id: int, symbol: str, side: str,
                             entry_price: float, amount: float) -> int:
    """
    Open a paper trade and deduct the amount from paper balance in a single
    transaction so a crash between the two operations cannot leave the
    balance inconsistent.
    Returns the new trade_id, or raises if balance is insufficient.
    """
    with get_conn() as conn:
        row = conn.execute(
            "SELECT paper_balance FROM user_settings WHERE user_id=?", (user_id,)
        ).fetchone()
        balance = float(row["paper_balance"]) if row and row["paper_balance"] is not None else 1000.0
        if balance < amount:
            raise ValueError(f"Insufficient paper balance: {balance:.2f} < {amount:.2f}")
        trade_id = conn.execute("""
            INSERT INTO paper_trades (user_id, symbol, side, entry_price, amount)
            VALUES (?, ?, ?, ?, ?) RETURNING id
        """, (user_id, symbol, side, entry_price, amount)).fetchone()["id"]
        new_balance = round(balance - amount, 6)
        conn.execute(
            "UPDATE user_settings SET paper_balance=? WHERE user_id=?",
            (new_balance, user_id)
        )
        return trade_id

def close_paper_trade(trade_id: int, exit_price: float, pnl: float, pnl_pct: float, reason: str = "tp"):
    with get_conn() as conn:
        conn.execute("""
            UPDATE paper_trades
            SET exit_price=?, pnl=?, pnl_pct=?, status='closed',
                closed_at=CURRENT_TIMESTAMP, close_reason=?
            WHERE id=?
        """, (exit_price, pnl, pnl_pct, reason, trade_id))

def get_open_paper_trades(user_id: int) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM paper_trades WHERE user_id=? AND status='open'", (user_id,)
        ).fetchall()
    return [dict(r) for r in rows]

def get_paper_trade_history(user_id: int, limit: int = 20) -> list:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM paper_trades WHERE user_id=? ORDER BY opened_at DESC LIMIT ?
        """, (user_id, limit)).fetchall()
    return [dict(r) for r in rows]

def get_paper_stats(user_id: int) -> dict:
    with get_conn() as conn:
        row = conn.execute("""
            SELECT COUNT(*) as total,
                   SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
                   SUM(CASE WHEN pnl < 0 THEN 1 ELSE 0 END) as losses,
                   COALESCE(SUM(pnl), 0) as total_pnl,
                   COALESCE(MAX(pnl_pct), 0) as best_pct,
                   COALESCE(MIN(pnl_pct), 0) as worst_pct
            FROM paper_trades WHERE user_id=? AND status='closed'
        """, (user_id,)).fetchone()
    return dict(row) if row else {}


# ── Webhook helpers ───────────────────────────────────────────────────────────

def generate_webhook_token(user_id: int) -> str:
    import secrets
    token = secrets.token_urlsafe(32)
    with get_conn() as conn:
        conn.execute("UPDATE users SET webhook_token=? WHERE user_id=?", (token, user_id))
    return token

def get_user_by_webhook_token(token: str):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE webhook_token=?", (token,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["api_key"]    = _dec(d.get("api_key", ""))
    d["api_secret"] = _dec(d.get("api_secret", ""))
    d["api_pass"]   = _dec(d.get("api_pass", ""))
    return d

def get_webhook_token(user_id: int) -> str | None:
    with get_conn() as conn:
        row = conn.execute("SELECT webhook_token FROM users WHERE user_id=?", (user_id,)).fetchone()
    return row["webhook_token"] if row else None

def log_webhook(user_id: int, token: str, payload: str, action: str,
                symbol: str, status: str, message: str = ""):
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO webhook_logs (user_id, token, payload, action, symbol, status, message)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (user_id, token, payload, action, symbol, status, message))

def get_webhook_logs(user_id: int, limit: int = 10) -> list:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM webhook_logs WHERE user_id=? ORDER BY created_at DESC LIMIT ?
        """, (user_id, limit)).fetchall()
    return [dict(r) for r in rows]


# ── DCA helpers ───────────────────────────────────────────────────────────────

def create_dca_plan(user_id: int, exchange_id: str, symbol: str,
                    amount_usdt: float, interval_sec: int,
                    price_ceiling: float = None) -> int:
    from datetime import datetime, timedelta
    next_run = (datetime.utcnow() + timedelta(seconds=interval_sec)).isoformat()
    with get_conn() as conn:
        return conn.execute("""
            INSERT INTO dca_plans
                (user_id, exchange_id, symbol, amount_usdt, interval_sec, price_ceiling, next_run_at)
            VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id
        """, (user_id, exchange_id, symbol, amount_usdt, interval_sec, price_ceiling, next_run)).fetchone()["id"]

def get_dca_plans(user_id: int) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM dca_plans WHERE user_id=? ORDER BY created_at DESC", (user_id,)
        ).fetchall()
    return [dict(r) for r in rows]

def get_due_dca_plans() -> list:
    now = datetime.utcnow().isoformat()
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT d.*, u.api_key, u.api_secret, u.api_pass
            FROM dca_plans d JOIN users u ON d.user_id = u.user_id
            WHERE d.status='active' AND d.next_run_at <= ?
        """, (now,)).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["api_key"]    = _dec(d.get("api_key", ""))
        d["api_secret"] = _dec(d.get("api_secret", ""))
        d["api_pass"]   = _dec(d.get("api_pass", ""))
        result.append(d)
    return result

def update_dca_after_run(plan_id: int, amount_usdt: float, qty_bought: float):
    from datetime import datetime
    with get_conn() as conn:
        row = conn.execute("SELECT interval_sec, runs_completed FROM dca_plans WHERE id=?", (plan_id,)).fetchone()
        if not row:
            return
        next_run = (datetime.utcnow() + timedelta(seconds=row["interval_sec"])).isoformat()
        conn.execute("""
            UPDATE dca_plans
            SET next_run_at=?, total_invested=total_invested+?,
                total_bought=total_bought+?, runs_completed=runs_completed+1
            WHERE id=?
        """, (next_run, amount_usdt, qty_bought, plan_id))

def set_dca_status(user_id: int, plan_id: int, status: str) -> bool:
    with get_conn() as conn:
        cursor = conn.execute(
            "UPDATE dca_plans SET status=? WHERE id=? AND user_id=?",
            (status, plan_id, user_id),
        )
    return cursor.rowcount > 0

def get_dca_plan(plan_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dca_plans WHERE id=?", (plan_id,)).fetchone()
    return dict(row) if row else None

def get_dca_stats(plan_id: int) -> dict:
    plan = get_dca_plan(plan_id)
    if not plan:
        return {}
    total_invested = plan["total_invested"]
    total_bought   = plan["total_bought"]
    avg_price = total_invested / total_bought if total_bought > 0 else 0.0
    return {
        "plan":          plan,
        "avg_price":     round(avg_price, 6),
        "total_invested":round(total_invested, 4),
        "total_bought":  round(total_bought, 8),
        "runs":          plan["runs_completed"],
    }


# ── Grid Trading helpers ───────────────────────────────────────────────────────

def create_grid_plan(user_id: int, exchange_id: str, symbol: str,
                     lower: float, upper: float, levels: int,
                     total_usdt: float) -> int:
    spacing = (upper - lower) / (levels - 1) if levels > 1 else 0
    with get_conn() as conn:
        return conn.execute("""
            INSERT INTO grid_plans
                (user_id, exchange_id, symbol, lower_price, upper_price,
                 grid_levels, total_usdt, grid_spacing)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
        """, (user_id, exchange_id, symbol, lower, upper, levels, total_usdt, spacing)).fetchone()["id"]

def get_active_grids(user_id: int = None) -> list:
    with get_conn() as conn:
        if user_id:
            rows = conn.execute(
                "SELECT * FROM grid_plans WHERE status='active' AND user_id=?", (user_id,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM grid_plans WHERE status='active'").fetchall()
    return [dict(r) for r in rows]

def get_grid_plan(plan_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM grid_plans WHERE id=?", (plan_id,)).fetchone()
    return dict(row) if row else None

def set_grid_status(plan_id: int, status: str):
    with get_conn() as conn:
        conn.execute("UPDATE grid_plans SET status=? WHERE id=?", (status, plan_id))

def add_grid_order(plan_id: int, order_id: str, side: str, price: float, amount: float):
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO grid_orders (plan_id, order_id, side, price, amount)
            VALUES (?, ?, ?, ?, ?)
        """, (plan_id, order_id, side, price, amount))

def get_grid_orders(plan_id: int) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM grid_orders WHERE plan_id=?", (plan_id,)
        ).fetchall()
    return [dict(r) for r in rows]

def update_grid_order_status(grid_order_id: int, status: str):
    with get_conn() as conn:
        conn.execute(
            "UPDATE grid_orders SET status=?, filled_at=CURRENT_TIMESTAMP WHERE id=?",
            (status, grid_order_id)
        )

def update_grid_profit(plan_id: int, profit_delta: float):
    with get_conn() as conn:
        conn.execute(
            "UPDATE grid_plans SET total_profit=total_profit+? WHERE id=?",
            (profit_delta, plan_id)
        )


# ── Strategy Marketplace helpers ──────────────────────────────────────────────

def publish_strategy(user_id: int, name: str, description: str, settings: dict) -> int:
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id, version FROM strategies WHERE user_id=?",
            (user_id,),
        ).fetchone()
        version = int(existing["version"] or 1) + 1 if existing else 1
        values = (
            user_id, name, description,
            settings.get("symbol", "BTC/USDT"),
            settings.get("multi_symbols"),
            settings.get("take_profit", 2.0),
            settings.get("stop_loss", 1.0),
            settings.get("tp_mode", "pct"),
            settings.get("sl_mode", "pct"),
            settings.get("trailing_stop", 0),
            settings.get("trade_mode", "auto"),
        )
        if existing:
            conn.execute("""
                UPDATE strategies
                SET name=?, description=?, symbol=?, multi_symbols=?,
                    take_profit=?, stop_loss=?, tp_mode=?, sl_mode=?,
                    trailing_stop=?, trade_mode=?, version=?
                WHERE id=?
            """, (
                values[1], values[2], values[3], values[4],
                values[5], values[6], values[7], values[8],
                values[9], values[10], version, existing["id"],
            ))
            return existing["id"]
        row = conn.execute("""
            INSERT INTO strategies
                (user_id, name, description, symbol, multi_symbols,
                 take_profit, stop_loss, tp_mode, sl_mode, trailing_stop, trade_mode, version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
        """, values + (version,))
        return row.fetchone()["id"]

def get_strategies(limit: int = 20, offset: int = 0) -> list:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT s.*, u.username FROM strategies s
            JOIN users u ON s.user_id = u.user_id
            WHERE s.is_public=1
            ORDER BY s.subscriber_count DESC, s.created_at DESC
            LIMIT ? OFFSET ?
        """, (limit, offset)).fetchall()
    return [dict(r) for r in rows]

def get_strategy(strategy_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM strategies WHERE id=?", (strategy_id,)).fetchone()
    return dict(row) if row else None

def subscribe_strategy(subscriber_id: int, strategy_id: int, prev_settings: str):
    with get_conn() as conn:
        conn.execute("""
            INSERT OR REPLACE INTO strategy_subscriptions
                (subscriber_id, strategy_id, prev_settings)
            VALUES (?, ?, ?)
        """, (subscriber_id, strategy_id, prev_settings))
        conn.execute(
            "UPDATE strategies SET subscriber_count=subscriber_count+1 WHERE id=?",
            (strategy_id,)
        )

def unsubscribe_strategy(subscriber_id: int) -> str | None:
    with get_conn() as conn:
        row = conn.execute("""
            SELECT prev_settings, strategy_id FROM strategy_subscriptions WHERE subscriber_id=?
        """, (subscriber_id,)).fetchone()
        if row:
            conn.execute(
                "UPDATE strategies SET subscriber_count=MAX(0,subscriber_count-1) WHERE id=?",
                (row["strategy_id"],)
            )
            conn.execute(
                "DELETE FROM strategy_subscriptions WHERE subscriber_id=?", (subscriber_id,)
            )
            return row["prev_settings"]
    return None

def get_user_strategy_sub(user_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("""
            SELECT ss.*, s.name FROM strategy_subscriptions ss
            JOIN strategies s ON ss.strategy_id = s.id
            WHERE ss.subscriber_id=?
        """, (user_id,)).fetchone()
    return dict(row) if row else None

def get_strategy_leaderboard(limit: int = 10) -> list:
    """Return top strategies by 30-day PnL of the strategy author."""
    since = (datetime.utcnow() - timedelta(days=30)).isoformat()
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT s.id, s.name, s.subscriber_count, s.user_id,
                   COALESCE(SUM(t.pnl), 0) as pnl_30d,
                   COUNT(t.id) as trades_30d,
                   SUM(CASE WHEN t.pnl > 0 THEN 1 ELSE 0 END) as wins_30d
            FROM strategies s
            LEFT JOIN trades t ON t.user_id = s.user_id
                AND t.status='closed' AND t.closed_at >= ?
            WHERE s.is_public=1
            GROUP BY s.id
            ORDER BY pnl_30d DESC
            LIMIT ?
        """, (since, limit)).fetchall()
    return [dict(r) for r in rows]


# ── Audit Log helpers ─────────────────────────────────────────────────────────

def write_audit(user_id: int, event_type: str, details: dict):
    """Append-only audit entry. Never raises to caller."""
    try:
        with get_conn() as conn:
            conn.execute("""
                INSERT INTO audit_log (user_id, event_type, details)
                VALUES (?, ?, ?)
            """, (user_id, event_type, json.dumps(details, default=str)))
    except Exception as e:
        import logging as _log
        _log.getLogger(__name__).warning(f"[AUDIT] write failed: {e}")

def get_audit_log(user_id: int = None, limit: int = 20) -> list:
    with get_conn() as conn:
        if user_id:
            rows = conn.execute("""
                SELECT * FROM audit_log WHERE user_id=?
                ORDER BY created_at DESC LIMIT ?
            """, (user_id, limit)).fetchall()
        else:
            rows = conn.execute("""
                SELECT * FROM audit_log ORDER BY created_at DESC LIMIT ?
            """, (limit,)).fetchall()
    return [dict(r) for r in rows]


def record_arb_execution(
    user_id: int,
    strategy: str,
    symbol: str,
    mode: str,
    status: str,
    estimated_profit_usdt: float = 0.0,
    actual_profit_usdt: float = 0.0,
    details: dict | None = None,
) -> int:
    with get_conn() as conn:
        row = conn.execute("""
            INSERT INTO arb_executions (
                user_id, strategy, symbol, mode, status,
                estimated_profit_usdt, actual_profit_usdt, details
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
        """, (
            int(user_id), str(strategy), str(symbol), str(mode), str(status),
            float(estimated_profit_usdt), float(actual_profit_usdt),
            json.dumps(details or {}, default=str),
        )).fetchone()
    return int(row["id"])


def update_arb_execution(execution_id: int, status: str, actual_profit_usdt: float = 0.0,
                         details: dict | None = None) -> None:
    with get_conn() as conn:
        conn.execute("""
            UPDATE arb_executions
            SET status=?, actual_profit_usdt=?, details=?, updated_at=CURRENT_TIMESTAMP
            WHERE id=?
        """, (
            str(status), float(actual_profit_usdt),
            json.dumps(details or {}, default=str), int(execution_id),
        ))


def get_arb_executions(user_id: int, limit: int = 20) -> list:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM arb_executions
            WHERE user_id=? ORDER BY created_at DESC LIMIT ?
        """, (int(user_id), max(1, min(int(limit), 100)))).fetchall()
    return [dict(row) for row in rows]


def record_arb_alert(user_id: int, fingerprint: str, strategy: str, symbol: str,
                     net_profit_pct: float, details: dict | None = None) -> int:
    with get_conn() as conn:
        row = conn.execute("""
            INSERT INTO arb_alert_history (
                user_id, fingerprint, strategy, symbol, net_profit_pct, details
            ) VALUES (?, ?, ?, ?, ?, ?)
            RETURNING id
        """, (
            int(user_id), str(fingerprint), str(strategy), str(symbol),
            float(net_profit_pct), json.dumps(details or {}, default=str),
        )).fetchone()
    return int(row["id"])


def has_recent_arb_alert(user_id: int, fingerprint: str, cooldown_seconds: int) -> bool:
    cutoff = (
        datetime.now(timezone.utc).replace(tzinfo=None)
        - timedelta(seconds=max(1, int(cooldown_seconds)))
    ).isoformat(sep=" ")
    with get_conn() as conn:
        row = conn.execute("""
            SELECT 1 FROM arb_alert_history
            WHERE user_id=? AND fingerprint=? AND
                  created_at >= ?
            LIMIT 1
        """, (int(user_id), str(fingerprint), cutoff)).fetchone()
    return bool(row)


def record_arb_transfer(
    user_id: int, asset: str, network: str, source_exchange: str,
    destination_exchange: str, amount: float, status: str = "pending",
    tx_id: str = "", error: str = "",
) -> int:
    with get_conn() as conn:
        row = conn.execute("""
            INSERT INTO arb_transfers (
                user_id, asset, network, source_exchange, destination_exchange,
                amount, status, tx_id, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
        """, (
            int(user_id), str(asset), str(network or ""),
            str(source_exchange), str(destination_exchange), float(amount),
            str(status), str(tx_id or ""), str(error or ""),
        )).fetchone()
    return int(row["id"])


def update_arb_transfer(transfer_id: int, status: str, tx_id: str = "", error: str = "") -> None:
    with get_conn() as conn:
        conn.execute("""
            UPDATE arb_transfers
            SET status=?, tx_id=?, error=?, updated_at=CURRENT_TIMESTAMP
            WHERE id=?
        """, (str(status), str(tx_id or ""), str(error or ""), int(transfer_id)))


def get_arb_transfers(user_id: int, limit: int = 20) -> list:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM arb_transfers
            WHERE user_id=? ORDER BY created_at DESC LIMIT ?
        """, (int(user_id), max(1, min(int(limit), 100)))).fetchall()
    return [dict(row) for row in rows]


def record_arb_inventory(user_id: int, exchange: str, balance: dict) -> int:
    with get_conn() as conn:
        row = conn.execute("""
            INSERT INTO arb_inventory_snapshots (user_id, exchange, balance_json)
            VALUES (?, ?, ?) RETURNING id
        """, (int(user_id), str(exchange), json.dumps(balance, default=str))).fetchone()
    return int(row["id"])


def record_arb_exchange_health(exchange: str, healthy: bool, latency_ms: float,
                               detail: str = "") -> None:
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO arb_exchange_health (exchange, healthy, latency_ms, detail)
            VALUES (?, ?, ?, ?)
        """, (str(exchange), int(bool(healthy)), float(latency_ms), str(detail or "")[:1000]))


def write_admin_audit(admin_id: int, event_type: str, details: dict) -> None:
    """Write an admin event and surface persistence failures to the caller."""
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO audit_log (user_id, event_type, details)
            VALUES (?, ?, ?)
        """, (int(admin_id), event_type, json.dumps(details, default=str)))


# ── Web Dashboard token helpers ───────────────────────────────────────────────

def create_webdash_token(user_id: int) -> str:
    import secrets
    from datetime import datetime, timedelta
    token   = secrets.token_urlsafe(24)
    expires = (datetime.utcnow() + timedelta(hours=24)).isoformat()
    with get_conn() as conn:
        conn.execute("DELETE FROM webdash_tokens WHERE user_id=?", (user_id,))
        conn.execute("""
            INSERT INTO webdash_tokens (user_id, token, expires_at)
            VALUES (?, ?, ?)
        """, (user_id, token, expires))
    return token

def get_webdash_token_user(token: str) -> dict | None:
    now = datetime.utcnow().isoformat()
    with get_conn() as conn:
        row = conn.execute("""
            SELECT wt.user_id, wt.expires_at FROM webdash_tokens wt
            WHERE wt.token=? AND wt.expires_at > ?
        """, (token, now)).fetchone()
    return dict(row) if row else None


def revoke_webdash_token(user_id: int) -> int:
    with get_conn() as conn:
        return conn.execute(
            "DELETE FROM webdash_tokens WHERE user_id=?",
            (user_id,),
        ).rowcount


def delete_exchange_credentials(user_id: int) -> int:
    with get_conn() as conn:
        rowcount = conn.execute(
            "DELETE FROM exchange_creds WHERE user_id=?",
            (user_id,),
        ).rowcount
        conn.execute(
            "UPDATE users SET exchange='', api_key='', api_secret='', api_pass='' WHERE user_id=?",
            (user_id,),
        )
        conn.execute("UPDATE user_settings SET trading_on=0 WHERE user_id=?", (user_id,))
    write_audit(user_id, "exchange_credentials_deleted", {"count": rowcount})
    return rowcount


def export_user_data(user_id: int) -> dict:
    """Return a portable JSON-safe snapshot excluding raw API secrets."""
    with get_conn() as conn:
        user = conn.execute(
            "SELECT user_id, username, granted, is_admin, exchange, sub_expiry, "
            "trial_used, tz_offset, created_at FROM users WHERE user_id=?",
            (user_id,),
        ).fetchone()
        settings = conn.execute(
            "SELECT * FROM user_settings WHERE user_id=?", (user_id,)
        ).fetchone()
        trades = conn.execute(
            "SELECT * FROM trades WHERE user_id=? ORDER BY opened_at DESC",
            (user_id,),
        ).fetchall()
        alerts = conn.execute(
            "SELECT * FROM price_alerts WHERE user_id=?", (user_id,)
        ).fetchall()
        audit = conn.execute(
            "SELECT event_type, details, created_at FROM audit_log "
            "WHERE user_id=? ORDER BY created_at DESC",
            (user_id,),
        ).fetchall()
    return {
        "user": dict(user) if user else {},
        "settings": dict(settings) if settings else {},
        "trades": [dict(row) for row in trades],
        "alerts": [dict(row) for row in alerts],
        "audit": [dict(row) for row in audit],
    }


def delete_account_data(user_id: int) -> None:
    """Delete user-owned operational data; preserve no raw credentials."""
    tables = [
        "exchange_creds", "trades", "paper_trades", "price_alerts",
        "trade_confirmations", "support_messages", "crypto_payments",
        "subscriptions", "dca_plans", "grid_plans", "smart_orders",
        "strategy_subscriptions", "audit_log", "webdash_tokens",
        "signal_history", "onboarding_state", "referral_codes", "webhook_logs",
        "order_intents", "admin_user_controls",
    ]
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM smart_order_legs WHERE smart_order_id IN "
            "(SELECT id FROM smart_orders WHERE user_id=?)",
            (user_id,),
        )
        conn.execute(
            "DELETE FROM grid_orders WHERE plan_id IN "
            "(SELECT id FROM grid_plans WHERE user_id=?)",
            (user_id,),
        )
        conn.execute(
            "DELETE FROM support_replies WHERE support_message_id IN "
            "(SELECT id FROM support_messages WHERE user_id=?)",
            (user_id,),
        )
        conn.execute(
            "DELETE FROM support_message_deliveries WHERE support_message_id IN "
            "(SELECT id FROM support_messages WHERE user_id=?)",
            (user_id,),
        )
        conn.execute(
            "DELETE FROM referrals WHERE referrer_id=? OR referred_id=?",
            (user_id, user_id),
        )
        for table in tables:
            column = "subscriber_id" if table == "strategy_subscriptions" else "user_id"
            conn.execute(f"DELETE FROM {table} WHERE {column}=?", (user_id,))
        conn.execute("DELETE FROM user_settings WHERE user_id=?", (user_id,))
        conn.execute(
            "DELETE FROM users WHERE user_id=?",
            (user_id,),
        )


# ── Web admin helpers ─────────────────────────────────────────────────────────

def get_global_trading_paused() -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT setting_value FROM app_settings WHERE setting_key=?",
            ("global_trading_paused",),
        ).fetchone()
    return bool(row and str(row["setting_value"]).lower() in {"1", "true", "yes"})


def set_global_trading_paused(paused: bool) -> None:
    value = "1" if paused else "0"
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO app_settings (setting_key, setting_value) VALUES (?, ?)",
            ("global_trading_paused", "0"),
        )
        conn.execute(
            "UPDATE app_settings SET setting_value=?, updated_at=? WHERE setting_key=?",
            (
                value,
                datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
                "global_trading_paused",
            ),
        )


def revoke_user_access(user_id: int) -> bool:
    updated = False
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE users SET granted=0, sub_expiry=NULL WHERE user_id=?",
            (user_id,),
        )
        updated = cur.rowcount > 0
        if updated:
            conn.execute(
                "UPDATE user_settings SET trading_on=0 WHERE user_id=?",
                (user_id,),
            )
    return updated


def get_admin_overview_stats() -> dict:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    today = now.date().isoformat()
    since_7d = (now - timedelta(days=7)).date().isoformat()
    with get_conn() as conn:
        user_stats = conn.execute("""
            SELECT COUNT(*) AS total_users,
                   SUM(CASE WHEN substr(created_at, 1, 10) >= ?
                       THEN 1 ELSE 0 END) AS new_users_7d,
                   SUM(CASE WHEN granted=1 OR
                       (sub_expiry IS NOT NULL AND sub_expiry > ?) THEN 1 ELSE 0 END)
                       AS active_subscribers,
                   SUM(CASE WHEN api_key IS NOT NULL AND api_key != ''
                       THEN 1 ELSE 0 END) AS connected_exchanges
            FROM users
        """, (since_7d, now.isoformat())).fetchone()
        trading_stats = conn.execute("""
            SELECT COUNT(*) AS active_traders
            FROM user_settings s
            JOIN users u ON u.user_id=s.user_id
            WHERE s.trading_on=1 AND u.api_key != ''
              AND NOT EXISTS (
                  SELECT 1 FROM admin_user_controls c
                  WHERE c.user_id=u.user_id AND c.trading_paused=1
              )
              AND (u.granted=1 OR (u.sub_expiry IS NOT NULL AND u.sub_expiry > ?))
        """, (now.isoformat(),)).fetchone()
        trade_stats = conn.execute("""
            SELECT SUM(CASE WHEN status='open' THEN 1 ELSE 0 END) AS open_trades,
                   SUM(CASE WHEN status='closed' AND closed_at LIKE ?
                       THEN 1 ELSE 0 END) AS trades_closed_today,
                   COALESCE(SUM(CASE WHEN status='closed' AND closed_at LIKE ?
                       THEN pnl ELSE 0 END), 0) AS pnl_today,
                   COALESCE(SUM(CASE WHEN status='closed' THEN pnl ELSE 0 END), 0)
                       AS total_realized_pnl
            FROM trades
        """, (f"{today}%", f"{today}%")).fetchone()
        payment_stats = conn.execute("""
            SELECT SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending_payments,
                   COALESCE(SUM(CASE WHEN status='confirmed'
                       THEN amount_usdt ELSE 0 END), 0) AS confirmed_payment_total
            FROM crypto_payments
        """).fetchone()
        activity = conn.execute("""
            SELECT substr(closed_at, 1, 10) AS day, COUNT(*) AS trades,
                   COALESCE(SUM(pnl), 0) AS pnl
            FROM trades
            WHERE status='closed' AND closed_at >= ?
            GROUP BY substr(closed_at, 1, 10)
            ORDER BY day
        """, ((now - timedelta(days=13)).date().isoformat(),)).fetchall()
    return {
        "total_users": int(user_stats["total_users"] or 0),
        "new_users_7d": int(user_stats["new_users_7d"] or 0),
        "active_subscribers": int(user_stats["active_subscribers"] or 0),
        "connected_exchanges": int(user_stats["connected_exchanges"] or 0),
        "active_traders": int(trading_stats["active_traders"] or 0),
        "open_trades": int(trade_stats["open_trades"] or 0),
        "trades_closed_today": int(trade_stats["trades_closed_today"] or 0),
        "pnl_today": round(float(trade_stats["pnl_today"] or 0), 4),
        "total_realized_pnl": round(float(trade_stats["total_realized_pnl"] or 0), 4),
        "pending_payments": int(payment_stats["pending_payments"] or 0),
        "confirmed_payment_total": round(
            float(payment_stats["confirmed_payment_total"] or 0), 2
        ),
        "daily_activity": [
            {
                "day": row["day"],
                "trades": int(row["trades"] or 0),
                "pnl": round(float(row["pnl"] or 0), 4),
            }
            for row in activity
        ],
    }


def list_admin_users(search: str = "", limit: int = 25, offset: int = 0) -> dict:
    limit = max(1, min(int(limit), 50))
    offset = max(0, int(offset))
    search = str(search or "").strip()[:80]
    search_pattern = f"%{search}%"
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    with get_conn() as conn:
        count = conn.execute("""
            SELECT COUNT(*) AS total
            FROM users u
            WHERE (? = '' OR CAST(u.user_id AS TEXT) LIKE ?
                   OR COALESCE(u.username, '') LIKE ?)
        """, (search, search_pattern, search_pattern)).fetchone()["total"]
        rows = conn.execute("""
            SELECT u.user_id, u.username, u.granted, u.sub_expiry, u.created_at,
                   CASE WHEN u.granted=1 OR
                       (u.sub_expiry IS NOT NULL AND u.sub_expiry > ?)
                       THEN 1 ELSE 0 END AS access_active,
                   CASE WHEN u.api_key IS NOT NULL AND u.api_key != ''
                       THEN 1 ELSE 0 END AS has_exchange,
                   CASE WHEN COALESCE(c.trading_paused, 0)=1 THEN 0
                        ELSE COALESCE(s.trading_on, 0) END AS trading_on,
                   COALESCE(c.trading_paused, 0) AS admin_trading_paused,
                   COALESCE(t.open_trades, 0) AS open_trades
            FROM users u
            LEFT JOIN user_settings s ON s.user_id=u.user_id
            LEFT JOIN admin_user_controls c ON c.user_id=u.user_id
            LEFT JOIN (
                SELECT user_id, COUNT(*) AS open_trades
                FROM trades WHERE status='open' GROUP BY user_id
            ) t ON t.user_id=u.user_id
            WHERE (? = '' OR CAST(u.user_id AS TEXT) LIKE ?
                   OR COALESCE(u.username, '') LIKE ?)
            ORDER BY u.created_at DESC
            LIMIT ? OFFSET ?
        """, (now, search, search_pattern, search_pattern, limit, offset)).fetchall()
    return {"total": int(count or 0), "users": [dict(row) for row in rows]}


def get_admin_user_profile(user_id: int) -> dict | None:
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    with get_conn() as conn:
        user = conn.execute("""
            SELECT user_id, username, granted, sub_expiry, trial_used,
                   trial_started_at, exchange, created_at,
                   CASE WHEN granted=1 OR
                       (sub_expiry IS NOT NULL AND sub_expiry > ?)
                       THEN 1 ELSE 0 END AS access_active,
                   CASE WHEN api_key IS NOT NULL AND api_key != ''
                       THEN 1 ELSE 0 END AS has_exchange
            FROM users WHERE user_id=?
        """, (now, user_id)).fetchone()
        if not user:
            return None
        settings = conn.execute("""
            SELECT symbol, trade_mode, trade_amount, trading_on, confirm_trades,
                   trading_kill_switch, max_total_exposure_usdt,
                   max_symbol_exposure_usdt,
                   COALESCE((SELECT trading_paused FROM admin_user_controls
                             WHERE user_id=user_settings.user_id), 0)
                       AS admin_trading_paused
            FROM user_settings WHERE user_id=?
        """, (user_id,)).fetchone()
        trade_stats = conn.execute("""
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) AS wins,
                   COALESCE(SUM(pnl), 0) AS total_pnl
            FROM trades WHERE user_id=? AND status='closed'
        """, (user_id,)).fetchone()
        open_trades = conn.execute("""
            SELECT id, symbol, side, entry_price, amount, exchange, opened_at
            FROM trades WHERE user_id=? AND status='open'
            ORDER BY opened_at DESC LIMIT 50
        """, (user_id,)).fetchall()
        payments = conn.execute("""
            SELECT tx_hash, amount_usdt, months, status, created_at, confirmed_at, expiry
            FROM crypto_payments WHERE user_id=?
            ORDER BY created_at DESC LIMIT 20
        """, (user_id,)).fetchall()
        referrals = conn.execute(
            "SELECT COUNT(*) AS total FROM referrals WHERE referrer_id=?",
            (user_id,),
        ).fetchone()["total"]
    return {
        "user": dict(user),
        "settings": dict(settings) if settings else {},
        "trade_stats": dict(trade_stats),
        "open_trades": [dict(row) for row in open_trades],
        "payments": [dict(row) for row in payments],
        "referrals": int(referrals or 0),
    }


def list_admin_payments(status: str = "pending", limit: int = 100) -> list:
    if status not in {"pending", "confirmed", "rejected"}:
        raise ValueError("Unsupported payment status")
    limit = max(1, min(int(limit), 100))
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT p.tx_hash, p.user_id, u.username, p.amount_usdt, p.months,
                   p.status, p.created_at, p.confirmed_at, p.expiry
            FROM crypto_payments p
            LEFT JOIN users u ON u.user_id=p.user_id
            WHERE p.status=?
            ORDER BY p.created_at DESC LIMIT ?
        """, (status, limit)).fetchall()
    return [dict(row) for row in rows]


def list_admin_open_trades(limit: int = 100) -> list:
    limit = max(1, min(int(limit), 100))
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT t.id, t.user_id, u.username, t.symbol, t.side, t.entry_price,
                   t.amount, t.exchange, t.opened_at
            FROM trades t LEFT JOIN users u ON u.user_id=t.user_id
            WHERE t.status='open'
            ORDER BY t.opened_at DESC LIMIT ?
        """, (limit,)).fetchall()
    return [dict(row) for row in rows]


def list_admin_open_trade_user_ids() -> list[int]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT user_id FROM trades WHERE status='open' ORDER BY user_id"
        ).fetchall()
    return [int(row["user_id"]) for row in rows]


def list_admin_recent_trades(limit: int = 25) -> list:
    limit = max(1, min(int(limit), 100))
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT t.id, t.user_id, u.username, t.symbol, t.side, t.entry_price,
                   t.exit_price, t.amount, t.pnl, t.pnl_pct, t.status, t.exchange,
                   t.opened_at, t.closed_at
            FROM trades t LEFT JOIN users u ON u.user_id=t.user_id
            ORDER BY COALESCE(t.closed_at, t.opened_at) DESC LIMIT ?
        """, (limit,)).fetchall()
    return [dict(row) for row in rows]


def list_admin_broadcast_user_ids() -> list[int]:
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT user_id FROM users
            WHERE api_key != ''
              AND (granted=1 OR (sub_expiry IS NOT NULL AND sub_expiry > ?))
            ORDER BY user_id
        """, (now,)).fetchall()
    return [int(row["user_id"]) for row in rows]


# ── Analytics helpers ─────────────────────────────────────────────────────────

def get_analytics_data(user_id: int, days: int = 30) -> list:
    """Return closed trades for analytics period."""
    since = (datetime.utcnow() - timedelta(days=days)).isoformat()
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM trades
            WHERE user_id=? AND status='closed' AND closed_at >= ?
            ORDER BY closed_at ASC
        """, (user_id, since)).fetchall()
    return [dict(r) for r in rows]

def get_full_trade_history(user_id: int, days: int = 0) -> list:
    with get_conn() as conn:
        if days > 0:
            since = (datetime.utcnow() - timedelta(days=days)).isoformat()
            rows = conn.execute("""
                SELECT * FROM trades WHERE user_id=? AND status='closed' AND closed_at >= ?
                ORDER BY closed_at ASC
            """, (user_id, since)).fetchall()
        else:
            rows = conn.execute("""
                SELECT * FROM trades WHERE user_id=? AND status='closed'
                ORDER BY closed_at ASC
            """, (user_id,)).fetchall()
    return [dict(r) for r in rows]
