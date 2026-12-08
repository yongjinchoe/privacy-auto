"""REFERENCE 관측 데이터 기반 가설 비교 + Walk-forward 검증.

원칙
- 각 거래일 D 의 예측에는 D 이전 주문·체결·잔고만 사용 (D 당일 낮에 확인된 잔고는 사용 가능).
- 파라미터(스프레드, 예산 등)는 D 이전 관측으로만 적합.
- 과거 주문가격을 그대로 외우는 하드코딩 금지: 직전 주문 '연속값'(carry/decay)은 PRIVACY 도 쓰는 상태값으로 허용하되,
  그것이 '무변화 가정' 이라는 점을 모델명에 표시.
- 시장 데이터(전일 종가, ATR) 기반 후보는 이 저장소의 data/market 캐시가 있을 때만 평가 (없으면 미검증).
"""
from __future__ import annotations

import statistics
from datetime import date

from src.core.money import D, money, qty_from_budget, round_buy_price, round_price, round_sell_price
from src.analysis.validation import ValidationReport, target_status
from src.data.historical import load_balances, load_fills, load_orders
from src.execution.reconciliation import replay
from src.strategy.base import Fill
from src.strategy.recovery import decay_steps

ESTIMATED_UNKNOWN_PRICE = {date(2026, 11, 25): D("30.35")}   # 평단가 역산 범위 30.33~30.37 의 중앙 (추정)


# ---------------------------------------------------------------- 상태 재구성
def _market():
    """data/market/SOXL_daily.csv 가 있으면 전일 종가·ATR 사용 (없으면 시장 기반 후보는 미검증)."""
    from src.data.market_data import CACHE, add_indicators
    import pandas as pd
    path = CACHE / "SOXL_daily.csv"
    if not path.exists():
        return None
    df = pd.read_csv(path, parse_dates=["date"]).set_index("date")
    df.index = df.index.date
    return add_indicators(df)


def build_history(year=2026):
    mkt = _market()
    orders = {d: o for d, o in load_orders().items() if d.year == year}
    fills = [f for f in load_fills() if f.trade_date.year == year]
    balances = [b for b in load_balances() if b.asof.year == year]
    days = sorted(orders)
    hist = []
    for i, d in enumerate(days):
        base = max((b for b in balances if b.asof <= d), key=lambda b: b.asof, default=None)
        if base is None:
            continue
        st = replay(base, fills, d, unknown_price_assumptions=ESTIMATED_UNKNOWN_PRICE).state
        hist.append({"day": d, "orders": orders[d], "prev_day": days[i - 1] if i else None,
                     "prev_orders": orders[days[i - 1]] if i else {},
                     "fills": [f for f in fills if f.trade_date < d], "cash": st.cash, "qty": st.qty,
                     "state_status": "CONFIRMED" if base.asof == d else st.status,
                     **_mkt_fields(mkt, d)})
    return hist


def _mkt_fields(mkt, d):
    if mkt is None:
        return {"prev_close": None, "atr": None}
    past = mkt[[x < d for x in mkt.index]]
    if past.empty:
        return {"prev_close": None, "atr": None}
    row = past.iloc[-1]
    return {"prev_close": D(str(round(float(row["close"]), 4))),
            "atr": None if row["atr14"] != row["atr14"] else D(str(round(float(row["atr14"]), 4)))}


def last_fill(h, side=None, known=True) -> Fill | None:
    for f in reversed(h["fills"]):
        if side and f.side != side:
            continue
        if known and f.price is None:
            continue
        return f
    return None


def _past(hist, i):
    return hist[:i]


def _median(xs, default):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else default


# ---------------------------------------------------------------- 가격 후보
def buy_spread_obs(h):
    lf, b = last_fill(h), h["orders"].get("BUY")
    return None if (lf is None or b is None) else 1 - D(b.price) / D(lf.price)


def lower_spread_obs(h):
    lf, s = last_fill(h), h["orders"].get("SELL_LOWER")
    return None if (lf is None or s is None) else D(s.price) / D(lf.price) - 1


