"""Unified broker interface for live and paper order execution."""

from abc import ABC, abstractmethod


class Broker(ABC):
    @abstractmethod
    def buy(self, symbol: str, amount_usdt: float, price: float = None) -> dict:
        raise NotImplementedError

    @abstractmethod
    def sell(self, symbol: str, amount_base: float, price: float = None) -> dict:
        raise NotImplementedError


class PaperBroker(Broker):
    def __init__(self, user_id: int):
        self.user_id = user_id

    def buy(self, symbol: str, amount_usdt: float, price: float = None) -> dict:
        from exchange import place_paper_order
        from database import open_paper_trade_atomic
        if not price or price <= 0:
            raise ValueError("paper buy requires a current price")
        order = place_paper_order(symbol, "buy", amount_usdt, price)
        open_paper_trade_atomic(self.user_id, symbol, "buy", price, amount_usdt)
        return order

    def sell(self, symbol: str, amount_base: float, price: float = None) -> dict:
        if not price or price <= 0:
            raise ValueError("paper sell requires a current price")
        import time
        import uuid
        return {
            "id": str(uuid.uuid4())[:8],
            "symbol": symbol,
            "side": "sell",
            "amount": amount_base,
            "price": price,
            "status": "closed",
            "timestamp": int(time.time() * 1000),
            "paper": True,
        }


class LiveBroker(Broker):
    def __init__(self, exchange):
        self.exchange = exchange

    def buy(self, symbol: str, amount_usdt: float, price: float = None) -> dict:
        from exchange import place_market_order
        return place_market_order(self.exchange, symbol, "buy", amount_usdt)

    def sell(self, symbol: str, amount_base: float, price: float = None) -> dict:
        return self.exchange.create_market_sell_order(symbol, float(amount_base))
