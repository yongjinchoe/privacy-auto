"""체결내역 기반 잔고 복원 및 대사.

규칙(관측 데이터로 확인): 한국시간 D일 낮 잔고 = 미국 D-1 거래일까지 체결 반영.
증권사 평단가 = 이동평균법(매수 시만 갱신, 매도 시 유지).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional

from src.core.money import D, money
from src.strategy.base import AccountState, Fill


@dataclass
class ReplayResult:
    state: AccountState
    unknown_fills: list = field(default_factory=list)   # 가격 미확인 체결 → 잔고는 ESTIMATED


def replay(start: AccountState, fills: list[Fill], until: date, fee_rate=D(0), sell_fee_rate=D(0),
           unknown_price_assumptions: Optional[dict] = None) -> ReplayResult:
    """start.asof(한국시간 낮) 이후 ~ until(한국시간 낮) 이전 미국 거래일 체결을 적용."""
    cash, qty = D(start.cash), start.qty
    avg = D(start.avg_price) if start.avg_price is not None else None
    unknown, status = [], start.status
    assumptions = unknown_price_assumptions or {}
    for f in fills:
        if not (start.asof <= f.trade_date < until):
            continue
        price = f.price
        if price is None:
            price = assumptions.get(f.trade_date)
            unknown.append(f)
            status = "ESTIMATED"
            if price is None:
                # 가격 미상: 수량만 반영, 현금은 확정 불가
                qty += f.qty if f.side == "BUY" else -f.qty
                cash = None if cash is None else cash
                continue
            price = D(price)
        if f.status in ("APPROX", "ESTIMATED"):
            status = "ESTIMATED" if status != "ESTIMATED" else status
        amt = D(price) * f.qty
        if f.side == "BUY":
            cost = amt * (1 + D(fee_rate))
            avg = ((avg or D(0)) * qty + amt) / (qty + f.qty)
            qty += f.qty
            cash -= cost
        else:
            if f.qty > qty:
                raise ValueError(f"보유수량 초과 매도 체결 {f}")
            qty -= f.qty
            cash += amt * (1 - D(fee_rate) - D(sell_fee_rate))
    st = AccountState(start.account_type, money(cash), qty, None if avg is None else avg.quantize(D("0.001")),
                      until, status)
    return ReplayResult(st, unknown)


@dataclass
class ReconResult:
    asof: date
    expected: AccountState
    actual: AccountState
    cash_diff: Decimal
    qty_diff: int
    avg_diff: Optional[Decimal]
    ok: bool
    note: str = ""


def reconcile(expected: AccountState, actual: AccountState, cash_tol=D("0.10"), avg_tol=D("0.002")) -> ReconResult:
    cash_diff = money(D(actual.cash) - D(expected.cash))
    qty_diff = actual.qty - expected.qty
    avg_diff = None
    if expected.avg_price is not None and actual.avg_price is not None:
        avg_diff = D(actual.avg_price) - D(expected.avg_price)
    ok = qty_diff == 0 and abs(cash_diff) <= cash_tol and (avg_diff is None or abs(avg_diff) <= avg_tol)
    note = "" if expected.status == "CONFIRMED" else "추정 체결가 포함 → 근사 대사"
    return ReconResult(actual.asof, expected, actual, cash_diff, qty_diff, avg_diff, ok, note)


def reconcile_series(balances: list[AccountState], fills: list[Fill], max_gap_days: int = 31, **kw) -> list[ReconResult]:
    """연속된 확인 잔고 쌍마다 체결 재생 결과와 대사. 가격 미확인 체결은 잔고로부터 역산 정보 제공."""
    out = []
    for a, b in zip(balances, balances[1:]):
        if (b.asof - a.asof).days > max_gap_days:
            continue      # 체결 기록이 없는 단절 구간(예: 2025-08 → 2026-11)은 대사 대상 아님
        rr = replay(a, fills, b.asof, **kw)
        res = reconcile(rr.state, b)
        if rr.unknown_fills:
            res.note = f"가격 미확인 체결 {len(rr.unknown_fills)}건 → 현금 대사 불가(수량만 대사)"
            res.ok = res.qty_diff == 0
        out.append(res)
    return out


def implied_unknown_price(start: AccountState, end: AccountState, fills: list[Fill]) -> Optional[Decimal]:
    """가격 미확인 체결이 1건일 때 잔고 변화로 역산한 '추정' 체결가 (다른 APPROX 체결 오차 포함)."""
    unknown = [f for f in fills if start.asof <= f.trade_date < end.asof and f.price is None]
    if len(unknown) != 1:
        return None
    rr = replay(start, [f for f in fills if f.price is not None], end.asof)
    u = unknown[0]
    diff = D(rr.state.cash) - D(end.cash)
    return money(diff / u.qty) if u.side == "BUY" else money(-diff / u.qty)