PRICE_MODELS = {
    "BUY": {
        "B1_체결가-3.8%(고정)": lambda h, past: round_buy_price(D(last_fill(h).price) * D("0.962")),
        "B2_체결가×(1-과거중앙스프레드)": lambda h, past: round_buy_price(
            D(last_fill(h).price) * (1 - _median([buy_spread_obs(p) for p in past], D("0.038")))),
        "B3_체결가×(1-직전일스프레드)": lambda h, past: round_buy_price(
            D(last_fill(h).price) * (1 - _median([buy_spread_obs(p) for p in past[-1:]], D("0.038")))),
    },
    "SELL_LOWER": {
        "L1_체결가+3.8%(고정)": lambda h, past: round_sell_price(D(last_fill(h).price) * D("1.038")),
        "L2_체결가×(1+과거중앙스프레드)": lambda h, past: round_sell_price(
            D(last_fill(h).price) * (1 + _median([lower_spread_obs(p) for p in past], D("0.038")))),
        "L3_체결가×(1+직전일스프레드)": lambda h, past: round_sell_price(
            D(last_fill(h).price) * (1 + _median([lower_spread_obs(p) for p in past[-1:]], D("0.038")))),
    },
    "SELL_UPPER": {
        "U0_직전가유지(무변화)": lambda h, past: D(h["prev_orders"]["SELL_UPPER"].price),
        "U1_직전×0.999(매일)": lambda h, past: round_price(D(h["prev_orders"]["SELL_UPPER"].price) * D("0.999")),
        "U2_직전×0.999^n(월유지·화2회)": lambda h, past: round_price(
            D(h["prev_orders"]["SELL_UPPER"].price) * D("0.999") ** decay_steps(h["prev_day"], h["day"], "MON_HOLD_TUE_DOUBLE")),
        "U3_직전×0.999^(거래일수)": lambda h, past: round_price(
            D(h["prev_orders"]["SELL_UPPER"].price) * D("0.999") ** max(1, _tdays(h["prev_day"], h["day"]))),
    },
    "SELL_MIDDLE": {
        "M0_직전가유지(무변화)": lambda h, past: D(h["prev_orders"]["SELL_MIDDLE"].price),
        "M1_직전-최근3일평균하락폭": lambda h, past: round_price(
            D(h["prev_orders"]["SELL_MIDDLE"].price) - _recent_mid_decay(past, 3)),
        "M2_상단예측×직전(중단/상단)비율": lambda h, past: round_price(
            PRICE_MODELS["SELL_UPPER"]["U1_직전×0.999(매일)"](h, past)
            * D(h["prev_orders"]["SELL_MIDDLE"].price) / D(h["prev_orders"]["SELL_UPPER"].price)),
        "M3_상단예측×0.79(고정비율)": lambda h, past: round_price(
            PRICE_MODELS["SELL_UPPER"]["U1_직전×0.999(매일)"](h, past) * D("0.79")),
    },
}


def _close_spread(past, leg, sign):
    xs = []
    for p in past:
        o = p["orders"].get(leg)
        if o is not None and p.get("prev_close"):
            xs.append(sign * (D(o.price) / D(p["prev_close"]) - 1))
    return _median(xs, D("0.038"))


def _atr_mult(past, leg, sign):
    xs = []
    for p in past:
        o = p["orders"].get(leg)
        if o is not None and p.get("prev_close") and p.get("atr"):
            xs.append(sign * (D(o.price) - D(p["prev_close"])) / D(p["atr"]))
    return _median(xs, D("0.5"))


MARKET_PRICE_MODELS = {
    "BUY": {
        "BM1_전일종가×(1-과거중앙스프레드)": lambda h, past: round_buy_price(
            D(h["prev_close"]) * (1 - _close_spread(past, "BUY", -1))),
        "BM2_전일종가-ATR×k(과거적합)": lambda h, past: round_buy_price(
            D(h["prev_close"]) - D(h["atr"]) * _atr_mult(past, "BUY", -1)),
    },
    "SELL_LOWER": {
        "LM1_전일종가×(1+과거중앙스프레드)": lambda h, past: round_sell_price(
            D(h["prev_close"]) * (1 + _close_spread(past, "SELL_LOWER", 1))),
        "LM2_전일종가+ATR×k(과거적합)": lambda h, past: round_sell_price(
            D(h["prev_close"]) + D(h["atr"]) * _atr_mult(past, "SELL_LOWER", 1)),
    },
}


