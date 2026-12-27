"""대시보드용 CSV 생성 → out/dashboard/*.csv (daily_pipeline 매 단계 후 실행, 매일 대시보드 갱신에 사용).

accounts.csv  LIVE(state/live_snapshot.json, 08:30 조회) · REFERENCE · PAPER, 최신 종가로 평가
prices.csv    SOXL 일봉(2026-09 이후) + REFERENCE 관측 주문가
orders.csv    최근 10 거래일 산출 주문 (LIVE/PAPER) + LIVE 제출 상태
status.csv    운영 상태
validation/leg_models/backtest.csv 는 분석 실행 시 갱신되는 고정 파일 (여기서 건드리지 않음)
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "out" / "dashboard"


def _read(p, default=None):
    p = ROOT / p
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def _write(name, header, rows):
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / name, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def main():
    import yaml
    # 시세 제공처가 종가를 비워 주는 날(2026-12-15 관측)은 제외
    daily = [r for r in csv.DictReader(open(ROOT / "data/market/SOXL_daily.csv", encoding="utf-8"))
             if (r.get("close") or "").strip()]
    last = daily[-1]
    px = round(float(last["close"]), 2)

    def acct_row(name, asof, cash, qty, avg, note):
        cash, avg = float(cash), (float(avg) if avg else None)
        eq = round(cash + qty * px, 2)
        pnl = round((px - avg) / avg * 100, 2) if avg else ""
        return [name, asof, round(cash, 2), qty, avg or "", px, eq, pnl, note]

    rows = []
    snap = _read("state/live_snapshot.json")
    if snap:
        rows.append(acct_row("LIVE", snap["asof_kst"][:10], snap["orderable_usd"], int(snap["qty"]), snap["avg_price"],
                             f"메리츠 조회 {snap['asof_kst'][11:16]} KST, 종가 {last['date']} 평가"))
    else:
        rows.append(acct_row("LIVE", "2026-12-08", "2401.01", 241, "63.6121", "메리츠 조회(12/08 점검), 아직 일일 조회 전"))
    bal = [b for b in csv.DictReader(open(ROOT / "data/historical_balances.csv", encoding="utf-8"))
           if b["account"] == "REFERENCE" and b["status"] == "CONFIRMED"]
    b = max(bal, key=lambda r: r["asof_kst_date"])
    rows.append(acct_row("REFERENCE", b["asof_kst_date"], b["cash"], int(b["qty"]), b["avg_price"], "PRIVACY 원본 최근 확인잔고"))
    pa = _read("state/account_PAPER.json")
    if pa:
        rows.append(acct_row("PAPER", pa["asof"], pa["cash"], int(pa["qty"]), pa.get("avg_price"), "모의(보수적 체결 가정)"))
    _write("accounts.csv", ["account", "asof", "cash_usd", "qty", "avg_price", "last_price", "equity_usd",
                            "unrealized_pct", "note"], rows)

    od = defaultdict(dict)
    legmap = {"BUY": "buy", "BUY_OUTER": "buy", "BUY_INNER": "buy", "SELL_LOWER": "sell_lower", "SELL_MIDDLE": "sell_middle"}
    for r in csv.DictReader(open(ROOT / "data/historical_orders.csv", encoding="utf-8")):
        k = legmap.get(r["leg"])
        if r["account"] == "REFERENCE" and k and k not in od[r["us_trade_date"]]:
            od[r["us_trade_date"]][k] = r["price"]
    _write("prices.csv", ["date", "close", "high", "low", "buy_order", "sell_lower_order", "sell_middle_order"],
           [[p["date"], round(float(p["close"]), 2), round(float(p["high"]), 2), round(float(p["low"]), 2),
             od.get(p["date"], {}).get("buy", ""), od.get(p["date"], {}).get("sell_lower", ""),
             od.get(p["date"], {}).get("sell_middle", "")] for p in daily if p["date"] >= "2026-09-01"])

    from src.execution.order_manager import client_key
    from src.strategy.base import OrderIntent
    from src.core.money import D
    sub = _read("state/submitted_LIVE.json", {}) or {}
    preds = {}
    p = ROOT / "state/predictions.jsonl"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            d = json.loads(line)["data"]
            preds[(d["trade_date"], d["account"])] = d
    # LIVE 는 실제 제출 주문장(state/orders_LIVE.json, 교체분 포함)을 우선 사용
    for td_, legs in (_read("state/orders_LIVE.json", {}) or {}).items():
        base = preds.get((td_, "LIVE"), {"trade_date": td_, "account": "LIVE", "mode": "RECOVERY"})
        preds[(td_, "LIVE")] = {**base, "orders": [{**o, "amount": str(round(float(o["price"]) * int(o["qty"]), 2))}
                                                  for o in legs.values()]}
    days = sorted({k[0] for k in preds})[-10:]
    live_fills = _read("state/fills_LIVE.json", []) or []
    first_fill = min((f.get("trade_date", "") for f in live_fills), default="9999")
    orows = []
    for (td, acct), d in sorted(preds.items(), reverse=True):
        if td not in days or acct not in ("LIVE", "PAPER"):
            continue
        for o in d["orders"]:
            st = "모의" if acct == "PAPER" else "산출"
            if acct == "LIVE":
                it = OrderIntent(**{k: (D(v) if k == "price" else v) for k, v in o.items() if k != "amount"})
                s = sub.get(client_key(date.fromisoformat(td), "LIVE", it))
                st = {"ACCEPTED": "접수", "REJECTED": "거절", "ERROR": "오류", "UNKNOWN": "접수불명",
                      "SUBMITTING": "접수불명"}.get((s or {}).get("status"), (s or {}).get("status") or "미제출")
            fq, fp = "", ""
            if acct == "LIVE" and snap and snap.get("us_date") == td:
                # 08:30 조회한 전일(미국) 체결내역과 매칭: 매매구분 + 주문가격
                side = "2" if o["side"] == "BUY" else "1"
                rows_ = [e for e in snap.get("executions", []) if str(e.get("seln_byov_clcd")) == side
                         and abs(float(e.get("ovrs_stck_oder_prc") or 0) - float(o["price"])) < 0.005]
                q = sum(float(e.get("cntg_dqty") or 0) for e in rows_)
                amt = sum(float(e.get("cntg_camt") or 0) for e in rows_)
                fq = int(q)
                fp = round(amt / q, 4) if q else ""
                if st == "접수":
                    st = "체결" if q >= int(o["qty"]) else ("부분체결" if q else "미체결")
            elif acct == "LIVE" and snap and td < str(snap.get("us_date", "")) and td >= first_fill:
                # 지난 거래일: state/fills_LIVE.json(일별 기록)에서 매매구분 + 수량으로 매칭
                hit = [f for f in live_fills if f.get("trade_date") == td and f.get("side") == o["side"]
                       and int(f.get("qty") or 0) == int(o["qty"])]
                fq = int(hit[0]["qty"]) if hit else 0
                fp = round(float(hit[0]["price"]), 4) if hit else ""
                if st == "접수":
                    st = "체결" if hit else "미체결"
            orows.append([f"{td}|{acct}|{o['leg']}", td, acct, d["mode"], o["side"], o["leg"], o["price"], o["qty"],
                          o.get("amount", ""), st, fq, fp])
    # VR5.0 (2026-12-28~): state/vr5_LIVE.json 에 기록된 실제 예약주문. 체결은 체결내역(주문가격·매매구분)으로 매칭
    vr = _read("state/vr5_LIVE.json", {}) or {}
    vex = {}
    def _add_ex(td_, side_, price_, q_, amt_):
        k = (td_, side_, f"{float(price_):.2f}")
        a = vex.setdefault(k, [0.0, 0.0])
        a[0] += q_
        a[1] += amt_
    seen_ex = set()
    if snap:
        for e in snap.get("executions", []):
            key = (str(e.get("oder_date")), str(e.get("oder_no")), str(e.get("cntg_no")))
            seen_ex.add(key)
            if e.get("ovrs_stck_oder_prc") not in (None, ""):
                _add_ex(snap.get("us_date"), "BUY" if str(e.get("seln_byov_clcd")) == "2" else "SELL",
                        e["ovrs_stck_oder_prc"], float(e.get("cntg_dqty") or 0), float(e.get("cntg_camt") or 0))
    for f in sorted((ROOT / "out/vr5").glob("snapshot_*.json")) if (ROOT / "out/vr5").exists() else []:
        for e in (_read(str(f.relative_to(ROOT)), {}) or {}).get("executions", []):
            od = str(e.get("oder_date") or "")
            if not e.get("order_price") or len(od) != 8 or (snap and snap.get("us_date") == f"{od[:4]}-{od[4:6]}-{od[6:]}"):
                continue
            _add_ex(f"{od[:4]}-{od[4:6]}-{od[6:]}", e["side"], e["order_price"], float(e["qty"]), float(e["amount"]))
    last_known = snap.get("us_date", "") if snap else ""
    vdays = sorted(vr.get("submitted", {}))[-10:]
    vrows = []
    for td in reversed(vdays):
        for o in vr["submitted"][td]:
            st = {"ACCEPTED": "접수", "ERROR": "오류"}.get(o.get("status"), o.get("status"))
            fq, fp = "", ""
            if st == "접수" and td <= last_known:
                a = vex.get((td, o["side"], f"{float(o['price']):.2f}"))
                q = int(a[0]) if a else 0
                fq, fp = q, (round(a[1] / a[0], 4) if a and a[0] else "")
                st = "체결" if q >= int(o["qty"]) else ("부분체결" if q else "미체결")
            lv = o["client_key"].split("-L")[-1].split("-")[0].replace("_", "~")
            vrows.append([f"{td}|LIVE|VR5|{o['client_key']}", td, "LIVE", "VR5.0", o["side"], f"{o['side']} L{lv}",
                          o["price"], o["qty"], round(float(o["price"]) * int(o["qty"]), 2), st, fq, fp])
    orows = vrows + orows
    _write("orders.csv", ["id", "trade_date", "account", "mode", "side", "leg", "price", "qty", "amount", "status",
                          "filled_qty", "fill_price"], orows)

    risk = yaml.safe_load(open(ROOT / "config/risk.yaml", encoding="utf-8"))
    auto = yaml.safe_load(open(ROOT / "config/automation.yaml", encoding="utf-8"))
    live_on = (not risk["dry_run"]) and risk["live_enabled"] and (ROOT / risk["live_approval_file"]).exists()
    kill = (ROOT / risk["kill_switch_file"]).exists()
    has_upper = any("SELL_UPPER" in v for v in (_read("state/orders_LIVE.json", {}) or {}).values())
    is_vr = str(risk.get("live_strategy", "PRIVACY")).upper() == "VR5"
    S = [("s1", "실주문(LIVE)", "중단" if kill else ("켜짐" if live_on else "잠금"),
          "Kill Switch 활성" if kill else ("VR5.0 기본(G=10) LOC 예약 자동 등록" if is_vr else "메리츠 LIMIT VWAP 예약주문 자동 제출")),
         ("s2", "일일 자동실행", "켜짐" if (is_vr or auto.get("enabled")) else "꺼짐",
          "평일 13:03 VR5.0 등록 · 08:52 체결 조회" if is_vr else "08:30 조회 · 12:30 산출 · 13:00 제출 · 13:30 확인 · 15:30 재점검 · 18:30 예비"),
         ("s3", "LIVE 잔고 조회", "완료" if snap else "대기", snap["asof_kst"][:16].replace("T", " ") if snap else "첫 08:30 조회 전"),
         ("s4", "예측 정확도 목표", "미달", "가격 오차 0.97% (목표 0.2%), 수량 일치 62.5% (목표 95%)"),
         ("s5", "예약 접수 시간", "완료", "낮 시간(13:00대) 접수 확인 (12/09). 거절 시 18:30 자동 재제출"),
         ("s6", "LIVE 상단·중단 매도", "켜짐" if has_upper else "대기",
          "전일 주문 이어받기" if has_upper else "시작 가격·수량 미설정")]
    if is_vr and vr:
        S = [x for x in S if x[0] not in ("s4", "s5", "s6")]
        S += [("s4", "VR5.0 사이클", f"{vr['cycle_no']}회차", f"시작 {vr['cycle_start_date']} · 다음 V 갱신 {vr['next_update_date']}"),
              ("s5", "VR5.0 V·밴드", "적용", f"V ${vr['V']} · 밴드 ±{vr['band']} "
               f"(${(D(vr['V']) * (1 - D(vr['band']))).quantize(D('0.01'), 'ROUND_HALF_UP'):,} ~ "
               f"${(D(vr['V']) * (1 + D(vr['band']))).quantize(D('0.01'), 'ROUND_HALF_UP'):,})"),
              ("s6", "VR5.0 Pool", "적용", f"사이클 시작 Pool ${vr['pool_at_cycle_start']} · 매수 한도 ${vr['cycle_buy_cap']}")]
    _write("status.csv", ["id", "item", "status", "detail"], S)
    print("dashboard CSV 생성:", OUT, "종가", last["date"], px, datetime.now(timezone.utc).isoformat())


if __name__ == "__main__":
    main()
