"""성과 지표."""
from __future__ import annotations

import math

import numpy as np


def compute(equity: list[float], cash: list[float], dates: list, principal: float, trades: int,
            realized: float, costs: float, min_buy_cost: list[float] | None = None) -> dict:
    eq = np.array(equity, dtype=float)
    if len(eq) < 2:
        return {}
    rets = np.diff(eq) / eq[:-1]
    years = max((dates[-1] - dates[0]).days / 365.25, 1e-9)
    peak = np.maximum.accumulate(eq)
    dd = eq / peak - 1
    cash_arr = np.array(cash, dtype=float)
    thresh = np.array(min_buy_cost if min_buy_cost is not None else [1.0] * len(cash), dtype=float)
    depleted = cash_arr < thresh
    episodes = int(np.sum(depleted[1:] & ~depleted[:-1]) + (1 if depleted[0] else 0))
    # 원금 하회 최장 기간(일). 종료 시점까지 회복 못 하면 unrecovered=True
    rec_days, start, unrecovered = 0, None, False
    for i, v in enumerate(eq):
        if v < principal and start is None:
            start = i
        elif v >= principal and start is not None:
            rec_days = max(rec_days, (dates[i] - dates[start]).days)
            start = None
    if start is not None:
        rec_days = max(rec_days, (dates[-1] - dates[start]).days)
        unrecovered = True
    return {
        "final_equity": round(float(eq[-1]), 2),
        "total_return_pct": round(float(100 * (eq[-1] / principal - 1)), 2),
        "cagr_pct": round(float(100 * ((eq[-1] / principal) ** (1 / years) - 1)), 2) if eq[-1] > 0 else -100.0,
        "mdd_pct": round(100 * float(dd.min()), 2),
        "sharpe": round(float(np.mean(rets) / np.std(rets) * math.sqrt(252)), 2) if np.std(rets) > 0 else None,
        "cash_depletion_episodes": episodes,
        "cash_depleted_days": int(depleted.sum()),
        "max_underwater_days": rec_days,
        "unrecovered_at_end": unrecovered,
        "realized_pnl": round(realized, 2),
        "trades": trades,
        "avg_cash_ratio_pct": round(100 * float(np.mean(cash_arr / np.maximum(eq, 1e-9))), 2),
        "costs": round(costs, 2),
    }
