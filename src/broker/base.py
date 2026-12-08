"""증권사 인터페이스. 전략 코드는 이 모듈을 import 하지 않는다."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional


class BrokerError(Exception):
    pass


class AmbiguousOrderResult(BrokerError):
    """응답 유실/타임아웃 → 접수 여부 불명. 재주문 금지, 주문조회로 판단."""


class UnsupportedOrderType(BrokerError):
    pass


@dataclass
class BrokerOrder:
    client_key: str               # 멱등성 키 (일자+계좌+leg+가격+수량)
    symbol: str
    side: str
    price: Decimal
    qty: int
    order_type: str = "LIMIT_VWAP"
    reserved: bool = True
    broker_order_no: Optional[str] = None
    status: str = "NEW"           # NEW | ACCEPTED | PARTIAL | FILLED | CANCELLED | REJECTED | UNKNOWN
    filled_qty: int = 0
    avg_fill_price: Optional[Decimal] = None
    raw: dict = field(default_factory=dict)


class Broker:
    name = "BASE"
    def get_balance(self): ...
    def get_orderable_cash(self, price) -> Decimal: ...
    def get_quote(self, symbol): ...
    def submit(self, order: BrokerOrder) -> BrokerOrder: ...
    def find_order(self, client_key: str, order: BrokerOrder) -> Optional[BrokerOrder]: ...
    def list_open_orders(self) -> list[BrokerOrder]: ...
    def list_executions(self, start, end) -> list: ...
    def cancel(self, order: BrokerOrder) -> BrokerOrder: ...
    def modify(self, order: BrokerOrder, price, qty) -> BrokerOrder: ...
