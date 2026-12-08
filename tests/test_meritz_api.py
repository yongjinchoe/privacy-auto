import pytest

from src.broker.base import BrokerError, BrokerOrder, UnsupportedOrderType
from src.broker.meritz_api import MeritzAPI, NotVerifiedError
from src.core.config import load_endpoints
from src.core.money import D


class Resp:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body


class FakeSession:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        return self.responses.pop(0)


def api(responses=(), verified=False, **kw):
    ep = load_endpoints()
    if verified:
        ep["verified"] = True
        for e in ep["endpoints"].values():
            e["path"], e["tr"] = "/test", "tr"
    return MeritzAPI("key", "secret", "A1B2C3D4E5F6", ep, FakeSession(responses), **kw)


def test_token_request_format():
    a = api([Resp({"access_token": "T", "token_type": "Bearer", "expires_in": 86400})])
    assert a.token() == "T"
    url, kw = a.s.calls[0]
    assert url.endswith(":9443/oauth2/token")
    assert kw["data"]["grant_type"] == "client_credentials" and kw["data"]["scope"] == "login"
    assert a.token() == "T" and len(a.s.calls) == 1        # 재사용


def test_mac_validation():
    a = api()
    a.mac = "a1-b2"
    with pytest.raises(BrokerError, match="MAC"):
        a.validate_credentials()


def test_unverified_endpoints_blocked():
    with pytest.raises(NotVerifiedError):
        api().get_balance()


def test_unverified_vwap_code_blocks_order():
    a = api(verified=True, allow_orders=True)
    with pytest.raises(UnsupportedOrderType):
        a.submit(BrokerOrder("k", "SOXL", "BUY", D("31.85"), 5))


def test_non_vwap_rejected():
    with pytest.raises(UnsupportedOrderType):
        api().submit(BrokerOrder("k", "SOXL", "BUY", D("31.85"), 5, order_type="LIMIT"))


def test_orders_disabled_by_default():
    a = api([Resp({"access_token": "T", "expires_in": 3600})], verified=True)
    a.ep["order_codes"]["reserve_limit_vwap"]["verified"] = True
    with pytest.raises(BrokerError, match="비활성"):
        a.submit(BrokerOrder("k", "SOXL", "BUY", D("31.85"), 5))


def test_token_refresh_on_expired_and_header():
    a = api([Resp({"access_token": "T1", "expires_in": 3600}), Resp({"rsp_cd": "EGW00123"}, 500),
             Resp({"access_token": "T2", "expires_in": 3600}), Resp({"rsp_cd": "0000", "ok": 1})], verified=True)
    body = a.get_balance()
    assert body["ok"] == 1
    hdr = a.s.calls[-1][1]["headers"]
    assert hdr["authorization"] == "Bearer T2" and hdr["mac_address"] == "A1B2C3D4E5F6"


def test_error_code_raises_even_on_http_500():
    a = api([Resp({"access_token": "T", "expires_in": 3600}), Resp({"rsp_cd": "0760", "rsp_msg": "권한"}, 500)],
            verified=True)
    with pytest.raises(BrokerError, match="0760"):
        a.get_balance()


def test_network_failure_on_order_is_ambiguous():
    from src.broker.base import AmbiguousOrderResult

    class Boom(FakeSession):
        def post(self, url, **kw):
            if "token" in url:
                return Resp({"access_token": "T", "expires_in": 3600})
            raise TimeoutError("timeout")
    a = api(verified=True, allow_orders=True)
    a.s = Boom([])
    a.ep["order_codes"]["reserve_limit_vwap"]["verified"] = True
    with pytest.raises(AmbiguousOrderResult):
        a.submit(BrokerOrder("k", "SOXL", "BUY", D("31.85"), 5))
