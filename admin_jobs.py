"""Queue Telegram-dependent admin work onto the bot's running event loop."""

import asyncio
import logging
import threading
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_jobs: dict[str, dict] = {}
_queue: asyncio.Queue | None = None
_loop: asyncio.AbstractEventLoop | None = None
_worker_task: asyncio.Task | None = None


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat()


def configure_admin_job_runtime(application) -> None:
    """Bind the web admin job queue to the initialized Telegram application."""
    global _loop, _queue, _worker_task
    _loop = asyncio.get_running_loop()
    _queue = asyncio.Queue()
    _worker_task = application.create_task(
        _run_worker(application), name="admin-job-worker"
    )


def admin_job_runtime_ready() -> bool:
    return bool(_loop and _loop.is_running() and _queue is not None)


def submit_admin_job(action: str, payload: dict, requested_by: int) -> str:
    if not admin_job_runtime_ready():
        raise RuntimeError("The Telegram admin job worker is not available.")

    job_id = uuid.uuid4().hex
    job = {
        "id": job_id,
        "action": action,
        "payload": dict(payload),
        "requested_by": int(requested_by),
        "status": "queued",
        "created_at": _utcnow_iso(),
        "updated_at": _utcnow_iso(),
        "result": None,
    }
    with _lock:
        _jobs[job_id] = job
        if len(_jobs) > 500:
            completed = [
                key for key, value in _jobs.items()
                if value["status"] in {"completed", "failed"}
            ]
            for key in completed[: len(_jobs) - 400]:
                _jobs.pop(key, None)

    loop = _loop
    queue = _queue
    if loop is None or queue is None:
        raise RuntimeError("The Telegram admin job worker is not available.")
    loop.call_soon_threadsafe(queue.put_nowait, job_id)
    return job_id


def get_admin_job(job_id: str) -> dict | None:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return None
        return {
            "id": job["id"],
            "action": job["action"],
            "status": job["status"],
            "created_at": job["created_at"],
            "updated_at": job["updated_at"],
            "result": job["result"],
        }


def _update_job(job_id: str, **fields) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if job:
            job.update(fields)
            job["updated_at"] = _utcnow_iso()


async def _run_worker(application) -> None:
    queue = _queue
    if queue is None:
        raise RuntimeError("Admin job queue was not initialized.")
    while True:
        job_id = await queue.get()
        try:
            with _lock:
                job = dict(_jobs.get(job_id) or {})
            if not job:
                continue
            _update_job(job_id, status="running")
            result = await _execute_job(application, job)
            _update_job(job_id, status="completed", result=result)
        except Exception:
            logger.exception("Admin job %s failed", job_id)
            _update_job(
                job_id,
                status="failed",
                result={"message": "Operation failed. Check the server logs."},
            )
        finally:
            queue.task_done()


async def _execute_job(application, job: dict) -> dict:
    if job["action"] == "broadcast":
        return await _broadcast(application, job)
    if job["action"] == "close_all":
        return await _close_all_positions(application, job)
    if job["action"] == "close_user":
        return await _close_user_positions(application, job)
    if job["action"] == "support_reply":
        return await _send_support_reply(application, job)
    if job["action"] == "exchange_test":
        return await _test_user_exchange(application, job)
    raise ValueError(f"Unknown admin job action: {job['action']}")


async def _broadcast(application, job: dict) -> dict:
    from database import list_admin_broadcast_user_ids, write_admin_audit

    message = str(job["payload"]["message"])
    user_ids = list_admin_broadcast_user_ids()
    sent = 0
    failed = 0
    for user_id in user_ids:
        delivered = False
        for attempt in range(3):
            try:
                await application.bot.send_message(chat_id=user_id, text=message)
                sent += 1
                delivered = True
                break
            except Exception as exc:
                retry_after = getattr(exc, "retry_after", None)
                if retry_after is not None and attempt < 2:
                    await asyncio.sleep(max(0, float(retry_after)))
                    continue
                failed += 1
                logger.warning(
                    "Admin broadcast delivery failed for user %s: %s",
                    user_id,
                    exc,
                )
                break
        if delivered and sent % 20 == 0:
            await asyncio.sleep(1)

    result = {"total": len(user_ids), "sent": sent, "failed": failed}
    write_admin_audit(
        job["requested_by"],
        "admin_broadcast_completed",
        result,
    )
    return result


