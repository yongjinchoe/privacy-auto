from datetime import date

from src.core.money import D
from src.data.historical import load_balances, load_fills
from src.execution.reconciliation import implied_unknown_price, reconcile_series, replay
from src.strategy.base import AccountState


def test_observed_balances_reconcile():
    res = reconcile_series(load_balances(), load_fills())
    assert len(res) == 6
    assert all(r.ok for r in res), [(r.asof, r.cash_diff, r.qty_diff) for r in res]


def test_moving_average_cost_matches_confirmed():
    b = [x for x in load_balances() if x.asof.year == 2026]
    st = replay(b[0], load_fills(), date(2026, 11, 24)).state
    assert st.avg_price == D("93.376") and st.qty == 121


def test_unknown_fill_marks_estimated():
    b = [x for x in load_balances() if x.asof.year == 2026]
    rr = replay(b[2], load_fills(), date(2026, 12, 1))
    assert rr.state.status == "ESTIMATED" and len(rr.unknown_fills) == 1


def test_implied_unknown_price_is_flagged_inconsistent():
    """11/25 미확인 체결가를 현금으로 역산하면 30.46 → 지정가 30.37 초과. 11/30 '약 40.17' 근사값 오차 때문."""
    b = [x for x in load_balances() if x.asof.year == 2026]
    p = implied_unknown_price(b[2], b[3], load_fills())
    assert p == D("30.46") and p > D("30.37")


def test_sell_more_than_held_raises():
    import pytest
    from src.strategy.base import Fill
    st = AccountState("PAPER", D(0), 1, D(10), date(2026, 1, 2))
    with pytest.raises(ValueError):
        replay(st, [Fill(date(2026, 1, 2), "SELL", D(10), 2)], date(2026, 1, 5))
