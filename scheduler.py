"""
scheduler.py - All automated background tasks:
  1. Auto-trading loop (TP/SL + signal scanning)
  2. Price alert monitor
  3. Signal suggestion scanner (every 5 min)
  4. Daily PnL report sender
  5. API key expiry checker (MEXC 90-day)
  6. Trade confirmation timeout handler
"""

import json
import logging
import time
import asyncio
import uuid
import math
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime, timedelta
from telegram.ext import ContextTypes

from database import (
    get_all_trading_users, get_open_trades, open_trade, close_trade,
    get_all_alert_users, get_active_alerts, mark_alert_triggered,
    get_users_due_for_report, mark_report_sent, get_daily_pnl, get_weekly_pnl,
    get_all_users_for_key_check, get_settings, get_multi_symbols,
    get_pending_confirmation, resolve_trade_confirmation,
    create_trade_confirmation, get_all_subscribed_users,
    get_users_expiring_soon, has_open_trade_for_symbol,
    log_signal_to_db, get_platform_stats, write_audit,
)
from exchange import (
    AmbiguousOrderSubmission,
    get_exchange,
    fetch_ohlcv,
    fetch_ticker,
    place_market_order,
)
from strategy import generate_signal
from arbitrage import run_arbitrage_scan
from logger_setup import (
    log_signal, log_trade_open, log_trade_close, report_error_to_admin
)
from config import ADMIN_IDS, MEXC_KEY_EXPIRY_DAYS, MAX_DAILY_LOSS_PCT

logger = logging.getLogger(__name__)

# ── Scheduler tick counters ───────────────────────────────────────────────────
_suggestion_counter  = 0
_key_check_counter   = 0
_arb_counter         = 0
SUGGESTION_INTERVAL  = 5    # every 5 ticks (5 min)
KEY_CHECK_INTERVAL   = 10   # every 10 ticks (10 min)
ARB_SCAN_INTERVAL    = 3    # every 3 ticks (3 min) — arb windows are short-lived
CONFIRM_TIMEOUT_SECS = 30   # trade confirmation expires after 30s

# Candidate symbols scanned for suggestions
SUGGESTION_SYMBOLS = [
    "BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT",
    "XRP/USDT", "ADA/USDT", "AVAX/USDT", "DOGE/USDT",
    "LINK/USDT", "DOT/USDT", "MATIC/USDT", "NEAR/USDT",
]
SUGGESTION_MIN_CONFIDENCE = 70
SUGGESTION_COOLDOWN_HOURS = 4
_recently_suggested: dict = {}

# ── Pending confirmations: {confirm_id: (user_id, expiry_ts)} ─────────────────
_pending_confirms: dict = {}

# ── Per-(user_id, symbol) locks to prevent duplicate order placement ──────────
_order_locks: dict = {}
_order_locks_meta: asyncio.Lock = asyncio.Lock()

async def _get_order_lock(user_id: int, symbol: str) -> asyncio.Lock:
    """Return a per-(user, symbol) lock, creating it if necessary."""
    key = (user_id, symbol)
    async with _order_locks_meta:
        if key not in _order_locks:
            _order_locks[key] = asyncio.Lock()
        return _order_locks[key]


async def reconcile_pending_order_intents(context) -> None:
    """Reconcile pending/placed intent rows with exchange state after restarts."""
    from database import (
        get_pending_order_intents,
        get_exchange_creds,
        update_order_intent,
    )
    intents = await asyncio.to_thread(get_pending_order_intents)
    for intent in intents:
        if not intent.get("exchange_order_id"):
            continue
        creds = await asyncio.to_thread(
            get_exchange_creds,
            intent["user_id"],
            intent["exchange"],
        )
        if not creds:
            continue
        try:
            exchange = get_exchange(
                intent["exchange"],
                creds["api_key"],
                creds["api_secret"],
                creds.get("api_pass", ""),
            )
            order_params = (
                {"clientOrderId": intent["exchange_order_id"]}
                if intent["status"] in ("ambiguous", "pending")
                else {}
            )
            order = await asyncio.to_thread(
                exchange.fetch_order,
                intent["exchange_order_id"],
                intent["symbol"],
                order_params,
            )
            status = str(order.get("status", "")).lower()
            if status in ("open", "new", "partially_filled"):
                if intent["status"] in ("ambiguous", "pending"):
                    await asyncio.to_thread(
                        update_order_intent,
                        intent["intent_key"],
                        "ambiguous",
                        str(order.get("id") or intent["exchange_order_id"]),
                        f"Exchange reports order status: {status}; manual review required.",
                    )
                else:
                    await asyncio.to_thread(
                        update_order_intent,
                        intent["intent_key"],
                        "placed",
                        str(order.get("id") or intent["exchange_order_id"]),
                    )
            elif status in ("closed", "filled", "canceled", "cancelled", "expired", "rejected"):
                final_status = "completed" if status in ("closed", "filled") else "cancelled"
                if (
                    intent["status"] in ("ambiguous", "pending")
                    and final_status == "completed"
                ):
                    await asyncio.to_thread(
                        update_order_intent,
                        intent["intent_key"],
                        "ambiguous",
                        str(order.get("id") or intent["exchange_order_id"]),
                        f"Exchange reports order status: {status}; manual review required.",
                    )
                    continue
                await asyncio.to_thread(
                    update_order_intent,
                    intent["intent_key"],
                    final_status,
                    str(order.get("id") or intent["exchange_order_id"]),
                )
        except Exception as exc:
            logger.warning(
                "[RECONCILE] intent=%s could not be queried: %s",
                intent["intent_key"],
                exc,
            )


# ═════════════════════════════════════════════════════════════════════════════
# Main scheduler entry point
# ═════════════════════════════════════════════════════════════════════════════

async def start_scheduler(context: ContextTypes.DEFAULT_TYPE):
    global _suggestion_counter, _key_check_counter, _arb_counter
    import time
    from metrics import increment, observe

    def record_error(label, error):
        increment("scheduler_errors")
        logger.error("%s error: %s", label, error)

    tick_started = time.monotonic()
    increment("scheduler_ticks")
    _suggestion_counter += 1
    _key_check_counter  += 1
    _arb_counter        += 1

    # 1. Auto-trading
    for user in get_all_trading_users():
        try:
            await process_user(context, user)
        except Exception as e:
            record_error(f"Trading error user {user['user_id']}", e)
            await report_error_to_admin(context, e, f"process_user uid={user['user_id']}")

    # 2. Price alerts
    try:
        await check_price_alerts(context)
    except Exception as e:
        record_error("Alert", e)

    # 3. Signal suggestions (every 5 min)
    if _suggestion_counter % SUGGESTION_INTERVAL == 0:
        try:
            await run_signal_suggestions(context)
        except Exception as e:
            record_error("Suggestion", e)

    # 4. Daily PnL reports
    try:
        await send_daily_reports(context)
    except Exception as e:
        record_error("Daily report", e)

    # 5. API key expiry checks (every 10 min)
    if _key_check_counter % KEY_CHECK_INTERVAL == 0:
        try:
            await check_api_key_expiry(context)
        except Exception as e:
            record_error("Key expiry check", e)
            await report_error_to_admin(context, e, "check_api_key_expiry")

    # 6. Confirmation timeouts
    try:
        await expire_pending_confirmations(context)
    except Exception as e:
        record_error("Confirmation timeout", e)

    # 7. Subscription renewal reminders (every 10 min)
    if _key_check_counter % KEY_CHECK_INTERVAL == 0:
        try:
            await send_renewal_reminders(context)
        except Exception as e:
            record_error("Renewal reminder", e)

    # 8. Daily database backup (every 24 hours = 1440 ticks)
    if _suggestion_counter % 1440 == 0:
        try:
            await run_db_backup(context)
        except Exception as e:
            record_error("DB backup", e)
            await report_error_to_admin(context, e, "run_db_backup")

    # 9. SL warning check (every 5 min)
    if _suggestion_counter % SUGGESTION_INTERVAL == 0:
        try:
            await check_sl_warnings(context)
        except Exception as e:
            record_error("SL warning check", e)

    # 10. Arbitrage scan (every 3 min)
    if _arb_counter % ARB_SCAN_INTERVAL == 0:
        try:
            await run_arbitrage_notifications(context)
        except Exception as e:
            record_error("Arbitrage scan", e)

    # 11. DCA orders (every tick)
    try:
        await run_dca_orders(context)
    except Exception as e:
        record_error("DCA", e)
        await report_error_to_admin(context, e, "run_dca_orders")

    # 12. Grid monitor (every tick)
    try:
        await run_grid_monitor(context)
    except Exception as e:
        record_error("Grid", e)

    # 13. Smart orders (every tick)
    try:
        await run_smart_orders(context)
    except Exception as e:
        record_error("Smart orders", e)

    # 14. Paper trade TP/SL monitor (every tick)
    try:
        await run_paper_monitor(context)
    except Exception as e:
        record_error("Paper monitor", e)

    # 15. TradingView webhook queue drain (every tick)
    try:
        await drain_tv_queue(context)
    except Exception as e:
        record_error("TV queue", e)
    observe("scheduler_tick_ms", (time.monotonic() - tick_started) * 1000)


# ═════════════════════════════════════════════════════════════════════════════
# 1. Auto-trading loop
# ═════════════════════════════════════════════════════════════════════════════

