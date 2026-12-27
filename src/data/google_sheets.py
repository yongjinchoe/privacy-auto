"""Google Sheets 연동 (서비스 계정, 무료 API 할당량 내).

인증: 환경변수 GOOGLE_SERVICE_ACCOUNT_JSON (서비스계정 키 JSON 문자열) + GOOGLE_SHEET_ID.
API 비밀키/계좌 비밀번호는 시트에 저장하지 않는다.
미설정 시 out/sheets/*.csv 로 동일 구조를 기록 (시트 없이도 주문 산출 가능).
"""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path

from src.core.config import ROOT
from src.core.redact import redact

SCHEMA = {
    "DASHBOARD": ["항목", "값", "갱신시각"],
    "ORDERS": ["주문일", "전략버전", "계좌구분", "운용모드", "매매구분", "leg", "주문가격", "주문수량", "주문금액",
               "증권사주문번호", "주문상태"],
    "EXECUTIONS": ["체결일시", "주문번호", "체결가격", "체결수량", "미체결수량", "수수료", "체결금액", "체결후잔고", "가격상태"],
    "VALIDATION": ["주문일", "leg", "PRIVACY실제가격", "PRIVACY실제수량", "예측가격", "예측수량", "가격절대오차",
                   "가격오차율", "수량오차", "수량일치", "알고리즘버전", "검증결과", "예측저장해시"],
    "LOT_LEDGER": ["lot_id", "개시일", "예약가", "체결가", "최초수량", "잔여수량", "목표가", "목표가이력", "회전횟수",
                   "실현손익", "모드"],
    "MARKET_DATA": ["일자", "시가", "고가", "저가", "종가", "거래량", "VWAP", "ATR14", "RSI14", "VOL20"],
    "CONFIG": ["키", "값"],
    "ERROR_LOG": ["발생시간", "실행단계", "오류메시지", "대응결과", "주문중단여부"],
}
FORBIDDEN_KEYS = ("secret", "password", "app_key", "token", "비밀")


class SheetsClient:
    def __init__(self, sheet_id=None, creds_json=None, out_dir: Path = ROOT / "out" / "sheets"):
        self.sheet_id = sheet_id or os.environ.get("GOOGLE_SHEET_ID")
        self.creds_json = creds_json or os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
        self.out_dir = Path(out_dir)
        self._svc = None

    @property
    def online(self) -> bool:
        return bool(self.sheet_id and self.creds_json)

    def _service(self):
        if self._svc is None:
            from google.oauth2.service_account import Credentials
            from googleapiclient.discovery import build
            creds = Credentials.from_service_account_info(
                json.loads(self.creds_json), scopes=["https://www.googleapis.com/auth/spreadsheets"])
            self._svc = build("sheets", "v4", credentials=creds, cache_discovery=False)
        return self._svc

    def ensure_tabs(self):
        if not self.online:
            return
        svc = self._service().spreadsheets()
        meta = svc.get(spreadsheetId=self.sheet_id).execute()
        have = {s["properties"]["title"] for s in meta["sheets"]}
        reqs = [{"addSheet": {"properties": {"title": t}}} for t in SCHEMA if t not in have]
        if reqs:
            svc.batchUpdate(spreadsheetId=self.sheet_id, body={"requests": reqs}).execute()
        for t, header in SCHEMA.items():
            svc.values().update(spreadsheetId=self.sheet_id, range=f"{t}!A1", valueInputOption="RAW",
                                body={"values": [header]}).execute()

    def append(self, tab: str, rows: list[list]):
        if tab not in SCHEMA:
            raise ValueError(tab)
        for row in rows:
            for cell in row:
                if any(k in str(cell).lower() for k in FORBIDDEN_KEYS) and tab == "CONFIG":
                    raise ValueError("비밀정보는 시트에 저장 금지")
        rows = [[redact(c) if c is not None else "" for c in r] for r in rows]
        if self.online:
            self._service().spreadsheets().values().append(
                spreadsheetId=self.sheet_id, range=f"{tab}!A1", valueInputOption="RAW",
                insertDataOption="INSERT_ROWS", body={"values": rows}).execute()
            return
        self.out_dir.mkdir(parents=True, exist_ok=True)
        path = self.out_dir / f"{tab}.csv"
        new = not path.exists()
        with path.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(SCHEMA[tab])
            w.writerows(rows)
