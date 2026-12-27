"""운용 모드 결정. 전환 조건이 규명되지 않아 기본은 MANUAL. SUGGEST 는 추천만 기록."""
from __future__ import annotations

from datetime import datetime, timezone

from src.core.money import D
from src.strategy.base import AccountState


class ModeManager:
    def __init__(self, config: dict, history: list | None = None):
        self.cfg = config
        self.history = history if history is not None else []

    def suggest(self, account: AccountState, reference_price) -> str:
        m = self.cfg["mode"]
        if reference_price is None:
            return "UNKNOWN"
        budget = D(self.cfg["capital"]["principal_usd"]) * D(self.cfg["normal"]["daily_buy_budget_ratio"])
        price = D(reference_price)
        if account.cash < price * D(m.get("recovery_cash_min", 1)):
            return "DEPLETED"
        if account.cash < budget * D(m.get("low_cash_ratio", 1)):
            # 손실 구간(평단 > 가격)이면 회복모드 후보
            if account.avg_price and D(account.avg_price) > price * D("1.2"):
                return "RECOVERY"
            return "LOW_CASH"
        return "NORMAL"

    def decide(self, account: AccountState, reference_price=None) -> tuple[str, str]:
        m = self.cfg["mode"]
        suggestion = self.suggest(account, reference_price)
        mode = m["manual_mode"] if m["selection"] in ("MANUAL", "SUGGEST") else suggestion
        if mode == "UNKNOWN":
            mode = m["manual_mode"]
        if not self.history or self.history[-1]["mode"] != mode:
            self.history.append({"at": datetime.now(timezone.utc).isoformat(), "mode": mode,
                                 "suggested": suggestion, "selection": m["selection"]})
        return mode, suggestion