async def process_user(context, user):
    user_id   = user["user_id"] if isinstance(user, dict) else user["user_id"]
    user      = dict(user)
    exchange  = get_exchange(user["exchange"], user["api_key"], user["api_secret"], user["api_pass"])
    settings  = get_settings(user_id)
    trade_mode = settings.get("trade_mode", "auto")
    tp_val    = settings["take_profit"]
    sl_val    = settings["stop_loss"]
    tp_mode   = settings.get("tp_mode", "pct")
    sl_mode   = settings.get("sl_mode", "pct")
    tp_pct    = tp_val / 100 if tp_mode == "pct" else None
    sl_pct    = sl_val / 100 if sl_mode == "pct" else None
    tp_price  = tp_val if tp_mode == "price" else None
    sl_price  = sl_val if sl_mode == "price" else None
    trade_amt = settings["trade_amount"]
    trailing  = bool(settings.get("trailing_stop", 0))
    trail_pct = settings.get("trailing_stop_pct", 0.5) / 100
    confirm   = bool(settings.get("confirm_trades", 0))

    # Multi-symbol support
    symbols = get_multi_symbols(user_id)
    if not symbols:
        symbols = [settings.get("symbol", "BTC/USDT")]

    # Divide trade_amount across all symbols so total exposure stays bounded.
    # e.g. $30 trade_amount with 3 symbols → $10 per symbol.
    per_symbol_amt = trade_amt / len(symbols)

    for symbol in symbols:
        try:
            await _process_symbol(
                context, user_id, exchange, user["exchange"],
                symbol, tp_pct, sl_pct, tp_price, sl_price,
                per_symbol_amt, trailing, trail_pct, confirm, trade_mode
            )
        except Exception as e:
            logger.error(f"Symbol {symbol} error for user {user_id}: {e}")


async def _process_symbol(context, user_id, exchange, exchange_id, symbol,
                           tp_pct, sl_pct, tp_price, sl_price,
                           trade_amt, trailing, trail_pct, confirm,
                           trade_mode: str = "auto"):
    settings = get_settings(user_id)
    open_t  = get_open_trades(user_id)
    sym_trades = [t for t in open_t if dict(t)["symbol"] == symbol]

    ticker        = fetch_ticker(exchange, symbol)
    current_price = ticker["last"]

    # ── Check open trades for TP / SL / trailing stop ────────────────────────
    for trade in sym_trades:
        trade   = dict(trade)
        entry   = trade["entry_price"]
        pnl_pct = (current_price - entry) / entry if trade["side"] == "buy" else (entry - current_price) / entry

        # ── Take Profit check (pct or fixed price) ────────────────────────────
        if tp_price is not None:
            hit_tp = current_price >= tp_price if trade["side"] == "buy" else current_price <= tp_price
        else:
            hit_tp = pnl_pct >= (tp_pct or 0.02)

        # ── Stop Loss check (pct or fixed price, with optional trailing) ──────
        if sl_price is not None:
            hit_sl = current_price <= sl_price if trade["side"] == "buy" else current_price >= sl_price
        else:
            effective_sl = sl_pct or 0.01
            if trailing and pnl_pct > 0:
                effective_sl = max(effective_sl, pnl_pct - trail_pct)
            hit_sl = pnl_pct <= -effective_sl

        if hit_tp or hit_sl:
            _amount   = Decimal(str(trade["amount"]))
            _pnl_pct  = Decimal(str(pnl_pct))
            pnl_usdt  = float((_amount * _pnl_pct).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))
            pnl_pct_r = float((_pnl_pct * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            reason    = "Take Profit" if hit_tp else ("Trailing Stop" if trailing else "Stop Loss")
            try:
                close_order = _submit_live_exit(exchange, trade, current_price)
            except Exception as exc:
                logger.error(
                    "[EXIT] TP/SL triggered but sell failed uid=%s trade=%s: %s",
                    user_id, trade["id"], exc, exc_info=True,
                )
                if isinstance(exc, AmbiguousOrderSubmission):
                    failure_text = (
                        f"⚠️ <b>{reason} triggered, but exit outcome is unknown.</b>\n\n"
                        f"Check exchange history for client order ID "
                        f"<code>{exc.client_order_id}</code> before taking further action."
                    )
                else:
                    failure_text = (
                        f"🚨 <b>{reason} triggered, but the live sell was not confirmed.</b>\n\n"
                        f"<code>{symbol}</code> remains open in the bot. Check your exchange "
                        f"orders and balance immediately. The bot will retry monitoring this position."
                    )
                await context.bot.send_message(
                    chat_id=user_id, text=failure_text, parse_mode="HTML"
                )
                return
            close_trade(trade["id"], current_price, pnl_usdt, pnl_pct_r)
            log_trade_close(user_id, symbol, reason, entry, current_price, pnl_usdt, pnl_pct_r)

            emoji = "✅" if hit_tp else "🛑"
            await context.bot.send_message(
                chat_id=user_id,
                text=(
                    f"{emoji} <b>{reason} Hit!</b>\n\n"
                    f"Symbol:  <code>{symbol}</code>\n"
                    f"Entry:   <code>${entry:,.6f}</code>\n"
                    f"Exit:    <code>${current_price:,.6f}</code>\n"
                    f"PnL:     <code>{'+'if pnl_usdt>=0 else ''}{pnl_usdt:.4f} USDT ({pnl_pct_r:+.2f}%)</code>\n"
                    f"Exchange order: <code>{close_order.get('id', 'confirmed')}</code>"
                ),
                parse_mode="HTML"
            )
            return

    # ── No open trade for this symbol → scan for signal ───────────────────────
    if sym_trades:
        return

    ohlcv  = fetch_ohlcv(exchange, symbol, timeframe="1h", limit=100)
    # Do not signal on the current, potentially unfinished candle.
    completed_ohlcv = ohlcv[:-1] if len(ohlcv) > 35 else ohlcv
    signal = generate_signal(completed_ohlcv, symbol)
    log_signal(symbol, signal["action"], signal["confidence"], signal["reason"], user_id)
    log_signal_to_db(user_id, symbol, signal["action"], signal["confidence"], signal["reason"])

    # In manual mode — only manage TP/SL on existing trades; skip new auto entries
    if trade_mode == "manual":
        return

    if signal["action"] == "BUY" and signal["confidence"] >= 50:
        # Circuit breaker: halt new buys if daily loss exceeds MAX_DAILY_LOSS_PCT
        if MAX_DAILY_LOSS_PCT > 0:
            try:
                daily = get_daily_pnl(user_id)
                daily_pnl = daily.get("total_pnl", 0) or 0
                from exchange import fetch_usdt_balance
                try:
                    bal_for_cb = fetch_usdt_balance(exchange)
                    if bal_for_cb > 0 and daily_pnl < 0:
                        daily_loss_pct = abs(daily_pnl) / bal_for_cb * 100
                        if daily_loss_pct >= MAX_DAILY_LOSS_PCT:
                            logger.warning(
                                f"[CIRCUIT BREAKER] uid={user_id} daily loss {daily_loss_pct:.2f}% "
                                f">= {MAX_DAILY_LOSS_PCT}% — halting new trades"
                            )
                            await context.bot.send_message(
                                chat_id=user_id,
                                text=(
                                    f"🚨 <b>Circuit Breaker Triggered</b>\n\n"
                                    f"Your daily loss has reached <code>{daily_loss_pct:.2f}%</code> "
                                    f"(limit: <code>{MAX_DAILY_LOSS_PCT}%</code>).\n\n"
                                    f"No new trades will be opened today to protect your capital.\n"
                                    f"Existing positions are still monitored for TP/SL."
                                ),
                                parse_mode="HTML"
                            )
                            return
                except Exception:
                    logger.exception("Could not persist failed order intent %s", intent_key)
            except Exception as _cb_e:
                logger.debug(f"[CB] Circuit breaker check failed (non-fatal): {_cb_e}")

        # Check balance before ordering
        from exchange import fetch_usdt_balance
        try:
            balance = fetch_usdt_balance(exchange)
            risk_pct = float(settings.get("risk_pct_per_trade", 0) or 0)
            if risk_pct > 0:
                if sl_price is not None:
                    stop_price = sl_price
                elif sl_pct is not None:
                    stop_price = current_price * (1 - sl_pct)
                else:
                    stop_price = 0.0
                if stop_price > 0:
                    from trading_safety import calculate_risk_position_usdt
                    risk_amount = calculate_risk_position_usdt(
                        balance,
                        risk_pct,
                        current_price,
                        stop_price,
                        minimum_usdt=1.0,
                        maximum_usdt=balance,
                    )
                    if risk_amount > 0:
                        trade_amt = min(trade_amt, risk_amount)

            from trading_safety import estimate_pre_trade_cost
            cost_preview = estimate_pre_trade_cost(
                exchange, symbol, trade_amt
            )
            if trade_amt > balance:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=(
                        f"⚠️ <b>Insufficient Balance</b>\n\n"
                        f"Wanted to buy <code>{symbol}</code> but your free USDT "
                        f"(<code>{balance:.4f}</code>) is below your trade amount "
                        f"(<code>{trade_amt} USDT</code>).\n\n"
                        f"Top up or lower your trade amount via /settings."
                    ),
                    parse_mode="HTML"
                )
                return
        except Exception as e:
            logger.warning(f"Balance check failed for {user_id}: {e}")

        # Deduplication: hold the per-(user, symbol) lock for the entire
        # check → place sequence so concurrent scheduler ticks cannot both pass.
        _sym_lock = await _get_order_lock(user_id, symbol)
        if _sym_lock.locked():
            logger.info(f"Skipping buy — order already in progress for {symbol} uid={user_id}")
            return

        async with _sym_lock:
            if has_open_trade_for_symbol(user_id, symbol):
                logger.info(f"Skipping buy — already have open trade on {symbol} for user {user_id}")
                return

            # TP/SL sanity check: for a buy, TP price must be above entry and SL below entry
            if tp_pct is not None and sl_pct is not None:
                if tp_pct <= 0:
                    logger.warning(f"[TPSL] uid={user_id} TP pct={tp_pct*100:.2f}% is not positive — skipping")
                    return
                if sl_pct <= 0:
                    logger.warning(f"[TPSL] uid={user_id} SL pct={sl_pct*100:.2f}% is not positive — skipping")
                    return
            if tp_price is not None and sl_price is not None and current_price:
                tp_ok = tp_price > current_price
                sl_ok = sl_price < current_price
                if not tp_ok or not sl_ok:
                    logger.warning(
                        f"[TPSL] uid={user_id} invalid TP/SL for BUY: "
                        f"entry={current_price} TP={tp_price} SL={sl_price}"
                    )
                    await context.bot.send_message(
                        chat_id=user_id,
                        text=(
                            f"⚠️ <b>Invalid TP/SL Configuration</b>\n\n"
                            f"For a BUY on <code>{symbol}</code>:\n"
                            f"  Take Profit must be above entry price\n"
                            f"  Stop Loss must be below entry price\n\n"
                            f"Please fix your settings via /settings."
                        ),
                        parse_mode="HTML"
                    )
                    return

            from trading_safety import trade_safety_error
            safety_error = trade_safety_error(
                settings, [dict(t) for t in get_open_trades(user_id)],
                symbol, trade_amt,
                allow_paper=bool(settings.get("paper_mode", 0)),
            )
            if safety_error:
                logger.warning(
                    "[SAFETY] Blocking buy uid=%s symbol=%s: %s",
                    user_id, symbol, safety_error,
                )
                await context.bot.send_message(
                    chat_id=user_id,
                    text=f"🛑 <b>Trade blocked</b>\n\n{safety_error}",
                    parse_mode="HTML",
                )
                return

            from trading_safety import validate_spot_market
            spot_error = validate_spot_market(exchange, symbol)
            if spot_error:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=f"🛑 <b>Trade blocked</b>\n\n{spot_error}",
                    parse_mode="HTML",
                )
                return

            from trading_safety import live_portfolio_drawdown_error
            drawdown_error = live_portfolio_drawdown_error(
                settings, user_id, exchange
            )
            if drawdown_error:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=f"🛑 <b>Trade blocked</b>\n\n{drawdown_error}",
                    parse_mode="HTML",
                )
                return

            # Correlation filter: skip if too correlated with an existing open position
            try:
                from correlation import is_too_correlated
                from config import CORRELATION_THRESHOLD
                open_t = [dict(t) for t in get_open_trades(user_id)]
                held   = list({t["symbol"] for t in open_t if t["symbol"] != symbol})
                if held:
                    too_corr, corr_sym, corr_val = await asyncio.to_thread(
                        is_too_correlated, exchange, symbol, held,
                        CORRELATION_THRESHOLD, context.bot_data
                    )
                    if too_corr:
                        logger.info(
                            f"[CORR] Skipping {symbol} uid={user_id} — "
                            f"{corr_val:.0%} correlated with {corr_sym}"
                        )
                        await context.bot.send_message(
                            chat_id=user_id,
                            text=f"⚠️ Skipped BUY <code>{symbol}</code> — "
                                 f"{corr_val*100:.0f}% correlated with your open "
                                 f"<code>{corr_sym}</code> position.",
                            parse_mode="HTML"
                        )
                        return
            except Exception as _corr_e:
                logger.debug(f"[CORR] check failed (non-fatal): {_corr_e}")

            if confirm:
                await _request_trade_confirmation(
                    context, user_id, symbol, "buy", current_price, trade_amt, signal, exchange_id
                )
            else:
                await _execute_buy(context, user_id, exchange, exchange_id, symbol, current_price, trade_amt, signal)


