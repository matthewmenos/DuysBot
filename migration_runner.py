"""Versioned PostgreSQL migration runner."""

from db import get_conn


MIGRATIONS = [
    (
        "20261227-001-order-intents",
        """
        CREATE TABLE IF NOT EXISTS order_intents (
            id BIGSERIAL PRIMARY KEY,
            intent_key TEXT UNIQUE,
            user_id BIGINT,
            symbol TEXT,
            side TEXT,
            amount REAL,
            exchange TEXT,
            status TEXT DEFAULT 'pending',
            exchange_order_id TEXT,
            error_text TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
    (
        "20261227-002-schema-migrations",
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ),
]


def run_migrations() -> list[str]:
    applied = []
    with get_conn() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version TEXT PRIMARY KEY, applied_at TEXT DEFAULT CURRENT_TIMESTAMP)"
        )
        conn.commit()
        for version, sql in MIGRATIONS:
            row = conn.execute(
                "SELECT version FROM schema_migrations WHERE version=?",
                (version,),
            ).fetchone()
            if row:
                continue
            try:
                conn.execute(sql)
                conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES (?)",
                    (version,),
                )
                conn.commit()
                applied.append(version)
            except Exception as exc:
                conn.rollback()
                raise RuntimeError(f"Migration {version} failed") from exc
    return applied
