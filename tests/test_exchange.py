from exchange import get_exchange


def test_bybit_market_loading_skips_private_currency_metadata(monkeypatch):
    exchange = get_exchange("bybit", "test-key", "test-secret")

    def unexpected_currency_fetch(*args, **kwargs):
        raise AssertionError("Bybit currency metadata should not be requested")

    monkeypatch.setattr(exchange, "fetch_currencies", unexpected_currency_fetch)
    monkeypatch.setattr(
        exchange,
        "fetch_markets",
        lambda params={}: [
            {
                "id": "BTCUSDT",
                "symbol": "BTC/USDT",
                "base": "BTC",
                "quote": "USDT",
                "baseId": "BTC",
                "quoteId": "USDT",
                "spot": True,
                "active": True,
                "precision": {"amount": 0.000001, "price": 0.01},
            }
        ],
    )

    markets = exchange.load_markets()

    assert "BTC/USDT" in markets
    assert "BTC" in exchange.currencies
    assert "USDT" in exchange.currencies
