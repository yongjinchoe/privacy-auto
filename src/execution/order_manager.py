"""주문 제출 관리: 멱등성 키, 응답 유실 시 조회 후 판단, LIMIT VWAP 외 대체 금지, DRY_RUN 기본."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date

from src.broker.base import AmbiguousOrderResult, BrokerError, BrokerOrder, UnsupportedOrderType
from src.data.state_store import StateStore
from src.strategy.base import OrderIntent


def client_key(trade_date: date, account: str, intent: OrderIntent) -> str:
    raw = f"{trade_date.isoformat()}|{account}|{intent.leg}|{intent.side}|{intent.price}|{intent.qty}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


@dataclass
class SubmitResult:
    intent: OrderIntent
    key: str
    status: str          # DRY_RUN | ACCEPTED | DUPLICATE_SKIPPED | UNKNOWN_HALT | REJECTED | ERROR
    broker_order_no: str | None = None
    message: str = ""


RETRYABLE = ("ERROR", "REJECTED")


class OrderManager:
    def __init__(self, broker, store: StateStore, live: bool, account_type: str):
        self.broker = broker
        self.store = store
        self.live = live
        self.account_type = account_type

    def _submitted(self) -> dict:
        return self.store.read(f"submitted_{self.account_type}", {})

    def _mark(self, key, payload):
        data = self._submitted()
        data[key] = {**payload, "trade_date": getattr(self, "_trade_date", None)}
        self.store.write(f"submitted_{self.account_type}", data)

    def submit_all(self, trade_date: date, intents: list[OrderIntent]) -> list[SubmitResult]:
        results = []
        self._trade_date = trade_date.isoformat()
        for intent in intents:
            key = client_key(trade_date, self.account_type, intent)
            if not self.live:
                results.append(SubmitResult(intent, key, "DRY_RUN", message="모의 주문(미제출)"))
                continue
            prev = self._submitted().get(key)
            # 증권사가 명확히 거절/오류 응답한 주문은 접수되지 않았으므로 재제출 허용 (응답 불명 건은 계속 차단)
            if prev is not None and prev.get("status") not in RETRYABLE:
                results.append(SubmitResult(intent, key, "DUPLICATE_SKIPPED", self._submitted()[key].get("no"),
                                            "이미 제출된 주문"))
                continue
            existing = self.broker.find_order(key, None)
            if existing is not None:
                self._mark(key, {"no": existing.broker_order_no, "status": existing.status})
                results.append(SubmitResult(intent, key, "DUPLICATE_SKIPPED", existing.broker_order_no,
                                            "증권사에 동일 주문 존재"))
                continue
            order = BrokerOrder(client_key=key, symbol="SOXL", side=intent.side, price=intent.price,
                                qty=intent.qty, order_type="LIMIT_VWAP", reserved=True,
                                raw={"trade_date": trade_date.isoformat()})
            # 미확정 상태를 먼저 기록 (크래시 후 재실행 시 중복 방지)
            self._mark(key, {"no": None, "status": "SUBMITTING"})
            try:
                out = self.broker.submit(order)
            except AmbiguousOrderResult as exc:
                found = self.broker.find_order(key, order)
                if found is not None and found.status not in ("REJECTED",):
                    self._mark(key, {"no": found.broker_order_no, "status": found.status})
                    results.append(SubmitResult(intent, key, "ACCEPTED", found.broker_order_no,
                                                f"응답 유실 후 조회로 접수 확인: {exc}"))
                    continue
                self._mark(key, {"no": None, "status": "UNKNOWN"})
                results.append(SubmitResult(intent, key, "UNKNOWN_HALT", None,
                                            "접수 여부 불명 → 재주문하지 않고 중단 (수동 확인 필요)"))
                break
            except UnsupportedOrderType as exc:
                # LIMIT VWAP 미지원 시 다른 주문유형으로 대체하지 않음
                self._mark(key, {"no": None, "status": "REJECTED"})
                results.append(SubmitResult(intent, key, "REJECTED", None, f"LIMIT VWAP 불가, 대체 금지: {exc}"))
                break
            except BrokerError as exc:
                self._mark(key, {"no": None, "status": "ERROR"})
                results.append(SubmitResult(intent, key, "ERROR", None, str(exc)))
                break
            if out.status == "REJECTED":
                self._mark(key, {"no": None, "status": "REJECTED"})
                results.append(SubmitResult(intent, key, "REJECTED", None, "증권사 거부"))
                break
            self._mark(key, {"no": out.broker_order_no, "status": out.status})
            results.append(SubmitResult(intent, key, "ACCEPTED", out.broker_order_no))
        return results
