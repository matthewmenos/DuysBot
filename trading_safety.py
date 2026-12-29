"""Central safety checks for live order placement."""

import logging
import math
from datetime import datetime, timezone

from config import GLOBAL_TRADING_ENABLED
from database import get_global_trading_paused

logger = logging.getLogger(__name__)


def live_risk_configuration_error(
    settings: dict, *, require_live_confirmation: bool = True
) -> str | None:
    """Require user-selected risk limits before permitting live orders."""
    required_limits = (
        ("risk_pct_per_trade", "risk per trade"),
        ("max_total_exposure_usdt", "maximum total exposure"),
        ("max_symbol_exposure_usdt", "maximum per-symbol exposure"),
        ("max_daily_drawdown_pct", "maximum daily drawdown"),
        ("max_peak_drawdown_pct", "maximum peak drawdown"),
    )
    missing = []
    for key, label in required_limits:
        try:
            value = float(settings.get(key, 0) or 0)
        except (TypeError, ValueError):
            missing.append(label)
            continue
        if not math.isfinite(value) or value <= 0:
            missing.append(label)
    if missing:
        return (
            "Set a positive value for "
            + ", ".join(missing)
            + " in /settings before live trading. A value of 0 disables that limit."
        )
    if (
        settings.get("trade_mode", "auto") == "auto"
        and not bool(settings.get("confirm_trades", 0))
    ):
        return (
            "Enable trade confirmations in /settings before starting live Auto mode. "
            "You will be asked to approve each proposed trade."
        )
    if require_live_confirmation and not bool(settings.get("live_trading_confirmed", 0)):
        return "Explicitly confirm live mode in /settings before placing real orders."
    return None


def trade_safety_error(settings: dict, open_trades: list, symbol: str,
                       amount_usdt: float, *, allow_paper: bool = False) -> str | None:
    """Return a reason when a live trade must be blocked, otherwise None."""
    if bool(settings.get("paper_mode", 0)):
        return None if allow_paper else "paper mode is enabled; this order type is not simulated"
    if not GLOBAL_TRADING_ENABLED:
        return "global trading kill switch is enabled"
    try:
        if get_global_trading_paused():
            return "global trading kill switch is enabled"
    except Exception:
        return "global trading kill switch status is unavailable"
    if bool(settings.get("trading_kill_switch", 0)):
        return "per-user trading kill switch is enabled"

    configuration_error = live_risk_configuration_error(settings)
    if configuration_error:
        return configuration_error

    try:
        amount = float(amount_usdt)
    except (TypeError, ValueError):
        return "trade amount must be a positive finite number"
    if not math.isfinite(amount) or amount <= 0:
        return "trade amount must be a positive finite number"

    active_trades = [
        trade
        for trade in open_trades
        if str(trade.get("status", "open")).lower() != "closed"
    ]
    try:
        open_amounts = [float(trade.get("amount", 0) or 0) for trade in active_trades]
    except (TypeError, ValueError):
        return "an open position has an invalid exposure amount"
    if any(not math.isfinite(value) or value <= 0 for value in open_amounts):
        return "an open position has an invalid exposure amount"
    exposure = sum(open_amounts)

    max_total = float(settings.get("max_total_exposure_usdt", 0) or 0)
    if max_total > 0 and exposure + amount > max_total:
        return (
            f"total exposure limit reached "
            f"(current ${exposure:.2f}, proposed ${amount:.2f}, limit ${max_total:.2f})"
        )

    symbol_exposure = sum(
        amount
        for trade, amount in zip(active_trades, open_amounts)
        if trade.get("symbol") == symbol
    )
    if not math.isfinite(symbol_exposure):
        return f"{symbol} has an invalid exposure amount"
    max_symbol = float(settings.get("max_symbol_exposure_usdt", 0) or 0)
    if max_symbol > 0 and symbol_exposure + amount > max_symbol:
        return (
            f"{symbol} exposure limit reached "
            f"(current ${symbol_exposure:.2f}, proposed ${amount:.2f}, limit ${max_symbol:.2f})"
        )
    return None


def calculate_risk_position_usdt(equity_usdt: float, risk_pct: float,
                                  entry_price: float, stop_price: float,
                                  minimum_usdt: float = 1.0,
                                  maximum_usdt: float = 1_000_000.0) -> float:
    """Size a position by account risk and distance to stop."""
    equity = float(equity_usdt)
    risk = float(risk_pct)
    entry = float(entry_price)
    stop = float(stop_price)
    if equity <= 0 or risk <= 0 or entry <= 0 or stop <= 0:
        return 0.0
    risk_distance_pct = abs(entry - stop) / entry
    if risk_distance_pct <= 0:
        return 0.0
    sized = equity * (risk / 100.0) / risk_distance_pct
    return round(max(float(minimum_usdt), min(float(maximum_usdt), sized)), 8)


