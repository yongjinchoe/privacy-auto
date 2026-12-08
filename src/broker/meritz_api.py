"""메리츠증권 Open API 클라이언트.

공식 공통규격(https://openapi.imeritz.com/apiservice/common, 2026-12-08 확인)에 근거한 부분:
  - REST base: https://openapi.imeritz.com:9443 (실전 서버만 존재, 모의투자 계좌 없음)
  - 토큰: POST /oauth2/token (x-www-form-urlencoded) grant_type=client_credentials, client_id, client_secret, scope=login
  - 헤더: authorization: Bearer {token}, mac_address: 12자리 대문자 HEX, content-type: application/json; charset=utf-8
  - 오류는 HTTP 500 으로도 오므로 본문 rsp_cd 로 판정. EGW00121/EGW00123 → 토큰 재발급, EGW00200 → 유량초과
  - 유량: App Key 당 REST 10건/초
해외주식 개별 API 경로·필드·코드값은 이 작업환경에서 확인하지 못함 → config/meritz_endpoints.yaml 의 verified 가
true 가 되기 전에는 주문 계열 호출을 거부한다(우회 금지).
"""
from __future__ import annotations

import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from src.broker.base import (AmbiguousOrderResult, Broker, BrokerError, BrokerOrder,
                             UnsupportedOrderType)
from src.core.config import load_endpoints

TOKEN_ERRORS = {"EGW00121", "EGW00123"}
RATE_ERRORS = {"EGW00200", "EGW00201"}
SUCCESS_CODES = {"0000", "00000", "0", "00"}     # TODO: 공식 명세로 성공코드 재확인


class NotVerifiedError(BrokerError):
    """공식 명세 미검증 엔드포인트 호출 차단."""


