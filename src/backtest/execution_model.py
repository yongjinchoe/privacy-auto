"""LIMIT VWAP 체결 모델.

관측 근거(REFERENCE): 매도 지정가 ≤ 당일 VWAP 이면 VWAP 가격으로 전량 체결(11/11 57.28·65.42 → 66.39×12),
매수 지정가 ≥ VWAP 이면 VWAP 로 체결(11/13 63.29 → 58.11). 11/12 은 64.33 지정가에서 14주 중 4주만 64.33 에 체결
→ 장중 가격이 지정가 이하인 구간에서만 참여하는 부분체결이 존재함.

분봉이 없으면 체결 여부를 확정하지 않고 시나리오로 평가:
- VWAP_1M     : 실제 1분봉 VWAP 기준 (가장 근접, 단 부분체결은 단순화)
- OPTIMISTIC  : 일봉 (H+L+C)/3 대용 VWAP 기준 전량 체결
- CONSERVATIVE: 대용 VWAP 와 종가가 모두 지정가 조건을 만족할 때만 체결, 체결가는 지정가(불리한 가격)
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from src.core.money import D


@dataclass
class FillResult:
    filled_qty: int
    price: Decimal | None


def simulate(side: str, limit, qty: int, bar: dict, scenario: str) -> FillResult:
    limit = D(limit)
    if scenario == "VWAP_1M":
        v = bar.get("vwap_1m")
        if v is None:
            raise ValueError("1분봉 VWAP 없음 → VWAP_1M 시나리오 불가")
        v = D(v)
        ok = v <= limit if side == "BUY" else v >= limit
        return FillResult(qty, v) if ok else FillResult(0, None)
    proxy = (D(bar["high"]) + D(bar["low"]) + D(bar["close"])) / 3
    if scenario == "OPTIMISTIC":
        ok = proxy <= limit if side == "BUY" else proxy >= limit
        return FillResult(qty, proxy.quantize(D("0.01"))) if ok else FillResult(0, None)
    if scenario == "CONSERVATIVE":
        c = D(bar["close"])
        ok = (proxy <= limit and c <= limit) if side == "BUY" else (proxy >= limit and c >= limit)
        return FillResult(qty, limit) if ok else FillResult(0, None)
    raise ValueError(scenario)
