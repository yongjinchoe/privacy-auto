"""PRIVACY 회복구간 매수금액 규칙 추정: 고정금액 vs 계좌 총평가액 비율 (leave-one-out).
현금이 매수금액을 제한한 날(11/25)은 제외."""
import csv
import statistics as st
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src.main as m  # noqa: E402
from src.core import market_calendar as cal  # noqa: E402

closes = {r["date"]: float(r["close"]) for r in csv.DictReader(open(ROOT / "data/market/SOXL_daily.csv"))}
buys = defaultdict(float)
for r in csv.DictReader(open(ROOT / "data/historical_orders.csv")):
    if r["side"] == "BUY" and r["us_trade_date"] >= "2026-11-24":
        buys[r["us_trade_date"]] += float(r["price"]) * int(r["qty"])
CASH_LIMITED = {"2026-11-25"}   # 잔금 52달러 → 1주만 매수 (현금 부족으로 규칙 금액을 못 낸 날)
rows = []
for d, amt in sorted(buys.items()):
    a = m.load_account("REFERENCE", m.StateStore(ROOT / "state"), date.fromisoformat(d))
    if d in CASH_LIMITED:
        continue
    eq = float(a.cash) + a.qty * closes[cal.prev_trading_day(date.fromisoformat(d)).isoformat()]
    rows.append((d, amt, eq))
amt = [r[1] for r in rows]
eq = [r[2] for r in rows]


def loo(f):
    return 100 * st.mean(abs(f([j for j in range(len(amt)) if j != i], i) - amt[i]) / amt[i] for i in range(len(amt)))


for r in rows:
    print(r[0], round(r[1], 2), round(r[2]), f"{r[1] / r[2]:.4f}")
print("ratio median", round(st.median(a / e for a, e in zip(amt, eq)), 4))
print("LOO fixed %.1f%%" % loo(lambda tr, i: st.median(amt[j] for j in tr)))
print("LOO equity-ratio %.1f%%" % loo(lambda tr, i: st.median(amt[j] / eq[j] for j in tr) * eq[i]))
