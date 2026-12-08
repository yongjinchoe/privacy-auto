"""일봉 기반 백테스트 엔진. 정책(policy)이 매일 주문을 내고 execution_model 이 체결을 판정.

비교 전략: BUY_HOLD, CLASSIC_SPLIT(40분할 단순화), V16_APPROX, V16_OPTIMIZED(학습/검증 분리), V16_LOT(내부장부)
가격은 분할조정 일봉끼리만 사용 (실제 주문가격과 혼용 금지).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

import pandas as pd

from src.backtest import metrics
from src.backtest.execution_model import simulate
from src.core.money import D, qty_from_budget, round_buy_price, round_sell_price
from src.strategy.lot_manager import LotLedger


@dataclass
class BTState:
    cash: Decimal
    qty: int = 0
    avg: Decimal = D(0)
    realized: Decimal = D(0)
    costs: Decimal = D(0)
    trades: int = 0
    mode: str = "NORMAL"
    upper: tuple | None = None      # (price, qty)
    middle: tuple | None = None
    ledger: LotLedger = field(default_factory=lambda: LotLedger("TARGET"))


def _apply(st: BTState, side, qty, price, fee_rate, d, lot_target=None):
    amt = D(price) * qty
    fee = amt * fee_rate
    if side == "BUY":
        if amt + fee > st.cash:
            qty = int((st.cash / (D(price) * (1 + fee_rate))).to_integral_value(rounding="ROUND_DOWN"))
            if qty <= 0:
                return 0
            amt, fee = D(price) * qty, D(price) * qty * fee_rate
        st.avg = (st.avg * st.qty + amt) / (st.qty + qty)
        st.qty += qty
        st.cash -= amt + fee
        st.ledger.open_lot(d, qty, price, target_price=lot_target, mode=st.mode)
    else:
        qty = min(qty, st.qty)
        if qty <= 0:
            return 0
        st.qty -= qty
        st.cash += amt - fee
        st.realized += (D(price) - st.avg) * qty - fee
        if st.ledger.total_qty() >= qty:
            st.ledger.apply_sell(d, qty, price)
        if st.qty == 0:
            st.avg = D(0)
    st.costs += fee
    st.trades += 1
    return qty


# ------------------------------------------------------------------ 정책
def policy_buy_hold(st, prev, d, p, first):
    if st.qty == 0 and st.cash > D(prev["close"]) * 2:   # 체결될 때까지 매일 재시도
        q = int((st.cash / D(prev["close"])).to_integral_value(rounding="ROUND_DOWN"))
        return [("BUY", D(prev["close"]) * D("1.05"), q)]
    return []


def policy_classic(st, prev, d, p, first):
    """40분할 단순화: 매일 원금/40 을 전일종가 이하 지정가로 매수, 평단 +10% 에서 전량 매도."""
    out = []
    budget = D(p["principal"]) / 40
    c = D(prev["close"])
    if st.cash >= c:
        out.append(("BUY", round_buy_price(c), qty_from_budget(min(budget, st.cash), c)))
    if st.qty > 0:
        out.append(("SELL", round_sell_price(st.avg * D("1.10")), st.qty))
    return out


def policy_v16(st, prev, d, p, first, lot_based=False):
    c = D(prev["close"])
    budget = D(p["principal"]) * D(p["daily_buy_ratio"])
    out = []
    if st.cash >= budget:
        st.mode = "NORMAL"
    elif st.cash >= c:
        st.mode = "RECOVERY" if st.avg > c * D("1.2") else "LOW_CASH"
    else:
        st.mode = "DEPLETED"
    if st.mode in ("NORMAL", "LOW_CASH"):
        outer = round_buy_price(c * (1 + D(p["buy_outer_pct"])))
        inner = round_buy_price(c * (1 + D(p["buy_inner_pct"])))
        total = qty_from_budget(min(budget, st.cash), outer)
        lo = total // 2
        out += [("BUY", outer, lo), ("BUY", inner, total - lo)]
        if not lot_based and st.qty > 0:
            out += [("SELL", round_sell_price(c * (1 + D(p["sell_inner_pct"]))), st.qty // 4),
                    ("SELL", round_sell_price(c * (1 + D(p["sell_outer_pct"]))), st.qty // 4),
                    ("SELL", round_sell_price(c * (1 + D(p["sell_target_pct"]))), st.qty // 10)]
        st.upper = st.middle = None
    else:
        s = D(p["recovery_spread"])
        if st.mode == "RECOVERY":
            bp = round_buy_price(c * (1 - s))
            out.append(("BUY", bp, min(qty_from_budget(p["recovery_budget"], bp),
                                       int((st.cash / bp).to_integral_value(rounding="ROUND_DOWN")))))
        if st.qty > 0 and not lot_based:
            out.append(("SELL", round_sell_price(c * (1 + s)), max(1, int(st.qty * 0.04))))
            if st.upper is None:
                st.upper = (round_sell_price(st.avg * D(p["upper_avg_ratio"])), max(1, int(st.qty * 0.09)))
                st.middle = (round_sell_price(st.upper[0] * D(p["middle_upper_ratio"])), max(1, int(st.qty * 0.06)))
            else:
                st.upper = (round_sell_price(st.upper[0] * D(p["upper_decay"])), st.upper[1])
                st.middle = (round_sell_price(st.upper[0] * D(p["middle_upper_ratio"])), st.middle[1])
            out += [("SELL", st.middle[0], st.middle[1]), ("SELL", st.upper[0], st.upper[1])]
    if lot_based:
        for lot in st.ledger.open_lots():
            if lot.fill_price is None:
                continue
            tgt = D(lot.target_price) if lot.target_price else D(lot.fill_price) * (1 + D(p["lot_target_pct"]))
            out.append(("SELL", round_sell_price(tgt), lot.remaining_qty))
    # 매도 합계 ≤ 보유
    total_sell, capped = 0, []
    for side, price, q in out:
        if side == "SELL":
            q = max(0, min(q, st.qty - total_sell))
            total_sell += q
        if q > 0:
            capped.append((side, price, q))
    return capped


POLICIES = {
    "BUY_HOLD": policy_buy_hold,
    "CLASSIC_SPLIT": policy_classic,
    "V16_APPROX": policy_v16,
    "V16_LOT": lambda st, prev, d, p, first: policy_v16(st, prev, d, p, first, lot_based=True),
}

DEFAULT_PARAMS = {
    "principal": "10000", "fee_rate": "0.0007", "daily_buy_ratio": "0.1725",
    "buy_outer_pct": "-0.009", "buy_inner_pct": "-0.004", "sell_inner_pct": "0.004", "sell_outer_pct": "0.009",
    "sell_target_pct": "0.02", "recovery_spread": "0.038", "recovery_budget": "180",
    "upper_avg_ratio": "0.78", "middle_upper_ratio": "0.786", "upper_decay": "0.999", "lot_target_pct": "0.04",
}


def run(df: pd.DataFrame, policy: str, params: dict | None = None, scenario="OPTIMISTIC") -> dict:
    p = {**DEFAULT_PARAMS, **(params or {})}
    fee = D(p["fee_rate"])
    st = BTState(cash=D(p["principal"]))
    fn = POLICIES[policy]
    rows = list(df.itertuples())
    eq, cash, dates, mincost = [], [], [], []
    for i in range(1, len(rows)):
        prev, bar = rows[i - 1]._asdict(), rows[i]._asdict()
        d = bar["Index"]
        intents = fn(st, prev, d, p, i == 1)
        for side, price, q in intents:
            if q <= 0:
                continue
            fr = simulate(side, price, q, bar, scenario)
            if fr.filled_qty:
                tgt = D(fr.price) * (1 + D(p["lot_target_pct"])) if side == "BUY" else None
                _apply(st, side, fr.filled_qty, fr.price, fee, d, lot_target=tgt)
        c = float(bar["close"])
        eq.append(float(st.cash) + st.qty * c)
        cash.append(float(st.cash))
        mincost.append(c)
        dates.append(d)
    m = metrics.compute(eq, cash, dates, float(p["principal"]), st.trades, float(st.realized), float(st.costs), mincost)
    m.update({"policy": policy, "scenario": scenario})
    return m


def optimize_then_test(df: pd.DataFrame, split=0.6, scenario="OPTIMISTIC") -> dict:
    """V16_OPTIMIZED: 앞 60% 구간에서 회복 스프레드/예산 그리드 탐색 → 뒤 40% 에서만 성과 보고 (과적합 방지)."""
    n = int(len(df) * split)
    train, test = df.iloc[:n], df.iloc[n - 1:]
    best, best_score = None, None
    for s in ("0.025", "0.03", "0.038", "0.05"):
        for b in ("120", "180", "250"):
            m = run(train, "V16_APPROX", {"recovery_spread": s, "recovery_budget": b}, scenario)
            score = m["cagr_pct"] - 0.5 * abs(m["mdd_pct"])
            if best_score is None or score > best_score:
                best, best_score = {"recovery_spread": s, "recovery_budget": b}, score
    out = run(test, "V16_APPROX", best, scenario)
    out.update({"policy": "V16_OPTIMIZED", "chosen_params": best, "test_start": str(test.index[0])})
    return out


def compare_all(df: pd.DataFrame, scenarios=("OPTIMISTIC", "CONSERVATIVE")) -> list[dict]:
    res = []
    for sc in scenarios:
        for pol in POLICIES:
            res.append(run(df, pol, scenario=sc))
        res.append(optimize_then_test(df, scenario=sc))
    return res


REGIMES = {
    "2020_코로나급락": ("2020-02-01", "2020-06-30"),
    "2022_반도체하락": ("2022-01-01", "2022-12-31"),
    "2023_강한상승": ("2023-01-01", "2024-06-30"),
    "2026_자금소진구간": ("2026-10-01", "2026-12-31"),
}


def by_regime(df: pd.DataFrame, policy="V16_APPROX", scenario="OPTIMISTIC") -> dict:
    out = {}
    for name, (a, b) in REGIMES.items():
        sub = df[[date.fromisoformat(a) <= x <= date.fromisoformat(b) for x in df.index]]
        out[name] = run(sub, policy, scenario=scenario) if len(sub) > 20 else "데이터 없음"
    return out
