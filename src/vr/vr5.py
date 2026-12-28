"""라오어 VR5.0 기본 (G=10) 순수 계산 모듈. Decimal 전용, 입출력 없음.

공식 (사용자 지시 2026-12-27):
  밴드      low = V×(1−BAND), high = V×(1+BAND)
  매수 사다리 i=1,2,…: price_i = round_down(low/(shares+i)), 1주씩, 누적 예상비용(수수료 포함)이 Pool×0.75 남은 한도를 넘기 직전까지
  매도 사다리 i=1,2,… (rem = shares−i > 0): price_i = round_up(high/rem), 1주씩
  사이클 갱신 V_next = V + Pool/G + 추가입금 (10 미국 거래일마다)
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, asdict
from datetime import date, timedelta
from decimal import Decimal

from src.core.market_calendar import is_trading_day
from src.core.money import D, money, round_buy_price, round_sell_price


INVESTMENT_RATIO = {"ACCUMULATE": Decimal("0.75"), "LUMP": Decimal("0.50"), "WITHDRAW": Decimal("0.25")}


def _ratio(raw, inv_type):
    if raw in (None, "", "TYPE"):
        if inv_type not in INVESTMENT_RATIO:
            raise ValueError("investment_type 은 ACCUMULATE / LUMP / WITHDRAW")
        return INVESTMENT_RATIO[inv_type]
    return D(raw)


@dataclass(frozen=True)
class VRParams:
    ticker: str = "SOXL"
    g: int = 10
    band: Decimal = Decimal("0.15")
    cycle_trading_days: int = 10
    pool_buy_limit_ratio: Decimal = Decimal("0.75")
    additional_deposit_usd: Decimal = Decimal("0")
    fee_rate: Decimal = Decimal("0.001")
    order_type: str = "LOC"
    max_orders_per_side: int = 15
    merge_when_exceeded: bool = True
    price_window_pct: Decimal | None = Decimal("0.30")
    cash_tolerance_usd: Decimal = Decimal("5")
    ladder_formula: str = "CURRENT"      # CURRENT: low/(q+i), high/(q−i) | ORIGINAL(라오어 원문): low/(q+k−1), high/(q−k+1)
    investment_type: str = "ACCUMULATE"  # ACCUMULATE 적립식 75% | LUMP 거치식 50% | WITHDRAW 인출식 25%
    v_formula: str = "BASIC"             # BASIC: V+Pool/G±적립 | SKILL(실력공식, 옵션): + (E−V)/(2√G)

    @classmethod
    def from_config(cls, cfg: dict, env: dict | None = None) -> "VRParams":
        env = os.environ if env is None else env
        def get(k, default):
            v = env.get(f"VR5_{k.upper()}", cfg.get(k, default))
            return default if v is None else v
        pw = env.get("VR5_PRICE_WINDOW_PCT", cfg.get("price_window_pct", "0.30"))
        p = cls(
            ticker=str(get("ticker", "SOXL")),
            g=int(get("g", 10)),
            band=D(get("band", "0.15")),
            cycle_trading_days=int(get("cycle_trading_days", 10)),
            pool_buy_limit_ratio=_ratio(get("pool_buy_limit_ratio", "TYPE"), str(get("investment_type", "ACCUMULATE")).upper()),
            additional_deposit_usd=D(get("additional_deposit_usd", "0")),
            fee_rate=D(get("fee_rate", "0.001")),
            order_type=str(get("order_type", "LOC")).upper(),
            max_orders_per_side=int(get("max_orders_per_side", 15)),
            merge_when_exceeded=str(get("merge_when_exceeded", True)).lower() in ("true", "1", "yes"),
            price_window_pct=None if pw in (None, "", "null", "none") else D(pw),
            cash_tolerance_usd=D(get("cash_tolerance_usd", "5")),
            ladder_formula=str(get("ladder_formula", "CURRENT")).upper(),
            investment_type=str(get("investment_type", "ACCUMULATE")).upper(),
            v_formula=str(get("v_formula", "BASIC")).upper(),
        )
        if p.investment_type not in INVESTMENT_RATIO:
            raise ValueError("investment_type 은 ACCUMULATE / LUMP / WITHDRAW")
        if p.ladder_formula not in ("CURRENT", "ORIGINAL") or p.v_formula not in ("BASIC", "SKILL"):
            raise ValueError("ladder_formula(CURRENT/ORIGINAL), v_formula(BASIC/SKILL) 값 오류")
        if p.g <= 0 or not (0 < p.band < 1) or not (0 < p.pool_buy_limit_ratio <= 1):
            raise ValueError("VR5 파라미터 범위 오류 (G>0, 0<BAND<1, 0<POOL_BUY_LIMIT_RATIO<=1)")
        if p.order_type not in ("LOC", "LIMIT"):
            raise ValueError("order_type 은 LOC 또는 LIMIT")
        return p


@dataclass
class Rung:
    side: str        # BUY | SELL
    level: int       # 사다리 단계 (마지막 단계 번호; 묶음이면 묶음의 끝)
    price: Decimal
    qty: int
    first_level: int = 0

    def amount(self) -> Decimal:
        return self.price * self.qty


# ---------- 달력 ----------
def add_trading_days(start: date, n: int) -> date:
    """start 이후 n 번째 미국 거래일 (start 자체는 세지 않음)."""
    d, k = start, 0
    while k < n:
        d += timedelta(days=1)
        if is_trading_day(d):
            k += 1
    return d


def first_trading_day_on_or_after(d: date) -> date:
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


# ---------- 공식 ----------
def initial_v(shares: int, ref_price) -> Decimal:
    return money(D(shares) * D(ref_price))


def bands(v, band) -> tuple[Decimal, Decimal]:
    v, band = D(v), D(band)
    return v * (1 - band), v * (1 + band)


def next_v(v, pool, g: int, additional_deposit=0, formula: str = "BASIC", equity=None) -> Decimal:
    """BASIC(기본값): V + Pool/G + 적립금(인출은 음수).
    SKILL(옵션, 기본 꺼짐): 기본 + (E − V)/(2√G), E = 갱신 시점 평가금(보유수량×종가)."""
    out = D(v) + D(pool) / D(g) + D(additional_deposit)
    if formula == "SKILL":
        if equity is None:
            raise ValueError("실력공식에는 평가금 E 가 필요")
        out += (D(equity) - D(v)) / (2 * D(g).sqrt())
    return money(out)


def _buy_den(shares, i, p):
    return shares + i - (1 if p.ladder_formula == "ORIGINAL" else 0)


def _sell_rem(shares, i, p):
    return shares - i + (1 if p.ladder_formula == "ORIGINAL" else 0)


def buy_ladder(v, shares: int, budget, p: VRParams) -> list[Rung]:
    """budget = 이번 사이클에 남은 매수 한도(달러). 누적 비용×(1+수수료)가 한도를 넘기 직전에서 멈춘다."""
    low, _ = bands(v, p.band)
    budget = D(budget)
    out, cum, i = [], Decimal(0), 1
    if budget <= 0:
        return out
    while True:
        den = _buy_den(shares, i, p)
        if den <= 0:
            break
        price = round_buy_price(low / D(den))
        if price <= 0:
            break
        cost = price * (1 + p.fee_rate)
        if cum + cost > budget:
            break
        cum += cost
        out.append(Rung("BUY", i, price, 1, i))
        i += 1
        if i > 100000:
            break
    return out


def sell_ladder(v, shares: int, p: VRParams) -> list[Rung]:
    """CURRENT: i=1..q−1, high/(q−i).  ORIGINAL: k=1..q, high/(q−k+1) (첫 줄 분모 = 보유수량 q)."""
    _, high = bands(v, p.band)
    last = shares if p.ladder_formula == "ORIGINAL" else shares - 1
    return [Rung("SELL", i, round_sell_price(high / D(_sell_rem(shares, i, p))), 1, i) for i in range(1, last + 1)]


def window(rungs: list[Rung], ref_price, pct) -> list[Rung]:
    """하루짜리 주문은 기준가 ±pct 밖에서 체결될 수 없으므로 등록에서 뺀다 (사다리 계산 자체는 그대로)."""
    if pct is None:
        return list(rungs)
    ref, pct = D(ref_price), D(pct)
    lo, hi = ref * (1 - pct), ref * (1 + pct)
    return [r for r in rungs if lo <= r.price <= hi]


def merge(rungs: list[Rung], max_orders: int) -> list[Rung]:
    """주문 건수가 한도를 넘으면 연속 단계를 같은 수량 묶음으로 합친다.
    묶음 가격은 묶음의 마지막(가장 먼) 단계 가격: 매수는 더 낮게, 매도는 더 높게 → 공식보다 불리하게 체결되지 않는다."""
    n = len(rungs)
    if n <= max_orders or max_orders <= 0:
        return list(rungs)
    size = -(-n // max_orders)  # ceil
    out = []
    for k in range(0, n, size):
        grp = rungs[k:k + size]
        last = grp[-1]
        out.append(Rung(last.side, last.level, last.price, sum(r.qty for r in grp), grp[0].first_level or grp[0].level))
    return out


@dataclass
class DayPlan:
    v: Decimal
    low: Decimal
    high: Decimal
    shares: int
    pool: Decimal
    buy_cap: Decimal
    buy_budget_left: Decimal
    ref_price: Decimal
    buy_full: list = field(default_factory=list)
    sell_full: list = field(default_factory=list)
    buys: list = field(default_factory=list)
    sells: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def totals(self, fee_rate=Decimal("0")):
        b = sum((r.amount() for r in self.buys), Decimal(0))
        s = sum((r.amount() for r in self.sells), Decimal(0))
        return {"buy_orders": len(self.buys), "buy_qty": sum(r.qty for r in self.buys), "buy_amount": money(b),
                "buy_amount_with_fee": money(b * (1 + D(fee_rate))),
                "sell_orders": len(self.sells), "sell_qty": sum(r.qty for r in self.sells), "sell_amount": money(s)}


def plan_day(v, shares: int, pool, cycle_buy_cap, cycle_buy_spent, orderable_usd, ref_price, p: VRParams) -> DayPlan:
    """하루 주문 계획. 매수 한도 = min(사이클 남은 한도, 주문가능금액)."""
    low, high = bands(v, p.band)
    left = max(Decimal(0), D(cycle_buy_cap) - D(cycle_buy_spent))
    budget = min(left, D(orderable_usd))
    dp = DayPlan(D(v), money(low), money(high), shares, D(pool), D(cycle_buy_cap), money(left), D(ref_price))
    if budget < left:
        dp.notes.append(f"매수 한도를 주문가능금액 {money(orderable_usd)}로 줄임")
    dp.buy_full = buy_ladder(v, shares, budget, p)
    dp.sell_full = sell_ladder(v, shares, p)
    b = window(dp.buy_full, ref_price, p.price_window_pct)
    s = window(dp.sell_full, ref_price, p.price_window_pct)
    if p.merge_when_exceeded:
        b, s = merge(b, p.max_orders_per_side), merge(s, p.max_orders_per_side)
    else:
        if len(b) > p.max_orders_per_side or len(s) > p.max_orders_per_side:
            raise ValueError(f"주문 건수 한도 초과 (매수 {len(b)}, 매도 {len(s)}, 한도 {p.max_orders_per_side}) 이고 합치기 꺼짐")
    if sum(r.qty for r in s) > shares:
        raise ValueError("매도 수량이 보유 수량을 넘음")
    dp.buys, dp.sells = b, s
    return dp


def client_key(trade_date: date, cycle_no: int, r: Rung) -> str:
    """중복 주문 방지 키: 같은 거래일·사이클·방향·단계·가격·수량이면 같은 키."""
    return f"VR5-{trade_date:%Y%m%d}-C{cycle_no}-{r.side}-L{r.first_level}_{r.level}-{r.price}-{r.qty}"


def dedupe(keys_submitted: set, trade_date: date, cycle_no: int, rungs: list[Rung]) -> list[Rung]:
    out, seen = [], set(keys_submitted)
    for r in rungs:
        k = client_key(trade_date, cycle_no, r)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def rung_dict(r: Rung) -> dict:
    d = asdict(r)
    d["price"] = str(r.price)
    return d
