from datetime import date

import pytest

from src.broker.mock_broker import MockBroker
from src.core.money import D
from src.data.state_store import StateStore, TamperError
from src.execution.order_manager import OrderManager
from src.strategy.base import OrderIntent

D8 = date(2026, 12, 8)


def intents():
    return [OrderIntent("BUY", "BUY", D("31.85"), 5), OrderIntent("SELL", "SELL_LOWER", D("34.38"), 4)]


def test_dry_run_never_calls_broker(tmp_path):
    b = MockBroker("1000", 100)
    res = OrderManager(b, StateStore(tmp_path), live=False, account_type="PAPER").submit_all(D8, intents())
    assert {r.status for r in res} == {"DRY_RUN"} and b.submit_calls == 0


def test_duplicate_prevented_across_runs(tmp_path):
    b = MockBroker("1000", 100)
    store = StateStore(tmp_path)
    OrderManager(b, store, True, "PAPER").submit_all(D8, intents())
    res = OrderManager(b, store, True, "PAPER").submit_all(D8, intents())
    assert {r.status for r in res} == {"DUPLICATE_SKIPPED"} and b.submit_calls == 2


def test_lost_response_checks_existing_order(tmp_path):
    b = MockBroker("1000", 100, fail_mode="LOST_RESPONSE")
    res = OrderManager(b, StateStore(tmp_path), True, "PAPER").submit_all(D8, intents())
    assert res[0].status == "ACCEPTED" and "조회" in res[0].message
    assert b.submit_calls == 2      # 재주문 없이 다음 주문만 제출


def test_lost_response_not_found_halts(tmp_path):
    class LostBroker(MockBroker):
        def submit(self, order):
            from src.broker.base import AmbiguousOrderResult
            self.submit_calls += 1
            raise AmbiguousOrderResult("timeout")
    b = LostBroker("1000", 100)
    res = OrderManager(b, StateStore(tmp_path), True, "PAPER").submit_all(D8, intents())
    assert res[0].status == "UNKNOWN_HALT" and len(res) == 1 and b.submit_calls == 1


def test_unsupported_order_type_no_fallback(tmp_path):
    class NoVwap(MockBroker):
        def submit(self, order):
            from src.broker.base import UnsupportedOrderType
            self.submit_calls += 1
            raise UnsupportedOrderType("VWAP 미지원")
    b = NoVwap("1000", 100)
    res = OrderManager(b, StateStore(tmp_path), True, "PAPER").submit_all(D8, intents())
    assert res[0].status == "REJECTED" and b.submit_calls == 1 and "대체 금지" in res[0].message


def test_prediction_log_is_append_only(tmp_path):
    s = StateStore(tmp_path)
    s.append_record("predictions", {"x": 1}, unique_key="2026-12-08|REFERENCE|V16-H1")
    with pytest.raises(TamperError):
        s.append_record("predictions", {"x": 2}, unique_key="2026-12-08|REFERENCE|V16-H1")
    p = tmp_path / "predictions.jsonl"
    p.write_text(p.read_text().replace('"x": 1', '"x": 9'))
    with pytest.raises(TamperError):
        s.read_records("predictions")
