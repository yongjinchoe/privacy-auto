"""메리츠증권 Open API 클라이언트 (공식 명세 JSON 2026-12-08 기준).

- REST https://openapi.imeritz.com:9443, 실전 서버만 존재(모의투자 없음)
- 토큰 POST /oauth2/token (client_credentials, scope=login). EGW00121/EGW00123 → 재발급
- 헤더 authorization / mac_address(12자리) / content-type(POST)
- 조회는 GET + query string, 주문은 POST + JSON
- 오류는 HTTP 500 → rsp_cd 로 판정 (주문 성공 0001, 조회 5766/5762/5820)
- 경고(warn_cls_code≠"0") 는 자동 재확인(warn_cnfr_yn=Y) 하지 않고 거부로 처리 → 사람이 확인
"""
from __future__ import annotations

import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from src.broker.base import (AmbiguousOrderResult, Broker, BrokerError, BrokerOrder,
                             UnsupportedOrderType)
from src.core.config import load_endpoints
from src.core.money import D

TOKEN_ERRORS = {"EGW00121", "EGW00123"}
RATE_ERRORS = {"EGW00200", "EGW00201"}


class NotVerifiedError(BrokerError):
    """공식 명세 미검증 항목 호출 차단."""


class OrderWarning(BrokerError):
    """증권사 경고(착오매매·PTP 등) → 자동 확인 금지, 사람 확인 필요."""


