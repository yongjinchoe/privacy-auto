import datetime as dt

import numpy as np
import pandas as pd
import pytest

from src.backtest.engine import compare_all, run
from src.backtest.execution_model import simulate
from src.core.money import D


@pytest.fixture
def df():
    rng = np.random.default_rng(1)
    n = 300
    c = 30 * np.exp(np.cumsum(rng.normal(0, 0.04, n)))
    idx = [dt.date(2022, 1, 3) + dt.timedelta(days=i) for i in range(n)]
    return pd.DataFrame({"open": c, "high": c * 1.03, "low": c * 0.97, "close": c, "volume": 1}, index=idx)


def test_limit_vwap_rules_match_observations():
    # 11/11: 매도 지정가 57.28, VWAP 66.39 → VWAP 로 체결
    r = simulate("SELL", "57.28", 6, {"vwap_1m": "66.39"}, "VWAP_1M")
    assert r.filled_qty == 6 and r.price == D("66.39")
    # 매수 지정가 54.21 < VWAP 66.39 → 미체결
    assert simulate("BUY", "54.21", 9, {"vwap_1m": "66.39"}, "VWAP_1M").filled_qty == 0


def test_conservative_is_not_better_than_optimistic():
    bar = {"high": 35, "low": 31, "close": 32}
    o = simulate("BUY", "33.5", 1, bar, "OPTIMISTIC")
    c = simulate("BUY", "33.5", 1, bar, "CONSERVATIVE")
    assert o.filled_qty == 1 and c.filled_qty == 1 and c.price >= o.price


def test_vwap_1m_requires_minute_data():
    with pytest.raises(ValueError):
        simulate("BUY", "33", 1, {"high": 1, "low": 1, "close": 1}, "VWAP_1M")


def test_engine_runs_all_policies(df):
    res = compare_all(df)
    assert {r["policy"] for r in res} >= {"BUY_HOLD", "CLASSIC_SPLIT", "V16_APPROX", "V16_LOT", "V16_OPTIMIZED"}
    for r in res:
        assert r["final_equity"] >= 0 and r["mdd_pct"] <= 0


def test_no_negative_cash(df):
    r = run(df, "V16_APPROX")
    assert r["final_equity"] > 0


def test_optimizer_market_models(monkeypatch):
    """시장 데이터가 있을 때 전일종가 기반 후보가 활성화되는지 (합성 종가)."""
    from src.analysis import optimizer as opt
    hist = opt.build_history()
    for h in hist:
        b, l = h["orders"].get("BUY"), h["orders"].get("SELL_LOWER")
        h["prev_close"] = (b.price + l.price) / 2 if b and l else (l.price / D("1.038") if l else None)
        h["atr"] = D("2")
    assert opt.enable_market_models(hist)
    rows = opt.evaluate_leg_models(hist)
    assert any(r["model"].startswith("BM1") for r in rows)


def test_walk_forward_no_future(monkeypatch):
    from src.analysis import optimizer as opt
    hist = opt.build_history()
    for i, h in enumerate(hist):
        assert all(f.trade_date < h["day"] for f in h["fills"])
