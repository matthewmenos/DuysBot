"""
CryptoTradeBot - Telegram Crypto Trading Bot
Entry point: starts the bot and scheduler
"""

import logging
from telegram.error import Conflict, RetryAfter
from telegram.ext import Application, ContextTypes
from config import BOT_TOKEN
from bot_registration import BOT_COMMANDS, register_handlers
from support_handlers import retry_pending_support_notifications
from scheduler import start_scheduler
from persistence import build_persistence, restore_in_memory_state, sync_to_bot_data

from logger_setup import setup_logging, init_error_reporter
logger = setup_logging()


# ── Error Handler ─────────────────────────────────────────────────────────────
#
# Handles errors that bubble up from command / callback handlers.
# `Conflict` and `RetryAfter` raised by the *polling* loop are handled
# internally by PTB's network_retry_loop — the handler below only catches
# errors from update handlers, but we register it so that NO error is
# logged with the "No error handlers are registered" message.

async def _error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log errors, notify admins for real failures, and silently absorb
    transient Telegram errors that are safe to ignore."""
    error = context.error

    # Transient — bot recovers automatically.  Typical during Render
    # deploys when two instances briefly overlap (getUpdates conflict).
    if isinstance(error, Conflict):
        logger.warning(
            "Telegram Conflict (likely deploy overlap) — bot will "
            "retry getUpdates automatically."
        )
        return

    # Rate-limited — just wait and retry.
    if isinstance(error, RetryAfter):
        delay = getattr(error, "retry_after", 0)
        logger.warning("Rate-limited by Telegram — retry after %ss", delay)
        return

    # Everything else — log full traceback and alert admins.
    logger.error("Unhandled error in handler", exc_info=context.error)
    try:
        from database import create_admin_alert
        error_name = type(error).__name__ if error else "UnknownError"
        create_admin_alert(
            f"runtime-unhandled-{error_name}",
            "high",
            f"Unhandled bot error: {error_name}",
            "An unhandled bot error occurred. Review the server logs for details.",
            "runtime",
        )
    except Exception:
        logger.exception("Could not persist the unhandled-error alert")
    try:
        from config import ADMIN_IDS as _admins
        from logger_setup import report_error_to_admin
        await report_error_to_admin(context, error, source="error_handler")
    except Exception:
        pass


def main():
    from leader import acquire_scheduler_leader
    leader = acquire_scheduler_leader()
    persistence = build_persistence()
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .persistence(persistence)
        .build()
    )

    register_handlers(app)

    async def _post_init(application):
        """
        Runs once after the bot is fully initialised and persistence has been loaded.
        1. Re-populate in-memory dicts from persisted bot_data (restart safety).
        2. Register the Telegram command menu.
        """
        restore_in_memory_state(application.bot_data)
        from admin_jobs import configure_admin_job_runtime
        configure_admin_job_runtime(application)
        await application.bot.set_my_commands(BOT_COMMANDS)
        try:
            from scheduler import reconcile_pending_order_intents
            await reconcile_pending_order_intents(
                type("Context", (), {"application": application})()
            )
        except Exception as exc:
            logger.warning("Startup order reconciliation failed: %s", exc)
        logger.info("Telegram command menu registered.")

    app.post_init = _post_init

    async def _sync_state(context):
        """Flush live scheduler dicts back into bot_data every 2 min so
        PostgresPersistence can persist them to the database on its 60-second cycle."""
        sync_to_bot_data(context.application.bot_data)

    app.job_queue.run_repeating(_sync_state, interval=120, first=30)

    # Start scheduler for auto-trading
    if leader:
        app.job_queue.run_repeating(start_scheduler, interval=60, first=10)
        app.job_queue.run_repeating(
            retry_pending_support_notifications,
            interval=60,
            first=30,
            name="support-notification-retries",
        )
    else:
        logger.warning("Scheduler and support retry jobs disabled because this process is not the leader.")

    # Start TradingView webhook server in background (port WEBHOOK_PORT + 1)
    from webhook_server import run_tv_webhook_server, TVWebhookHandler
    from web_app import run_web_app
    from threading import Thread

    tv_thread = Thread(target=run_tv_webhook_server, daemon=True)
    tv_thread.start()

    # Web dashboard (port 5000)
    Thread(target=run_web_app, daemon=True).start()

    # Wire bot app reference so TV handler can enqueue trades
    TVWebhookHandler.bot_app = app

    # Initialise error reporter so scheduler can DM admins on errors
    from config import ADMIN_IDS as _ADMIN_IDS
    init_error_reporter(app.bot, _ADMIN_IDS)

    # Add encryption key check
    from encryption import is_configured as _enc_ok
    if not _enc_ok():
        logger.warning("⚠️  ENCRYPTION_KEY not set — API keys stored unencrypted. See encryption.py for setup.")

    logger.info("CryptoTradeBot is starting...")
    app.add_error_handler(_error_handler)
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