class MeritzAPI(Broker):
    name = "MERITZ"

    def __init__(self, app_key=None, app_secret=None, mac_address=None, endpoints=None, session=None,
                 allow_orders=False):
        self.app_key = app_key or os.environ.get("MERITZ_APP_KEY")
        self.app_secret = app_secret or os.environ.get("MERITZ_APP_SECRET")
        self.mac = (mac_address or os.environ.get("MERITZ_MAC_ADDRESS") or "").replace("-", "").replace(":", "").upper()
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

    # ---------------- 공통 ----------------
    def validate_credentials(self):
        if not self.app_key or not self.app_secret:
            raise BrokerError("MERITZ_APP_KEY / MERITZ_APP_SECRET 미설정")
        if not re.fullmatch(r"[0-9A-F]{12}", self.mac or ""):
            raise BrokerError("MERITZ_MAC_ADDRESS 는 12자리 HEX (예: A1B2C3D4E5F6)")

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
            raise BrokerError(f"토큰 발급 실패: {body.get('rsp_cd') or body.get('error')} "
                              f"{body.get('rsp_msg') or body.get('error_description') or ''}")
        self._token = tok
        self._token_exp = now + timedelta(seconds=max(int(body.get("expires_in", 3600)) - 300, 60))
        return tok

    def _endpoint(self, name):
        e = self.ep["endpoints"].get(name)
        if not self.ep.get("verified") or e is None or e.get("path", "UNVERIFIED") == "UNVERIFIED":
            raise NotVerifiedError(f"{name}: 공식 명세 미검증 → 호출 차단")
        return e

    def _call(self, name, params: dict | None = None, is_order=False, retry_token=True, _rate_retry=0):
        e = self._endpoint(name)
        if is_order and not self.allow_orders:
            raise BrokerError("주문 기능 비활성 (DRY_RUN 또는 미승인)")
        self._throttle()
        headers = {"authorization": f"Bearer {self.token()}", "mac_address": self.mac}
        try:
            if e["method"] == "GET":
                r = self.s.get(self.base + e["path"], params=params or {}, headers=headers, timeout=20)
            else:
                headers["content-type"] = "application/json; charset=utf-8"
                r = self.s.post(self.base + e["path"], json=params or {}, headers=headers, timeout=20)
        except Exception as exc:
            if is_order:
                raise AmbiguousOrderResult(f"주문 응답 유실: {exc}") from exc
            raise BrokerError(f"조회 실패: {exc}") from exc
        body = _json(r)
        code = str(body.get("rsp_cd", ""))
        if code in TOKEN_ERRORS and retry_token:
            self.token(force=True)
            return self._call(name, params, is_order, retry_token=False)
        if code in RATE_ERRORS:
            if is_order:
                raise AmbiguousOrderResult(f"유량 제한 {code} → 조회 후 판단")
            if _rate_retry >= 3:
                raise BrokerError(f"유량 제한 지속 {code}")
            time.sleep(0.5)
            return self._call(name, params, is_order, retry_token, _rate_retry + 1)
        ok = e.get("ok")
        if ok is not None:
            if code not in ok:
                raise BrokerError(f"{name} 오류 {code}: {body.get('rsp_msg')} {body.get('rsp_sub_msg', '')}")
        elif getattr(r, "status_code", 200) >= 400:
            raise BrokerError(f"{name} 오류 {code}: {body.get('rsp_msg')} {body.get('rsp_sub_msg', '')}")
        return body

    def _paged(self, name, params):
        rows, p = [], dict(params)
        for _ in range(50):
            body = self._call(name, p)
            data = body.get("data") or []
            rows += data if isinstance(data, list) else [data]
            if str(body.get("tr_cont", "0")) != "1" or not body.get("tr_cont_key"):
                break
            p = {**params, "tr_cont": "1", "tr_cont_key": body["tr_cont_key"]}
        return rows

    # ---------------- 조회 ----------------
    def get_holdings(self):
        return self._paged("overseas_holdings", {})

    def get_currencies(self):
        return self._call("overseas_currencies").get("data") or []

    def get_balance(self):
        """SOXL 보유수량·평단 + USD 예수금."""
        sym = self.ep.get("symbol", "SOXL")
        qty, avg, exch = 0, None, None
        for h in self.get_holdings():
            if h.get("ovrs_stck_symb_iscd") == sym:
                qty += int(D(h.get("rmnd_dqty", "0")))
                avg = D(h["avrg_unpr"]) if h.get("avrg_unpr") else avg
                exch = h.get("ovrs_exch_vndr_idno")
        usd = next((c for c in self.get_currencies() if c.get("crcd") == "USD"), {})
        return {"qty": qty, "avg_price": avg, "exchange_vendor": exch,
                "usd_deposit": D(usd["frcr_amt"]) if usd.get("frcr_amt") else None,
                "usd_estimated": D(usd["estm_frcr_amt"]) if usd.get("estm_frcr_amt") else None}

    def get_orderable_cash(self, price=None) -> Decimal:
        rows = self._call("overseas_orderable", {"intg_marg_iqry_yn": "N"}).get("data") or []
        usd = next((x for x in rows if x.get("crcd") == "USD"), None)
        if usd is None or usd.get("oder_crnc_oder_able_camt") in (None, ""):
            raise BrokerError("USD 주문가능금액 없음")
        return D(usd["oder_crnc_oder_able_camt"])

    def get_quote(self, symbol="SOXL", exch=None):
        body = self._call("overseas_quote", {"mrkt_div_code": "OV", "mrkt_cls_code": exch or self.ep["quote_exchange_code"],
                                             "iscd": symbol, "dely_rltm_cls_code": "0"})
        return body.get("data") or {}

    def get_daily_close(self, day, symbol="SOXL", exch=None):
        """메리츠 일봉 종가(보정 전 원주가). 없으면 None. 읽기 전용."""
        ds = day.strftime("%Y%m%d")
        body = self._call("overseas_daily_chart", {"mrkt_div_code": "OV",
                                                   "mrkt_cls_code": exch or self.ep["quote_exchange_code"],
                                                   "iscd": symbol, "dely_rltm_cls_code": "0",
                                                   "mod_stpr_cls_code": "1", "from": ds, "to": ds})
        for r in body.get("data") or []:
            if str(r.get("date")) == ds and r.get("prpr") not in (None, "", "0", 0):
                return D(str(r["prpr"]))
        return None

    def resolve_exchange(self, symbol="SOXL"):
        """시세 조회가 값을 돌려주는 거래소 코드를 찾는다 (읽기 전용)."""
        found = {}
        for code in ("AX", "NY", "OQ"):
            try:
                q = self.get_quote(symbol, code)
                if q and q.get("prpr") not in (None, "", "0", 0):
                    found[code] = q.get("prpr")
            except BrokerError:
                continue
        return found

    def list_reserved(self, start: date, end: date, side="0", only_active=True):
        p = {"iqry_sta_date": start.strftime("%Y%m%d"), "iqry_fin_date": end.strftime("%Y%m%d"),
             "seln_byov_clcd": side, "iqry_idnt_clcd": "2" if only_active else "0"}
        return self._paged("overseas_reserve_list", p)

    def list_open_orders(self):
        today = datetime.now(timezone.utc).date()
        return self.list_reserved(today - timedelta(days=3), today + timedelta(days=3))

    def list_today_orders(self, filled="0"):
        return self._paged("overseas_today_orders", {"cntg_cls_code": filled, "seln_byov_clcd": "0"})

    def list_executions(self, start: date, end: date):
        return self._paged("overseas_order_history", {"oder_sta_date": start.strftime("%Y%m%d"),
                                                      "oder_fin_date": end.strftime("%Y%m%d"),
                                                      "seln_byov_clcd": "0", "cntg_cls_code": "1"})

    def market_hours(self):
        return self._call("overseas_market_hours", {"ovrs_stck_mrkt_tr_cls_code": "01"}).get("data") or {}

    def find_order(self, client_key, order: BrokerOrder | None):
        """증권사는 client_key 를 모르므로 (종목·매매구분·수량·가격·Limit VWAP·미취소) 로 예약주문 매칭."""
        if order is None:
            return None
        d = order.raw.get("trade_date") if order.raw else None
        d = date.fromisoformat(d) if d else datetime.now(timezone.utc).date()
        side = "2" if order.side == "BUY" else "1"
        for r in self.list_reserved(d - timedelta(days=1), d + timedelta(days=1), side=side, only_active=False):
            if (r.get("ovrs_stck_symb_iscd") == order.symbol and str(r.get("rsev_aspr_tpcd")) == "8"
                    and int(D(r.get("odqt", "0"))) == order.qty and D(r.get("ovrs_stck_oder_prc", "0")) == D(order.price)
                    and r.get("rsev_cncl_yn") != "Y"):
                order.broker_order_no = str(r.get("rsev_acpt_srno") or "")
                order.status = "ACCEPTED"
                return order
        return None

    # ---------------- 주문 ----------------
    def submit(self, order: BrokerOrder) -> BrokerOrder:
        if order.order_type in ("LOC", "LIMIT") and order.reserved:
            return self._submit_reserved_vr(order)
        if order.order_type != "LIMIT_VWAP":
            raise UnsupportedOrderType("LIMIT_VWAP 외 주문 금지")
        if order.symbol != self.ep.get("symbol", "SOXL"):
            raise BrokerError("SOXL 외 주문 금지")
        if not self.ep.get("exchange_verified"):
            raise NotVerifiedError("SOXL 거래소 코드 미확인 → 조회 점검으로 확정 후 주문 가능")
        codes = self.ep["order_codes"]
        price = str(D(order.price).quantize(D("0.0001")).normalize())
        if order.reserved:
            c = codes["reserve_limit_vwap"]
            rv = self.ep["reservation"]
            if not (c.get("verified") and rv.get("date_basis_verified")):
                raise UnsupportedOrderType("예약 Limit VWAP 설정 미검증 (예약일 기준 미확정) → 주문 차단")
            d = (order.raw.get("trade_date") if order.raw else None) or datetime.now(timezone.utc).date().isoformat()
            ymd = d.replace("-", "")
            payload = {"ovrs_stck_symb_iscd": order.symbol, "ovrs_exch_vndr_idno": self.ep["order_exchange_code"],
                       c["field"]: c["value"], "odqt": str(order.qty), "ovrs_stck_oder_prc": price,
                       "oder_rsev_cls_code": rv["oder_rsev_cls_code"], "oder_rsev_hour_clcd": rv["oder_rsev_hour_clcd"],
                       "oder_sta_date": ymd, "oder_fin_date": ymd}
            name = "overseas_reserve_buy" if order.side == "BUY" else "overseas_reserve_sell"
            body = self._call(name, payload, is_order=True)
            data = body.get("data") or {}
            if str(data.get("warn_cls_code", "0")) != "0":
                raise OrderWarning(f"증권사 경고({data.get('warn_cls_code')}): {data.get('warn_msg')} → 사람 확인 필요")
            if not data.get("oder_rsev_mst_no"):
                raise AmbiguousOrderResult(f"예약번호 없는 응답 {body.get('rsp_cd')} {body.get('rsp_msg')}")
            order.broker_order_no = str(data["oder_rsev_mst_no"])
        else:
            c = codes["limit_vwap"]
            if not c.get("verified"):
                raise UnsupportedOrderType("Limit VWAP 코드 미검증")
            payload = {"ovrs_stck_symb_iscd": order.symbol, "ovrs_exch_vndr_idno": self.ep["order_exchange_code"],
                       c["field"]: c["value"], codes["order_condition"]["field"]: codes["order_condition"]["value"],
                       "odqt": order.qty, "ovrs_stck_oder_prc": price}
            name = "overseas_buy" if order.side == "BUY" else "overseas_sell"
            body = self._call(name, payload, is_order=True)
            data = body.get("data") or {}
            if str(data.get("warn_cls_code", "0")) != "0":
                raise OrderWarning(f"증권사 경고({data.get('warn_cls_code')}): {data.get('warn_msg')} → 사람 확인 필요")
            order.broker_order_no = str(data.get("oder_no", ""))
        order.raw = {**(order.raw or {}), "response": body}
        order.status = "ACCEPTED"
        return order

    def _submit_reserved_vr(self, order: BrokerOrder) -> BrokerOrder:
        """VR5.0 전용 예약 LOC(5)/지정가(1). 코드 값은 공식 명세 기재값이며, endpoints 의 verified 가 true 일 때만 제출."""
        if order.symbol != self.ep.get("symbol", "SOXL"):
            raise BrokerError("SOXL 외 주문 금지")
        if not self.ep.get("exchange_verified"):
            raise NotVerifiedError("SOXL 거래소 코드 미확인")
        c = self.ep["order_codes"]["reserve_loc" if order.order_type == "LOC" else "reserve_limit"]
        if not c.get("verified"):
            raise UnsupportedOrderType(f"예약 {order.order_type} 코드 미검증 → 사용자 승인 후 verified 를 켜야 제출 가능")
        rv = self.ep["reservation"]
        d = (order.raw or {}).get("trade_date")
        if not d:
            raise BrokerError("VR 예약주문에 거래일 없음")
        ymd = d.replace("-", "")
        price = str(D(order.price).quantize(D("0.0001")).normalize())
        payload = {"ovrs_stck_symb_iscd": order.symbol, "ovrs_exch_vndr_idno": self.ep["order_exchange_code"],
                   c["field"]: c["value"], "odqt": str(order.qty), "ovrs_stck_oder_prc": price,
                   "oder_rsev_cls_code": rv["oder_rsev_cls_code"], "oder_rsev_hour_clcd": rv["oder_rsev_hour_clcd"],
                   "oder_sta_date": ymd, "oder_fin_date": ymd}
        body = self._call("overseas_reserve_buy" if order.side == "BUY" else "overseas_reserve_sell", payload, is_order=True)
        data = body.get("data") or {}
        if str(data.get("warn_cls_code", "0")) != "0":
            raise OrderWarning(f"증권사 경고({data.get('warn_cls_code')}): {data.get('warn_msg')} → 사람 확인 필요")
        if not data.get("oder_rsev_mst_no"):
            raise AmbiguousOrderResult(f"예약번호 없는 응답 {body.get('rsp_cd')} {body.get('rsp_msg')}")
        order.broker_order_no = str(data["oder_rsev_mst_no"])
        order.raw = {**(order.raw or {}), "response": body}
        order.status = "ACCEPTED"
        return order

    def cancel(self, order: BrokerOrder):
        if order.reserved:
            d = (order.raw or {}).get("reserve_date") or datetime.now(timezone.utc).strftime("%Y%m%d")
            return self._call("overseas_reserve_cancel", {"oder_rsev_mst_date": d,
                                                          "oder_rsev_mst_no": order.broker_order_no}, is_order=True)
        return self._call("overseas_cancel", {"oder_date": datetime.now(timezone.utc).strftime("%Y%m%d"),
                                              "orgl_oder_no": order.broker_order_no, "oder_cls_code": "35",
                                              "odqt": order.qty}, is_order=True)

    def modify(self, order, price, qty):
        raise NotVerifiedError("정정은 사용하지 않음: 취소 후 재주문은 사람 확인 하에서만")


def _json(r):
    try:
        return r.json()
    except Exception:
        return {"rsp_cd": f"HTTP{getattr(r, 'status_code', '?')}", "rsp_msg": getattr(r, "text", "")[:200]}