def enable_market_models(hist):
    if any(h.get("prev_close") for h in hist):
        for leg, models in MARKET_PRICE_MODELS.items():
            PRICE_MODELS[leg].update(models)
        return True
    return False


def _tdays(a, b):
    from src.core.market_calendar import trading_days_between
    return trading_days_between(a, b)


def _recent_mid_decay(past, n):
    diffs = []
    for p in past[-n:]:
        a, b = p["prev_orders"].get("SELL_MIDDLE"), p["orders"].get("SELL_MIDDLE")
        if a and b:
            diffs.append(D(a.price) - D(b.price))
    return D(statistics.mean(diffs)) if diffs else D("0.1")


# ---------------------------------------------------------------- 수량 후보
def _afford(h, price):
    return int((D(h["cash"]) / D(price)).to_integral_value(rounding="ROUND_DOWN")) if h["cash"] is not None else 0


def _buy_amounts(past):
    return [D(p["orders"]["BUY"].price) * p["orders"]["BUY"].qty for p in past
            if "BUY" in p["orders"] and p["orders"]["BUY"].qty < _afford(p, p["orders"]["BUY"].price) + 1]


QTY_MODELS = {
    "BUY": {
        "Q1_180달러/가격 내림, 현금상한": lambda h, past, price: min(qty_from_budget(180, price), _afford(h, price)),
        "Q2_180달러/가격 반올림, 현금상한": lambda h, past, price: min(qty_from_budget(180, price, "ROUND"), _afford(h, price)),
        "Q3_과거중앙주문금액/가격 내림, 현금상한": lambda h, past, price: min(
            qty_from_budget(_median(_buy_amounts(past), D(180)), price), _afford(h, price)),
        "Q4_과거중앙주문금액/가격 반올림, 현금상한": lambda h, past, price: min(
            qty_from_budget(_median(_buy_amounts(past), D(180)), price, "ROUND"), _afford(h, price)),
        "Q5_잔금50%/가격 내림": lambda h, past, price: qty_from_budget(D(h["cash"]) * D("0.5"), price),
        "Q6_직전매도대금/가격 내림, 현금상한": lambda h, past, price: min(
            qty_from_budget(D(last_fill(h, "SELL").price) * last_fill(h, "SELL").qty, price), _afford(h, price))
        if last_fill(h, "SELL") else 0,
    },
    "SELL_LOWER": {
        "LQ1_직전매수체결수량": lambda h, past, price: (last_fill(h, "BUY", known=False) or Fill(None, "BUY", None, 0)).qty,
        "LQ2_보유량×4% 반올림": lambda h, past, price: int((D(h["qty"]) * D("0.04")).to_integral_value()),
        "LQ3_직전하단수량유지": lambda h, past, price: h["prev_orders"]["SELL_LOWER"].qty
        if "SELL_LOWER" in h["prev_orders"] else 4,
        "LQ4_직전체결수량(매수·매도무관)": lambda h, past, price: (last_fill(h, known=False) or Fill(None, "BUY", None, 0)).qty,
    },
    "SELL_MIDDLE": {
        "MQ1_직전수량유지": lambda h, past, price: h["prev_orders"]["SELL_MIDDLE"].qty,
        "MQ2_보유량×5% 내림": lambda h, past, price: int(D(h["qty"]) * D("0.05")),
    },
    "SELL_UPPER": {
        "UQ1_직전수량유지": lambda h, past, price: h["prev_orders"]["SELL_UPPER"].qty,
    },
}


# ---------------------------------------------------------------- 평가
def _safe(fn, *a):
    """후보 모델이 필요한 데이터(전일 종가 등)가 없으면 None (해당 일자는 그 후보 평가에서 제외)."""
    try:
        return fn(*a)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def _applicable(leg, h):
    if leg in ("SELL_UPPER", "SELL_MIDDLE"):
        return leg in h["prev_orders"]
    return last_fill(h) is not None


