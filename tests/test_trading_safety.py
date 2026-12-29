import os
from datetime import datetime, timezone

os.environ.setdefault("ENCRYPTION_KEY", "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")

import trading_safety


def live_settings(**overrides):
    settings = {
        "risk_pct_per_trade": 1.0,
        "max_total_exposure_usdt": 1000.0,
        "max_symbol_exposure_usdt": 300.0,
        "max_daily_drawdown_pct": 5.0,
        "max_peak_drawdown_pct": 10.0,
        "trade_mode": "manual",
        "confirm_trades": 1,
        "live_trading_confirmed": 1,
    }
    settings.update(overrides)
    return settings


def test_live_drawdown_guard_fails_closed_when_balance_unavailable(monkeypatch):
    import exchange

    monkeypatch.setattr(exchange, "fetch_usdt_balance", lambda _exchange: 0.0)
    error = trading_safety.live_portfolio_drawdown_error(
        live_settings(), 7, object()
    )
    assert "balance is unavailable" in error


def test_live_drawdown_guard_blocks_at_daily_limit(monkeypatch):
    import database
    import exchange

    monkeypatch.setattr(exchange, "fetch_usdt_balance", lambda _exchange: 100.0)
    monkeypatch.setattr(
        database,
        "get_full_trade_history",
        lambda _user_id, _days: [
            {"pnl": -5.0, "closed_at": datetime.now(timezone.utc).date().isoformat()}
        ],
    )
    error = trading_safety.live_portfolio_drawdown_error(
        live_settings(max_daily_drawdown_pct=4.0), 7, object()
    )
    assert "daily drawdown limit reached" in error


def test_risk_position_sizing():
    sized = trading_safety.calculate_risk_position_usdt(
        1000.0, 1.0, 100.0, 99.0
    )
    assert sized == 1000.0


def test_risk_position_sizing_zero_distance():
    sized = trading_safety.calculate_risk_position_usdt(
        1000.0, 1.0, 100.0, 100.0
    )
    assert sized == 0.0


def test_pre_trade_cost_estimate():
    class FakeExchange:
        id = "fake"

        def fetch_order_book(self, symbol, limit=5):
            return {"bids": [[99.0, 1.0]], "asks": [[101.0, 1.0]]}

    cost = trading_safety.estimate_pre_trade_cost(
        FakeExchange(), "BTC/USDT", 100.0
    )
    assert cost["spread_pct"] > 1.0
    assert cost["estimated_cost_usdt"] > 0


def test_global_kill_switch_blocks_live_trade(monkeypatch):
    monkeypatch.setattr(trading_safety, "GLOBAL_TRADING_ENABLED", False)
    error = trading_safety.trade_safety_error(
        {}, [], "BTC/USDT", 10.0
    )
    assert "global trading" in error


def test_per_user_kill_switch_blocks_live_trade(monkeypatch):
    monkeypatch.setattr(trading_safety, "GLOBAL_TRADING_ENABLED", True)
    monkeypatch.setattr(trading_safety, "get_global_trading_paused", lambda: False)
    error = trading_safety.trade_safety_error(
        {"trading_kill_switch": 1}, [], "BTC/USDT", 10.0
    )
    assert "per-user" in error


def test_paper_trading_bypasses_live_kill_switches(monkeypatch):
    monkeypatch.setattr(trading_safety, "GLOBAL_TRADING_ENABLED", False)
    error = trading_safety.trade_safety_error(
        {"paper_mode": 1, "trading_kill_switch": 1},
        [],
        "BTC/USDT",
        10.0,
        allow_paper=True,
    )
    assert error is None


def test_paper_mode_blocks_order_types_without_simulation():
    error = trading_safety.trade_safety_error(
        {"paper_mode": 1},
        [],
        "BTC/USDT",
        10.0,
    )
    assert "not simulated" in error


def test_live_trade_requires_all_user_selected_limits(monkeypatch):
    monkeypatch.setattr(trading_safety, "GLOBAL_TRADING_ENABLED", True)
    monkeypatch.setattr(trading_safety, "get_global_trading_paused", lambda: False)

    error = trading_safety.trade_safety_error(
        live_settings(max_total_exposure_usdt=0),
        [],
        "BTC/USDT",
        10.0,
    )

    assert "maximum total exposure" in error


def test_live_trade_requires_explicit_opt_in(monkeypatch):
    monkeypatch.setattr(trading_safety, "GLOBAL_TRADING_ENABLED", True)
    monkeypatch.setattr(trading_safety, "get_global_trading_paused", lambda: False)

    error = trading_safety.trade_safety_error(
        live_settings(live_trading_confirmed=0),
        [],
        "BTC/USDT",
        10.0,
    )

    assert "Explicitly confirm live mode" in error


def test_auto_live_trade_requires_per_trade_confirmation():
    error = trading_safety.live_risk_configuration_error(
        live_settings(trade_mode="auto", confirm_trades=0)
    )
    assert "Enable trade confirmations" in error


def test_total_exposure_limit(monkeypatch):
    monkeypatch.setattr(trading_safety, "GLOBAL_TRADING_ENABLED", True)
    monkeypatch.setattr(trading_safety, "get_global_trading_paused", lambda: False)
    open_trades = [{"symbol": "ETH/USDT", "amount": 400.0, "status": "open"}]
    error = trading_safety.trade_safety_error(
        live_settings(max_total_exposure_usdt=500.0),
        open_trades,
        "BTC/USDT",
        150.0,
    )
    assert "total exposure" in error


def test_symbol_exposure_limit(monkeypatch):
    monkeypatch.setattr(trading_safety, "GLOBAL_TRADING_ENABLED", True)
    monkeypatch.setattr(trading_safety, "get_global_trading_paused", lambda: False)
    open_trades = [{"symbol": "BTC/USDT", "amount": 80.0, "status": "open"}]
    error = trading_safety.trade_safety_error(
        live_settings(max_symbol_exposure_usdt=100.0),
        open_trades,
        "BTC/USDT",
        30.0,
    )
    assert "BTC/USDT exposure" in error


def test_trade_is_allowed_below_exposure_limits(monkeypatch):
    monkeypatch.setattr(trading_safety, "GLOBAL_TRADING_ENABLED", True)
    monkeypatch.setattr(trading_safety, "get_global_trading_paused", lambda: False)
    error = trading_safety.trade_safety_error(
        live_settings(),
        [{"symbol": "BTC/USDT", "amount": 100.0, "status": "open"}],
        "ETH/USDT",
        50.0,
    )
    assert error is None


def test_persisted_global_pause_blocks_live_trade(monkeypatch):
    monkeypatch.setattr(trading_safety, "GLOBAL_TRADING_ENABLED", True)
    monkeypatch.setattr(trading_safety, "get_global_trading_paused", lambda: True)

    error = trading_safety.trade_safety_error({}, [], "BTC/USDT", 10.0)

    assert "global trading" in error


def test_unavailable_global_pause_state_fails_closed(monkeypatch):
    monkeypatch.setattr(trading_safety, "GLOBAL_TRADING_ENABLED", True)

    def unavailable():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(trading_safety, "get_global_trading_paused", unavailable)

    error = trading_safety.trade_safety_error({}, [], "BTC/USDT", 10.0)

    assert "unavailable" in error
