"""PAPER 계좌 통합 실행 테스트 (실제 CLI 경로 사용, 증권사 미호출).

임시 복사본에서 실행해 저장소의 state/ 를 오염시키지 않는다.
시작 상태는 REFERENCE 11/11 확인 잔고와 같은 값으로 두어(비교 목적의 시뮬레이션), PAPER 결과를 원본계좌 실제 흐름과 비교한다.
사용: python scripts/paper_replay.py 2026-11-11 2026-12-07 OPTIMISTIC
"""
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.core.market_calendar import is_trading_day  # noqa: E402


def main(start, end, scenario):
    tmp = Path(tempfile.mkdtemp()) / "pa"
    shutil.copytree(ROOT, tmp, ignore=shutil.ignore_patterns(".git", "__pycache__", "state", "out"))
    (tmp / "state").mkdir()
    st = {"cash": "496.00", "qty": 115, "avg_price": "100.862", "asof": start}
    (tmp / "state" / "account_PAPER.json").write_text(json.dumps(st))
    # 상단·중단 초기값(이 비교 시뮬레이션 한정, 원본계좌 11/11 주문과 동일하게 시작)
    seed = {"2026-11-10": {
        "SELL_MIDDLE": {"side": "SELL", "leg": "SELL_MIDDLE", "price": "65.42", "qty": 6, "mode": "RECOVERY",
                        "strategy_version": "SEED", "account_type": "PAPER", "note": "seed"},
        "SELL_UPPER": {"side": "SELL", "leg": "SELL_UPPER", "price": "76.87", "qty": 11, "mode": "RECOVERY",
                       "strategy_version": "SEED", "account_type": "PAPER", "note": "seed"}}}
    (tmp / "state" / "orders_PAPER.json").write_text(json.dumps(seed))
    d, log = date.fromisoformat(start), []
    while d <= date.fromisoformat(end):
        if is_trading_day(d):
            r1 = subprocess.run([sys.executable, "-m", "src.main", "paper", "--date", d.isoformat()], cwd=tmp,
                                capture_output=True, text=True)
            r2 = subprocess.run([sys.executable, "-m", "src.main", "paper-settle", "--date", d.isoformat(),
                                 "--scenario", scenario], cwd=tmp, capture_output=True, text=True)
            book = json.loads((tmp / "state" / "orders_PAPER.json").read_text()).get(d.isoformat(), {})
            acct = json.loads((tmp / "state" / "account_PAPER.json").read_text())
            log.append({"date": d.isoformat(), "rc": (r1.returncode, r2.returncode),
                        "orders": {k: f"{v['price']}x{v['qty']}" for k, v in book.items()},
                        "after": acct, "err": (r1.stderr + r2.stderr).strip().splitlines()[-1:] if (r1.returncode or r2.returncode) else []})
        d += timedelta(days=1)
    fills = json.loads((tmp / "state" / "fills_PAPER.json").read_text()) if (tmp / "state" / "fills_PAPER.json").exists() else []
    preds = (tmp / "state" / "predictions.jsonl").read_text().count("\n")
    out = {"scenario": scenario, "days": log, "fills": fills, "saved_predictions": preds}
    (ROOT / "out").mkdir(exist_ok=True)
    (ROOT / "out" / f"paper_replay_{scenario}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for x in log:
        print(x["date"], x["rc"], x["orders"], "→ cash", x["after"]["cash"], "qty", x["after"]["qty"], x["err"])
    print("체결", len(fills), "건, 저장된 예측", preds, "건")


if __name__ == "__main__":
    main(*(sys.argv[1:4] if len(sys.argv) > 3 else ("2026-11-11", "2026-12-07", "OPTIMISTIC")))
