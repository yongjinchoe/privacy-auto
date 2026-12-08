"""예측 vs 실제 PRIVACY 주문 비교 지표.

지표 정의
- 가격 MAPE: 실제·예측 모두 존재하는 leg 의 |예측-실제|/실제 평균
- 수량 정확 일치율: 실제·예측 모두 존재하는 leg 중 수량이 정확히 같은 비율
- 매매 방향 일치율: 거래일별 (매수 유무, 매도 유무) 집합이 일치하는 비율
- leg 구성 일치율: 거래일별 leg 집합 일치 비율
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from src.core.money import D


@dataclass
class LegResult:
    day: object
    leg: str
    actual_price: Decimal | None
    actual_qty: int | None
    pred_price: Decimal | None
    pred_qty: int | None

    @property
    def both(self):
        return self.actual_price is not None and self.pred_price is not None

    @property
    def ape(self):
        return abs(D(self.pred_price) - D(self.actual_price)) / D(self.actual_price) if self.both else None


@dataclass
class ValidationReport:
    model: str
    legs: list = field(default_factory=list)
    direction_hits: int = 0
    days: int = 0
    legset_hits: int = 0

    def add_day(self, day, actual: dict, pred: dict):
        self.days += 1
        sides = lambda d: {("BUY" if k.startswith("BUY") else "SELL") for k in d}
        if sides(actual) == sides(pred):
            self.direction_hits += 1
        if set(actual) == set(pred):
            self.legset_hits += 1
        for leg in sorted(set(actual) | set(pred)):
            a, p = actual.get(leg), pred.get(leg)
            self.legs.append(LegResult(day, leg, a[0] if a else None, a[1] if a else None,
                                       p[0] if p else None, p[1] if p else None))

    def summary(self, leg_filter=None) -> dict:
        legs = [l for l in self.legs if l.both and (leg_filter is None or l.leg in leg_filter)]
        n = len(legs)
        mape = float(sum(l.ape for l in legs) / n) if n else None
        qn = [l for l in legs if l.pred_qty is not None]
        qty_hit = sum(1 for l in qn if l.pred_qty == l.actual_qty)
        return {"model": self.model, "days": self.days, "legs_compared": n,
                "price_mape_pct": None if mape is None else round(mape * 100, 3),
                "qty_exact_pct": round(100 * qty_hit / len(qn), 1) if qn else None,
                "direction_pct": round(100 * self.direction_hits / self.days, 1) if self.days else None,
                "legset_pct": round(100 * self.legset_hits / self.days, 1) if self.days else None}

    def by_leg(self) -> list[dict]:
        out = []
        for leg in sorted({l.leg for l in self.legs}):
            s = self.summary({leg})
            s["leg"] = leg
            out.append(s)
        return out


TARGETS = {"price_mape_pct": 0.2, "qty_exact_pct": 95.0, "direction_pct": 100.0}


def target_status(summary: dict) -> dict:
    out = {}
    for k, t in TARGETS.items():
        v = summary.get(k)
        if v is None:
            out[k] = "미검증(데이터 없음)"
        elif k == "price_mape_pct":
            out[k] = "충족" if v <= t else "미충족"
        else:
            out[k] = "충족" if v >= t else "미충족"
    return out
