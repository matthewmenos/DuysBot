import ccxt
import pytest

from exchange import (
    AmbiguousOrderSubmission,
    get_exchange,
    get_min_trade_amount,
    place_market_order,
    check_exchange_connection,
)


class FakeExchange:
    id = "fake"

    def __init__(
        self, *, amount_min=0.0, amount_max=None, cost_min=0.0, cost_max=None,
        quote="USDT",
    ):
        self.markets = {
            "BTC/USDT": {
                "quote": quote,
                "limits": {
                    "amount": {"min": amount_min, "max": amount_max},
                    "cost": {"min": cost_min, "max": cost_max},
                },
            }
        }
        self.created = []
        self.reconciled = []

    def fetch_ticker(self, symbol):
        return {"last": 50.0}

    def load_markets(self):
        return self.markets

    def amount_to_precision(self, symbol, amount):
        return f"{amount:.3f}"

    def create_market_buy_order(self, symbol, amount, params):
        self.created.append((symbol, amount, params))
        return {"id": "order-1"}

    def create_market_sell_order(self, symbol, amount, params):
        self.created.append((symbol, amount, params))
        return {"id": "order-1"}

    def fetch_order(self, order_id, symbol, params):
        self.reconciled.append((order_id, symbol, params))
        return {"id": "recovered-order"}


def test_binance_does_not_require_private_currency_endpoint():
    exchange = get_exchange("binance", "key", "secret")
    assert exchange.has["fetchCurrencies"] is False


def test_market_order_rejects_invalid_input_before_exchange_call():
    exchange = FakeExchange()

    with pytest.raises(ValueError, match="side must"):
        place_market_order(exchange, "BTC/USDT", "short", 10)
    with pytest.raises(ValueError, match="positive finite"):
        place_market_order(exchange, "BTC/USDT", "buy", 0)

    assert exchange.created == []


def test_market_order_validates_price_market_quote_and_published_limits():
    exchange = FakeExchange(amount_min=0.5)
    with pytest.raises(ValueError, match="minimum"):
        place_market_order(exchange, "BTC/USDT", "buy", 10)

    exchange = FakeExchange(amount_max=1.0)
    with pytest.raises(ValueError, match="exceeds.*maximum"):
        place_market_order(exchange, "BTC/USDT", "buy", 100)

    exchange = FakeExchange(cost_min=75)
    with pytest.raises(ValueError, match="below the exchange minimum"):
        place_market_order(exchange, "BTC/USDT", "buy", 50)

    exchange = FakeExchange(quote="USDC")
    with pytest.raises(ValueError, match="not a USDT-quoted"):
        place_market_order(exchange, "BTC/USDT", "buy", 100)


def test_market_order_rejects_missing_or_invalid_ticker_price():
    exchange = FakeExchange()
    exchange.fetch_ticker = lambda symbol: {"last": 0}

    with pytest.raises(ValueError, match="invalid price"):
        place_market_order(exchange, "BTC/USDT", "buy", 10)


def test_market_order_submits_once_with_client_id_and_reconciles_network_error():
    exchange = FakeExchange()

    def uncertain_submit(symbol, amount, params):
        exchange.created.append((symbol, amount, params))
        raise ccxt.NetworkError("response lost")

    exchange.create_market_buy_order = uncertain_submit

    order = place_market_order(exchange, "BTC/USDT", "buy", 100)

    assert order == {"id": "recovered-order"}
    assert len(exchange.created) == 1
    order_id = exchange.created[0][2]["clientOrderId"]
    assert exchange.reconciled == [
        (order_id, "BTC/USDT", {"clientOrderId": order_id})
    ]


def test_market_order_surfaces_unconfirmed_submission_without_retry():
    exchange = FakeExchange()

    def uncertain_submit(symbol, amount, params):
        exchange.created.append((symbol, amount, params))
        raise ccxt.NetworkError("response lost")

    def failed_reconcile(order_id, symbol, params):
        raise ccxt.NotSupported("lookup by client ID unsupported")

    exchange.create_market_buy_order = uncertain_submit
    exchange.fetch_order = failed_reconcile

    with pytest.raises(AmbiguousOrderSubmission) as error:
        place_market_order(exchange, "BTC/USDT", "buy", 100)

    assert len(exchange.created) == 1
    assert error.value.client_order_id == exchange.created[0][2]["clientOrderId"]


@pytest.mark.parametrize(
    ("exception", "message"),
    [
        (ccxt.PermissionDenied("denied"), "does not have permission"),
        (ccxt.AuthenticationError("unauthorized"), "invalid, expired"),
        (ccxt.NetworkError("offline"), "could not be reached"),
    ],
)
def test_connection_test_returns_sanitized_diagnostics(exception, message):
    class BrokenExchange:
        id = "fake"

        def fetch_balance(self):
            raise exception

    result = check_exchange_connection(BrokenExchange())

    assert result["valid"] is False
    assert message in result["error"]
    assert "offline" not in result["error"]
    assert "unauthorized" not in result["error"]


def test_connection_test_succeeds_for_read_only_balance_access():
    class ReadOnlyExchange:
        id = "fake"

        def fetch_balance(self):
            return {}

    assert check_exchange_connection(ReadOnlyExchange()) == {"valid": True}


def test_min_trade_amount_reports_unknown_instead_of_zero():
    exchange = FakeExchange()
    exchange.markets["BTC/USDT"]["limits"] = {}

    assert get_min_trade_amount(exchange, "BTC/USDT") is None


def test_min_trade_amount_converts_base_minimum_using_live_price():
    exchange = FakeExchange(amount_min=0.01)

    assert get_min_trade_amount(exchange, "BTC/USDT") == pytest.approx(0.5)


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
