"""LOW_CASH: NORMAL 구조 유지, 매수 수량을 실제 주문가능금액 이내로 제한."""
from __future__ import annotations

from src.core.money import D
from src.strategy.base import affordable_qty
from src.strategy.normal import NormalStrategy


class LowCashStrategy(NormalStrategy):
    name = "LOW_CASH"

    def generate(self, ctx, budget_override=None):
        cap = self.config["capital"]
        usable = D(ctx.account.cash) - D(cap.get("cash_buffer_usd", "0"))
        fee = D(cap.get("fee_rate", "0"))
        budget = min(self.daily_budget(), max(usable, D(0)) / (1 + fee))
        intents = super().generate(ctx, budget_override=budget)
        # 2개 매수 합계가 주문가능금액을 넘으면 높은가 주문부터 축소
        buys = sorted([i for i in intents if i.side == "BUY"], key=lambda i: -i.price)
        total = sum(i.amount * (1 + fee) for i in buys)
        for b in buys:
            while total > usable and b.qty > 0:
                b.qty -= 1
                total -= b.price * (1 + fee)
        intents = [i for i in intents if i.qty > 0]
        # 안전 검증
        for b in intents:
            if b.side == "BUY":
                assert b.qty <= affordable_qty(ctx.account.cash, b.price, fee, cap.get("cash_buffer_usd", "0"))
        return intents