def _submit_live_exit(exchange, trade: dict, current_price: float) -> dict:
    """Submit an idempotent spot exit and require exchange confirmation before closing locally."""
    entry_price = float(trade["entry_price"])
    amount = float(trade["amount"])
    current_price = float(current_price)
    if (
            not math.isfinite(entry_price)
            or not math.isfinite(amount)
            or not math.isfinite(current_price)
            or entry_price <= 0
            or amount <= 0
            or current_price <= 0
    ):
            raise ValueError("open position has an invalid entry, amount, or market price")

    base_quantity = amount / entry_price
    close_notional = base_quantity * current_price
    if not math.isfinite(close_notional) or close_notional <= 0:
            raise ValueError("calculated exit amount is invalid")
    exit_side = "sell" if trade["side"] == "buy" else "buy"
    client_order_id = uuid.uuid5(
            uuid.NAMESPACE_URL, f"duysbot:exit:{trade['id']}"
    ).hex
    order = place_market_order(
            exchange,
            trade["symbol"],
            exit_side,
            close_notional,
            client_order_id=client_order_id,
    )

    status = str(order.get("status") or "").lower()
    filled = order.get("filled")
    if status not in {"closed", "filled"}:
            try:
                is_fully_filled = (
                    filled is not None
                    and math.isfinite(float(filled))
                    and float(filled) >= base_quantity * 0.999
                )
            except (TypeError, ValueError):
                is_fully_filled = False
            if not is_fully_filled:
                raise RuntimeError(
                    f"exchange did not confirm a completed exit order "
                    f"(order {order.get('id', client_order_id)}, status {status or 'unknown'})"
                )
    elif filled is not None and (
        not math.isfinite(float(filled)) or float(filled) < base_quantity * 0.999
    ):
            raise RuntimeError(
                f"exchange reported a partial exit fill "
                f"(order {order.get('id', client_order_id)}); manual reconciliation is required"
            )
    return order


async def _execute_buy(context, user_id, exchange, exchange_id, symbol, price, amount, signal):
    intent_key = ""
    try:
        s          = get_settings(user_id)
        is_paper   = bool(s.get("paper_mode", 0))

        if is_paper:
            from exchange import place_paper_order
            from database import (open_paper_trade_atomic, get_paper_balance)
            bal = get_paper_balance(user_id)
            if bal < amount:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=f"⚠️ Paper balance insufficient (<code>${bal:.2f}</code>).",
                    parse_mode="HTML"
                )
                return
            order    = place_paper_order(symbol, "buy", amount, price)
            order_id = order["id"]
            try:
                open_paper_trade_atomic(user_id, symbol, "buy", price, amount)
            except ValueError as _ve:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=f"⚠️ Paper trade failed: {_ve}",
                    parse_mode="HTML"
                )
                return
            await context.bot.send_message(
                chat_id=user_id,
                text=(
                    f"🧪 <b>PAPER BUY Executed</b>\n\n"
                    f"Symbol:      <code>{symbol}</code>\n"
                    f"Price:       <code>${price:,.6f}</code>\n"
                    f"Amount:      <code>{amount} USDT</code>\n"
                    f"Paper Bal:   <code>${bal-amount:.2f}</code>\n"
                    f"Confidence:  <code>{signal['confidence']}%</code>"
                ),
                parse_mode="HTML"
            )
            return

        from trading_safety import trade_safety_error
        safety_error = trade_safety_error(
            s, [dict(t) for t in get_open_trades(user_id)],
            symbol, amount,
        )
        if safety_error:
            await context.bot.send_message(
                chat_id=user_id,
                text=f"🛑 <b>Trade blocked</b>\n\n{safety_error}",
                parse_mode="HTML",
            )
            return

        from trading_safety import live_portfolio_drawdown_error
        drawdown_error = live_portfolio_drawdown_error(s, user_id, exchange)
        if drawdown_error:
            await context.bot.send_message(
                chat_id=user_id,
                text=f"🛑 <b>Trade blocked</b>\n\n{drawdown_error}",
                parse_mode="HTML",
            )
            return

        from database import create_order_intent, update_order_intent
        intent_key = f"{user_id}:{exchange_id}:{symbol}:buy:{int(time.time() // 60)}:{amount:.6f}"
        client_order_id = uuid.uuid4().hex
        intent = await asyncio.to_thread(
            create_order_intent,
            intent_key,
            user_id,
            symbol,
            "buy",
            amount,
            exchange_id,
            client_order_id,
        )
        if intent is None:
            logger.info(
                "[DEDUP] Duplicate live buy intent skipped uid=%s symbol=%s",
                user_id,
                symbol,
            )
            return

        order = place_market_order(
            exchange, symbol, "buy", amount, client_order_id=client_order_id
        )
        order_id = str(order.get("id", "N/A"))
        await asyncio.to_thread(
            update_order_intent,
            intent_key,
            "placed",
            order_id,
        )
        open_trade(user_id, symbol, "buy", price, amount, exchange_id, order_id, signal["reason"])
        await asyncio.to_thread(
            update_order_intent,
            intent_key,
            "completed",
            order_id,
        )
        from metrics import increment
        increment("live_buys")
        log_trade_open(user_id, symbol, "buy", price, amount, exchange_id, order_id)
        await context.bot.send_message(
            chat_id=user_id,
            text=(
                f"🚀 <b>BUY Executed</b>\n\n"
                f"Symbol:     <code>{symbol}</code>\n"
                f"Price:      <code>${price:,.6f}</code>\n"
                f"Amount:     <code>{amount} USDT</code>\n"
                f"Confidence: <code>{signal['confidence']}%</code>\n"
                f"📊 {signal['reason'][:180]}"
            ),
            parse_mode="HTML"
        )
    except Exception as e:
        if intent_key:
            try:
                from database import update_order_intent
                is_ambiguous = isinstance(e, AmbiguousOrderSubmission)
                await asyncio.to_thread(
                    update_order_intent,
                    intent_key,
                    "ambiguous" if is_ambiguous else "failed",
                    e.client_order_id if is_ambiguous else "",
                    error_text=str(e),
                )
            except Exception:
                pass
        logger.error(f"Buy failed user={user_id} symbol={symbol}: {e}")
        if isinstance(e, AmbiguousOrderSubmission):
            user_message = (
                f"⚠️ <b>Order outcome unknown</b> for <code>{symbol}</code>.\n\n"
                f"Check exchange order history for client ID "
                f"<code>{e.client_order_id}</code> before trying again. "
                "Automatic buys for this symbol are paused until this is resolved."
            )
        else:
            user_message = (
                f"⚠️ <b>Order failed</b> for <code>{symbol}</code>\n\n"
                "The exchange returned an error. Please check your API key permissions, "
                "available balance, and minimum order size. Contact support if the issue persists."
            )
        await context.bot.send_message(
            chat_id=user_id,
            text=user_message,
            parse_mode="HTML"
        )
        await report_error_to_admin(context, e, f"buy_order uid={user_id} {symbol}")


