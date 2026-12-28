from datetime import date
from decimal import Decimal as Dm

import pytest

from src.vr import vr5
from src.vr.runner import init_state, reconcile, roll_cycle, fills_since

P = vr5.VRParams()


def test_v_update_basic_formula():
    assert vr5.next_v("8917.10", "2989.09", 10) == Dm("9216.01")
    assert vr5.next_v("8917.10", "2989.09", 10, "100") == Dm("9316.01")


def test_band_15pct():
    low, high = vr5.bands("10000", "0.15")
    assert (low, high) == (Dm("8500.00"), Dm("11500.00"))


def test_pool_75pct_cap_stops_before_exceeding():
    pool = Dm("2989.09")
    cap = pool * Dm("0.75")
    rungs = vr5.buy_ladder("8917.10", 230, cap, P)
    cost = sum(r.price * (1 + P.fee_rate) for r in rungs)
    assert cost <= cap
    nxt = vr5.round_buy_price(vr5.bands("8917.10", P.band)[0] / (230 + len(rungs) + 1))
    assert cost + nxt * (1 + P.fee_rate) > cap          # 한 단계 더 사면 한도 초과
    assert all(r.qty == 1 for r in rungs)
    assert [r.price for r in rungs] == sorted([r.price for r in rungs], reverse=True)


def test_buy_and_sell_prices_follow_formula_with_tick_rounding():
    low, high = vr5.bands("8917.10", "0.15")
    b = vr5.buy_ladder("8917.10", 230, 1000, P)
    s = vr5.sell_ladder("8917.10", 230, P)
    assert b[0].price == Dm("32.81")            # 7579.535/231 = 32.8118 → 내림
    assert b[0].price == (low / 231).quantize(Dm("0.01"), rounding="ROUND_FLOOR")
    assert s[0].price == (high / 229).quantize(Dm("0.01"), rounding="ROUND_CEILING")
    assert len(s) == 229 and s[-1].price == (high / 1).quantize(Dm("0.01"), rounding="ROUND_CEILING")
    for r in b + s:
        assert r.price == r.price.quantize(Dm("0.01"))


def test_10_trading_days_skip_holidays():
    assert vr5.add_trading_days(date(2026, 12, 28), 10) == date(2027, 1, 12)   # 1/1 휴장 제외
    assert vr5.add_trading_days(date(2026, 12, 23), 1) == date(2026, 12, 24)
    assert vr5.add_trading_days(date(2026, 12, 24), 1) == date(2026, 12, 28)   # 12/25 휴장, 주말
    assert vr5.first_trading_day_on_or_after(date(2026, 12, 27)) == date(2026, 12, 28)


def test_merge_keeps_qty_and_uses_far_price():
    rungs = vr5.sell_ladder("8917.10", 230, P)[:40]
    m = vr5.merge(rungs, 15)
    assert len(m) <= 15 and sum(r.qty for r in m) == 40
    assert m[0].price == rungs[m[0].level - 1].price and m[0].price >= rungs[0].price


def test_window_filters_unreachable_levels():
    s = vr5.sell_ladder("8917.10", 230, P)
    w = vr5.window(s, "38.77", "0.30")
    assert w and all(r.price <= Dm("38.77") * Dm("1.3") for r in w)


def test_duplicate_order_prevention():
    td = date(2026, 12, 28)
    b = vr5.buy_ladder("8917.10", 230, 500, P)
    keys = {vr5.client_key(td, 1, r) for r in b[:3]}
    left = vr5.dedupe(keys, td, 1, b)
    assert len(left) == len(b) - 3
    assert vr5.dedupe(set(), td, 1, b + b) == b            # 같은 계획 두 번 → 한 번만


def test_plan_day_respects_orderable_cash_and_holdings():
    dp = vr5.plan_day("8917.10", 230, "2989.09", "2241.82", "0", "100", "38.77", P)
    assert sum(r.amount() for r in dp.buys) <= 100
    assert sum(r.qty for r in dp.sells) <= 230


def _snap(qty=230, cash="3049.08", active=(), ex=()):
    return {"asof_kst": "x", "qty": qty, "orderable_usd": cash, "prev_close": "38.77", "prev_close_date": "2026-12-24",
            "active_reserved": list(active), "executions": list(ex)}


def test_init_and_reconcile_mismatch_stops():
    st = init_state(date(2026, 12, 28), _snap(), P)
    assert st["V"] == "8917.10" and st["next_update_date"] == "2027-01-12"
    assert st["cycle_buy_cap"] == "2286.81"
    assert reconcile(st, _snap(), date(2026, 12, 29), P) == []
    assert reconcile(st, _snap(qty=231), date(2026, 12, 29), P)           # 체결 기록 없이 수량 변함
    ex = [{"oder_date": "20261228", "side": "BUY", "qty": "1", "amount": "32.95"}]
    assert reconcile(st, _snap(qty=231, cash="3016.13", ex=ex), date(2026, 12, 29), P) == []
    assert reconcile(st, _snap(cash="2000"), date(2026, 12, 29), P)        # 현금 불일치
    assert reconcile(st, _snap(active=[{"rsev_acpt_srno": 1}]), date(2026, 12, 29), P)  # 모르는 예약주문