async def _close_all_positions(application, job: dict) -> dict:
    from database import (
        list_admin_open_trade_user_ids,
        set_global_trading_paused,
        write_admin_audit,
    )
    from handlers import _execute_user_panic

    set_global_trading_paused(True)
    platform_users = list_admin_open_trade_user_ids()
    bot_context = SimpleNamespace(bot=application.bot)
    closed = 0
    errors = 0
    notifications_failed = 0

    for user_id in platform_users:
        user_closed, user_errors = await _execute_user_panic(bot_context, user_id)
        closed += user_closed
        errors += len(user_errors)
        try:
            await application.bot.send_message(
                chat_id=user_id,
                text=(
                    "DUYS Trading Bot emergency action: platform-wide trading was "
                    "paused and an attempt was made to close all open positions. "
                    f"Positions closed: {user_closed}."
                ),
            )
        except Exception as exc:
            notifications_failed += 1
            logger.warning("Could not notify user %s about admin close: %s", user_id, exc)

    result = {
        "users": len(platform_users),
        "closed": closed,
        "close_errors": errors,
        "notifications_failed": notifications_failed,
        "global_trading_paused": True,
    }
    write_admin_audit(job["requested_by"], "admin_global_close_completed", result)
    return result


async def _close_user_positions(application, job: dict) -> dict:
    from database import write_admin_audit
    from handlers import _execute_user_panic

    user_id = int(job["payload"]["user_id"])
    bot_context = SimpleNamespace(bot=application.bot)
    closed, errors = await _execute_user_panic(bot_context, user_id)
    notified = True
    try:
        await application.bot.send_message(
            chat_id=user_id,
            text=(
                "DUYS Trading Bot admin action: auto-trading was paused and an "
                f"attempt was made to close your open positions. Closed: {closed}."
            ),
        )
    except Exception as exc:
        notified = False
        logger.warning("Could not notify user %s about admin close: %s", user_id, exc)

    result = {
        "user_id": user_id,
        "closed": closed,
        "close_errors": len(errors),
        "user_notified": notified,
    }
    write_admin_audit(job["requested_by"], "admin_user_close_completed", result)
    return result


async def _send_support_reply(application, job: dict) -> dict:
    from database import record_support_reply, write_admin_audit

    payload = job["payload"]
    await application.bot.send_message(
        chat_id=int(payload["user_id"]),
        text=f"Reply from DUYS Support\n\n{payload['message']}",
    )
    if not record_support_reply(
        int(payload["ticket_id"]),
        int(job["requested_by"]),
        str(payload["message"]),
    ):
        raise RuntimeError("The support ticket disappeared before the reply was recorded.")
    result = {"ticket_id": int(payload["ticket_id"]), "delivered": True}
    write_admin_audit(
        job["requested_by"],
        "admin_support_reply_sent",
        {"ticket_id": result["ticket_id"], "message_length": len(payload["message"])},
    )
    return result


async def _test_user_exchange(application, job: dict) -> dict:
    from database import (
        create_admin_alert,
        get_user,
        record_admin_exchange_health,
        resolve_admin_alert_by_key,
        write_admin_audit,
    )
    from exchange import check_exchange_connection, get_exchange

    user_id = int(job["payload"]["user_id"])
    user = get_user(user_id)
    if not user or not user.get("api_key") or not user.get("api_secret"):
        raise RuntimeError("User exchange credentials are unavailable.")
    exchange_id = str(user.get("exchange") or "")
    exchange = get_exchange(
        exchange_id,
        user["api_key"],
        user["api_secret"],
        user.get("api_pass") or "",
    )
    diagnostic = await asyncio.to_thread(check_exchange_connection, exchange)
    detail = "Read-only balance access succeeded." if diagnostic["valid"] else diagnostic["error"]
    record_admin_exchange_health(
        user_id,
        exchange_id,
        bool(diagnostic["valid"]),
        detail,
        int(job["requested_by"]),
    )
    alert_key = f"exchange-health-{user_id}"
    if diagnostic["valid"]:
        resolve_admin_alert_by_key(alert_key)
    else:
        create_admin_alert(
            alert_key,
            "high",
            "Exchange connection test failed",
            f"Read-only test failed for user {user_id} on {exchange_id}: {detail}",
            "exchange",
        )
    result = {
        "user_id": user_id,
        "exchange": exchange_id,
        "healthy": bool(diagnostic["valid"]),
        "detail": detail,
    }
    write_admin_audit(
        job["requested_by"],
        "admin_exchange_test_completed",
        result,
    )
    return result