class MeritzAPI(Broker):
    name = "MERITZ"

    def __init__(self, app_key=None, app_secret=None, mac_address=None, endpoints=None, session=None,
                 allow_orders=False):
        self.app_key = app_key or os.environ.get("MERITZ_APP_KEY")
        self.app_secret = app_secret or os.environ.get("MERITZ_APP_SECRET")
        self.mac = (mac_address or os.environ.get("MERITZ_MAC_ADDRESS") or "").upper()
        self.ep = endpoints or load_endpoints()
        self.base = self.ep["base_url"]
        self.allow_orders = allow_orders
        self._token = None
        self._token_exp = None
        self._lock = threading.Lock()
        self._last_call = 0.0
        self._min_interval = 1.0 / float(self.ep.get("rate_limit_per_sec", 8))
        if session is None:
            import requests
            session = requests.Session()
        self.s = session

    # ---------- 공통 ----------
    def validate_credentials(self):
        if not self.app_key or not self.app_secret:
            raise BrokerError("MERITZ_APP_KEY / MERITZ_APP_SECRET 미설정")
        if not re.fullmatch(r"[0-9A-F]{12}", self.mac or ""):
            raise BrokerError("MERITZ_MAC_ADDRESS 는 12자리 대문자 HEX (예: A1B2C3D4E5F6)")

    def _throttle(self):
        with self._lock:
            wait = self._min_interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()

    def token(self, force=False) -> str:
        now = datetime.now(timezone.utc)
        if not force and self._token and self._token_exp and now < self._token_exp:
            return self._token
        self.validate_credentials()
        self._throttle()
        r = self.s.post(self.base + self.ep["token_path"], timeout=15,
                        headers={"content-type": "application/x-www-form-urlencoded"},
                        data={"grant_type": "client_credentials", "client_id": self.app_key,
                              "client_secret": self.app_secret, "scope": "login"})
        body = _json(r)
        tok = body.get("access_token")
        if not tok:
            raise BrokerError(f"토큰 발급 실패: {body.get('rsp_cd') or body.get('error')} {body.get('rsp_msg') or ''}")
        self._token = tok
        # 서버가 만료 전에도 거부할 수 있으므로 여유 5분
        self._token_exp = now + timedelta(seconds=int(body.get("expires_in", 3600)) - 300)
        return tok

    def _endpoint(self, name):
        e = self.ep["endpoints"].get(name)
        if not self.ep.get("verified") or e is None or e["path"] == "UNVERIFIED":
            raise NotVerifiedError(f"{name}: 공식 명세 미검증 → 호출 차단 (scripts/verify_meritz_spec.py 참고)")
        return e

    def _call(self, name, payload: dict, is_order=False, retry_token=True):
        e = self._endpoint(name)
        if is_order and not self.allow_orders:
            raise BrokerError("주문 기능 비활성 (DRY_RUN 또는 미승인)")
        self._throttle()
        headers = {"authorization": f"Bearer {self.token()}", "mac_address": self.mac,
                   "content-type": "application/json; charset=utf-8"}
        if e.get("tr") and e["tr"] != "UNVERIFIED":
            headers["tr_cd"] = e["tr"]          # TODO: 헤더명 공식 명세로 확인
        try:
            r = self.s.post(self.base + e["path"], json=payload, headers=headers, timeout=20)
        except Exception as exc:  # 네트워크 단절/타임아웃
            if is_order:
                raise AmbiguousOrderResult(f"주문 응답 유실: {exc}") from exc
            raise BrokerError(f"조회 실패: {exc}") from exc
        body = _json(r)
        code = str(body.get("rsp_cd", ""))
        if code in TOKEN_ERRORS and retry_token:
            self.token(force=True)
            return self._call(name, payload, is_order, retry_token=False)
        if code in RATE_ERRORS:
            if is_order:
                # 유량초과는 미접수로 판단되지만 확실치 않으므로 조회 후 판단하도록 모호 처리
                raise AmbiguousOrderResult(f"유량 제한 {code}")
            time.sleep(0.5)
            return self._call(name, payload, is_order, retry_token)
        if code and code not in SUCCESS_CODES:
            raise BrokerError(f"{name} 오류 {code}: {body.get('rsp_msg')} {body.get('rsp_sub_msg', '')}")
        return body

    # ---------- 조회 ----------
    def get_balance(self):
        return self._call("overseas_balance", {"exch_code": self.ep["order_exchange_code"]})

    def get_fx_balance(self):
        return self._call("overseas_fx_balance", {})

    def get_orderable_cash(self, price) -> Decimal:
        body = self._call("overseas_orderable", {"symbol": "SOXL", "price": str(price)})
        raise NotVerifiedError(f"주문가능금액 응답 필드 미확인: {list(body)[:10]}")

    def get_quote(self, symbol="SOXL"):
        return self._call("overseas_quote", {"symbol": symbol, "exch_code": self.ep["quote_exchange_code"]})

    def list_open_orders(self):
        return self._call("overseas_reserve_list", {})

    def list_executions(self, start, end):
        return self._call("overseas_executions", {"start_date": start.strftime("%Y%m%d"),
                                                  "end_date": end.strftime("%Y%m%d")})

    def find_order(self, client_key, order):
        """증권사는 client_key 를 모르므로 (종목, 구분, 가격, 수량)으로 당일 예약/주문 내역 매칭."""
        self._endpoint("overseas_reserve_list")
        raise NotVerifiedError("예약주문 조회 응답 필드 미확인")

    # ---------- 주문 ----------
    def submit(self, order: BrokerOrder) -> BrokerOrder:
        if order.order_type != "LIMIT_VWAP":
            raise UnsupportedOrderType("LIMIT_VWAP 외 주문 금지")
        if order.symbol != "SOXL":
            raise BrokerError("SOXL 외 주문 금지")
        codes = self.ep["order_codes"]
        code = codes["reserve_limit_vwap"] if order.reserved else codes["limit_vwap"]
        if not code.get("verified"):
            raise UnsupportedOrderType(f"LIMIT VWAP 코드({code['field']}={code['value']}) 공식 미검증 → 주문 차단")
        name = ("overseas_reserve_buy" if order.side == "BUY" else "overseas_reserve_sell") if order.reserved \
            else ("overseas_buy" if order.side == "BUY" else "overseas_sell")
        payload = {code["field"]: code["value"], "symbol": "SOXL", "qty": str(order.qty),
                   "price": str(order.price), "exch_code": self.ep["order_exchange_code"],
                   codes["order_condition"]["field"]: codes["order_condition"]["value"]}
        body = self._call(name, payload, is_order=True)
        order.raw = body
        order.status = "ACCEPTED"
        return order

    def cancel(self, order):
        name = "overseas_reserve_cancel" if order.reserved else "overseas_cancel"
        return self._call(name, {"order_no": order.broker_order_no}, is_order=True)

    def modify(self, order, price, qty):
        return self._call("overseas_modify", {"order_no": order.broker_order_no, "price": str(price),
                                              "qty": str(qty)}, is_order=True)


def _json(r):
    try:
        return r.json()
    except Exception:
        return {"rsp_cd": f"HTTP{getattr(r, 'status_code', '?')}", "rsp_msg": getattr(r, "text", "")[:200]}
