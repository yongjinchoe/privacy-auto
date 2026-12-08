"""텔레그램 알림. 토큰/채팅ID 는 환경변수(GitHub Secrets)로만 주입. 미설정 시 콘솔 출력."""
from __future__ import annotations

import os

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
    if not token or not chat_id:
        print("[telegram 미설정] " + text)
        return False
    import requests
    s = session or requests
    r = s.post(f"https://api.telegram.org/bot{token}/sendMessage",
               json={"chat_id": chat_id, "text": text}, timeout=10)
    return getattr(r, "status_code", 0) == 200
