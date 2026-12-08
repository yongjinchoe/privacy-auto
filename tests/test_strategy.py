from datetime import date

import pytest

from src.core import market_calendar as cal
from src.core.money import D, qty_from_budget, round_buy_price, round_sell_price
from src.data.historical import load_orders
from src.strategy.base import (AccountState, Fill, MarketSnapshot, MissingDataError, OrderIntent,
                               StrategyContext)
from src.strategy.depleted import DepletedStrategy
from src.strategy.lot_manager import LotLedger
from src.strategy.low_cash import LowCashStrategy
from src.strategy.mode_manager import ModeManager
from src.strategy.normal import NormalStrategy
from src.strategy.recovery import RecoveryStrategy, decay_steps


def ctx(scfg, d=date(2026, 12, 8), cash="158.96", qty=124, fills=None, prev=None, prev_day=date(2026, 12, 7),
        close=None, acct="PAPER"):
    scfg["account_type"] = acct
    return StrategyContext(d, AccountState(acct, D(cash), qty, D("85")), MarketSnapshot(prev_close=close),
                           scfg, prev or {}, prev_day, fills or [])


def test_money_rounding():
    assert round_buy_price("31.8578") == D("31.85")
    assert round_sell_price("34.3712") == D("34.38")
    assert round_buy_price("0.123456") == D("0.1234")
    assert qty_from_budget(1725, D("24.39")) == 70


def test_normal_qty_formula_matches_2025_observations(scfg):
    """2025-08-06~08 수량: 동일 데이터로 도출된 공식이므로 '적합도' 확인일 뿐."""
    s = NormalStrategy(scfg)
    for d, legs in load_orders().items():
        if d.year != 2025:
            continue
        lo, up = s.buy_quantities(D(1725), legs["BUY_OUTER"].price)
        assert (lo, up) == (legs["BUY_OUTER"].qty, legs["BUY_INNER"].qty)


def test_normal_odd_qty_goes_to_higher_price(scfg):
    s = NormalStrategy(scfg)
    lo, up = s.buy_quantities(D(1725), D("23.60"))   # 73주
    assert (lo, up) == (36, 37)


def test_normal_requires_reference_price(scfg):
    scfg["normal"]["reference_price"] = "PREV_CLOSE"
    with pytest.raises(MissingDataError):
        NormalStrategy(scfg).generate(ctx(scfg, cash="10000", qty=0))


def test_low_cash_never_exceeds_cash(scfg):
    scfg["normal"]["reference_price"] = "PREV_CLOSE"
    c = ctx(scfg, cash="300", qty=0, close=D("25"))
    intents = LowCashStrategy(scfg).generate(c)
    buy_total = sum(i.amount for i in intents if i.side == "BUY")
    assert 0 < buy_total <= D("300") - D(scfg["capital"]["cash_buffer_usd"])


def test_recovery_symmetric_around_last_fill(scfg):
    scfg["recovery"]["center_price"] = "LAST_FILL"
    scfg["recovery"]["buy_spread_pct"] = scfg["recovery"]["sell_spread_pct"] = "0.038"
    fills = [Fill(date(2026, 12, 7), "BUY", D("33.11"), 5)]
    prev = {"SELL_UPPER": OrderIntent("SELL", "SELL_UPPER", D("72.62"), 11),
            "SELL_MIDDLE": OrderIntent("SELL", "SELL_MIDDLE", D("57.03"), 5)}
    out = {i.leg: i for i in RecoveryStrategy(scfg).generate(ctx(scfg, fills=fills, prev=prev))}
    assert out["BUY"].price == D("31.85")          # 12/8 실제 31.85
    assert out["SELL_LOWER"].price == D("34.37")   # 12/8 실제 34.38 (1센트 차)
    assert out["SELL_UPPER"].price == D("72.47")   # 화요일 2회 하향 → 실제 72.47
    assert out["SELL_UPPER"].qty == 11


def test_recovery_buy_capped_by_cash(scfg):
    scfg["recovery"]["center_price"] = "LAST_FILL"
    fills = [Fill(date(2026, 12, 7), "BUY", D("33.11"), 5)]
    out = RecoveryStrategy(scfg).generate(ctx(scfg, cash="40", fills=fills))
    buys = [i for i in out if i.side == "BUY"]
    assert buys and buys[0].qty == 1 and buys[0].amount <= D(40)


