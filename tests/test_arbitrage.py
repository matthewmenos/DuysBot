import arbitrage
import database


class FakeExchange:
    def __init__(self, exchange_id, prices):
        self.id = exchange_id
        self.has = {"fetchOrderBook": True}
        self.prices = prices

    def fetch_order_book(self, symbol, limit=1):
        bid, ask = self.prices[symbol]
        return {"bids": [[bid, 1.0]], "asks": [[ask, 1.0]]}


def test_cross_exchange_profit_includes_withdrawal_fee():
    exchanges = {
        "binance": FakeExchange("binance", {"BTC/USDT": (100.0, 101.0)}),
        "bybit": FakeExchange("bybit", {"BTC/USDT": (104.0, 105.0)}),
    }

    opportunities, errors = arbitrage.scan_cross_exchange(
        exchanges,
        symbols=["BTC/USDT"],
        trade_amount_usdt=100.0,
    )

    assert not errors
    assert len(opportunities) == 1
    opportunity = next(
        opp for opp in opportunities
        if opp.buy_exchange == "binance" and opp.sell_exchange == "bybit"
    )
    assert opportunity.spread_pct == 2.9703
    assert opportunity.net_profit_pct == 1.2703
    assert opportunity.net_profit_usdt == 1.2703


def test_triangular_filter_requires_both_usdt_legs_in_selection():
    paths = [
        ("BTC/USDT", "ETH/BTC", "ETH/USDT"),
        ("BTC/USDT", "SOL/BTC", "SOL/USDT"),
    ]
    filtered = arbitrage._filter_paths_for_symbols(["BTC/USDT", "ETH/USDT"], paths)
    assert filtered == [paths[0]]


def test_cross_execution_aborts_before_order_when_profit_vanished(monkeypatch):
    buy = FakeExchange("binance", {"BTC/USDT": (100.0, 101.0)})
    sell = FakeExchange("bybit", {"BTC/USDT": (101.0, 102.0)})
    opportunity = arbitrage.CrossExchangeOpportunity(
        symbol="BTC/USDT",
        buy_exchange="binance",
        sell_exchange="bybit",
        buy_price=100.0,
        sell_price=102.0,
        spread_pct=2.0,
        fee_pct=0.2,
        withdrawal_usdt=1.5,
        net_profit_pct=1.8,
        net_profit_usdt=1.8,
        viable=True,
        trade_amount_usdt=100.0,
    )

    result = arbitrage.execute_cross_exchange_arb(opportunity, buy, sell)

    assert result["buy_order"] is None
    assert result["sell_order"] is None
    assert "Opportunity gone" in result["error"]


def test_complete_order_requires_full_fill():
    assert arbitrage._is_complete_order(
        {"status": "closed", "filled": 10.0}, 10.0
    )
    assert not arbitrage._is_complete_order(
        {"status": "closed", "filled": 5.0}, 10.0
    )


def test_paper_cross_execution_does_not_place_real_orders():
    opportunity = arbitrage.CrossExchangeOpportunity(
        symbol="BTC/USDT",
        buy_exchange="binance",
        sell_exchange="bybit",
        buy_price=100.0,
        sell_price=101.0,
        spread_pct=1.0,
        fee_pct=0.2,
        withdrawal_usdt=1.5,
        net_profit_pct=0.8,
        net_profit_usdt=0.8,
        viable=True,
        trade_amount_usdt=100.0,
    )

    result = arbitrage.execute_paper_cross_exchange(opportunity)

    assert result["mode"] == "paper"
    assert result["error"] is None
    assert result["actual_profit_usdt"] == 0.8


def test_recent_arbitrage_alert_uses_portable_timestamp(monkeypatch):
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE arb_alert_history (
            id INTEGER PRIMARY KEY,
            user_id INTEGER,
            fingerprint TEXT,
            strategy TEXT,
            symbol TEXT,
            net_profit_pct REAL,
            details TEXT,
            created_at TEXT
        );
    """)
    conn.execute("""
        INSERT INTO arb_alert_history (
            user_id, fingerprint, strategy, symbol, created_at
        ) VALUES (?, ?, 'cross', 'BTC/USDT', CURRENT_TIMESTAMP)
    """, (7, "X:binance>bybit:BTC/USDT"))
    conn.commit()
    monkeypatch.setattr(database, "get_conn", lambda: conn)

    assert database.has_recent_arb_alert(
        7, "X:binance>bybit:BTC/USDT", 600
    )


def test_callback_does_not_import_exchange_lookup_locally():
    import ast
    from pathlib import Path

    source = Path("handlers.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    callback = next(
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "handle_callback"
    )
    imports = [
        alias.name
        for node in ast.walk(callback)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    ]

    assert "get_stored_exchanges" not in imports