# ── Trade confirmation flow ───────────────────────────────────────────────────

async def _request_trade_confirmation(context, user_id, symbol, side, price, amount, signal, exchange_id):
    import json as _json
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    confirm_id = create_trade_confirmation(
        user_id, symbol, side, price, amount,
        _json.dumps({"reason": signal["reason"], "confidence": signal["confidence"]})
    )
    expiry_ts = datetime.utcnow().timestamp() + CONFIRM_TIMEOUT_SECS
    _pending_confirms[confirm_id] = (user_id, expiry_ts, exchange_id)

    keyboard = [[
        InlineKeyboardButton("✅ Approve", callback_data=f"confirm_trade_{confirm_id}_approve"),
        InlineKeyboardButton("⏭ Skip",    callback_data=f"confirm_trade_{confirm_id}_skip"),
    ]]
    await context.bot.send_message(
        chat_id=user_id,
        text=(
            f"⚡ <b>Trade Signal — Approve?</b>\n\n"
            f"Symbol:     <code>{symbol}</code>\n"
            f"Side:       <code>{side.upper()}</code>\n"
            f"Price:      <code>${price:,.6f}</code>\n"
            f"Amount:     <code>{amount} USDT</code>\n"
            f"Confidence: <code>{signal['confidence']}%</code>\n\n"
            f"📊 {signal['reason'][:150]}\n\n"
            f"⏱ Auto-skips in {CONFIRM_TIMEOUT_SECS} seconds."
        ),
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="HTML"
    )


async def handle_trade_confirmation_callback(context, user_id: int, confirm_id: int, decision: str):
    """Called from handle_callback in handlers.py."""
    row = get_pending_confirmation(confirm_id)
    if not row:
        return  # already resolved or expired
    resolve_trade_confirmation(confirm_id, decision)
    _pending_confirms.pop(confirm_id, None)

    row = dict(row)
    if decision == "approve":
        from database import get_user
        user = get_user(user_id)
        if not user:
            return
        exchange = get_exchange(user["exchange"], user["api_key"], user["api_secret"], user["api_pass"])
        signal   = {"reason": "Manual approval", "confidence": 100}
        try:
            sig_data = json.loads(row.get("signal_data") or "{}")
            signal   = {"reason": sig_data.get("reason", ""), "confidence": sig_data.get("confidence", 0)}
        except Exception:
            pass
        await _execute_buy(context, user_id, exchange, user["exchange"],
                           row["symbol"], row["price"], row["amount"], signal)
    else:
        await context.bot.send_message(
            chat_id=user_id,
            text=f"⏭ Trade on <code>{row['symbol']}</code> skipped.",
            parse_mode="HTML"
        )


async def expire_pending_confirmations(context):
    """Auto-skip confirmations that have timed out."""
    now = datetime.utcnow().timestamp()
    expired = [(cid, data) for cid, data in list(_pending_confirms.items()) if data[1] < now]
    for confirm_id, (user_id, _, exchange_id) in expired:
        resolve_trade_confirmation(confirm_id, "expired")
        _pending_confirms.pop(confirm_id, None)
        try:
            row = get_pending_confirmation(confirm_id)
            sym = dict(row)["symbol"] if row else "?"
        except Exception:
            sym = "?"
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=f"⏱ Trade confirmation for <code>{sym}</code> expired — skipped.",
                parse_mode="HTML"
            )
        except Exception:
            pass


# ═════════════════════════════════════════════════════════════════════════════
# 2. Price alert monitor
# ═════════════════════════════════════════════════════════════════════════════

async def check_price_alerts(context):
    alert_users = get_all_alert_users()
    if not alert_users:
        return

    for user in alert_users:
        user_id = user["user_id"]
        alerts  = get_active_alerts(user_id)
        if not alerts:
            continue
        try:
            exch = get_exchange(user["exchange"], user["api_key"], user["api_secret"], user["api_pass"])
        except Exception as e:
            logger.warning(f"Alert exchange connect failed uid={user_id}: {e}")
            continue

        price_cache: dict = {}
        for alert in alerts:
            alert  = dict(alert)
            symbol = alert["symbol"]
            if symbol not in price_cache:
                try:
                    price_cache[symbol] = fetch_ticker(exch, symbol)["last"]
                except Exception:
                    continue

            current_price = price_cache[symbol]
            triggered = (
                (alert["condition"] == "above" and current_price >= alert["target_price"]) or
                (alert["condition"] == "below" and current_price <= alert["target_price"])
            )
            if triggered:
                mark_alert_triggered(alert["id"])
                await _send_alert_notification(context, user_id, alert, current_price)


