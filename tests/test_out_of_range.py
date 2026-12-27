from datetime import date, datetime, timezone

import pandas as pd
import pytest

from src.core.money import D
from src.data.market_data import splits_since
from src.execution.risk_manager import RiskContext, RiskManager, RiskViolation
from src.strategy.base import AccountState, OrderIntent

NOW = datetime(2026, 12, 23, 4, tzinfo=timezone.utc)


def o(side, leg, p, q=5):
    return OrderIntent(side, leg, D(p), q, account_type="PAPER")


def ctx(ref="80", **kw):
    return RiskContext(**{**dict(trade_date=date(2026, 12, 23), account=AccountState("PAPER", D("5000"), 200, D("60")),
                                 reference_price=D(ref), quote_asof=date(2026, 12, 22)), **kw})


@pytest.fixture
def orders():
    return [o("BUY", "BUY", "76.00"), o("SELL", "SELL_LOWER", "81.52"), o("SELL", "SELL_MIDDLE", "56.03"), o("SELL", "SELL_UPPER", "71.63")]


@pytest.fixture
def rm(rcfg, scfg, tmp_path):
    scfg["account_type"] = "PAPER"
    return RiskManager(dict(rcfg), scfg, root=tmp_path)


def test_block_all_mode_blocks_everything(rm, orders):
    rm.cfg["out_of_range_order"] = "BLOCK_ALL"
    with pytest.raises(RiskViolation, match="과도하게 낮음"):
        rm.check(orders, ctx(), now=NOW)


def test_skip_only_removes_the_bad_sell(rm, orders):
    rm.cfg["out_of_range_order"] = "SKIP_ORDER"
    ok = rm.check(orders, ctx(), now=NOW)
    assert [i.leg for i in ok] == ["BUY", "SELL_LOWER", "SELL_UPPER"]
    assert [i.leg for i in rm.skipped] == ["SELL_MIDDLE"]


def test_skip_bad_buy_keeps_sells(rm):
    rm.cfg["out_of_range_order"] = "SKIP_ORDER"
    ok = rm.check([o("BUY", "BUY", "55.00"), o("SELL", "SELL_LOWER", "81.52")], ctx(), now=NOW)
    assert [i.leg for i in ok] == ["SELL_LOWER"]


@pytest.mark.parametrize("kw,msg", [({"balance_matched": False}, "잔고"), ({"auth_ok": False}, "인증"),
                                    ({"quote_asof": date(2026, 12, 21)}, "STALE"), ({"trade_date": date(2026, 12, 25)}, "휴장")])
def test_system_failures_still_block_everything(rm, orders, kw, msg):
    rm.cfg["out_of_range_order"] = "SKIP_ORDER"
    with pytest.raises(RiskViolation, match=msg):
        rm.check(orders, ctx(**kw), now=NOW)


def test_other_limits_still_block(rm):
    rm.cfg["out_of_range_order"] = "SKIP_ORDER"
    with pytest.raises(RiskViolation, match="보유수량"):
        rm.check([o("SELL", "SELL_LOWER", "81.52", 199), o("SELL", "SELL_UPPER", "71.63", 5)], ctx(), now=NOW)


def test_splits_since():
    df = pd.DataFrame({"splits": [0.0, 15.0, 0.0]}, index=[date(2021, 3, 1), date(2021, 3, 2), date(2021, 3, 3)])
    assert splits_since(df, date(2021, 3, 1), date(2021, 3, 3)) == {date(2021, 3, 2): 15.0}
    assert splits_since(df, date(2021, 3, 2), date(2021, 3, 3)) == {}


def test_skipped_leg_stays_in_the_book_and_resumes(tmp_path, monkeypatch, rm, orders):
    import src.main as main
    from src.data.state_store import StateStore
    monkeypatch.setattr(main, "_store", lambda: StateStore(tmp_path / "s"))
    rm.cfg["out_of_range_order"] = "SKIP_ORDER"
    ok = rm.check(orders, ctx(), now=NOW)
    main._save_book("PAPER", date(2026, 12, 23), ok + rm.skipped, only_if_missing=True)
    book = StateStore(tmp_path / "s").read("orders_PAPER", {})["2026-12-23"]
    assert book["SELL_MIDDLE"]["price"] == "56.03" and len(book) == 4