def evaluate_leg_models(hist, start_idx=1):
    """leg 별 후보를 독립 평가 (실제 leg 가 존재하는 날만). 수량은 실제 가격을 주고 평가해 가격 오차와 분리."""
    rows = []
    for leg, models in PRICE_MODELS.items():
        for name, fn in models.items():
            errs = []
            for i in range(start_idx, len(hist)):
                h = hist[i]
                if leg not in h["orders"] or not _applicable(leg, h):
                    continue
                pred = _safe(fn, h, _past(hist, i))
                if pred is None:
                    continue
                act = D(h["orders"][leg].price)
                errs.append((h["day"], float(abs(pred - act) / act)))
            if errs:
                rows.append({"leg": leg, "kind": "PRICE", "model": name, "n": len(errs),
                             "mape_pct": round(100 * statistics.mean(e for _, e in errs), 3),
                             "exact_pct": round(100 * sum(1 for _, e in errs if e == 0) / len(errs), 1),
                             "errors": errs})
    for leg, models in QTY_MODELS.items():
        for name, fn in models.items():
            hits = []
            for i in range(start_idx, len(hist)):
                h = hist[i]
                if leg not in h["orders"]:
                    continue
                if leg in ("SELL_MIDDLE", "SELL_UPPER") and leg not in h["prev_orders"]:
                    continue
                act = h["orders"][leg]
                pred = fn(h, _past(hist, i), act.price)
                hits.append((h["day"], pred, act.qty))
            if hits:
                rows.append({"leg": leg, "kind": "QTY", "model": name, "n": len(hits),
                             "exact_pct": round(100 * sum(1 for _, p, a in hits if p == a) / len(hits), 1),
                             "errors": hits})
    return rows


def walk_forward(hist, price_choice: dict, qty_choice: dict, start_idx=1, name="WF", selector=False,
                 leg_rows=None):
    """하루씩 전진하며 전체 주문 세트를 예측. selector=True 면 leg별로 D 이전 성과가 가장 좋은 후보를 자동 선택."""
    rep = ValidationReport(name)
    for i in range(start_idx, len(hist)):
        h, past = hist[i], _past(hist, i)
        pred = {}
        for leg in ("BUY", "SELL_LOWER", "SELL_MIDDLE", "SELL_UPPER"):
            if not _applicable(leg, h):
                continue
            pm = _select(leg, "PRICE", past, hist, i) if selector else price_choice[leg]
            qm = _select(leg, "QTY", past, hist, i) if selector else qty_choice[leg]
            price = _safe(PRICE_MODELS[leg][pm], h, past)
            if price is None:
                continue
            qty = _safe(QTY_MODELS[leg][qm], h, past, price)
            if qty and qty > 0:
                pred[leg] = (price, qty)
        actual = {k: (D(v.price), v.qty) for k, v in h["orders"].items()}
        rep.add_day(h["day"], actual, pred)
    return rep


def _select(leg, kind, past, hist, i):
    models = PRICE_MODELS[leg] if kind == "PRICE" else QTY_MODELS[leg]
    if len(past) < 3:
        return next(iter(models))
    sub = past[1:] if len(past) > 1 else past
    best, best_score = None, None
    for name in models:
        scores = []
        for j, h in enumerate(past):
            if j == 0 or leg not in h["orders"] or not _applicable(leg, h):
                continue
            if leg in ("SELL_MIDDLE", "SELL_UPPER") and leg not in h["prev_orders"]:
                continue
            pp = past[:j]
            act = h["orders"][leg]
            v = _safe(models[name], h, pp) if kind == "PRICE" else _safe(models[name], h, pp, act.price)
            if v is None:
                continue
            if kind == "PRICE":
                scores.append(float(abs(v - D(act.price)) / D(act.price)))
            else:
                scores.append(0 if v == act.qty else 1)
        if not scores:
            continue
        s = statistics.mean(scores)
        if best_score is None or s < best_score:
            best, best_score = name, s
    return best or next(iter(models))


