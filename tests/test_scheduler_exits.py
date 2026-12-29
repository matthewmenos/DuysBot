import os

os.environ.setdefault("ENCRYPTION_KEY", "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")

import pytest

import scheduler


def test_live_exit_sells_the_original_position_quantity(monkeypatch):
    calls = []

    def fake_place_market_order(*args, **kwargs):
        calls.append((args, kwargs))
        return {"id": "exit-1", "status": "closed"}

    monkeypatch.setattr(scheduler, "place_market_order", fake_place_market_order)
    trade = {
        "id": 8,
        "symbol": "BTC/USDT",
        "side": "buy",
        "entry_price": 10.0,
        "amount": 100.0,
    }

    scheduler._submit_live_exit(object(), trade, 20.0)
    scheduler._submit_live_exit(object(), trade, 20.0)

    assert calls[0][0][2] == "sell"
    assert calls[0][0][3] == 200.0
    assert calls[0][1]["client_order_id"] == calls[1][1]["client_order_id"]


def test_live_exit_rejects_unconfirmed_order(monkeypatch):
    monkeypatch.setattr(
        scheduler,
        "place_market_order",
        lambda *args, **kwargs: {"id": "exit-2", "status": "open", "filled": 0.1},
    )

    with pytest.raises(RuntimeError, match="did not confirm a completed exit"):
        scheduler._submit_live_exit(
            object(),
            {
                "id": 9,
                "symbol": "BTC/USDT",
                "side": "buy",
                "entry_price": 10.0,
                "amount": 100.0,
            },
            20.0,
        )


def test_live_exit_rejects_partial_fill(monkeypatch):
    monkeypatch.setattr(
        scheduler,
        "place_market_order",
        lambda *args, **kwargs: {"id": "exit-3", "status": "closed", "filled": 9.0},
    )

    with pytest.raises(RuntimeError, match="partial exit fill"):
        scheduler._submit_live_exit(
            object(),
            {
                "id": 10,
                "symbol": "BTC/USDT",
                "side": "buy",
                "entry_price": 10.0,
                "amount": 100.0,
            },
            20.0,
        )