def validate_spot_market(exchange, symbol: str) -> str | None:
    """Reject unsupported spot or malformed market states."""
    if "/" not in symbol:
        return f"{symbol} is not in exchange base/quote format"
    try:
        market = exchange.market(symbol)
    except Exception:
        return f"{symbol} is not available on {exchange.id}"
    if market.get("spot") is False or market.get("type") not in (None, "spot"):
        return f"{symbol} is not a spot market"
    if market.get("active") is False:
        return f"{symbol} is inactive"
    return None


def portfolio_drawdown_error(settings: dict, closed_trades: list,
                              equity_usdt: float) -> str | None:
    """Block new live entries when daily or peak portfolio drawdown is exceeded."""
    equity = float(equity_usdt)
    if equity <= 0:
        return None

    max_daily = float(settings.get("max_daily_drawdown_pct", 0) or 0)
    max_peak = float(settings.get("max_peak_drawdown_pct", 0) or 0)

    today = datetime.now(timezone.utc).date().isoformat()
    daily_pnl = sum(
        float(t.get("pnl", 0) or 0)
        for t in closed_trades
        if str(t.get("closed_at") or "")[:10] == today
    )
    if max_daily > 0:
        daily_loss_pct = max(0.0, -daily_pnl / equity * 100.0)
        if daily_loss_pct >= max_daily:
            return f"daily drawdown limit reached ({daily_loss_pct:.2f}% of ${equity:.2f})"

    if max_peak > 0 and closed_trades:
        peak = equity
        running = equity
        max_drawdown = 0.0
        for trade in sorted(closed_trades, key=lambda t: str(t.get("closed_at") or "")):
            running -= float(trade.get("pnl", 0) or 0)
            peak = max(peak, running)
            if peak > 0:
                max_drawdown = max(max_drawdown, (peak - running) / peak * 100.0)
        if max_drawdown >= max_peak:
            return f"peak drawdown limit reached ({max_drawdown:.2f}%)"
    return None


def live_portfolio_drawdown_error(settings: dict, user_id: int, exchange) -> str | None:
    """Fail closed if live portfolio drawdown cannot be checked."""
    if bool(settings.get("paper_mode", 0)):
        return None
    try:
        from database import get_full_trade_history
        from exchange import fetch_usdt_balance

        balance = fetch_usdt_balance(exchange)
        if not math.isfinite(float(balance)) or balance <= 0:
            return "USDT balance is unavailable; live order blocked because drawdown cannot be checked"
        closed_trades = get_full_trade_history(user_id, 365)
        return portfolio_drawdown_error(
            settings, [dict(trade) for trade in closed_trades], balance
        )
    except Exception:
        logger.exception("Could not verify live portfolio drawdown for user %s", user_id)
        return "Portfolio drawdown status is unavailable; live order blocked"


def estimate_pre_trade_cost(exchange, symbol: str, amount_usdt: float,
                             taker_fee_pct: float = 0.10,
                             slippage_pct: float = 0.05) -> dict:
    """Estimate spread, fees, and slippage for a pre-trade preview."""
    amount = float(amount_usdt)
    spread_pct = 0.0
    try:
        order_book = exchange.fetch_order_book(symbol, limit=5)
        bid = float(order_book["bids"][0][0]) if order_book.get("bids") else 0.0
        ask = float(order_book["asks"][0][0]) if order_book.get("asks") else 0.0
        if bid > 0 and ask > 0:
            spread_pct = ((ask - bid) / ((ask + bid) / 2.0)) * 100.0
    except Exception:
        pass

    fee_pct = max(0.0, float(taker_fee_pct)) * 2.0
    slippage = max(0.0, float(slippage_pct))
    gross_cost_pct = spread_pct + fee_pct + slippage
    gross_cost_usdt = amount * gross_cost_pct / 100.0
    return {
        "spread_pct": round(spread_pct, 4),
        "fee_pct": round(fee_pct, 4),
        "slippage_pct": round(slippage, 4),
        "total_cost_pct": round(gross_cost_pct, 4),
        "estimated_cost_usdt": round(gross_cost_usdt, 8),
    }
