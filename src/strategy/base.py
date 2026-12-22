"""전략 공통 자료구조. 전략은 증권사 API 를 모르며, 순수 함수처럼 OrderIntent 만 반환한다."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional

from src.core.money import D


class MissingDataError(Exception):
    """필수 데이터 누락 → 추정 주문을 만들지 않고 실행 중단."""


@dataclass
class AccountState:
    account_type: str            # REFERENCE | PAPER | LIVE
    cash: Decimal                # 주문가능 USD
    qty: int
    avg_price: Optional[Decimal]
    asof: Optional[date] = None
    status: str = "CONFIRMED"    # CONFIRMED | ESTIMATED


@dataclass
class Fill:
    trade_date: date
    side: str                    # BUY | SELL
    price: Optional[Decimal]     # None = 미확인
    qty: int
    status: str = "OBSERVED"     # OBSERVED | APPROX | UNKNOWN | ESTIMATED


@dataclass
class MarketSnapshot:
    asof: Optional[date] = None          # 마지막 종가 기준일
    prev_close: Optional[Decimal] = None
    atr: Optional[Decimal] = None
    vwap: Optional[Decimal] = None


@dataclass
class OrderIntent:
    side: str
    leg: str
    price: Decimal
    qty: int
    mode: str = ""
    strategy_version: str = ""
    account_type: str = ""
    note: str = ""

    @property
    def amount(self) -> Decimal:
        return D(self.price) * self.qty

    def to_dict(self) -> dict:
        d = asdict(self)
        d["price"] = str(self.price)
        d["amount"] = str(self.amount)
        return d


@dataclass
class StrategyContext:
    trade_date: date
    account: AccountState
    market: MarketSnapshot
    config: dict
    prev_orders: dict = field(default_factory=dict)   # leg -> OrderIntent (직전 주문일)
    prev_order_date: Optional[date] = None
    fills: list = field(default_factory=list)          # trade_date 이전 체결만 (미래정보 차단)
    center_state: dict = field(default_factory=dict)   # V8 매수 중심가격 이력 {YYYY-MM-DD: price} (trade_date 이전만 사용)

    def __post_init__(self):
        leaked = [f for f in self.fills if f.trade_date >= self.trade_date]
        if leaked:
            raise ValueError(f"미래 정보 누출: {self.trade_date} 이후 체결 {len(leaked)}건 포함")

    def last_fill(self, side: Optional[str] = None, known_price: bool = True) -> Optional[Fill]:
        for f in reversed(self.fills):
            if side and f.side != side:
                continue
            if known_price and f.price is None:
                continue
            return f
        return None


class Strategy:
    name = "BASE"

    def __init__(self, config: dict):
        self.config = config
        self.version = config.get("strategy_version", "UNKNOWN")

    def generate(self, ctx: StrategyContext) -> list[OrderIntent]:  # pragma: no cover
        raise NotImplementedError

    def _intent(self, ctx, side, leg, price, qty, note="") -> OrderIntent:
        return OrderIntent(side=side, leg=leg, price=D(price), qty=int(qty), mode=self.name,
                           strategy_version=self.version, account_type=ctx.account.account_type, note=note)


def affordable_qty(cash: Decimal, price: Decimal, fee_rate: Decimal, buffer: Decimal) -> int:
    usable = D(cash) - D(buffer)
    if usable <= 0:
        return 0
    unit = D(price) * (1 + D(fee_rate))
    return int((usable / unit).to_integral_value(rounding="ROUND_DOWN"))


def cap_sells_to_holding(intents: list[OrderIntent], holding: int, priority: list[str]) -> list[OrderIntent]:
    """매도 합계가 보유수량을 넘지 않게 우선순위 낮은 leg 부터 축소."""
    sells = [i for i in intents if i.side == "SELL"]
    total = sum(i.qty for i in sells)
    excess = total - holding
    if excess <= 0:
        return intents
    for leg in reversed(priority):
        for i in sells:
            if i.leg == leg and excess > 0:
                cut = min(i.qty, excess)
                i.qty -= cut
                excess -= cut
                i.note = (i.note + f" 보유수량 초과로 {cut}주 축소").strip()
    return [i for i in intents if i.qty > 0]
