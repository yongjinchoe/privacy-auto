"""텔레그램 알림. 토큰/채팅ID 는 환경변수(GitHub Secrets)로만 주입. 미설정 시 콘솔 출력."""
from __future__ import annotations

import os

from src.core.redact import redact

STATUS_LABEL = {"DRY_RUN": "모의 주문", "PAPER": "가상계좌 주문", "PENDING_APPROVAL": "승인 대기",
                "ACCEPTED": "접수 완료", "REJECTED": "거부", "UNKNOWN_HALT": "접수불명-중단"}


def format_orders(trade_date, mode, account, intents, status, version) -> str:
    buys = [i for i in intents if i.side == "BUY"]
    sells = [i for i in intents if i.side == "SELL"]
    avg = f"${account.avg_price:.2f}" if account.avg_price is not None else "-"
    lines = ["[PRIVACY AUTO]" + (" ⚠️모의" if status in ("DRY_RUN", "PAPER") else ""), "",
             f"거래일: {trade_date}", "종목: SOXL", f"계좌: {account.account_type}", f"운용 모드: {mode}",
             f"잔금: ${account.cash}" + (" (추정)" if account.status != "CONFIRMED" else ""),
             f"보유수량: {account.qty}주", f"평단가: {avg}", ""]
    for b in buys:
        lines.append(f"매수: ${b.price} × {b.qty}주")
    if not buys:
        lines.append("매수: 없음")
    circled = "①②③④⑤"
    for n, s in enumerate(sells):
        lines.append(f"매도 {circled[n]}: ${s.price} × {s.qty}주")
    lines += ["", f"주문 상태: {STATUS_LABEL.get(status, status)}", f"전략 버전: {version}"]
    return "\n".join(lines)


def send(text: str, token=None, chat_id=None, session=None) -> bool:
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID")
    import requests
    s = session or requests
    if token and not chat_id:
        chat_id = discover_chat_id(token, s)
    if not token or not chat_id:
        print("[telegram 미설정] " + text)
        return False
    try:
        r = s.post(f"https://api.telegram.org/bot{token}/sendMessage",
                   json={"chat_id": chat_id, "text": redact(text)}, timeout=10)
    except requests.RequestException as exc:
        # 예외 문구의 URL 에 봇 토큰이 있다. 알림 실패가 주문 단계를 오류로 만들지도 않게 여기서 끝낸다.
        print(f"[warn] 텔레그램 전송 실패: {type(exc).__name__}")
        return False
    return getattr(r, "status_code", 0) == 200


def discover_chat_id(token, s=None):
    """TELEGRAM_CHAT_ID 를 따로 등록하지 않아도 되도록, 봇에게 보낸 최근 메시지의 개인 채팅 ID 를 찾는다.
    (사용자가 봇에게 /start 를 한 번 보내 두어야 함)"""
    import requests
    s = s or requests
    try:
        r = s.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=10)
        ids = [u["message"]["chat"]["id"] for u in r.json().get("result", [])
               if "message" in u and u["message"]["chat"].get("type") == "private"]
        return ids[-1] if ids else None
    except Exception:
        return None