async def _send_alert_notification(context, user_id, alert, current_price):
    direction = "risen above" if alert["condition"] == "above" else "fallen below"
    arrow     = "📈" if alert["condition"] == "above" else "📉"
    coin      = alert["symbol"].split("/")[0]
    pct_diff  = ((current_price - alert["target_price"]) / alert["target_price"]) * 100
    text = (
        f"🔔 <b>Price Alert Triggered!</b>\n\n"
        f"{arrow} <b>{coin}</b> has {direction} your target\n\n"
        f"Symbol:  <code>{alert['symbol']}</code>\n"
        f"Target:  <code>${alert['target_price']:,.6f}</code>\n"
        f"Current: <code>${current_price:,.6f}</code>  (<code>{pct_diff:+.2f}%</code>)\n"
    )
    if alert.get("note"):
        text += f"\n📝 <i>{alert['note']}</i>\n"
    text += "\n⚡ This alert has been removed. Use /setalert to set a new one."
    try:
        await context.bot.send_message(chat_id=user_id, text=text, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Alert notification failed uid={user_id}: {e}")


# ═════════════════════════════════════════════════════════════════════════════
# 3. Signal suggestions
# ═════════════════════════════════════════════════════════════════════════════

async def run_signal_suggestions(context):
    """
    Scan SUGGESTION_SYMBOLS for high-confidence signals and push Telegram
    notifications to every subscribed user who has signal_suggestions ON.

    Runs every SUGGESTION_INTERVAL ticks (~5 min by default).

    Per-user, per-symbol cooldown (SUGGESTION_COOLDOWN_HOURS) prevents
    repeated alerts for the same opportunity.  Signals are also written to
    the database so /signals history is always up-to-date.
    """
    now_ts            = time.time()
    ohlcv_cache: dict = {}   # keyed "exch_id:symbol" — shared across users
    users             = get_all_subscribed_users()

    for user in users:
        user    = dict(user)
        user_id = user["user_id"]
        exch_id = user.get("exchange", "")

        if not user.get("api_key"):
            continue
        s = get_settings(user_id)
        if not s or not s.get("signal_suggestions", 1):
            continue

        try:
            exch = get_exchange(exch_id, user["api_key"], user["api_secret"], user.get("api_pass", ""))
        except Exception as e:
            logger.warning(f"[SIG] Could not connect {exch_id} uid={user_id}: {e}")
            continue

        user_syms  = get_multi_symbols(user_id) or [user.get("symbol", "BTC/USDT")]
        user_cache = _recently_suggested.setdefault(user_id, {})

        for symbol in SUGGESTION_SYMBOLS:
            if symbol in user_syms:
                continue   # already trading it — skip suggestion

            if now_ts - user_cache.get(symbol, 0) < SUGGESTION_COOLDOWN_HOURS * 3600:
                continue   # too soon to repeat

            ck = f"{exch_id}:{symbol}"
            if ck not in ohlcv_cache:
                try:
                    ohlcv_cache[ck] = fetch_ohlcv(exch, symbol, "1h", 100)
                except Exception as e:
                    logger.debug(f"[SIG] OHLCV fetch failed {ck}: {e}")
                    ohlcv_cache[ck] = []

            if not ohlcv_cache[ck]:
                continue

            try:
                signal = generate_signal(ohlcv_cache[ck], symbol)
            except Exception as e:
                logger.warning(f"[SIG] generate_signal error {symbol} uid={user_id}: {e}")
                continue

            # Always persist to DB (populates /signals history)
            try:
                log_signal(symbol, signal["action"], signal["confidence"], signal["reason"], user_id)
                log_signal_to_db(user_id, symbol, signal["action"], signal["confidence"], signal["reason"])
            except Exception as e:
                logger.warning(f"[SIG] DB log failed {symbol} uid={user_id}: {e}")

            action     = signal.get("action", "HOLD")
            confidence = signal.get("confidence", 0)

            # Only notify on strong actionable signals
            if action == "HOLD" or confidence < SUGGESTION_MIN_CONFIDENCE:
                continue

            # Stamp cooldown before the send so parallel ticks cannot double-fire
            user_cache[symbol] = now_ts

            action_icon = "\U0001f4c8" if action == "BUY" else "\U0001f4c9"
            filled      = confidence // 20
            conf_bar    = "\U0001f7e9" * filled + "\u2b1c" * (5 - filled)

            text = (
                f"{action_icon} <b>Signal Alert \u2014 {action} {symbol}</b>\n\n"
                f"Confidence: <code>{confidence}%</code>  {conf_bar}\n"
                f"Reason:     <i>{signal.get('reason', 'N/A')}</i>\n\n"
                f"\U0001f4a1 This is a <b>suggestion</b> \u2014 you are not currently trading {symbol}.\n"
                f"Add it via /settings \u2192 \U0001f501 Multi-Symbol, or update your symbol and /start_trade.\n\n"
                f"\U0001f515 Disable these alerts: /settings \u2192 Signal Alerts"
            )
            try:
                await context.bot.send_message(chat_id=user_id, text=text, parse_mode="HTML")
                logger.info(f"[SIG] Sent signal alert uid={user_id} {symbol} {action} {confidence}%")
            except Exception as e:
                logger.warning(f"[SIG] Notification failed uid={user_id} {symbol}: {e}")
                user_cache.pop(symbol, None)   # revert so it retries next tick
                await report_error_to_admin(context, e, f"signal_notification uid={user_id} {symbol}")

# ═════════════════════════════════════════════════════════════════════════════
# 4. Daily PnL report
# ═════════════════════════════════════════════════════════════════════════════

async def send_daily_reports(context):
    users = get_users_due_for_report()
    for user in users:
        user    = dict(user)
        uid     = user["user_id"]
        daily   = get_daily_pnl(uid)
        weekly  = get_weekly_pnl(uid)
        if not daily or daily.get("total", 0) == 0:
            mark_report_sent(uid)
            continue

        win_rate = round((daily["wins"] / daily["total"]) * 100) if daily["total"] else 0
        text = (
            f"📊 <b>Daily Report — {datetime.utcnow().strftime('%d %b %Y')}</b>\n\n"
            f"<b>Today</b>\n"
            f"  Trades:    <code>{daily['total']}</code>\n"
            f"  Wins:      <code>{daily['wins']} ✅  Losses: {daily['losses']} 🔴</code>\n"
            f"  Win Rate:  <code>{win_rate}%</code>\n"
            f"  PnL:       <code>{'+'if daily['total_pnl']>=0 else ''}{daily['total_pnl']:.4f} USDT</code>\n"
            f"  Best:      <code>+{daily['best_trade']:.4f} USDT</code>\n"
            f"  Worst:     <code>{daily['worst_trade']:.4f} USDT</code>\n\n"
            f"<b>Last 7 Days</b>\n"
            f"  Trades:    <code>{weekly.get('total', 0)}</code>\n"
            f"  PnL:       <code>{'+'if weekly.get('total_pnl',0)>=0 else ''}{weekly.get('total_pnl',0):.4f} USDT</code>\n\n"
            f"Use /history for full trade log."
        )
        try:
            await context.bot.send_message(chat_id=uid, text=text, parse_mode="HTML")
            mark_report_sent(uid)
        except Exception as e:
            logger.warning(f"Daily report failed uid={uid}: {e}")


# ═════════════════════════════════════════════════════════════════════════════
# 5. API key expiry check
# ═════════════════════════════════════════════════════════════════════════════

async def check_api_key_expiry(context):
    users = get_all_users_for_key_check()
    for user in users:
        user = dict(user)
        uid  = user["user_id"]
        if not user.get("mexc_key_saved_at"):
            continue
        try:
            saved    = datetime.fromisoformat(user["mexc_key_saved_at"])
            age_days = (datetime.utcnow() - saved).days
            days_left = MEXC_KEY_EXPIRY_DAYS - age_days
        except ValueError:
            continue

        if days_left in (14, 7, 3, 1):
            await context.bot.send_message(
                chat_id=uid,
                text=(
                    f"⚠️ <b>MEXC API Key Expiry Warning</b>\n\n"
                    f"Your MEXC API key expires in <b>{days_left} day(s)</b>.\n\n"
                    f"Please:\n"
                    f"1. Log in to MEXC\n"
                    f"2. Go to API Management\n"
                    f"3. Create a new key\n"
                    f"4. Update via /settings → ⚙️ Settings → 🔑 Connect Exchange"
                ),
                parse_mode="HTML"
            )


# ═════════════════════════════════════════════════════════════════════════════
# 7. Subscription renewal reminders
# ═════════════════════════════════════════════════════════════════════════════

async def send_renewal_reminders(context):
    """Notify users 3 days and 1 day before subscription expiry."""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    for days in [3, 1]:
        users = get_users_expiring_soon(days)
        for user in users:
            uid = user["user_id"]
            day_word = f"{days} day" + ("s" if days > 1 else "")
            # Build full renewal keyboard with all payment options
            from config import CRYPTO_NETWORKS, FREE_TRIAL_DAYS
            active_nets = {k: v for k, v in CRYPTO_NETWORKS.items() if v.get("address")}
            renew_keyboard = [
                [InlineKeyboardButton("1 Month  $12",        callback_data="pay_1"),
                 InlineKeyboardButton("3 Months $34",        callback_data="pay_3")],
                [InlineKeyboardButton("6 Months $65 (best)", callback_data="pay_6")],
            ]
            if active_nets:
                renew_keyboard += [[InlineKeyboardButton("── 🪙 Renew via Crypto (USDT) ───────", callback_data="noop")]]
                for net_key, net_info in active_nets.items():
                    renew_keyboard += [[InlineKeyboardButton(
                        f"🪙 {net_info['label']} — USDT",
                        callback_data=f"crypto_net_{net_key}"
                    )]]
            try:
                await context.bot.send_message(
                    chat_id=uid,
                    text=(
                        f"⏰ <b>Subscription Expiring Soon!</b>\n\n"
                        f"Your CryptoTradeBot subscription expires in "
                        f"<b>{day_word}</b> on <code>{user['sub_expiry'][:10]}</code>.\n\n"
                        f"Renew now to avoid losing access and having open trades "
                        f"go unmonitored.\n\n"
                        f"Choose a payment method below:"
                    ),
                    reply_markup=InlineKeyboardMarkup(renew_keyboard),
                    parse_mode="HTML"
                )
                logger.info(f"Renewal reminder sent to uid={uid} ({day_word} left)")
            except Exception as e:
                logger.warning(f"Renewal reminder failed uid={uid}: {e}")


# ═════════════════════════════════════════════════════════════════════════════
# 8. Database backup
# ═════════════════════════════════════════════════════════════════════════════

async def run_db_backup(context):
    """Run a database backup and notify admins."""
    from backup import run_backup
    try:
        path = run_backup()
        for admin_id in ADMIN_IDS:
            try:
                await context.bot.send_message(
                    chat_id=admin_id,
                    text=f"💾 <b>Database Backup Complete</b>\n\n<code>{path}</code>",
                    parse_mode="HTML"
                )
            except Exception:
                pass
    except Exception as e:
        logger.error(f"Backup failed: {e}")
        raise


# ═════════════════════════════════════════════════════════════════════════════
# 9. Stop Loss warning before close
# ═════════════════════════════════════════════════════════════════════════════

# Track which trades have already been warned to avoid repeat messages
_sl_warned: set = set()


async def check_sl_warnings(context):
    """
    Warn users when a trade reaches 80% of its stop loss distance
    so they can intervene before it auto-closes.
    """
    from database import get_all_trading_users, get_open_trades, get_settings
    users = get_all_trading_users()
    for user in users:
        uid  = user["user_id"]
        s    = get_settings(uid)
        open_t = get_open_trades(uid)
        if not open_t:
            continue
        try:
            exch = get_exchange(user["exchange"], user["api_key"], user["api_secret"], user["api_pass"])
        except Exception:
            continue

        sl_val  = s["stop_loss"]
        sl_mode = s.get("sl_mode", "pct")

        for trade in open_t:
            trade = dict(trade)
            tid   = trade["id"]
            if tid in _sl_warned:
                continue
            try:
                ticker = fetch_ticker(exch, trade["symbol"])
                price  = ticker["last"]
                entry  = trade["entry_price"]

                if sl_mode == "pct":
                    sl_distance_pct = sl_val / 100
                    current_loss    = (entry - price) / entry if trade["side"] == "buy" else (price - entry) / entry
                    pct_to_sl       = current_loss / sl_distance_pct if sl_distance_pct > 0 else 0
                else:
                    sl_price       = sl_val
                    total_dist     = abs(entry - sl_price)
                    current_dist   = abs(price - sl_price)
                    pct_to_sl      = 1 - (current_dist / total_dist) if total_dist > 0 else 0

                if pct_to_sl >= 0.80:
                    _sl_warned.add(tid)
                    pnl_pct = ((price - entry) / entry * 100) if trade["side"] == "buy" else ((entry - price) / entry * 100)
                    await context.bot.send_message(
                        chat_id=uid,
                        text=(
                            f"⚠️ <b>Stop Loss Warning!</b>\n\n"
                            f"<b>{trade['symbol']}</b> is approaching your stop loss.\n\n"
                            f"Entry:     <code>${entry:,.6f}</code>\n"
                            f"Current:   <code>${price:,.6f}</code>\n"
                            f"Current P/L: <code>{pnl_pct:+.2f}%</code>\n"
                            f"SL proximity: <code>{pct_to_sl*100:.0f}%</code> of the way there\n\n"
                            f"The trade will close automatically when SL is hit.\n"
                            f"Use /panic to close now if you want to exit manually."
                        ),
                        parse_mode="HTML"
                    )
                    logger.info(f"SL warning sent: uid={uid} trade={tid} {trade['symbol']}")
            except Exception as e:
                logger.warning(f"SL warning check failed for trade {tid}: {e}")



# ═════════════════════════════════════════════════════════════════════════════
# 10. Arbitrage scan + Telegram notifications
# ═════════════════════════════════════════════════════════════════════════════

# Per-opportunity fingerprint tracking for arb alerts.
# Maps user_id → {fingerprint: last_sent_ts}.
# A fingerprint encodes the specific exchange pair + symbol (cross) or
# exchange + path (triangular).  This means:
#   • The SAME opportunity won't spam across back-to-back scan ticks
#   • A DIFFERENT opportunity fires immediately regardless
#   • Fingerprints expire after ARB_OPP_COOLDOWN_SECS so recurring opps re-alert
_arb_seen:             dict[int, dict[str, float]] = {}
ARB_OPP_COOLDOWN_SECS: int = 600   # 10 min per specific opportunity


def _arb_fp_cross(opp) -> str:
    return f"X:{opp.buy_exchange}>{opp.sell_exchange}:{opp.symbol}"


def _arb_fp_tri(opp) -> str:
    return f"T:{opp.exchange}:{'|'.join(opp.path)}"


def _filter_new_arb_opps(
    user_id: int,
    opps_cross: list,
    opps_tri:   list,
    now:        float,
) -> tuple[list, list]:
    """
    Return only opps whose fingerprint hasn't been notified within the cooldown
    window.  Prunes expired fingerprints to keep the dict bounded.
    """
    seen = _arb_seen.setdefault(user_id, {})
    for fp in [k for k, ts in list(seen.items()) if now - ts > ARB_OPP_COOLDOWN_SECS]:
        del seen[fp]
    from database import has_recent_arb_alert
    new_cross = [
        o for o in opps_cross
        if _arb_fp_cross(o) not in seen
        and not has_recent_arb_alert(
            user_id, _arb_fp_cross(o), ARB_OPP_COOLDOWN_SECS
        )
    ]
    new_tri = [
        o for o in opps_tri
        if _arb_fp_tri(o) not in seen
        and not has_recent_arb_alert(
            user_id, _arb_fp_tri(o), ARB_OPP_COOLDOWN_SECS
        )
    ]
    return new_cross, new_tri


async def run_arbitrage_notifications(context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Iterate every subscribed user, build their exchange pool, scan for
    arbitrage opportunities, and fire a Telegram alert when viable ones exist.

    The network-bound scan runs in a thread pool (asyncio.to_thread) so it
    does not block the async event loop.
    """
    from database import get_all_subscribed_users
    subscribed = get_all_subscribed_users()
    if not subscribed:
        return

    for user in subscribed:
        user_id = user["user_id"] if isinstance(user, dict) else int(user)
        try:
            await _run_arb_for_user(context, user_id)
        except Exception as e:
            logger.warning(f"[ARB] User {user_id} arb scan error: {e}")


async def _run_arb_for_user(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> None:
    """
    Background arb scan for one user.

    New-opportunity model: each distinct opportunity (exchange+pair fingerprint)
    has its own 10-min cooldown so:
    • A brand-new opportunity notifies immediately even if another just fired
    • The same stale opportunity doesn't spam every 3-min scan tick
    • A previously seen opportunity re-alerts after ARB_OPP_COOLDOWN_SECS (10 min)
    """
    from database import get_stored_exchanges, get_exchange_creds, get_settings
    from exchange import get_exchange as _get_exchange

    now = time.time()

    # ── User preferences ──────────────────────────────────────────────────────
    settings = get_settings(user_id)
    if not settings.get("arb_enabled", 1):
        return
    if not settings.get("arb_alerts", 1):
        return

    # ── Exchange credentials ──────────────────────────────────────────────────
    stored = get_stored_exchanges(user_id)
    if not stored:
        return

    exchanges: dict = {}
    for ex_id in stored:
        try:
            creds = get_exchange_creds(user_id, ex_id)
            if not creds:
                continue
            import time as _time
            from database import record_arb_exchange_health
            started = _time.perf_counter()
            exchanges[ex_id] = _get_exchange(
                ex_id,
                creds.get("api_key",    ""),
                creds.get("api_secret", ""),
                creds.get("api_pass",   ""),
            )
            try:
                exchanges[ex_id].fetch_status()
            except Exception:
                pass
            latency_ms = (_time.perf_counter() - started) * 1000.0
            record_arb_exchange_health(ex_id, True, latency_ms, "reachable")
        except Exception as e:
            try:
                from database import record_arb_exchange_health
                record_arb_exchange_health(ex_id, False, 0.0, str(e))
            except Exception:
                pass
            logger.debug(f"[ARB] Could not build {ex_id} uid={user_id}: {e}")

    if not exchanges:
        return

    # ── Resolve user-selected symbols ─────────────────────────────────────────
    import json as _json
    user_symbols = None
    raw_syms = settings.get("arb_symbols")
    if raw_syms:
        try:
            parsed = _json.loads(raw_syms)
            user_symbols = parsed if isinstance(parsed, list) and parsed else None
        except Exception:
            pass

    # ── Blocking scan off the event loop ─────────────────────────────────────
    arb_amount = float(settings.get("arb_trade_amount_usdt", 1000.0))
    try:
        result = await asyncio.to_thread(run_arbitrage_scan, exchanges, arb_amount, user_symbols)
    except Exception as e:
        logger.error(f"[ARB] Scan thread crashed uid={user_id}: {e}", exc_info=True)
        await report_error_to_admin(context, e, f"arb_background_scan uid={user_id}")
        return

    # ── Surface exchange-wide scan errors to admin ────────────────────────────
    scan_errors   = result.get("scan_errors", [])
    exchange_wide = [e for e in scan_errors if e.symbol in ("cross_exchange", "triangular")]
    if exchange_wide:
        summary = "; ".join(f"{e.exchange}: {e.error}" for e in exchange_wide[:3])
        logger.warning(f"[ARB] Exchange-wide errors uid={user_id}: {summary}")
        await report_error_to_admin(context, Exception(summary), f"arb_scan uid={user_id}")
    elif scan_errors:
        logger.warning(
            f"[ARB] {len(scan_errors)} symbol errors uid={user_id}: "
            + "; ".join(f"{e.exchange}/{e.symbol}" for e in scan_errors[:5])
        )

    if result["viable_count"] == 0:
        return

    # ── Filter to only NEW (unseen/expired) opportunities ────────────────────
    min_profit = float(settings.get("arb_min_profit_pct", 0.3))
    all_cross_viable = [
        o for o in result["cross_exchange"]
        if o.viable and o.net_profit_pct >= min_profit
    ]
    all_tri_viable = [
        o for o in result["triangular"]
        if o.viable and o.net_profit_pct >= min_profit
    ]
    new_cross, new_tri = _filter_new_arb_opps(user_id, all_cross_viable, all_tri_viable, now)

    if not new_cross and not new_tri:
        return   # all current opps were already notified recently

    # ── Stamp fingerprints BEFORE sending ─────────────────────────────────────
    seen = _arb_seen.setdefault(user_id, {})
    for o in new_cross:
        seen[_arb_fp_cross(o)] = now
    for o in new_tri:
        seen[_arb_fp_tri(o)] = now

    # ── Build notification ────────────────────────────────────────────────────
    total_new = len(new_cross) + len(new_tri)
    lines: list[str] = [f"⚡ *{total_new} New Arbitrage Opportunity(ies) Found!*\n"]

    if new_cross:
        lines.append(f"📊 *Cross-Exchange ({len(new_cross)}):*")
        for opp in new_cross[:4]:
            lines.append(opp.summary())

    if new_tri:
        lines.append(f"🔺 *Triangular ({len(new_tri)}):*")
        for opp in new_tri[:4]:
            lines.append(opp.summary())

    lines.append(
        f"\n💡 _Estimates based on ${arb_amount:,.2f} notional, all fees included._\n"
        "⚠️ _Cross-exchange arb requires pre-funded balances on both sides._\n"
        "👉 /arbitrage to scan on-demand, change tokens, or adjust settings."
    )

    try:
        await context.bot.send_message(
            chat_id=user_id,
            text="\n".join(lines),
            parse_mode="Markdown",
        )
        from database import record_arb_alert
        for opp in new_cross:
            record_arb_alert(
                user_id,
                _arb_fp_cross(opp),
                "cross",
                opp.symbol,
                opp.net_profit_pct,
                {"buy": opp.buy_exchange, "sell": opp.sell_exchange},
            )
        for opp in new_tri:
            record_arb_alert(
                user_id,
                _arb_fp_tri(opp),
                "triangular",
                "|".join(opp.path),
                opp.net_profit_pct,
                {"exchange": opp.exchange, "path": opp.path},
            )
        logger.info(f"[ARB] Notified uid={user_id}: {total_new} new opportunities "
                    f"({len(new_cross)} cross, {len(new_tri)} tri)")
    except Exception as e:
        logger.warning(f"[ARB] Failed to send alert to uid={user_id}: {e}")
        # Revert fingerprints so they re-attempt next tick
        for o in new_cross:
            seen.pop(_arb_fp_cross(o), None)
        for o in new_tri:
            seen.pop(_arb_fp_tri(o), None)



# ── TV Webhook queue ──────────────────────────────────────────────────────────
_tv_trade_queue: asyncio.Queue = asyncio.Queue()

async def drain_tv_queue(context):
    """Process all pending TradingView webhook-triggered trades."""
    while not _tv_trade_queue.empty():
        try:
            job = _tv_trade_queue.get_nowait()
        except Exception:
            break
        try:
            await _execute_tv_trade(context, job)
        except Exception as e:
            logger.error(f"[TV] Execute error uid={job.get('user_id')}: {e}", exc_info=True)
            await report_error_to_admin(context, e, f"tv_trade uid={job.get('user_id')}")

async def _execute_tv_trade(context, job: dict):
    from database import log_webhook, write_audit, get_open_trades, close_trade
    user_id  = job["user_id"]
    action   = job["action"]
    symbol   = job["symbol"]
    amount   = job.get("amount", 0)
    exchange = job["exchange_obj"]
    token    = job["token"]

    try:
        if action == "buy":
            from database import get_settings
            from trading_safety import trade_safety_error
            settings = get_settings(user_id)
            safety_error = trade_safety_error(
                settings,
                [dict(t) for t in get_open_trades(user_id)],
                symbol,
                amount,
            )
            if safety_error:
                log_webhook(user_id, token, str(job), action, symbol, "blocked", safety_error)
                await context.bot.send_message(
                    chat_id=user_id,
                    text=f"🛑 <b>TradingView trade blocked</b>\n\n{safety_error}",
                    parse_mode="HTML",
                )
                return
            from trading_safety import live_portfolio_drawdown_error
            drawdown_error = live_portfolio_drawdown_error(settings, user_id, exchange)
            if drawdown_error:
                log_webhook(user_id, token, str(job), action, symbol, "blocked", drawdown_error)
                await context.bot.send_message(
                    chat_id=user_id,
                    text=f"🛑 <b>TradingView trade blocked</b>\n\n{drawdown_error}",
                    parse_mode="HTML",
                )
                return
            order = await asyncio.to_thread(
                __import__("exchange").place_market_order, exchange, symbol, "buy", amount
            )
            log_webhook(user_id, token, str(job), action, symbol, "executed",
                        f"order {order.get('id')}")
            write_audit(user_id, "webhook_trigger",
                        {"action": action, "symbol": symbol, "order_id": order.get("id")})
            await context.bot.send_message(
                chat_id=user_id,
                text=f"⚡ <b>TradingView BUY executed</b>\n"
                     f"Symbol: <code>{symbol}</code>\n"
                     f"Amount: <code>${amount:.2f}</code>\n"
                     f"Order: <code>{order.get('id')}</code>",
                parse_mode="HTML"
            )
        elif action in ("sell", "close"):
            open_t = [dict(t) for t in get_open_trades(user_id) if dict(t)["symbol"] == symbol]
            for t in open_t:
                ticker = await asyncio.to_thread(
                    __import__("exchange").fetch_ticker, exchange, symbol
                )
                price   = ticker["last"]
                qty     = t["amount"] / t["entry_price"]
                await asyncio.to_thread(exchange.create_market_sell_order, symbol, qty)
                pnl_pct = (price - t["entry_price"]) / t["entry_price"]
                pnl     = t["amount"] * pnl_pct
                close_trade(t["id"], price, pnl, pnl_pct * 100)
                write_audit(user_id, "webhook_trigger",
                            {"action": "sell", "symbol": symbol, "trade_id": t["id"]})
            log_webhook(user_id, token, str(job), action, symbol, "executed",
                        f"closed {len(open_t)} trade(s)")
            await context.bot.send_message(
                chat_id=user_id,
                text=f"⚡ <b>TradingView SELL executed</b> — closed {len(open_t)} position(s) on <code>{symbol}</code>",
                parse_mode="HTML"
            )
    except Exception as e:
        log_webhook(user_id, token, str(job), action, symbol, "error", str(e))
        if isinstance(e, AmbiguousOrderSubmission):
            failure_text = (
                f"⚠️ <b>TradingView order outcome unknown</b>\n\n"
                f"Check exchange history for client ID "
                f"<code>{e.client_order_id}</code> before retrying this alert."
            )
        else:
            failure_text = (
                f"❌ <b>TradingView webhook error</b>\n\n"
                f"Action <code>{action.upper()}</code> on <code>{symbol}</code> failed. "
                f"Check your exchange connection and balance."
            )
        await context.bot.send_message(
            chat_id=user_id,
            text=failure_text,
            parse_mode="HTML"
        )
        raise


# ── DCA orders ────────────────────────────────────────────────────────────────

async def run_dca_orders(context):
    from database import get_due_dca_plans, update_dca_after_run, set_dca_status, write_audit
    from exchange import get_exchange, place_market_order

    plans = await asyncio.to_thread(get_due_dca_plans)
    for plan in plans:
        user_id = plan["user_id"]
        try:
            from database import get_settings, get_open_trades
            from trading_safety import trade_safety_error
            plan_settings = get_settings(user_id)
            safety_error = trade_safety_error(
                plan_settings,
                [dict(t) for t in get_open_trades(user_id)],
                plan["symbol"],
                plan["amount_usdt"],
            )
            if safety_error:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=f"🛑 <b>DCA blocked</b>\n\n{safety_error}",
                    parse_mode="HTML",
                )
                continue
            exch = get_exchange(
                plan["exchange_id"],
                plan["api_key"], plan["api_secret"], plan.get("api_pass", "")
            )
            from trading_safety import live_portfolio_drawdown_error
            drawdown_error = live_portfolio_drawdown_error(plan_settings, user_id, exch)
            if drawdown_error:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=f"🛑 <b>DCA blocked</b>\n\n{drawdown_error}",
                    parse_mode="HTML",
                )
                continue
            # Check price ceiling
            if plan["price_ceiling"]:
                ticker = await asyncio.to_thread(fetch_ticker, exch, plan["symbol"])
                if ticker["last"] > plan["price_ceiling"]:
                    await context.bot.send_message(
                        chat_id=user_id,
                        text=f"🔄 <b>DCA Skipped</b> — {plan['symbol']} is above your price ceiling "
                             f"(${plan['price_ceiling']:.2f}). Will retry next interval.",
                        parse_mode="HTML"
                    )
                    await asyncio.to_thread(
                        update_dca_after_run, plan["id"], 0.0, 0.0
                    )
                    continue

            order = await asyncio.to_thread(
                place_market_order, exch, plan["symbol"], "buy", plan["amount_usdt"]
            )
            qty = float(order.get("filled") or order.get("amount") or 0)
            await asyncio.to_thread(
                update_dca_after_run, plan["id"], plan["amount_usdt"], qty
            )
            write_audit(user_id, "dca_buy", {
                "symbol": plan["symbol"], "amount": plan["amount_usdt"],
                "qty": qty, "order_id": order.get("id"), "run": plan["runs_completed"] + 1
            })
            await context.bot.send_message(
                chat_id=user_id,
                text=f"🔄 <b>DCA Buy Executed</b>\n"
                     f"Symbol: <code>{plan['symbol']}</code>\n"
                     f"Amount: <code>${plan['amount_usdt']:.2f}</code>\n"
                     f"Qty: <code>{qty:.6f}</code>\n"
                     f"Run #{plan['runs_completed'] + 1}",
                parse_mode="HTML"
            )
        except Exception as e:
            logger.error(f"[DCA] Plan {plan['id']} uid={user_id}: {e}", exc_info=True)
            await report_error_to_admin(context, e, f"dca_plan {plan['id']}")
            if isinstance(e, AmbiguousOrderSubmission):
                await asyncio.to_thread(
                    set_dca_status, user_id, plan["id"], "paused"
                )
                user_message = (
                    f"⚠️ <b>DCA plan paused</b> — order outcome is unknown for "
                    f"<code>{plan['symbol']}</code>.\n\n"
                    f"Check exchange order history for client ID "
                    f"<code>{e.client_order_id}</code> before resuming the plan."
                )
            else:
                user_message = (
                    f"⚠️ <b>DCA Error</b> — <code>{plan['symbol']}</code>\n\n"
                    "The scheduled buy could not be placed. Check your exchange connection "
                    "and balance, then use /dca to review your plan."
                )
            await context.bot.send_message(
                chat_id=user_id,
                text=user_message,
                parse_mode="HTML"
            )


# ── Grid monitor ──────────────────────────────────────────────────────────────

async def run_grid_monitor(context):
    from database import (get_active_grids, get_grid_orders, update_grid_order_status,
                           add_grid_order, update_grid_profit, get_exchange_creds, write_audit)
    from exchange import get_exchange, place_limit_order

    grids = await asyncio.to_thread(get_active_grids)
    for grid in grids:
        user_id = grid["user_id"]
        try:
            from database import get_settings
            from trading_safety import trade_safety_error
            grid_settings = get_settings(user_id)
            safety_error = trade_safety_error(
                grid_settings,
                [dict(t) for t in get_open_trades(user_id)],
                grid["symbol"],
                grid["total_usdt"] / grid["grid_levels"],
            )
            if safety_error:
                continue
            creds = await asyncio.to_thread(get_exchange_creds, user_id, grid["exchange_id"])
            if not creds:
                continue
            exch   = get_exchange(grid["exchange_id"], creds["api_key"],
                                  creds["api_secret"], creds.get("api_pass", ""))
            from trading_safety import live_portfolio_drawdown_error
            drawdown_error = live_portfolio_drawdown_error(grid_settings, user_id, exch)
            if drawdown_error:
                logger.warning("[GRID] Blocking plan %s uid=%s: %s", grid["id"], user_id, drawdown_error)
                continue
            orders = await asyncio.to_thread(get_grid_orders, grid["id"])
            spacing   = grid["grid_spacing"]
            usdt_per  = grid["total_usdt"] / grid["grid_levels"]

            for go in orders:
                if go["status"] != "open":
                    continue
                try:
                    fetched = await asyncio.to_thread(exch.fetch_order, go["order_id"], grid["symbol"])
                    if fetched["status"] in ("closed", "filled"):
                        await asyncio.to_thread(update_grid_order_status, go["id"], "filled")
                        fill_price = float(fetched.get("average") or fetched.get("price") or go["price"])
                        # Place counter-order one level away
                        if go["side"] == "buy":
                            counter_price = fill_price + spacing
                            counter_side  = "sell"
                            profit_delta  = 0.0
                        else:
                            counter_price = fill_price - spacing
                            counter_side  = "buy"
                            profit_delta  = spacing * go["amount"]
                            await asyncio.to_thread(update_grid_profit, grid["id"], profit_delta)

                        qty    = usdt_per / counter_price if counter_side == "buy" else go["amount"]
                        new_o  = await asyncio.to_thread(
                            place_limit_order, exch, grid["symbol"], counter_side, qty, counter_price
                        )
                        await asyncio.to_thread(
                            add_grid_order, grid["id"], new_o["id"], counter_side, counter_price, qty
                        )
                        write_audit(user_id, "grid_fill", {
                            "plan_id": grid["id"], "filled_side": go["side"],
                            "fill_price": fill_price, "counter_order": new_o.get("id")
                        })
                        await context.bot.send_message(
                            chat_id=user_id,
                            text=f"🔲 <b>Grid Fill</b> — {grid['symbol']}\n"
                                 f"  {go['side'].upper()} filled @ <code>${fill_price:.4f}</code>\n"
                                 f"  Placed {counter_side.upper()} @ <code>${counter_price:.4f}</code>",
                            parse_mode="HTML"
                        )
                except Exception as e:
                    logger.debug(f"[GRID] order check {go['order_id']}: {e}")

        except Exception as e:
            logger.error(f"[GRID] plan {grid['id']} uid={user_id}: {e}", exc_info=True)


# ── Smart orders monitor ──────────────────────────────────────────────────────

async def run_smart_orders(context):
    from smart_orders import (
        get_active_smart_orders, twap_slice_due, twap_completed,
        execute_twap_slice, update_smart_order_status, get_smart_order,
        check_iceberg_fill, place_iceberg_chunk, iceberg_remaining,
        get_iceberg_visible_amount, check_oco_fills, cancel_all_smart_order_legs,
        get_smart_order_legs,
    )
    from database import get_exchange_creds, write_audit
    from exchange import get_exchange
    import json as _json

    orders = await asyncio.to_thread(get_active_smart_orders)
    for order in orders:
        uid  = order["user_id"]
        otype = order["type"]
        try:
            from database import get_settings
            from trading_safety import trade_safety_error
            order_settings = get_settings(uid)
            safety_error = trade_safety_error(
                order_settings,
                [dict(t) for t in get_open_trades(uid)],
                order["symbol"],
                float(order["total_usdt"]),
            )
            if safety_error:
                continue
            creds = await asyncio.to_thread(get_exchange_creds, uid, order["exchange_id"])
            if not creds:
                continue
            exch   = get_exchange(order["exchange_id"], creds["api_key"],
                                  creds["api_secret"], creds.get("api_pass", ""))
            from trading_safety import live_portfolio_drawdown_error
            drawdown_error = live_portfolio_drawdown_error(order_settings, uid, exch)
            if drawdown_error:
                logger.warning("[SMART] Blocking order %s uid=%s: %s", order["id"], uid, drawdown_error)
                continue
            params = _json.loads(order["params"])

            if otype == "twap":
                if twap_completed(order):
                    update_smart_order_status(order["id"], "completed")
                    await context.bot.send_message(
                        chat_id=uid, parse_mode="HTML",
                        text=f"✅ <b>TWAP Completed</b> — {order['symbol']} "
                             f"({order['slices_done']}/{params['slices']} slices)"
                    )
                    continue
                if twap_slice_due(order):
                    slice_usdt = order["total_usdt"] / params["slices"]
                    o = await asyncio.to_thread(
                        execute_twap_slice, exch, order["symbol"], order["side"], slice_usdt
                    )
                    new_done = order["slices_done"] + 1
                    update_smart_order_status(order["id"], "active", new_done)
                    write_audit(uid, "twap_slice", {
                        "order_id": order["id"], "slice": new_done,
                        "ccxt_id": o.get("id")
                    })
                    await context.bot.send_message(
                        chat_id=uid, parse_mode="HTML",
                        text=f"⏱ <b>TWAP Slice {new_done}/{params['slices']}</b> — "
                             f"{order['side'].upper()} <code>{order['symbol']}</code> "
                             f"${slice_usdt:.2f}"
                    )

            elif otype == "iceberg":
                legs = get_smart_order_legs(order["id"])
                open_legs = [l for l in legs if l["status"] == "open"]
                if not open_legs:
                    remaining = iceberg_remaining(order)
                    if remaining < 1.0:
                        update_smart_order_status(order["id"], "completed")
                        await context.bot.send_message(
                            chat_id=uid, parse_mode="HTML",
                            text=f"✅ <b>Iceberg Completed</b> — {order['symbol']}"
                        )
                        continue
                    ticker = await asyncio.to_thread(fetch_ticker, exch, order["symbol"])
                    price  = ticker["last"]
                    chunk  = min(get_iceberg_visible_amount(order), remaining)
                    new_o  = await asyncio.to_thread(
                        place_iceberg_chunk, exch, order["symbol"], order["side"], chunk, price
                    )
                    from smart_orders import add_smart_order_leg
                    add_smart_order_leg(order["id"], new_o["id"], order["side"], price,
                                        chunk / price, "open")
                    new_done = order["slices_done"] + 1
                    update_smart_order_status(order["id"], "active", new_done)
                else:
                    for leg in open_legs:
                        filled = await asyncio.to_thread(
                            check_iceberg_fill, exch, order["symbol"], leg["order_id"]
                        )
                        if filled:
                            from smart_orders import update_leg_status
                            update_leg_status(leg["id"], "filled")
                            write_audit(uid, "iceberg_fill", {"order_id": leg["order_id"]})

            elif otype == "oco":
                result = await asyncio.to_thread(
                    check_oco_fills, exch, order["symbol"], order["id"]
                )
                if result:
                    update_smart_order_status(order["id"], "completed")
                    write_audit(uid, "oco_filled", {"leg": result, "symbol": order["symbol"]})
                    await context.bot.send_message(
                        chat_id=uid, parse_mode="HTML",
                        text=f"✅ <b>OCO {result.upper()} hit</b> — {order['symbol']}\n"
                             f"The {'take-profit' if result == 'tp' else 'stop-loss'} "
                             f"leg was filled and the other order cancelled."
                    )

        except Exception as e:
            logger.error(f"[SMART] order {order['id']} uid={uid}: {e}", exc_info=True)
            if isinstance(e, AmbiguousOrderSubmission):
                update_smart_order_status(
                    order["id"], "paused", order.get("slices_done", 0)
                )
                await context.bot.send_message(
                    chat_id=uid,
                    parse_mode="HTML",
                    text=(
                        f"⚠️ <b>{otype.upper()} paused</b> — order outcome is unknown "
                        f"for <code>{order['symbol']}</code>.\n\n"
                        f"Check exchange history for client ID "
                        f"<code>{e.client_order_id}</code> before resuming."
                    ),
                )


# ── Paper trade TP/SL monitor ─────────────────────────────────────────────────

async def run_paper_monitor(context):
    from database import (get_settings, close_paper_trade, update_paper_balance,
                           get_paper_balance, write_audit)

    with __import__("database").get_conn() as conn:
        rows = conn.execute("""
            SELECT pt.*, s.take_profit, s.stop_loss, s.tp_mode, s.sl_mode
            FROM paper_trades pt
            JOIN user_settings s ON pt.user_id = s.user_id
            WHERE pt.status='open'
        """).fetchall()

    for row in rows:
        t = dict(row)
        uid  = t["user_id"]
        s    = get_settings(uid)
        if not s.get("paper_mode"):
            continue
        try:
            exch_id = __import__("database").get_user(uid)
            if not exch_id or not exch_id.get("exchange"):
                continue
            creds = await asyncio.to_thread(
                __import__("database").get_exchange_creds, uid, exch_id["exchange"]
            )
            if not creds:
                continue
            from exchange import get_exchange, fetch_ticker
            exch   = get_exchange(exch_id["exchange"], creds["api_key"],
                                  creds["api_secret"], creds.get("api_pass", ""))
            ticker = await asyncio.to_thread(fetch_ticker, exch, t["symbol"])
            price  = ticker["last"]
            entry  = t["entry_price"]
            tp_val = t["take_profit"]
            sl_val = t["stop_loss"]
            tp_mode = t.get("tp_mode", "pct")
            sl_mode = t.get("sl_mode", "pct")

            tp_price = entry * (1 + tp_val / 100) if tp_mode == "pct" else tp_val
            sl_price = entry * (1 - sl_val / 100) if sl_mode == "pct" else sl_val

            reason = None
            exit_p = price
            if price >= tp_price:
                reason, exit_p = "tp", tp_price
            elif price <= sl_price:
                reason, exit_p = "sl", sl_price

            if reason:
                pnl_pct  = (exit_p - entry) / entry
                qty      = t["amount"] / entry
                pnl_usdt = qty * (exit_p - entry)
                await asyncio.to_thread(close_paper_trade, t["id"], exit_p,
                                        pnl_usdt, pnl_pct * 100, reason)
                new_bal = get_paper_balance(uid) + pnl_usdt
                await asyncio.to_thread(update_paper_balance, uid, new_bal)
                write_audit(uid, "paper_trade_close", {
                    "symbol": t["symbol"], "reason": reason,
                    "entry": entry, "exit": exit_p, "pnl": pnl_usdt
                })
                icon = "✅" if reason == "tp" else "🛑"
                await context.bot.send_message(
                    chat_id=uid, parse_mode="HTML",
                    text=f"{icon} <b>Paper Trade Closed</b> — {t['symbol']}\n"
                         f"  Reason: <code>{'Take Profit' if reason == 'tp' else 'Stop Loss'}</code>\n"
                         f"  Entry:  <code>${entry:.4f}</code>\n"
                         f"  Exit:   <code>${exit_p:.4f}</code>\n"
                         f"  PnL:    <code>${pnl_usdt:+.4f} ({pnl_pct*100:+.2f}%)</code>\n"
                         f"  Balance: <code>${new_bal:.2f}</code>"
                )
        except Exception as e:
            logger.debug(f"[PAPER] trade {t['id']}: {e}")
