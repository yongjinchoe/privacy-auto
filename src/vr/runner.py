"""VR5.0 실행기. 기본은 DRY_RUN (계획표만 만들고 주문·취소·상태 변경 없음).

python -m src.vr.runner plan [--trade-date YYYY-MM-DD] [--snapshot file.json]
  - API(또는 스냅샷)에서 ① 활성 예약주문 ② 실제 보유수량 ③ 주문가능 USD ④ 직전 정규장 종가를 읽고
    상태 파일(state/vr5_LIVE.json)과 대조한다. 불일치면 중단·알림.
  - 실주문은 아래가 모두 참일 때만: 환경변수 DRY_RUN=false, LIVE_CONFIRM=true, risk.yaml dry_run=false·live_enabled=true,
    state/LIVE_APPROVED 존재, state/KILL_SWITCH 없음, endpoints 의 예약 LOC/지정가 verified=true.
  - 기존 주문 취소는 이 실행기에 없다 (사용자 승인 후 별도 단계).
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from src.core.market_calendar import is_trading_day, prev_trading_day, us_trade_date_for_kst
from src.core.money import D, money
from src.vr import vr5

ROOT = Path(__file__).resolve().parents[2]
KST = ZoneInfo("Asia/Seoul")
STATE = ROOT / "state" / "vr5_LIVE.json"
OUT = ROOT / "out" / "vr5"


class StopRun(Exception):
    """대조 불일치·안전장치 → 중단하고 알림."""


def load_params() -> vr5.VRParams:
    return vr5.VRParams.from_config(yaml.safe_load((ROOT / "config" / "vr5.yaml").read_text()))


def read_state():
    return json.loads(STATE.read_text()) if STATE.exists() else None


def write_state(st):
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n")


# ---------- 계좌 조회 (읽기 전용) ----------
def fetch_snapshot(trade_date: date, since: date | None) -> dict:
    from src.broker.meritz_api import MeritzAPI
    api = MeritzAPI()
    b = api.get_balance()
    cash = api.get_orderable_cash()
    prev = prev_trading_day(trade_date)
    close = api.get_daily_close(prev)
    active = api.list_reserved(trade_date - timedelta(days=7), trade_date + timedelta(days=30), only_active=True)
    ex = api.list_executions(since, datetime.now(KST).date()) if since else []
    return {"asof_kst": datetime.now(KST).isoformat(timespec="seconds"), "qty": b["qty"], "orderable_usd": str(cash),
            "usd_deposit": str(b.get("usd_deposit")), "prev_close_date": prev.isoformat(),
            "prev_close": None if close is None else str(close),
            "active_reserved": [{k: r.get(k) for k in ("rsev_acpt_date", "rsev_acpt_srno", "seln_byov_clcd", "rsev_aspr_tpcd",
                                                       "odqt", "ovrs_stck_oder_prc", "oder_sta_date", "oder_fin_date")}
                                for r in active],
            "executions": [{"oder_date": e.get("oder_date"), "side": "BUY" if str(e.get("seln_byov_clcd")) == "2" else "SELL",
                            "qty": str(e.get("cntg_dqty") or 0), "amount": str(e.get("cntg_camt") or 0),
                            "order_price": str(e.get("ovrs_stck_oder_prc") or "")} for e in ex]}


def fills_since(snap, start: date):
    buy_q = sell_q = 0
    buy_amt = sell_amt = Decimal(0)
    for e in snap.get("executions", []):
        d = str(e.get("oder_date") or "")
        if d and d < start.strftime("%Y%m%d"):
            continue
        q, a = int(D(e["qty"])), D(e["amount"])
        if e["side"] == "BUY":
            buy_q, buy_amt = buy_q + q, buy_amt + a
        else:
            sell_q, sell_amt = sell_q + q, sell_amt + a
    return buy_q, buy_amt, sell_q, sell_amt


# ---------- 상태 ----------
def init_state(trade_date: date, snap: dict, p: vr5.VRParams) -> dict:
    start = vr5.first_trading_day_on_or_after(trade_date)
    ref = D(snap["prev_close"])
    pool = D(snap["orderable_usd"])
    return {"strategy_version": "VR5.0-BASIC", "ticker": p.ticker, "g": p.g, "band": str(p.band),
            "cycle_no": 1, "cycle_start_date": start.isoformat(),
            "next_update_date": vr5.add_trading_days(start, p.cycle_trading_days).isoformat(),
            "V": str(vr5.initial_v(snap["qty"], ref)), "V_ref_price": str(ref), "V_ref_date": snap["prev_close_date"],
            "pool_at_cycle_start": str(money(pool)), "cycle_buy_cap": str(money(pool * p.pool_buy_limit_ratio)),
            "shares_at_cycle_start": int(snap["qty"]), "cash_at_cycle_start": str(money(pool)),
            "submitted": {}, "history": []}


def reconcile(st: dict, snap: dict, trade_date: date, p: vr5.VRParams) -> list[str]:
    """상태 파일 vs 실제 계좌. 불일치 목록 (비면 통과)."""
    problems = []
    start = date.fromisoformat(st["cycle_start_date"])
    bq, bamt, sq, samt = fills_since(snap, start)
    exp_qty = st["shares_at_cycle_start"] + bq - sq
    if int(snap["qty"]) != exp_qty:
        problems.append(f"보유수량 불일치: 계좌 {snap['qty']}주, 상태+체결 기준 {exp_qty}주")
    exp_cash = D(st["cash_at_cycle_start"]) - bamt + samt
    tol = max(p.cash_tolerance_usd, exp_cash.copy_abs() * Decimal("0.02"))   # 원화 자동환전 환율 변동 허용
    if (D(snap["orderable_usd"]) - exp_cash).copy_abs() > tol:
        problems.append(f"주문가능 USD 불일치: 계좌 {snap['orderable_usd']}, 상태+체결 기준 {money(exp_cash)} (허용 ±{money(tol)})")
    ours = {str(o.get("broker_order_no")) for day in st.get("submitted", {}).values() for o in day}
    foreign = [r for r in snap["active_reserved"] if str(r.get("rsev_acpt_srno")) not in ours]
    if foreign:
        problems.append(f"상태 파일에 없는 활성 예약주문 {len(foreign)}건 (예: {foreign[0]}) → 중복 위험, 사용자 확인 필요")
    return problems


def roll_cycle(st: dict, snap: dict, trade_date: date, p: vr5.VRParams) -> dict:
    """10 거래일 갱신: V_next = V + Pool/G + 추가입금. Pool 은 갱신 시점 실제 주문가능 USD."""
    pool = D(snap["orderable_usd"])
    v_old = D(st["V"])
    equity = D(snap["qty"]) * D(snap["prev_close"])
    v_new = vr5.next_v(v_old, pool, p.g, p.additional_deposit_usd, p.v_formula, equity)
    st["history"].append({k: st[k] for k in ("cycle_no", "cycle_start_date", "next_update_date", "V", "pool_at_cycle_start", "cycle_buy_cap")})
    start = trade_date
    st.update({"cycle_no": st["cycle_no"] + 1, "cycle_start_date": start.isoformat(),
               "next_update_date": vr5.add_trading_days(start, p.cycle_trading_days).isoformat(),
               "V": str(v_new), "pool_at_cycle_start": str(money(pool)),
               "cycle_buy_cap": str(money(pool * p.pool_buy_limit_ratio)),
               "shares_at_cycle_start": int(snap["qty"]), "cash_at_cycle_start": str(money(pool))})
    return st


# ---------- 실주문 게이트 ----------
def live_gate() -> list[str]:
    why = []
    if os.environ.get("DRY_RUN", "true").lower() != "false":
        why.append("DRY_RUN=true (기본값)")
    if os.environ.get("LIVE_CONFIRM", "").lower() != "true":
        why.append("LIVE_CONFIRM=true 없음")
    risk = yaml.safe_load((ROOT / "config" / "risk.yaml").read_text())
    if risk.get("dry_run", True) or not risk.get("live_enabled", False):
        why.append("risk.yaml 잠금 (dry_run/live_enabled)")
    if str(risk.get("live_strategy", "")).upper() != "VR5":
        why.append("risk.yaml live_strategy 가 VR5 아님")
    if not (ROOT / risk["live_approval_file"]).exists():
        why.append("승인 파일 없음")
    if (ROOT / risk["kill_switch_file"]).exists():
        why.append("KILL_SWITCH 켜짐")
    if os.environ.get("LIVE_ENABLED", "") == "false":
        why.append("저장소 변수 LIVE_ENABLED=false")
    return why


# ---------- 출력 ----------
def write_outputs(trade_date, st, dp, p, snap, status):
    OUT.mkdir(parents=True, exist_ok=True)
    tag = trade_date.isoformat()
    with open(OUT / f"plan_{tag}.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["trade_date", "cycle", "side", "order_type", "levels", "price", "qty", "amount", "client_key"])
        for r in dp.buys + dp.sells:
            w.writerow([tag, st["cycle_no"], r.side, p.order_type, f"{r.first_level}-{r.level}", r.price, r.qty,
                        money(r.amount()), vr5.client_key(trade_date, st["cycle_no"], r)])
    t = dp.totals(p.fee_rate)
    lines = [f"# VR5.0 기본 주문 계획 {tag} (미국 거래일) — {status}", "",
             f"- 계좌 조회 {snap['asof_kst']}: 보유 {snap['qty']}주, 주문가능 USD {snap['orderable_usd']}, 활성 예약 {len(snap['active_reserved'])}건",
             f"- 기준가 {snap['prev_close']} ({snap['prev_close_date']} 종가)",
             f"- 사이클 {st['cycle_no']}: 시작 {st['cycle_start_date']}, 다음 V 갱신 {st['next_update_date']}",
             f"- V {st['V']}, 밴드 {dp.low} ~ {dp.high} (±{p.band})",
             f"- Pool {st['pool_at_cycle_start']}, 사이클 매수 한도(×{p.pool_buy_limit_ratio}) {st['cycle_buy_cap']}, 남은 한도 {dp.buy_budget_left}",
             f"- 다음 V(지금 Pool 기준 예상) = V + Pool/{p.g} + {p.additional_deposit_usd} = {vr5.next_v(st['V'], st['pool_at_cycle_start'], p.g, p.additional_deposit_usd)}",
             f"- 전체 사다리: 매수 {len(dp.buy_full)}단계 ({dp.buy_full[0].price if dp.buy_full else '-'} ~ {dp.buy_full[-1].price if dp.buy_full else '-'}), "
             f"매도 {len(dp.sell_full)}단계 ({dp.sell_full[0].price if dp.sell_full else '-'} ~ {dp.sell_full[-1].price if dp.sell_full else '-'})",
             f"- 오늘 등록분: 기준가 ±{p.price_window_pct} 안, 한쪽 최대 {p.max_orders_per_side}건 (초과 시 합침={p.merge_when_exceeded}), 주문유형 {p.order_type}",
             f"- 합계: 매수 {t['buy_orders']}건 {t['buy_qty']}주 ${t['buy_amount']} (수수료 {p.fee_rate} 포함 ${t['buy_amount_with_fee']}), "
             f"매도 {t['sell_orders']}건 {t['sell_qty']}주 ${t['sell_amount']}", "",
             "| 방향 | 단계 | 가격 | 수량 | 금액 |", "|---|---|---|---|---|"]
    for r in dp.buys + dp.sells:
        lines.append(f"| {'매수' if r.side == 'BUY' else '매도'} | {r.first_level}-{r.level} | {r.price} | {r.qty} | {money(r.amount())} |")
    lines += [""] + [f"- 참고: {n}" for n in dp.notes]
    (OUT / f"plan_{tag}.md").write_text("\n".join(lines) + "\n")
    (OUT / f"snapshot_{tag}.json").write_text(json.dumps(snap, ensure_ascii=False, indent=2) + "\n")
    (OUT / f"state_preview_{tag}.json").write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n")
    print("\n".join(lines))


def cmd_plan(args) -> int:
    p = load_params()
    now = datetime.now(KST)
    trade_date = date.fromisoformat(args.trade_date) if args.trade_date else us_trade_date_for_kst(now)
    if not is_trading_day(trade_date):
        print(f"{trade_date} 미국 휴장일 → 주문 없음")
        return 0
    st = read_state()
    since = date.fromisoformat(st["cycle_start_date"]) - timedelta(days=1) if st else None
    snap = json.loads(Path(args.snapshot).read_text()) if args.snapshot else fetch_snapshot(trade_date, since)
    if snap.get("prev_close") in (None, "None", ""):
        raise StopRun("직전 정규장 종가 없음 → 중단")
    status = "DRY_RUN"
    if st is None:
        if snap["active_reserved"]:
            raise StopRun(f"VR5.0 시작 전인데 활성 예약주문 {len(snap['active_reserved'])}건 → 기존 주문 정리(사용자 승인) 필요")
        st = init_state(trade_date, snap, p)
        status += " · Cycle 1 초기화 미리보기(저장 안 함)"
    else:
        problems = reconcile(st, snap, trade_date, p)
        if problems:
            raise StopRun("; ".join(problems))
        if trade_date >= date.fromisoformat(st["next_update_date"]):
            st = roll_cycle(st, snap, trade_date, p)
            status += f" · 사이클 {st['cycle_no']} 갱신"
    bq, bamt, _, _ = fills_since(snap, date.fromisoformat(st["cycle_start_date"]))
    spent = bamt * (1 + p.fee_rate)
    dp = vr5.plan_day(st["V"], int(snap["qty"]), st["pool_at_cycle_start"], st["cycle_buy_cap"], spent,
                      snap["orderable_usd"], snap["prev_close"], p)
    keys = {o["client_key"] for o in st.get("submitted", {}).get(trade_date.isoformat(), []) if o.get("status") != "ERROR"}
    dp.buys = vr5.dedupe(keys, trade_date, st["cycle_no"], dp.buys)
    dp.sells = vr5.dedupe(keys, trade_date, st["cycle_no"], dp.sells)
    day_recs = st.get("submitted", {}).get(trade_date.isoformat(), [])
    already = bool(day_recs) and all(o.get("status") == "ACCEPTED" for o in day_recs) and not args.only_lowest_buy \
        and len(day_recs) > 1
    if already:   # 그 거래일 등록을 이미 마침 → 재계산값이 조금 달라도 추가 등록하지 않는다 (중복 방지)
        dp.buys, dp.sells = [], []
        dp.notes.append(f"{trade_date} 예약 {len(day_recs)}건 이미 등록됨 → 추가 등록 없음")
    if args.only_lowest_buy:
        dp.buys, dp.sells = dp.buys[-1:], []
        if dp.buys and dp.buys[0].qty != 1:
            raise StopRun("시험 주문은 1주여야 함")
    blocked = live_gate()
    if args.live and not blocked:
        status = "LIVE"
        submit_live(trade_date, st, dp, p)
        write_state(st)
    elif args.live:
        status = "DRY_RUN (실주문 차단: " + ", ".join(blocked) + ")"
    write_outputs(trade_date, st, dp, p, snap, status)
    return 0


def submit_live(trade_date, st, dp, p):
    from src.broker.base import BrokerOrder
    from src.broker.meritz_api import MeritzAPI
    api = MeritzAPI(allow_orders=True)   # live_gate 통과 후에만 호출됨
    day = st.setdefault("submitted", {}).setdefault(trade_date.isoformat(), [])
    for r in dp.buys + dp.sells:
        k = vr5.client_key(trade_date, st["cycle_no"], r)
        o = BrokerOrder(client_key=k, symbol=p.ticker, side=r.side, price=r.price, qty=r.qty, order_type=p.order_type,
                        reserved=True, raw={"trade_date": trade_date.isoformat()})
        rec = {"client_key": k, "side": r.side, "price": str(r.price), "qty": r.qty}
        try:
            api.submit(o)
            rec.update(status=o.status, broker_order_no=o.broker_order_no)
        except Exception as exc:  # 한 건 실패 시 나머지 중단 (부분 등록 상태는 기록)
            rec.update(status="ERROR", error=str(exc)[:300])
            day.append(rec)
            write_state(st)
            raise StopRun(f"주문 실패로 중단: {k}: {exc}")
        day.append(rec)
        write_state(st)


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("plan")
    pl.add_argument("--trade-date")
    pl.add_argument("--snapshot")
    pl.add_argument("--live", action="store_true", help="게이트를 모두 통과할 때만 실주문")
    pl.add_argument("--only-lowest-buy", action="store_true", help="첫 시험: 가장 낮은 매수 1건만 등록")
    args = ap.parse_args(argv)
    try:
        return cmd_plan(args)
    except StopRun as exc:
        msg = f"[VR5.0] 중단: {exc}"
        print(msg)
        try:
            from src.notification import telegram
            telegram.send(msg)
        except Exception:
            pass
        return 3


if __name__ == "__main__":
    sys.exit(main())
