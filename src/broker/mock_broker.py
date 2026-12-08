"""모의 증권사 (DRY_RUN/PAPER/테스트용). LIMIT VWAP 체결은 backtest.execution_model 규칙 사용."""
from __future__ import annotations

import itertools
from decimal import Decimal

from src.broker.base import AmbiguousOrderResult, Broker, BrokerError, BrokerOrder, UnsupportedOrderType
from src.core.money import D


class MockBroker(Broker):
    name = "MOCK"

    def __init__(self, cash="0", qty=0, avg=None, fail_mode: str | None = None):
        self.cash = D(cash)
        self.qty = qty
        self.avg = D(avg) if avg is not None else None
        self.orders: dict[str, BrokerOrder] = {}
        self.fail_mode = fail_mode        # None | "LOST_RESPONSE" | "REJECT"
        self._seq = itertools.count(1)
        self.submit_calls = 0

    def get_balance(self):
        return {"cash": self.cash, "qty": self.qty, "avg_price": self.avg}

    def get_orderable_cash(self, price=None) -> Decimal:
        reserved = sum(o.price * o.qty for o in self.orders.values()
                       if o.side == "BUY" and o.status in ("ACCEPTED", "PARTIAL"))
        return self.cash - reserved

    def submit(self, order: BrokerOrder) -> BrokerOrder:
        self.submit_calls += 1
        if order.order_type != "LIMIT_VWAP":
            raise UnsupportedOrderType(order.order_type)
        if order.symbol != "SOXL":
            raise BrokerError("SOXL 외 종목")
        if self.fail_mode == "REJECT":
            order.status = "REJECTED"
            return order
        order.broker_order_no = f"M{next(self._seq):06d}"
        order.status = "ACCEPTED"
        self.orders[order.client_key] = order
        if self.fail_mode == "LOST_RESPONSE":
            self.fail_mode = None
            raise AmbiguousOrderResult("응답 유실(모의)")
        return order

    def find_order(self, client_key, order=None):
        return self.orders.get(client_key)

    def list_open_orders(self):
        return [o for o in self.orders.values() if o.status in ("ACCEPTED", "PARTIAL")]

    def cancel(self, order):
        o = self.orders[order.client_key]
        o.status = "CANCELLED"
        return o

    def modify(self, order, price, qty):
        o = self.orders[order.client_key]
        o.price, o.qty = D(price), int(qty)
        return o

    def fill(self, client_key: str, qty: int, price) -> None:
        """테스트/모의매매용 체결 반영."""
        o = self.orders[client_key]
        price = D(price)
        if o.side == "BUY":
            self.avg = ((self.avg or D(0)) * self.qty + price * qty) / (self.qty + qty)
            self.qty += qty
            self.cash -= price * qty
        else:
            self.qty -= qty
            self.cash += price * qty
        o.filled_qty += qty
        o.avg_fill_price = price
        o.status = "FILLED" if o.filled_qty >= o.qty else "PARTIAL"
