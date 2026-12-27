from datetime import date, datetime, timezone

import pytest

from src.core.money import D
from src.execution.risk_manager import RiskContext, RiskManager, RiskViolation
from src.strategy.base import AccountState, OrderIntent

NOW = datetime(2026, 12, 8, 3, 0, tzinfo=timezone.utc)
QT = datetime(2026, 12, 7, 21, 0, tzinfo=timezone.utc)


def rc(**kw):
    base = dict(trade_date=date(2026, 12, 8), account=AccountState("PAPER", D("300"), 124, D("85")),
                reference_price=D("33.11"), quote_time=QT, quote_asof=date(2026, 12, 7))
    base.update(kw)
    return RiskContext(**base)


def buy(p="31.85", q=5):
    return OrderIntent("BUY", "BUY", D(p), q, account_type="PAPER")


def sell(p="34.38", q=4, leg="SELL_LOWER"):
    return OrderIntent("SELL", leg, D(p), q, account_type="PAPER")


@pytest.fixture
def rm(rcfg, scfg, tmp_path):
    scfg["account_type"] = "PAPER"
    rcfg["out_of_range_order"] = "BLOCK_ALL"     # 제외 방식(SKIP_ORDER)은 test_out_of_range.py 에서 검증
    return RiskManager(rcfg, scfg, root=tmp_path)


def test_ok(rm):
    assert len(rm.check([buy(), sell()], rc(), now=NOW)) == 2


@pytest.mark.parametrize("kw,intents,msg", [
    ({"account": AccountState("PAPER", D("100"), 124, D(85))}, [buy()], "주문가능금액"),
    ({}, [sell(q=125)], "보유수량"),
    ({"trade_date": date(2026, 11, 26)}, [buy()], "휴장"),
    ({"quote_asof": None}, [buy()], "기준일 없음"),
    ({"reference_price": None}, [buy()], "기준 시세"),
    ({"balance_matched": False}, [buy()], "잔고 불일치"),
    ({"auth_ok": False}, [buy()], "인증"),
    ({}, [buy("20.00")], "이상치"),
    ({"quote_asof": date(2026, 12, 4)}, [buy()], "오래된"),
    ({}, [buy("31.855")], "호가단위"),
    ({}, [buy(), buy()], "중복"),
    ({}, [OrderIntent("BUY", "BUY", D("31.85"), 1, account_type="LIVE")], "계좌"),
])
def test_violations(rm, kw, intents, msg):
    with pytest.raises(RiskViolation, match=msg):
        rm.check(intents, rc(**kw), now=NOW)


def test_daily_max(rm, rcfg):
    rm.cfg["max_daily_buy_usd"] = "100"
    with pytest.raises(RiskViolation, match="일일 최대"):
        rm.check([buy()], rc(), now=NOW)


def test_open_sells_plus_new_exceed(rm):
    with pytest.raises(RiskViolation, match="미체결 매도"):
        rm.check([sell(q=10)], rc(open_sell_qty=120), now=NOW)


def test_kill_switch(rm, tmp_path, rcfg):
    p = tmp_path / rcfg["kill_switch_file"]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x")
    with pytest.raises(RiskViolation, match="Kill Switch"):
        rm.check([buy()], rc(), now=NOW)


def test_live_disabled_by_default(rm, tmp_path, rcfg):
    assert rm.live_allowed() is False
    rm.cfg["dry_run"] = False
    rm.cfg["live_enabled"] = True
    assert rm.live_allowed() is False          # 승인 파일 없음
    p = tmp_path / rcfg["live_approval_file"]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("approved")
    rm.cfg["live_strategy"] = "VR5"
    assert rm.live_allowed() is False          # LIVE 가 VR5.0 전용이면 PRIVACY 경로 차단
    rm.cfg["live_strategy"] = "PRIVACY"
    assert rm.live_allowed() is True


def test_config_rejects_fallback(rcfg):
    from src.core.config import ConfigError, validate_risk
    rcfg["allow_order_type_fallback"] = True
    with pytest.raises(ConfigError):
        validate_risk(rcfg)
    rcfg["allow_order_type_fallback"] = False
    rcfg["order_type"] = "LIMIT"
    with pytest.raises(ConfigError):
        validate_risk(rcfg)


def test_config_rejects_other_symbol(scfg):
    from src.core.config import ConfigError, validate_strategy
    scfg["symbol"] = "TQQQ"
    with pytest.raises(ConfigError):
        validate_strategy(scfg)
