"""수량 공식 탐색 (원본계좌 관측). 작은 표본이므로 in-sample 일치율과 leave-one-out(LOO) 일치율을 함께 보고한다.
후보: q = R(a × X + b), X ∈ 상태변수, a·b 는 격자, R ∈ {floor, round, ceil}.
LOO: 하루를 빼고 나머지로 (a,b,R) 를 고른 뒤 뺀 날을 맞히는지 → 과적합 정도 확인.
"""
import itertools
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.analysis.optimizer import build_history, last_fill  # noqa: E402
from src.core.money import D  # noqa: E402

R = {"floor": math.floor, "round": lambda x: math.floor(x + 0.5), "ceil": math.ceil}


def features(h):
    lb, ls = last_fill(h, "BUY", known=False), last_fill(h, "SELL", known=False)
    pc = float(h["prev_close"]) if h.get("prev_close") else None
    up = h["prev_orders"].get("SELL_UPPER")
    held = h["qty"]
    f = {"보유량": held, "현금": float(h["cash"]), "보유-상단": held - (up.qty if up else 0),
         "직전매수수량": lb.qty if lb else 0, "직전매도수량": ls.qty if ls else 0}
    if pc:
        f["현금/종가"] = float(h["cash"]) / pc
        f["180/종가"] = 180 / pc
        f["평가액/종가비"] = held * pc / 1000
    return f


def search(rows):
    best = []
    a_grid = [x / 1000 for x in range(1, 201)] + [x / 100 for x in range(21, 101)]
    b_grid = [-3, -2, -1, 0, 1, 2, 3]
    feats = sorted({k for r in rows for k in r[0]})
    cands = []
    for k in feats:
        if not all(k in r[0] for r in rows):
            continue
        for a, b, rn in itertools.product(a_grid, b_grid, R):
            hits = [R[rn](a * r[0][k] + b) == r[1] for r in rows]
            cands.append((sum(hits), k, a, b, rn, hits))
    cands.sort(key=lambda c: -c[0])
    return cands


def loo(rows):
    ok = 0
    for i in range(len(rows)):
        train = rows[:i] + rows[i + 1:]
        c = search(train)[0]
        _, k, a, b, rn, _ = c
        if k in rows[i][0] and R[rn](a * rows[i][0][k] + b) == rows[i][1]:
            ok += 1
    return ok / len(rows)


def main():
    hist = build_history()
    for leg in ("BUY", "SELL_LOWER", "SELL_MIDDLE"):
        rows = [(features(h), h["orders"][leg].qty) for h in hist[1:] if leg in h["orders"]]
        c = search(rows)
        top = c[0]
        print(f"[{leg}] n={len(rows)} 최고 in-sample {top[0]}/{len(rows)}: q={top[4]}({top[2]}×{top[1]}{top[3]:+d})")
        for x in c[1:4]:
            print(f"    다음 후보 {x[0]}/{len(rows)}: q={x[4]}({x[2]}×{x[1]}{x[3]:+d})")
        print(f"    leave-one-out 일치율: {loo(rows):.1%}  (in-sample 과의 차이 = 과적합 정도)")


if __name__ == "__main__":
    main()