def test_roll_cycle():
    st = init_state(date(2026, 12, 28), _snap(), P)
    st = roll_cycle(st, _snap(cash="3000"), date(2027, 1, 12), P)
    assert st["cycle_no"] == 2 and st["V"] == str(vr5.next_v("8917.10", "3000", 10))
    assert st["next_update_date"] == "2027-01-27"   # 1/19 휴장


def test_next_day_reregisters_window_levels_without_refilling_or_breaking_cap():
    """1일차 종가 30 으로 하락 → 매수 일부 체결 → 2일차: 빠졌던 하단 단계가 들어오고, 체결분은 다시 안 나가고, 사이클 한도 유지."""
    from src.vr.runner import init_state, reconcile, fills_since
    snap1 = _snap()
    st = init_state(date(2026, 12, 28), snap1, P)
    cap = Dm(st["cycle_buy_cap"])
    d1 = vr5.plan_day(st["V"], 230, st["pool_at_cycle_start"], cap, 0, snap1["orderable_usd"], "38.77", P)
    low1 = min(r.price for r in d1.buys)
    filled = [r for r in d1.buys if r.price >= Dm("30.00")]          # LOC 매수: 종가 ≤ 주문가면 체결
    fq = sum(r.qty for r in filled)
    famt = sum(r.amount() for r in filled)
    ex = [{"oder_date": "20261228", "side": "BUY", "qty": str(fq), "amount": str(famt)}]
    snap2 = _snap(qty=230 + fq, cash=str(Dm("3049.08") - famt), ex=ex)
    snap2["prev_close"] = "30.00"
    assert reconcile(st, snap2, date(2026, 12, 29), P) == []
    _, bamt, _, _ = fills_since(snap2, date(2026, 12, 28))
    spent = bamt * (1 + P.fee_rate)
    d2 = vr5.plan_day(st["V"], 230 + fq, st["pool_at_cycle_start"], cap, spent, snap2["orderable_usd"], "30.00", P)
    # 1) 1일차 ±30% 밖이던 더 낮은 단계가 2일차에 등록됨
    assert min(r.price for r in d2.buys) < low1
    # 2) 체결된 단계는 다시 안 나감: 2일차 첫 단계 = low/(보유+1), 1일차 체결가들보다 낮음
    assert max(r.price for r in d2.buys) < min(r.price for r in filled)
    assert d2.buy_full[0].level == 1 and d2.buy_full[0].price == vr5.round_buy_price(vr5.bands(st["V"], P.band)[0] / (230 + fq + 1))
    # 3) 사이클 누적 매수 (체결 + 2일차 전체 사다리) ≤ 한도
    assert spent + sum(r.price * (1 + P.fee_rate) for r in d2.buy_full) <= cap
    # 매도도 보유수량 기준으로 다시 계산
    assert sum(r.qty for r in d2.sells) <= 230 + fq


def test_original_ladder_formula_first_row_uses_q():
    from dataclasses import replace
    o = replace(P, ladder_formula="ORIGINAL")
    low, high = vr5.bands("8917.10", "0.15")
    b, s = vr5.buy_ladder("8917.10", 230, 1000, o), vr5.sell_ladder("8917.10", 230, o)
    assert b[0].price == vr5.round_buy_price(low / 230) and b[1].price == vr5.round_buy_price(low / 231)
    assert s[0].price == vr5.round_sell_price(high / 230) and s[-1].price == vr5.round_sell_price(high / 1)
    assert len(s) == 230
    cur = vr5.buy_ladder("8917.10", 230, 1000, P)
    assert b[1].price == cur[0].price                      # 원문 식은 현재 식보다 한 단계 앞에서 시작


def test_investment_type_ratio_and_default_config():
    import yaml
    from pathlib import Path
    cfg = yaml.safe_load(Path("config/vr5.yaml").read_text())
    p = vr5.VRParams.from_config(cfg, env={})
    assert p.investment_type == "ACCUMULATE" and p.pool_buy_limit_ratio == Dm("0.75")
    assert p.ladder_formula == "ORIGINAL" and p.v_formula == "BASIC"   # 2026-12-28 승인: 원문 식, 75%
    assert vr5.VRParams.from_config({**cfg, "investment_type": "LUMP"}, env={}).pool_buy_limit_ratio == Dm("0.50")
    assert vr5.VRParams.from_config({**cfg, "investment_type": "WITHDRAW"}, env={}).pool_buy_limit_ratio == Dm("0.25")
    assert vr5.VRParams.from_config({**cfg, "pool_buy_limit_ratio": "0.6"}, env={}).pool_buy_limit_ratio == Dm("0.6")


def test_skill_v_formula_is_optional():
    assert vr5.next_v("10000", "3000", 10) == Dm("10300.00")
    # E=11000: + (11000−10000)/(2√10) = 158.11
    assert vr5.next_v("10000", "3000", 10, 0, "SKILL", "11000") == Dm("10458.11")
