import pytest

from src.broker.base import AmbiguousOrderResult, BrokerError, BrokerOrder, UnsupportedOrderType
from src.broker.meritz_api import MeritzAPI, NotVerifiedError, OrderWarning
from src.core.config import load_endpoints
from src.core.money import D

TOKEN = {"access_token": "T", "token_type": "Bearer", "expires_in": 86400}


class Resp:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body


class FakeSession:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def _next(self, method, url, kw):
        self.calls.append((method, url, kw))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def post(self, url, **kw):
        return self._next("POST", url, kw)

    def get(self, url, **kw):
        return self._next("GET", url, kw)


def api(responses=(), allow_orders=False, live_ready=False):
    ep = load_endpoints()
    if live_ready:
        ep["exchange_verified"] = True
        ep["reservation"]["date_basis_verified"] = True
    return MeritzAPI("key", "secret", "A1-B2-C3-D4-E5-F6", ep, FakeSession(responses), allow_orders=allow_orders)


def order(**kw):
    base = dict(client_key="k", symbol="SOXL", side="BUY", price=D("31.85"), qty=5, raw={"trade_date": "2026-12-09"})
    base.update(kw)
    return BrokerOrder(**base)


def test_spec_codes_verified():
    ep = load_endpoints()
    assert ep["order_codes"]["limit_vwap"]["value"] == "35"
    assert ep["order_codes"]["reserve_limit_vwap"]["value"] == "8"
    assert ep["endpoints"]["overseas_reserve_buy"]["path"] == "/trading/v1/overseas/reserved-orders/buy"


def test_token_request_and_mac_normalized():
    a = api([Resp(TOKEN)])
    assert a.token() == "T" and a.mac == "A1B2C3D4E5F6"
    m, url, kw = a.s.calls[0]
    assert url.endswith(":9443/oauth2/token") and kw["data"]["scope"] == "login"
    assert a.token() == "T" and len(a.s.calls) == 1


def test_get_uses_query_string_and_headers():
    a = api([Resp(TOKEN), Resp({"rsp_cd": "5766", "data": [{"crcd": "USD", "oder_crnc_oder_able_camt": "158.96"}]})])
    assert a.get_orderable_cash() == D("158.96")
    m, url, kw = a.s.calls[-1]
    assert m == "GET" and url.endswith("/trading/v1/overseas/orders/estimate")
    assert kw["params"] == {"intg_marg_iqry_yn": "N"} and kw["headers"]["mac_address"] == "A1B2C3D4E5F6"


def test_balance_parsing():
    a = api([Resp(TOKEN),
             Resp({"rsp_cd": "5766", "tr_cont": "0", "data": [{"ovrs_stck_symb_iscd": "SOXL", "rmnd_dqty": "124.0000000000",
                                                              "avrg_unpr": "85.065", "ovrs_exch_vndr_idno": "0066"}]}),
             Resp({"rsp_cd": "5766", "data": [{"crcd": "USD", "frcr_amt": "158.96", "estm_frcr_amt": "158.96"}]})])
    b = a.get_balance()
    assert b["qty"] == 124 and b["avg_price"] == D("85.065") and b["usd_deposit"] == D("158.96")


def test_paging_follows_tr_cont():
    a = api([Resp(TOKEN), Resp({"rsp_cd": "5762", "tr_cont": "1", "tr_cont_key": "K  ", "data": [{"x": 1}]}),
             Resp({"rsp_cd": "5766", "tr_cont": "0", "data": [{"x": 2}]})])
    assert len(a.get_holdings()) == 2
    assert a.s.calls[-1][2]["params"]["tr_cont_key"] == "K  "


def test_error_code_raises_even_on_http_500():
    a = api([Resp(TOKEN), Resp({"rsp_cd": "0760", "rsp_msg": "권한"}, 500)])
    with pytest.raises(BrokerError, match="0760"):
        a.get_currencies()


def test_token_refresh_on_expired():
    a = api([Resp(TOKEN), Resp({"rsp_cd": "EGW00123"}, 500), Resp({**TOKEN, "access_token": "T2"}),
             Resp({"rsp_cd": "5766", "data": []})])
    a.get_currencies()
    assert a.s.calls[-1][2]["headers"]["authorization"] == "Bearer T2"


def test_orders_disabled_by_default():
    with pytest.raises(BrokerError):
        api([Resp(TOKEN)], live_ready=True).submit(order())


def test_exchange_unverified_blocks_order():
    a = api(allow_orders=True)
    a.ep["exchange_verified"] = False
    with pytest.raises(NotVerifiedError):
        a.submit(order())


def test_reserved_date_basis_unverified_blocks_order():
    a = api(allow_orders=True)
    a.ep["exchange_verified"] = True
    a.ep["reservation"]["date_basis_verified"] = False
    with pytest.raises(UnsupportedOrderType, match="예약일"):
        a.submit(order())


def test_non_vwap_rejected():
    with pytest.raises(UnsupportedOrderType):
        api().submit(order(order_type="LIMIT"))


def test_reserved_limit_vwap_payload():
    a = api([Resp(TOKEN), Resp({"rsp_cd": "0001", "data": {"oder_rsev_mst_no": "77", "warn_cls_code": "0"}})],
            allow_orders=True, live_ready=True)
    o = a.submit(order())
    m, url, kw = a.s.calls[-1]
    body = kw["json"]
    assert url.endswith("/reserved-orders/buy") and body["rsev_aspr_tpcd"] == "8"
    assert body["ovrs_stck_oder_prc"] == "31.85" and body["odqt"] == "5" and body["oder_sta_date"] == "20261209"
    assert o.broker_order_no == "77"


def test_warning_is_not_auto_confirmed():
    a = api([Resp(TOKEN), Resp({"rsp_cd": "0001", "data": {"oder_rsev_mst_no": "", "warn_cls_code": "1",
                                                            "warn_msg": "착오매매"}})], allow_orders=True, live_ready=True)
    with pytest.raises(OrderWarning):
        a.submit(order())
    assert len(a.s.calls) == 2      # warn_cnfr_yn=Y 재전송 없음


def test_network_failure_on_order_is_ambiguous():
    a = api([Resp(TOKEN), TimeoutError("timeout")], allow_orders=True, live_ready=True)
    with pytest.raises(AmbiguousOrderResult):
        a.submit(order())


def test_find_order_matches_reserved_list():
    rows = {"rsp_cd": "5766", "tr_cont": "0", "data": [
        {"ovrs_stck_symb_iscd": "SOXL", "rsev_aspr_tpcd": "8", "odqt": "5", "ovrs_stck_oder_prc": "31.8500",
         "rsev_cncl_yn": "N", "rsev_acpt_srno": "12"}]}
    a = api([Resp(TOKEN), Resp(rows)])
    found = a.find_order("k", order())
    assert found is not None and found.broker_order_no == "12"
