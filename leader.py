"""PostgreSQL advisory-lock based single-scheduler leadership."""

import logging
from db import get_conn

logger = logging.getLogger(__name__)
_leader_connection = None


def acquire_scheduler_leader() -> bool:
    global _leader_connection
    try:
        conn = get_conn()
        row = conn.execute(
            "SELECT pg_try_advisory_lock(hashtext('duysbot-scheduler')) AS acquired"
        ).fetchone()
        if row and bool(row["acquired"]):
            _leader_connection = conn
            logger.info("This process acquired the scheduler leadership lock.")
            return True
        conn.close()
        logger.warning("Another process holds the scheduler leadership lock.")
        return False
    except Exception as exc:
        logger.error("Could not acquire scheduler leadership lock: %s", exc)
        return False


def release_scheduler_leader() -> None:
    global _leader_connection
    if _leader_connection is not None:
        try:
            _leader_connection.execute(
                "SELECT pg_advisory_unlock(hashtext('duysbot-scheduler'))"
            )
            _leader_connection.close()
        except Exception:
            pass
        _leader_connection = None
