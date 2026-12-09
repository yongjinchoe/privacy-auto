from datetime import date, datetime, timedelta
from decimal import Decimal as D
import argparse

import src.main as m
from src.broker.base import BrokerOrder
from src.data.state_store import StateStore
from src.strategy.base import AccountState, MarketSnapshot, StrategyContext


class FakeAPI:
    def __init__(self, *a, **k):
        self.cancelled, self.submitted = [], []

    def list_reserved(self, s, e):
        return [{"rsev_acpt_srno": 44156, "rsev_acpt_date": "20261209"}, {"rsev_acpt_srno": 44157, "rsev_acpt_date": "20261209"}]

    def cancel(self, o):
        FakeAPI.last_cancel.append(o.broker_order_no)

    def find_order(self, k, o):
        return None

    def submit(self, o: BrokerOrder):
        o.broker_order_no = str(100 + len(FakeAPI.last_submit)); o.status = "ACCEPTED"
        FakeAPI.last_submit.append((o.side, str(o.price), o.qty))
        return o


def test_override_cancels_then_submits(tmp_path, monkeypatch):
    FakeAPI.last_cancel, FakeAPI.last_submit = [], []
    store = StateStore(tmp_path)
    td = date(2026, 12, 9)
    store.write("submitted_LIVE", {"a": {"no": "44156", "status": "ACCEPTED", "trade_date": "2026-12-09"},
                                   "b": {"no": "44157", "status": "ACCEPTED", "trade_date": "2026-12-09"}})
    store.write("override_LIVE", {"trade_date": "2026-12-09", "cancel": ["44156", "44157"], "orders": [
        {"side": "BUY", "leg": "BUY", "price": "31.61", "qty": 5},
        {"side": "SELL", "leg": "SELL_LOWER", "price": "34.28", "qty": 4},
        {"side": "SELL", "leg": "SELL_MIDDLE", "price": "56.76", "qty": 5},
        {"side": "SELL", "leg": "SELL_UPPER", "price": "72.40", "qty": 11}]})
    import src.broker.meritz_api as ma
    monkeypatch.setattr(ma, "MeritzAPI", FakeAPI)
    monkeypatch.setattr(m, "_store", lambda: store)
    monkeypatch.setattr(m, "_in_window", lambda risk, now=None: True)
    monkeypatch.setattr("src.execution.risk_manager.RiskManager.live_allowed", lambda self: True)
    cfg = m.load_strategy(); cfg["account_type"] = "LIVE"
    monkeypatch.setattr(m, "load_strategy", lambda: cfg)

    class FakeNow(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 9, 18, 40, tzinfo=tz)
    monkeypatch.setattr(m, "datetime", FakeNow)
    acct = AccountState("LIVE", D("2719.70"), 241, D("63.6121"), td, "CONFIRMED")
    ctx = StrategyContext(td, acct, MarketSnapshot(asof=date(2026, 12, 8), prev_close=D("32.79")), cfg, {}, None, [])
    monkeypatch.setattr(m, "cmd_predict", lambda a, save=True: (ctx, "RECOVERY", [], cfg))
    monkeypatch.setattr(m, "_risk_check", lambda c, i, cf, s, now=None: (None, i, None))
    monkeypatch.setattr(m, "_notify", lambda *a: None)
    rc = m.cmd_override(argparse.Namespace(confirm="", account=None, date=None))
    assert rc == 0
    assert FakeAPI.last_cancel == ["44156", "44157"]
    assert len(FakeAPI.last_submit) == 4
    sub = store.read("submitted_LIVE")
    assert sub["a"]["status"] == "CANCELLED" and sub["b"]["status"] == "CANCELLED"
    assert store.read("orders_LIVE")["2026-12-09"]["SELL_UPPER"]["price"] == "72.40"
    assert store.read("override_LIVE")["done"] is True
    assert m.cmd_override(argparse.Namespace(confirm="", account=None, date=None)) == 0   # 재실행 시 아무것도 안 함
    assert len(FakeAPI.last_submit) == 4
