"""PRIVACY AUTO CLI.

python -m src.main <command> [options]
  predict    당일 예상 주문 산출 (예측은 append-only 저장, 사후 수정 불가)
  validate   저장된 예측/가설 모델을 실제 PRIVACY 주문과 비교
  backtest   과거 시세 기반 전략 비교
  optimize   가설 후보 비교 + walk-forward
  balance    계좌 잔고 조회
  reconcile  체결내역 기반 잔고 복원·대사
  dry-run    모의 주문 (증권사 미제출)
  paper      가상계좌 매매
  live       실계좌 주문 (검증·승인 완료 후에만)
  stop       자동매매 비활성화 (Kill Switch 생성)
  resume     Kill Switch 해제 (사용자 수동)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from src.core import market_calendar as cal
from src.core.config import ROOT, ConfigError, load_risk, load_strategy
from src.core.money import D
from src.core.redact import redact
from src.data.state_store import StateStore
from src.strategy.adaptive import generate_orders
from src.strategy.base import AccountState, MarketSnapshot, MissingDataError, OrderIntent, StrategyContext
from src.strategy.mode_manager import ModeManager

STATE = ROOT / "state"


def _store():
    return StateStore(STATE)


def _err(stage, exc, halted=True):
    from src.data.google_sheets import SheetsClient
    from src.notification import telegram
    msg = redact(f"{type(exc).__name__}: {exc}")
    try:
        SheetsClient().append("ERROR_LOG", [[datetime.now(timezone.utc).isoformat(), stage, msg,
                                             "주문 중단" if halted else "계속", halted]])
    except Exception:
        pass
    telegram.send(f"[PRIVACY AUTO] 오류\n단계: {stage}\n{msg}\n주문 중단: {'예' if halted else '아니오'}")
    print(f"[ERROR] {stage}: {msg}", file=sys.stderr)


# ------------------------------------------------------------------ 상태 로딩
def load_account(account_type: str, store: StateStore, asof: date | None = None) -> AccountState:
    if account_type == "REFERENCE":
        from src.data.historical import load_balances, load_fills
        from src.execution.reconciliation import replay
        from src.analysis.optimizer import ESTIMATED_UNKNOWN_PRICE
        asof = asof or date.today()
        base = max((b for b in load_balances() if b.asof <= asof), key=lambda b: b.asof)
        st = replay(base, load_fills(), asof, unknown_price_assumptions=ESTIMATED_UNKNOWN_PRICE).state
        if base.asof == asof:
            st = base
        return st
    if account_type == "LIVE":
        # 실계좌는 항상 증권사 조회값 사용 (조회 실패 시 예외 → 주문 중단)
        from src.broker.meritz_api import MeritzAPI
        api = MeritzAPI()
        b = api.get_balance()
        cash = api.get_orderable_cash()
        return AccountState("LIVE", cash, int(b["qty"]), b["avg_price"], date.today(), "CONFIRMED")
    data = store.read(f"account_{account_type}")
    if data is None:
        raise MissingDataError(f"{account_type} 계좌 상태 없음 → state/account_{account_type}.json 초기화 필요 "
                               f"(python -m src.main paper --init-cash ...)")
    return AccountState(account_type, D(data["cash"]), int(data["qty"]),
                        D(data["avg_price"]) if data.get("avg_price") else None,
                        date.fromisoformat(data["asof"]), data.get("status", "CONFIRMED"))


def load_context(trade_date: date, account_type: str, cfg: dict, store: StateStore, market_required: bool):
    account = load_account(account_type, store, trade_date if account_type == "REFERENCE" else None)
    if account_type == "REFERENCE":
        from src.data.historical import load_fills, load_orders
        import yaml
        meta = yaml.safe_load((ROOT / "data" / "dataset_meta.yaml").read_text(encoding="utf-8"))["REFERENCE"]
        known = date.fromisoformat(meta["executions_known_through"])
        if cal.prev_trading_day(trade_date) > known:
            raise MissingDataError(f"전일({cal.prev_trading_day(trade_date)}) 체결 결과 미확인(기록은 {known} 까지) "
                                   f"→ 체결내역을 추가한 뒤 예측하세요")
        orders = load_orders()
        prev_days = [d for d in orders if d < trade_date]
        prev_day = prev_days[-1] if prev_days else None
        prev = orders[prev_day] if prev_day else {}
        fills = [f for f in load_fills() if f.trade_date < trade_date]
    else:
        book = store.read(f"orders_{account_type}", {})
        prev_days = sorted(d for d in book if d < trade_date.isoformat())
        prev_day = date.fromisoformat(prev_days[-1]) if prev_days else None
        prev = {k: OrderIntent(**{**v, "price": D(v["price"])}) for k, v in
                (book[prev_days[-1]].items() if prev_days else [])}
        from src.strategy.base import Fill
        fills = [Fill(date.fromisoformat(f["trade_date"]), f["side"], D(f["price"]) if f["price"] else None,
                      int(f["qty"]), f.get("status", "OBSERVED"))
                 for f in store.read(f"fills_{account_type}", []) if f["trade_date"] < trade_date.isoformat()]
    snap = MarketSnapshot()
    try:
        from src.data.market_data import add_indicators, fetch_daily, snapshot_asof, splits_since
        df = add_indicators(fetch_daily())
        row, asof = snapshot_asof(df, trade_date)
        sp = splits_since(df, prev_day, trade_date) if prev_day else {}
        snap = MarketSnapshot(asof=asof, prev_close=D(str(round(float(row["close"]), 4))),
                              atr=None if row["atr14"] != row["atr14"] else D(str(round(float(row["atr14"]), 4))))
    except Exception as exc:
        if market_required:
            raise MissingDataError(f"시세 데이터 없음: {exc}") from exc
        print(f"[warn] 시세 데이터 없음 ({exc}) → 시세 불필요 모델만 실행")
    else:
        if sp:      # 주문장부·중심가격·직전 매수수량이 분할 전 기준 → 그대로 쓰면 수량·가격이 비율만큼 어긋난다
            raise MissingDataError(f"주식분할 감지 {sp}: 내부 상태(주문장부·중심가격·체결수량)를 환산하기 전에는 주문하지 않음")
    center_state = store.read(f"center_{account_type}", {}) or {}
    return StrategyContext(trade_date, account, snap, cfg, prev, prev_day, fills, center_state)


def _needs_market(cfg):
    r, n = cfg["recovery"], cfg["normal"]
    mode = cfg["mode"]["manual_mode"]
    if mode in ("RECOVERY", "DEPLETED"):
        return r["center_price"] != "LAST_FILL" or r.get("spread_model") == "ATR"
    return n["reference_price"] != "LAST_FILL"


# ------------------------------------------------------------------ 명령
def cmd_predict(args, save=True):
    cfg = load_strategy()
    acct = args.account or cfg["account_type"]
    cfg["account_type"] = acct
    store = _store()
    # 기본 거래일 = 한국시간 오늘 (러너는 UTC 이므로 date.today() 사용 금지)
    td = date.fromisoformat(args.date) if args.date else datetime.now(cal.SEOUL).date()
    if not cal.is_trading_day(td):
        print(f"{td} 는 NYSE 휴장일 → 주문 산출 생략")
        return None
    ctx = load_context(td, acct, cfg, store, market_required=_needs_market(cfg))
    ref = ctx.market.prev_close or (ctx.last_fill().price if ctx.last_fill() else None)
    from src.strategy.capital import apply_capital
    capital = apply_capital(cfg, ctx.account, ref)
    mm = ModeManager(cfg, store.read(f"mode_history_{acct}", []))
    mode, suggestion = mm.decide(ctx.account, ref)
    store.write(f"mode_history_{acct}", mm.history)
    intents = generate_orders(mode, ctx, cfg)
    center = _v8_center(mode, ctx, cfg)
    if center is not None and save:
        # V8 매수 중심가격 상태 저장 (거래일 키 → 같은 날 재실행 시 덮어쓰기만, 중복 갱신 없음)
        cs = store.read(f"center_{acct}", {}) or {}
        cs[td.isoformat()] = str(center)
        store.write(f"center_{acct}", cs)
    out = {"trade_date": td.isoformat(), "account": acct, "mode": mode, "suggested_mode": suggestion,
           "strategy_version": cfg["strategy_version"], "capital": capital,
           "account_state": {"cash": str(ctx.account.cash), "qty": ctx.account.qty,
                             "avg": str(ctx.account.avg_price), "status": ctx.account.status},
           "orders": [i.to_dict() for i in intents]}
    if save:
        key = f"{td}|{acct}|{cfg['strategy_version']}"
        try:
            rec = store.append_record("predictions", out, unique_key=key)
            out["saved_hash"] = rec["hash"]
        except Exception as exc:
            print(f"[info] 예측 저장 생략: {exc}")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return ctx, mode, intents, cfg


def _v8_center(mode, ctx, cfg):
    if mode != "RECOVERY" or cfg["recovery"].get("center_price") != "EMA_STATE":
        return None
    from src.strategy.recovery import RecoveryStrategy
    return RecoveryStrategy(cfg).ema_center(ctx)


def _risk_check(ctx, intents, cfg, store, now=None):
    from src.execution.risk_manager import RiskContext, RiskManager
    from src.data.market_data import quote_time_for
    risk = load_risk()
    rm = RiskManager(risk, cfg)
    ref = ctx.market.prev_close or (ctx.last_fill().price if ctx.last_fill() else None)
    qt = quote_time_for(ctx.market.asof) if ctx.market.asof else (
        datetime.combine(ctx.last_fill().trade_date, time(21), timezone.utc) if ctx.last_fill() else None)
    rc = RiskContext(ctx.trade_date, ctx.account, ref, qt, quote_asof=ctx.market.asof)
    return rm, rm.check(intents, rc, now=now), risk


def _in_window(risk, now=None):
    now = (now or datetime.now(timezone.utc)).astimezone(cal.SEOUL)
    a, b = [time.fromisoformat(x) for x in risk["order_window_kst"]]
    return a <= now.time() <= b


def _notify(ctx, mode, intents, status, cfg):
    from src.notification import telegram
    from src.data.google_sheets import SheetsClient
    telegram.send(telegram.format_orders(ctx.trade_date, mode, ctx.account, intents, status, cfg["strategy_version"]))
    try:
        SheetsClient().append("ORDERS", [[ctx.trade_date, cfg["strategy_version"], ctx.account.account_type, mode,
                                           i.side, i.leg, i.price, i.qty, i.amount, "", status] for i in intents])
    except Exception as exc:
        print(f"[warn] 시트 기록 실패: {exc}")


def cmd_dry_run(args):
    r = cmd_predict(args)
    if not r:
        return 0
    ctx, mode, intents, cfg = r
    store = _store()
    _, intents, _ = _risk_check(ctx, intents, cfg, store,
                                now=None if not args.date else datetime.combine(ctx.trade_date, time(3), timezone.utc))
    from src.broker.mock_broker import MockBroker
    from src.execution.order_manager import OrderManager
    res = OrderManager(MockBroker(), store, live=False, account_type=ctx.account.account_type).submit_all(ctx.trade_date, intents)
    for x in res:
        print(x.status, x.intent.leg, x.intent.price, x.intent.qty, x.message)
    _notify(ctx, mode, intents, "DRY_RUN", cfg)
    return 0


def cmd_paper(args):
    store = _store()
    if args.init_cash is not None:
        store.write("account_PAPER", {"cash": str(D(args.init_cash)), "qty": args.init_qty,
                                      "avg_price": args.init_avg, "asof": date.today().isoformat()})
        print("PAPER 계좌 초기화 완료")
        return 0
    args.account = "PAPER"
    r = cmd_predict(args)
    if not r:
        return 0
    ctx, mode, intents, cfg = r
    _risk_check(ctx, intents, cfg, store,
                now=None if not args.date else datetime.combine(ctx.trade_date, time(3), timezone.utc))
    book = store.read("orders_PAPER", {})
    book[ctx.trade_date.isoformat()] = {i.leg: {**i.to_dict(), "price": str(i.price)} for i in intents}
    for v in book[ctx.trade_date.isoformat()].values():
        v.pop("amount", None)
    store.write("orders_PAPER", book)
    _notify(ctx, mode, intents, "PAPER", cfg)
    print("PAPER 주문 기록 완료. 체결 반영: python -m src.main paper-settle --date YYYY-MM-DD")
    return 0


def cmd_paper_settle(args):
    """가상계좌 체결 반영: 해당 거래일 일봉으로 LIMIT VWAP 체결 시나리오(기본 CONSERVATIVE) 적용."""
    from src.backtest.execution_model import simulate
    from src.data.market_data import fetch_daily
    store = _store()
    # 기본값: 한국시간 오늘 기준 직전 미국 거래일
    td = date.fromisoformat(args.date) if args.date else cal.prev_trading_day(datetime.now(cal.SEOUL).date())
    book_all = store.read("orders_PAPER", {})
    if td.isoformat() not in book_all:
        print(f"{td} PAPER 주문 없음 → 체결 반영 생략")
        return 0
    if any(f["trade_date"] == td.isoformat() for f in store.read("fills_PAPER", [])):
        print(f"{td} 이미 체결 반영됨 → 생략 (중복 반영 방지)")
        return 0
    df = fetch_daily()
    if td not in df.index:
        raise MissingDataError(f"{td} 일봉 없음")
    bar = df.loc[td].to_dict()
    acct = load_account("PAPER", store)
    book = store.read("orders_PAPER", {}).get(td.isoformat(), {})
    fills = store.read("fills_PAPER", [])
    cash, qty, avg = acct.cash, acct.qty, acct.avg_price or D(0)
    for leg, o in book.items():
        fr = simulate(o["side"], o["price"], int(o["qty"]), bar, args.scenario)
        if not fr.filled_qty:
            continue
        p = D(fr.price)
        if o["side"] == "BUY":
            avg = (avg * qty + p * fr.filled_qty) / (qty + fr.filled_qty)
            qty += fr.filled_qty
            cash -= p * fr.filled_qty
        else:
            q = min(fr.filled_qty, qty)
            qty -= q
            cash += p * q
        fills.append({"trade_date": td.isoformat(), "side": o["side"], "price": str(p), "qty": fr.filled_qty,
                      "status": f"SIM_{args.scenario}"})
    store.write("fills_PAPER", fills)
    store.write("account_PAPER", {"cash": str(cash), "qty": qty, "avg_price": str(avg.quantize(D('0.001'))),
                                  "asof": cal.next_trading_day(td).isoformat()})
    print(f"PAPER 체결 반영: cash={cash} qty={qty}")
    return 0


def cmd_live(args):
    risk = load_risk()
    from src.execution.risk_manager import RiskManager
    cfg = load_strategy()
    rm = RiskManager(risk, cfg)
    if cfg["account_type"] != "LIVE":
        print("strategy.yaml account_type 이 LIVE 가 아님 → 중단")
        return 2
    if not rm.live_allowed():
        print("실계좌 주문 비활성: risk.yaml dry_run=false, live_enabled=true, 승인파일(state/LIVE_APPROVED) 모두 필요")
        return 2
    if args.confirm != "I-APPROVE-LIVE-ORDERS":
        print("--confirm I-APPROVE-LIVE-ORDERS 인자가 필요")
        return 2
    if not risk.get("order_window_verified"):
        print("예약주문 가능 시간 미검증 → 실주문 중단")
        return 2
    if not _in_window(risk):
        print("주문 가능 시간대가 아님 → 자동 제출하지 않음")
        return 2
    from src.broker.meritz_api import MeritzAPI
    api = MeritzAPI(allow_orders=True)
    api.token()          # 인증 실패 시 예외 → 중단
    args.account = "LIVE"
    r = cmd_predict(args)
    if not r:
        return 0
    ctx, mode, intents, cfg = r
    rm, intents, _ = _risk_check(ctx, intents, cfg, _store())
    if rm.skipped:
        from src.notification import telegram
        telegram.send("[PRIVACY AUTO] 가격 범위를 벗어난 주문 제외\n" +
                      "\n".join(f"{o.leg} {o.side} {o.price} x {o.qty} ({o.note})" for o in rm.skipped))
    from src.execution.order_manager import OrderManager
    res = OrderManager(api, _store(), live=True, account_type="LIVE").submit_all(ctx.trade_date, intents)
    status = "ACCEPTED" if all(x.status in ("ACCEPTED", "DUPLICATE_SKIPPED") for x in res) else "UNKNOWN_HALT"
    _save_book("LIVE", ctx.trade_date, intents + rm.skipped, only_if_missing=True)
    _notify(ctx, mode, intents, status, cfg)
    return 0 if status == "ACCEPTED" else 3


def _save_book(acct, td, intents, only_if_missing=False):
    store = _store()
    book = store.read(f"orders_{acct}", {})
    if only_if_missing and td.isoformat() in book:
        return
    book[td.isoformat()] = {i.leg: {k: (str(v) if k == "price" else v) for k, v in i.to_dict().items() if k != "amount"}
                            for i in intents}
    store.write(f"orders_{acct}", book)


def cmd_override(args):
    """사용자가 승인한 주문으로 당일 LIVE 예약주문 교체: 지정 예약번호 취소 → 지정 주문 제출 (state/override_LIVE.json)."""
    from src.broker.base import BrokerOrder
    from src.broker.meritz_api import MeritzAPI
    from src.execution.order_manager import OrderManager
    from src.execution.risk_manager import RiskManager
    risk, cfg = load_risk(), load_strategy()
    if not (cfg["account_type"] == "LIVE" and RiskManager(risk, cfg).live_allowed() and _in_window(risk)):
        print("실주문 잠금 또는 허용 시간 밖 → 중단")
        return 2
    spec = _store().read("override_LIVE")
    if not spec or spec.get("done"):
        print("override_LIVE 없음 또는 이미 처리됨")
        return 0
    td = date.fromisoformat(spec["trade_date"])
    if td != datetime.now(cal.SEOUL).date() or not cal.is_trading_day(td):
        print(f"override 거래일 {td} 가 오늘(KST)이 아니거나 휴장일 → 중단")
        return 2
    api = MeritzAPI(allow_orders=True)
    store = _store()
    sub = store.read("submitted_LIVE", {})
    mine = {v.get("no"): k for k, v in sub.items() if v.get("trade_date") == td.isoformat()}
    active = {str(r.get("rsev_acpt_srno")): r for r in api.list_reserved(td - timedelta(days=1), td + timedelta(days=1))}
    for no in spec.get("cancel", []):
        if no not in mine:
            print(f"예약 {no} 는 오늘 시스템 제출분이 아님 → 취소하지 않고 중단")
            return 2
        if no not in active:
            print(f"예약 {no} 는 이미 활성 아님 → 취소 생략")
        else:
            api.cancel(BrokerOrder(client_key=mine[no], symbol="SOXL", side="", price=D(0), qty=0,
                                   order_type="LIMIT_VWAP", reserved=True, broker_order_no=no,
                                   raw={"reserve_date": active[no]["rsev_acpt_date"]}))
            print(f"예약 {no} 취소")
        sub[mine[no]]["status"] = "CANCELLED"
        store.write("submitted_LIVE", sub)
    intents = [OrderIntent(o["side"], o["leg"], D(o["price"]), int(o["qty"]), cfg["mode"]["manual_mode"],
                           cfg["strategy_version"], "LIVE", "PRIVACY 주문 수동 지정(사용자 승인)") for o in spec["orders"]]
    args.account, args.date = "LIVE", td.isoformat()
    r = cmd_predict(args, save=False)
    ctx = r[0]
    _, intents, _ = _risk_check(ctx, intents, cfg, store)
    res = OrderManager(api, store, live=True, account_type="LIVE").submit_all(td, intents)
    for x in res:
        print(x.status, x.intent.leg, x.intent.price, x.intent.qty, x.broker_order_no or "", x.message)
    _save_book("LIVE", td, intents)
    spec["done"] = True
    store.write("override_LIVE", spec)
    ok = all(x.status in ("ACCEPTED", "DUPLICATE_SKIPPED") for x in res)
    _notify(ctx, cfg["mode"]["manual_mode"], intents, "ACCEPTED" if ok else "UNKNOWN_HALT", cfg)
    return 0 if ok else 3


def cmd_validate(args):
    from src.analysis.optimizer import print_report, run_all
    from src.data.historical import load_orders
    print_report(run_all())
    # 저장된 사전 예측과 실제 주문 비교
    store = _store()
    actual = load_orders()
    from src.analysis.validation import ValidationReport, target_status
    rep = ValidationReport("SAVED_PREDICTIONS")
    for rec in store.read_records("predictions"):
        d = date.fromisoformat(rec["data"]["trade_date"])
        if rec["data"]["account"] != "REFERENCE" or d not in actual:
            continue
        pred = {o["leg"]: (D(o["price"]), int(o["qty"])) for o in rec["data"]["orders"]}
        rep.add_day(d, {k: (v.price, v.qty) for k, v in actual[d].items()}, pred)
    if rep.days:
        s = rep.summary()
        print("\n=== 사전 저장 예측 vs 실제 ===", s, target_status(s))
    else:
        print("\n사전 저장된 REFERENCE 예측과 비교 가능한 실제 주문 없음")
    return 0


def cmd_optimize(args):
    from src.analysis.optimizer import print_report, run_all
    print_report(run_all())
    return 0


def cmd_backtest(args):
    from src.backtest.engine import by_regime, compare_all
    from src.data.market_data import fetch_daily
    df = fetch_daily(refresh=not args.offline)
    df = df[[x >= date.fromisoformat(args.start) for x in df.index]]
    res = compare_all(df)
    for r in res:
        print(json.dumps(r, ensure_ascii=False, default=str))
    print(json.dumps(by_regime(df), ensure_ascii=False, default=str, indent=1))
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    (out / "backtest_result.json").write_text(json.dumps(res, ensure_ascii=False, default=str, indent=1))
    return 0


def cmd_balance(args):
    cfg = load_strategy()
    acct = args.account or cfg["account_type"]
    if acct == "LIVE":
        from src.broker.meritz_api import MeritzAPI
        print(MeritzAPI().get_balance())
    else:
        a = load_account(acct, _store())
        print(json.dumps({"account": acct, "cash": str(a.cash), "qty": a.qty, "avg": str(a.avg_price),
                          "status": a.status}, ensure_ascii=False))
    return 0


def cmd_reconcile(args):
    acct = args.account or "REFERENCE"
    if acct == "REFERENCE":
        from src.data.historical import load_balances, load_fills
        from src.execution.reconciliation import reconcile_series
        ok = True
        for r in reconcile_series(load_balances(), load_fills()):
            print(r.asof, "기대", r.expected.cash, r.expected.qty, "실제", r.actual.cash, r.actual.qty,
                  "현금차", r.cash_diff, "수량차", r.qty_diff, "OK" if r.ok else "불일치", r.note)
            ok &= r.ok
        return 0 if ok else 4
    if acct == "LIVE":
        from src.broker.meritz_api import MeritzAPI
        MeritzAPI().list_executions(date.today(), date.today())
    return 0


def cmd_stop(args):
    risk = load_risk()
    p = ROOT / risk["kill_switch_file"]
    p.parent.mkdir(exist_ok=True)
    p.write_text(f"stopped at {datetime.now(timezone.utc).isoformat()} reason={args.reason}\n")
    from src.notification import telegram
    telegram.send(f"[PRIVACY AUTO] 자동매매 중단 (Kill Switch)\n사유: {args.reason}")
    print("Kill Switch 활성화:", p)
    return 0


def cmd_resume(args):
    risk = load_risk()
    p = ROOT / risk["kill_switch_file"]
    if p.exists():
        p.unlink()
    print("Kill Switch 해제")
    return 0


# ------------------------------------------------------------------ 일일 스케줄 단계
def _live_ready():
    """LIVE 실주문 잠금 해제 여부 (모든 조건 충족 시에만 True)."""
    from src.execution.risk_manager import RiskManager
    risk, cfg = load_risk(), load_strategy()
    return (cfg["account_type"] == "LIVE" and RiskManager(risk, cfg).live_allowed()
            and bool(risk.get("order_window_verified")) and os.environ.get("LIVE_ENABLED", "").lower() != "false")


def _has_meritz():
    return bool(os.environ.get("MERITZ_APP_KEY") and os.environ.get("MERITZ_APP_SECRET"))


def _step_fills(p, args):
    from src.notification import telegram
    lines = [p.summary()]
    cmd_reconcile(argparse.Namespace(account="REFERENCE"))
    try:
        cmd_paper_settle(argparse.Namespace(date=p.us_date.isoformat(), scenario=args.scenario))
        a = load_account("PAPER", _store())
        lines.append(f"PAPER: 현금 {a.cash} / {a.qty}주")
    except Exception as exc:
        lines.append(f"PAPER 체결 반영 실패: {exc}")
    if _has_meritz():
        from src.broker.meritz_api import MeritzAPI
        api = MeritzAPI()
        b, cash = api.get_balance(), api.get_orderable_cash()
        ex = api.list_executions(p.us_date, p.now_kst.date())
        snap = {"asof_kst": p.now_kst.isoformat(), "us_date": p.us_date.isoformat(), "qty": int(b["qty"]),
                "avg_price": str(b["avg_price"]), "orderable_usd": str(cash), "executions": ex}
        _store().write("live_snapshot", snap)
        _record_live_fills(p.us_date, ex)
        lines.append(f"LIVE: {b['qty']}주, 평단 {b['avg_price']}, 주문가능 USD {cash}, 체결 {len(ex)}건")
    telegram.send("[PRIVACY AUTO] 체결내역 조회\n" + "\n".join(lines))
    print("\n".join(lines))
    return 0


def _record_live_fills(us_date, executions):
    """증권사 체결내역 → state/fills_LIVE.json (하단 매도 수량 = 직전 매수 체결 수량 규칙에 사용). 같은 날 중복 기록 안 함."""
    store = _store()
    fills = store.read("fills_LIVE", [])
    if any(f["trade_date"] == us_date.isoformat() for f in fills):
        return
    agg = {}
    for e in executions or []:
        side = "BUY" if str(e.get("seln_byov_clcd")) == "2" else "SELL"
        q, amt = D(str(e.get("cntg_dqty") or 0)), D(str(e.get("cntg_camt") or 0))
        if q <= 0:
            continue
        a = agg.setdefault(side, [D(0), D(0)])
        a[0] += q
        a[1] += amt
    for side, (q, amt) in agg.items():
        fills.append({"trade_date": us_date.isoformat(), "side": side, "price": str((amt / q).quantize(D("0.0001"))),
                      "qty": int(q), "status": "BROKER"})
    store.write("fills_LIVE", fills)


def _accounts_for_steps():
    cfg = load_strategy()
    accts = ["PAPER"]
    if cfg["account_type"] == "LIVE" and _has_meritz():
        accts.append("LIVE")
    return accts


def _step_predict(p, args):
    for acct in _accounts_for_steps():
        a = argparse.Namespace(**{**vars(args), "account": acct, "date": p.us_date.isoformat(), "init_cash": None})
        if acct == "PAPER":
            cmd_paper(a)
        else:
            cmd_predict(a)
    return 0


def _step_submit(p, args):
    if _live_ready():
        a = argparse.Namespace(**{**vars(args), "account": "LIVE", "date": None, "confirm": "I-APPROVE-LIVE-ORDERS"})
        return cmd_live(a)
    print("실주문 잠금 상태 → DRY_RUN 으로 주문 산출·기록만 수행")
    a = argparse.Namespace(**{**vars(args), "account": None, "date": p.us_date.isoformat()})
    return cmd_dry_run(a)


def _step_confirm(p, args, recheck=False):
    from src.notification import telegram
    store = _store()
    acct = load_strategy()["account_type"]
    sub = {k: v for k, v in store.read(f"submitted_{acct}", {}).items()
           if v.get("trade_date") == p.us_date.isoformat() and v.get("status") != "CANCELLED"}
    unsure = [k for k, v in sub.items() if v.get("status") in ("SUBMITTING", "UNKNOWN")]
    lines = [p.summary(), f"{acct} 제출 기록 {len(sub)}건" + (f" (접수 불명 {len(unsure)}건 → 수동 확인)" if unsure else "")]
    problem = bool(unsure)
    if acct == "LIVE" and _has_meritz():
        from src.broker.meritz_api import MeritzAPI
        api = MeritzAPI()
        # 예약일 기준(미국/한국 날짜) 미확인 → 양쪽 날짜를 모두 조회
        rows = api.list_reserved(p.us_date - timedelta(days=1), p.us_date + timedelta(days=1))
        lines.append(f"증권사 활성 예약주문 {len(rows)}건")
        if _live_ready() and len(rows) < len(sub):
            problem = True
    elif acct == "LIVE":
        lines.append("메리츠 키 없음 → 증권사 접수 확인 불가")
    if not sub and _live_ready():
        problem = True
    if problem and recheck and _live_ready():
        lines.append("누락 의심 → 중복 방지 검사 후 재제출 시도")
        a = argparse.Namespace(**{**vars(args), "account": "LIVE", "date": None, "confirm": "I-APPROVE-LIVE-ORDERS"})
        rc = cmd_live(a)
        lines.append(f"재제출 결과 코드 {rc}")
        problem = rc != 0
    tag = "오류 재점검" if recheck else "접수 확인"
    telegram.send(f"[PRIVACY AUTO] {tag}{' ⚠ 확인 필요' if problem else ''}\n" + "\n".join(lines))
    print("\n".join(lines))
    return 5 if problem else 0


def _step_submit_late(p, args):
    acct = load_strategy()["account_type"]
    sub = [v for v in _store().read(f"submitted_{acct}", {}).values() if v.get("trade_date") == p.us_date.isoformat()]
    if sub and all(v.get("status") not in ("ERROR", "REJECTED") for v in sub):
        print(f"{p.us_date} 주문이 이미 접수됨(또는 접수 불명) → 18:30 예비 제출 생략")
        return 0
    if not _live_ready():
        print("실주문 잠금 상태 → 예비 제출 생략")
        return 0
    a = argparse.Namespace(**{**vars(args), "account": "LIVE", "date": None, "confirm": "I-APPROVE-LIVE-ORDERS"})
    rc = cmd_live(a)
    _step_confirm(p, args)
    return rc


def cmd_step(args):
    from src import scheduler
    name = args.step or scheduler.step_from_cron(os.environ.get("SCHEDULE_CRON"))
    if not name:
        print("실행할 단계를 알 수 없음 (--step 또는 SCHEDULE_CRON 필요)")
        return 2
    scheduled = bool(os.environ.get("SCHEDULE_CRON")) and not args.step
    p = scheduler.plan(name, scheduled=scheduled)
    print(p.summary())
    if not p.run:
        if "지연" in p.reason or "개장" in p.reason:
            from src.notification import telegram
            telegram.send(f"[PRIVACY AUTO] 단계 생략 ⚠\n{p.summary()}")
        return 0
    if (ROOT / load_risk()["kill_switch_file"]).exists() and name in ("submit", "recheck", "submit_late"):
        print("Kill Switch 활성 → 주문 단계 중단")
        return 0
    return {"fills": _step_fills, "predict": _step_predict, "submit": _step_submit,
            "confirm": _step_confirm, "recheck": lambda p, a: _step_confirm(p, a, recheck=True),
            "submit_late": _step_submit_late}[name](p, args)


COMMANDS = {"predict": lambda a: (cmd_predict(a), 0)[1], "validate": cmd_validate, "backtest": cmd_backtest,
            "optimize": cmd_optimize, "balance": cmd_balance, "reconcile": cmd_reconcile, "dry-run": cmd_dry_run,
            "paper": cmd_paper, "paper-settle": cmd_paper_settle, "live": cmd_live, "stop": cmd_stop,
            "resume": cmd_resume, "step": cmd_step, "override": cmd_override}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="privacy-auto")
    ap.add_argument("command", choices=list(COMMANDS))
    ap.add_argument("--date")
    ap.add_argument("--account", choices=["REFERENCE", "PAPER", "LIVE"])
    ap.add_argument("--confirm", default="")
    ap.add_argument("--reason", default="manual")
    ap.add_argument("--start", default="2015-01-01")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--scenario", default="CONSERVATIVE", choices=["CONSERVATIVE", "OPTIMISTIC", "VWAP_1M"])
    ap.add_argument("--step", choices=["fills", "predict", "submit", "confirm", "recheck", "submit_late"])
    ap.add_argument("--init-cash")
    ap.add_argument("--init-qty", type=int, default=0)
    ap.add_argument("--init-avg")
    args = ap.parse_args(argv)
    try:
        return COMMANDS[args.command](args) or 0
    except (ConfigError, MissingDataError) as exc:
        _err(args.command, exc)
        return 2
    except Exception as exc:
        from src.execution.risk_manager import RiskViolation
        _err(args.command, exc)
        if not isinstance(exc, RiskViolation):
            print(redact(traceback.format_exc()), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
