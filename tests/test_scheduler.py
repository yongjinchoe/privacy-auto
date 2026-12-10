from datetime import datetime, timezone
from decimal import Decimal as D

from src import scheduler
from src.strategy.base import AccountState
from src.strategy.capital import apply_capital, privacy_daily_cap


def at(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def test_cron_mapping_is_utc_of_kst_times():
    assert scheduler.step_from_cron("30 23 * * 1-5") == "fills"      # KST 08:30
    assert scheduler.step_from_cron("30 3 * * 1-5") == "predict"     # KST 12:30
    assert scheduler.step_from_cron("0 4 * * 1-5") == "submit"       # KST 13:00
    assert scheduler.step_from_cron("30 4 * * 1-5") == "confirm"     # KST 13:30
    assert scheduler.step_from_cron("30 6 * * 1-5") == "recheck"     # KST 15:30


def test_normal_day_runs():
    p = scheduler.plan("submit", at("2026-12-08T04:00"))
    assert p.run and str(p.us_date) == "2026-12-08"
    assert p.session_open_kst.hour == 23 and p.session_open_kst.minute == 30 and not p.dst


def test_holiday_skips():
    assert not scheduler.plan("predict", at("2026-12-25T03:30")).run           # 크리스마스
    assert not scheduler.plan("fills", at("2026-12-25T23:30")).run             # KST 12/26 아침 = 미국 12/25 휴장


def test_dst_open_time():
    p = scheduler.plan("submit", at("2026-07-06T04:00"))
    assert p.run and p.dst and p.session_open_kst.hour == 22 and p.session_open_kst.minute == 30


def test_early_close():
    p = scheduler.plan("fills", at("2026-11-27T23:30"))      # 추수감사절 다음날 조기폐장
    assert p.run and p.early_close and p.session_close_kst.hour == 3


def test_delayed_run_skipped():
    assert not scheduler.plan("submit", at("2026-12-08T07:00")).run
    assert scheduler.plan("submit", at("2026-12-08T07:00"), scheduled=False).run


def test_monday_fills_skip_sunday():
    # 월요일 KST 08:30 (일요일 UTC 23:30) 은 cron 에 없고, 계산상으로도 미국 일요일 → 생략
    assert not scheduler.plan("fills", at("2026-12-06T23:30")).run


def _cfg():
    return {"capital": {"principal_usd": "10000", "principal_source_by_account": {"LIVE": "ACCOUNT_TOTAL"}},
            "normal": {"daily_buy_budget_ratio": "0.1725"},
            "recovery": {"buy_budget_usd": "180", "buy_budget_by_account": {"LIVE": "PRINCIPAL_RATIO"},
                         "buy_budget_principal_ratio": "0.018"}}


def test_live_principal_is_account_total():
    cfg = _cfg()
    acct = AccountState("LIVE", D("2401.01"), 241, D("63.6121"), None, "CONFIRMED")
    info = apply_capital(cfg, acct, D("34.15"))
    assert D(info["principal_usd"]) == D("10631.16")
    assert D(cfg["recovery"]["buy_budget_usd"]) == D("191.36")  # PRINCIPAL_RATIO 지정 시
    assert privacy_daily_cap(cfg) == D("1833.88")


def test_paper_principal_fixed():
    cfg = _cfg()
    acct = AccountState("PAPER", D("158.96"), 124, D("85"), None, "CONFIRMED")
    apply_capital(cfg, acct, D("34.15"))
    assert cfg["capital"]["principal_usd"] == "10000" and cfg["recovery"]["buy_budget_usd"] == "180"


def test_submit_late_slot():
    assert scheduler.step_from_cron("30 9 * * 1-5") == "submit_late"   # KST 18:30
    assert scheduler.plan("submit_late", at("2026-12-09T09:30")).run       # 표준시 개장 23:30 → 22:30 까지 허용
    assert scheduler.plan("submit_late", at("2026-07-06T09:30")).run       # 서머타임 개장 22:30 → 21:30 까지 허용


def test_rejected_order_can_be_retried(tmp_path):
    from datetime import date
    from src.data.state_store import StateStore
    from src.execution.order_manager import OrderManager, client_key
    from src.strategy.base import OrderIntent
    from src.broker.mock_broker import MockBroker
    store = StateStore(tmp_path)
    it = OrderIntent("BUY", "BUY", D("31.87"), 5, "RECOVERY", "V16-H2", "LIVE")
    k = client_key(date(2026, 12, 9), "LIVE", it)
    store.write("submitted_LIVE", {k: {"no": None, "status": "ERROR", "trade_date": "2026-12-09"}})
    res = OrderManager(MockBroker(), store, live=True, account_type="LIVE").submit_all(date(2026, 12, 9), [it])
    assert res[0].status == "ACCEPTED"
    store.write("submitted_LIVE", {k: {"no": None, "status": "UNKNOWN", "trade_date": "2026-12-09"}})
    res = OrderManager(MockBroker(), store, live=True, account_type="LIVE").submit_all(date(2026, 12, 9), [it])
    assert res[0].status == "DUPLICATE_SKIPPED"


def test_live_sell_qty_scaled_once():
    from datetime import date
    from src.core.config import load_strategy
    from src.strategy.base import MarketSnapshot, OrderIntent, StrategyContext
    from src.strategy.recovery import RecoveryStrategy
    cfg = load_strategy(); cfg["account_type"] = "LIVE"
    acct = AccountState("LIVE", D("2860.77"), 237, D("63.6121"), date(2026, 12, 11), "CONFIRMED")
    prev = {"SELL_UPPER": OrderIntent("SELL", "SELL_UPPER", D("72.33"), 11, "RECOVERY", "V16-H2", "LIVE"),
            "SELL_MIDDLE": OrderIntent("SELL", "SELL_MIDDLE", D("56.71"), 5, "RECOVERY", "V16-H2", "LIVE")}
    ctx = StrategyContext(date(2026, 12, 11), acct, MarketSnapshot(asof=date(2026, 12, 10), prev_close=D("35")), cfg,
                          prev, date(2026, 12, 10), [])
    apply_capital(cfg, acct, D("35"))
    s = RecoveryStrategy(cfg)
    assert s.upper(ctx)[1] == 22 and s.middle(ctx, s.upper(ctx)[0])[1] == 10
    assert s.lower_sell_qty(ctx) == 8
    assert D(cfg["recovery"]["buy_budget_usd"]) == (D(cfg["capital"]["principal_usd"]) * D("0.0307")).quantize(D("0.01"))
    ctx2 = StrategyContext(date(2026, 12, 14), acct, ctx.market, cfg,
                           {k: OrderIntent(v.side, v.leg, v.price, 22 if k == "SELL_UPPER" else 10, "RECOVERY", "V16-H2", "LIVE")
                            for k, v in prev.items()}, date(2026, 12, 11), [])
    assert s.upper(ctx2)[1] == 22 and s.middle(ctx2, s.upper(ctx2)[0])[1] == 10   # 두 번 곱하지 않음
