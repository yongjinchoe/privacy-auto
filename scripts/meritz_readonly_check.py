"""메리츠 조회 전용 점검 (주문·취소 없음). 토큰 값·계좌번호는 출력하지 않는다.
1) 토큰 발급  2) 미국 장운영 시각  3) SOXL 거래소 코드 확인(시세 조회)  4) USD 주문가능금액
5) 외화 예수금  6) SOXL 보유수량·평단  7) 예약주문 목록 건수
결과는 out/meritz_readonly_check.txt 로 저장 (워크플로가 커밋)."""
import os
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.broker.meritz_api import MeritzAPI  # noqa: E402


def step(name, fn, out):
    try:
        v = fn()
        out.append(f"[OK] {name}: {v}")
        return v
    except Exception as exc:
        out.append(f"[FAIL] {name}: {type(exc).__name__}: {str(exc)[:300]}")
        return None


def main():
    out = []
    missing = [k for k in ("MERITZ_APP_KEY", "MERITZ_APP_SECRET", "MERITZ_MAC_ADDRESS") if not os.environ.get(k)]
    if missing:
        out.append("미등록 Secret: " + ", ".join(missing))
    else:
        api = MeritzAPI()
        tok = step("토큰 발급", lambda: f"성공(길이 {len(api.token())})", out)
        if tok:
            step("미국 장운영(한국시간)", api.market_hours, out)
            step("SOXL 시세 거래소 후보(코드→현재가)", api.resolve_exchange, out)
            step("USD 주문가능금액", api.get_orderable_cash, out)
            step("SOXL 잔고·USD 예수금", api.get_balance, out)
            step("활성 예약주문 건수", lambda: len(api.list_open_orders()), out)
            from datetime import date, timedelta
            keys = ("rsev_acpt_date", "rsev_acpt_srno", "seln_byov_clcd", "ovrs_stck_symb_iscd", "rsev_aspr_tpcd", "odqt",
                    "ovrs_stck_oder_prc", "oder_rsev_cls_code", "oder_rsev_hour_clcd", "oder_sta_date", "oder_fin_date",
                    "pros_cls_code", "rsev_cncl_yn", "acml_cntg_qty", "code_vald_val_kor_name")
            step("예약주문 상세(최근 3일)", lambda: [{k: r.get(k) for k in keys} for r in
                 api.list_reserved(date.today() - timedelta(days=3), date.today() + timedelta(days=3), only_active=False)], out)
    text = "\n".join(out)
    print(text)
    Path("out").mkdir(exist_ok=True)
    Path("out/meritz_readonly_check.txt").write_text(text + "\n", encoding="utf-8")
    return 1 if any(l.startswith("[FAIL]") for l in out) else 0


if __name__ == "__main__":
    sys.exit(main())