def test_recovery_prev_close_center(scfg):
    out = {i.leg: i for i in RecoveryStrategy(scfg).generate(ctx(scfg, close=D("33.36")))}
    assert out["BUY"].price == round_buy_price(D("33.36") * (1 - D(scfg["recovery"]["buy_spread_pct"])))
    with pytest.raises(MissingDataError):
        RecoveryStrategy(scfg).generate(ctx(scfg, close=None))


def test_depleted_has_no_buy(scfg):
    scfg["recovery"]["center_price"] = "LAST_FILL"
    fills = [Fill(date(2026, 11, 17), "BUY", D("46.88"), 1)]
    out = DepletedStrategy(scfg).generate(ctx(scfg, d=date(2026, 11, 18), cash="9.46", fills=fills))
    assert all(i.side == "SELL" for i in out)


def test_sells_never_exceed_holding(scfg):
    scfg["recovery"]["center_price"] = "LAST_FILL"
    fills = [Fill(date(2026, 12, 7), "BUY", D("33.11"), 5)]
    prev = {"SELL_UPPER": OrderIntent("SELL", "SELL_UPPER", D("72.62"), 11),
            "SELL_MIDDLE": OrderIntent("SELL", "SELL_MIDDLE", D("57.03"), 5)}
    out = RecoveryStrategy(scfg).generate(ctx(scfg, qty=12, fills=fills, prev=prev))
    assert sum(i.qty for i in out if i.side == "SELL") <= 12


def test_future_leak_rejected(scfg):
    with pytest.raises(ValueError):
        ctx(scfg, fills=[Fill(date(2026, 12, 8), "BUY", D("31"), 1)])


def test_decay_steps_rule():
    assert decay_steps(date(2026, 12, 4), date(2026, 12, 7), "MON_HOLD_TUE_DOUBLE") == 0
    assert decay_steps(date(2026, 12, 7), date(2026, 12, 8), "MON_HOLD_TUE_DOUBLE") == 2
    assert decay_steps(date(2026, 12, 8), date(2026, 12, 9), "MON_HOLD_TUE_DOUBLE") == 1


def test_mode_manager_manual_default(scfg):
    mm = ModeManager(scfg)
    mode, sugg = mm.decide(AccountState("PAPER", D("9"), 125, D("93")), D("46"))
    assert mode == scfg["mode"]["manual_mode"]
    assert sugg == "DEPLETED"


def test_lot_ledger_lifo_and_persist(tmp_path):
    led = LotLedger("LIFO")
    led.open_lot(date(2026, 12, 2), 5, D("43.37"), target_price=D("47.40"), mode="RECOVERY")
    led.open_lot(date(2026, 12, 4), 4, D("38.50"), target_price=D("40.02"))
    pnl = led.apply_sell(date(2026, 12, 5), 4, D("40.02"))
    assert pnl == D("6.08") and led.total_qty() == 5
    led.set_target("L0001", date(2026, 12, 6), D("47.00"))
    p = tmp_path / "ledger.json"
    led.save(p)
    led2 = LotLedger.load(p)
    assert led2.total_qty() == 5 and len(led2.get("L0001").target_history) == 2
    with pytest.raises(ValueError):
        led2.apply_sell(date(2026, 12, 7), 6, D("50"))


def test_calendar():
    assert not cal.is_trading_day(date(2026, 11, 26))   # Thanksgiving
    assert cal.is_early_close(date(2026, 11, 27))
    assert not cal.is_trading_day(date(2026, 12, 25))
    assert cal.is_trading_day(date(2026, 12, 8))
    assert cal.is_dst(date(2026, 7, 1)) and not cal.is_dst(date(2026, 12, 8))
    assert cal.next_trading_day(date(2026, 11, 25)) == date(2026, 11, 27)


def test_middle_prev_ratio(scfg):
    scfg["recovery"]["center_price"] = "LAST_FILL"
    fills = [Fill(date(2026, 12, 7), "BUY", D("33.11"), 5)]
    prev = {"SELL_UPPER": OrderIntent("SELL", "SELL_UPPER", D("72.62"), 11),
            "SELL_MIDDLE": OrderIntent("SELL", "SELL_MIDDLE", D("57.03"), 5)}
    out = {i.leg: i for i in RecoveryStrategy(scfg).generate(ctx(scfg, fills=fills, prev=prev))}
    assert out["SELL_MIDDLE"].price == D("56.91")   # 실제 56.89
