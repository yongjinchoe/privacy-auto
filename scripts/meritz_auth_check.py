"""메리츠 토큰 발급만 시험 (주문·조회 없음). 토큰 값은 출력하지 않는다.
GitHub Actions 처럼 해외 IP·가변 MAC 환경에서 인증이 되는지 확인하는 용도."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.broker.meritz_api import MeritzAPI  # noqa: E402


def main():
    missing = [k for k in ("MERITZ_APP_KEY", "MERITZ_APP_SECRET", "MERITZ_MAC_ADDRESS") if not os.environ.get(k)]
    if missing:
        print("미등록 Secret:", ", ".join(missing))
        return 0
    api = MeritzAPI()
    try:
        tok = api.token()
        print(f"토큰 발급 성공 (길이 {len(tok)}, 만료 {api._token_exp.isoformat()})")
        return 0
    except Exception as exc:
        print("토큰 발급 실패:", type(exc).__name__, str(exc)[:300])
        return 1


if __name__ == "__main__":
    sys.exit(main())