def normal_mode_qty_check():
    """2025 NORMAL: 실제 하단 매수가를 주고 수량 공식만 검증 (동일 데이터로 도출 → 적합도일 뿐 예측력 아님)."""
    out = []
    for d, legs in load_orders().items():
        if d.year != 2025:
            continue
        outer, inner = legs["BUY_OUTER"], legs["BUY_INNER"]
        total = qty_from_budget(1725, outer.price)
        lq, uq = total // 2, total - total // 2
        out.append({"day": d, "pred": (lq, uq), "actual": (outer.qty, inner.qty), "match": (lq, uq) == (outer.qty, inner.qty)})
    return out


def run_all():
    hist = build_history(2026)
    market_ok = enable_market_models(hist)
    leg_rows = evaluate_leg_models(hist)
    best_price = {}
    best_qty = {}
    for leg in PRICE_MODELS:
        cands = [r for r in leg_rows if r["leg"] == leg and r["kind"] == "PRICE"]
        best_price[leg] = min(cands, key=lambda r: r["mape_pct"])["model"]
    for leg in QTY_MODELS:
        cands = [r for r in leg_rows if r["leg"] == leg and r["kind"] == "QTY"]
        best_qty[leg] = max(cands, key=lambda r: r["exact_pct"])["model"]
    default_price = {"BUY": "B1_체결가-3.8%(고정)", "SELL_LOWER": "L1_체결가+3.8%(고정)",
                     "SELL_UPPER": "U2_직전×0.999^n(월유지·화2회)", "SELL_MIDDLE": "M1_직전-최근3일평균하락폭"}
    default_qty = {"BUY": "Q1_180달러/가격 내림, 현금상한", "SELL_LOWER": "LQ1_직전매수체결수량",
                   "SELL_MIDDLE": "MQ1_직전수량유지", "SELL_UPPER": "UQ1_직전수량유지"}
    reports = {
        "V16-H1(설정 기본값, 사전고정)": walk_forward(hist, default_price, default_qty, name="V16-H1"),
        "WF-SELECT(과거성과로 leg별 후보 자동선택)": walk_forward(hist, {}, {}, name="WF-SELECT", selector=True),
        "IN-SAMPLE-BEST(전체기간 최적, 사후적합·참고용)": walk_forward(hist, best_price, best_qty, name="IN-SAMPLE"),
    }
    if market_ok:
        h2 = {**default_price, "BUY": "BM1_전일종가×(1-과거중앙스프레드)", "SELL_LOWER": "LM1_전일종가×(1+과거중앙스프레드)"}
        reports["V16-H2(전일종가 중심, 사전고정)"] = walk_forward(hist, h2, default_qty, name="V16-H2")
    rec_idx = next(i for i, h in enumerate(hist) if h["day"] >= date(2026, 11, 24))
    reports_recovery = {
        k.split("(")[0] + "[회복구간 11/24~]": walk_forward(hist, (h2 if "H2" in k else default_price) if "V16" in k else best_price,
                                                         default_qty if "V16" in k else best_qty,
                                                         start_idx=rec_idx, name=k, selector="WF-SELECT" in k)
        for k in reports}
    return {"market_ok": market_ok, "hist": hist, "leg_rows": leg_rows, "best_price": best_price, "best_qty": best_qty,
            "reports": reports, "reports_recovery": reports_recovery, "normal_qty": normal_mode_qty_check()}


def print_report(res):
    print("시장데이터 기반 후보:", "평가함" if res["market_ok"] else "미검증 (data/market/SOXL_daily.csv 없음)")
    print("=== leg별 후보 비교 (11/12~12/08, walk-forward 적합) ===")
    for r in res["leg_rows"]:
        extra = f" MAPE={r['mape_pct']}%" if r["kind"] == "PRICE" else ""
        print(f"{r['leg']:12s} {r['kind']:5s} n={r['n']:2d}{extra} 정확일치={r['exact_pct']}%  {r['model']}")
    for title, reps in (("전체 구간", res["reports"]), ("회복 구간", res["reports_recovery"])):
        print(f"\n=== 전체 주문세트 walk-forward: {title} ===")
        for k, rep in reps.items():
            s = rep.summary()
            print(k, s, target_status(s))
    print("\n=== NORMAL(2025) 수량 공식 (동일 데이터 적합) ===")
    for r in res["normal_qty"]:
        print(r)


if __name__ == "__main__":
    print_report(run_all())
