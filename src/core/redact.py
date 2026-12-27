"""로그·오류기록·알림에 비밀값이 남지 않게 가린다. 저장소에 커밋되는 파일은 GitHub 가 자동으로 가려 주지 않는다."""
from __future__ import annotations

import os
import re

SECRET_ENV = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "MERITZ_APP_KEY", "MERITZ_APP_SECRET", "MERITZ_MAC_ADDRESS",
              "GOOGLE_SERVICE_ACCOUNT_JSON", "GOOGLE_SHEET_ID")
_PATTERNS = (
    (re.compile(r"/bot[^/\s\"']+"), "/bot***"),                                   # 텔레그램 URL
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}"), "***"),                        # 텔레그램 토큰 단독
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1***"),
    (re.compile(r"\beyJ[\w-]{8,}\.[\w-]+(?:\.[\w-]+)?"), "***"),                  # JWT 접근토큰
    (re.compile(r"(?i)((?:client_id|client_secret|app_?key|app_?secret|access_token)[\"']?\s*[=:]\s*[\"']?)[^\s\"'&,}]+"), r"\1***"),
)


def redact(text) -> str:
    out = str(text)
    for name in SECRET_ENV:
        v = os.environ.get(name)
        if v and len(v) >= 6:
            out = out.replace(v, "***")
    for pat, rep in _PATTERNS:
        out = pat.sub(rep, out)
    return out
