"""NORMAL 모드 (2025 관측 기반 가설). 1일 매수 2건 + 다단계 매도."""
from __future__ import annotations

from src.core.money import D, qty_from_budget, round_buy_price, round_sell_price
from src.strategy.base import MissingDataError, Strategy, StrategyContext, cap_sells_to_holding


def reference_price(ctx: StrategyContext, kind: str, weight) -> D:
    last = ctx.last_fill()
    close = ctx.market.prev_close
    if kind == "PREV_CLOSE":
        if close is None:
            raise MissingDataError("전일 종가 없음")
        return D(close)
    if kind == "LAST_FILL":
        if last is None:
            raise MissingDataError("직전 체결가 없음")
        return D(last.price)
    if kind == "WEIGHTED":
        if close is None or last is None:
            raise MissingDataError("가중 기준가 계산용 종가/체결가 없음")
        w = D(weight)
        return D(close) * w + D(last.price) * (1 - w)
    raise MissingDataError(f"알 수 없는 기준가 방식: {kind}")


class NormalStrategy(Strategy):
    name = "NORMAL"

    def daily_budget(self) -> D:
        return D(self.config["capital"]["principal_usd"]) * D(self.config["normal"]["daily_buy_budget_ratio"])

    def buy_quantities(self, budget, lower_price) -> tuple[int, int]:
        total = qty_from_budget(budget, lower_price)
        lower = total // 2
        return lower, total - lower     # 홀수면 높은 가격(inner) 주문에 1주 추가

    def generate(self, ctx: StrategyContext, budget_override=None):
        n = self.config["normal"]
        ref = reference_price(ctx, n["reference_price"], n.get("weighted_close_weight", "0.5"))
        outer = round_buy_price(ref * (1 + D(n["buy_outer_pct"])))
        inner = round_buy_price(ref * (1 + D(n["buy_inner_pct"])))
        budget = self.daily_budget() if budget_override is None else D(budget_override)
        lower_qty, upper_qty = self.buy_quantities(budget, outer)
        intents = []
        if lower_qty > 0:
            intents.append(self._intent(ctx, "BUY", "BUY_OUTER", outer, lower_qty))
        if upper_qty > 0:
            intents.append(self._intent(ctx, "BUY", "BUY_INNER", inner, upper_qty))
        intents += self.sell_orders(ctx, ref)
        return cap_sells_to_holding(intents, ctx.account.qty, ["SELL_1", "SELL_2", "SELL_3"])

    def sell_orders(self, ctx, ref):
        n = self.config["normal"]
        held = ctx.account.qty
        if held <= 0:
            return []
        s1 = round_sell_price(ref * (1 + D(n["sell_inner_pct"])))
        s2 = round_sell_price(ref * (1 + D(n["sell_outer_pct"])))
        s3 = round_sell_price(ref * (1 + D(n["sell_target_pct"])))
        out = []
        if n.get("sell_qty_model") == "PREV_BUY_SPLIT":
            last_buy = ctx.last_fill("BUY", known_price=False)
            base = last_buy.qty if last_buy else 0
            q1 = base // 2
            q2 = base - q1
            rest = max(held - base, 0)
            q3 = int(D(rest) * D(n["sell_target_holding_ratio"]))
        else:
            r = D(n["sell_target_holding_ratio"])
            q1 = q2 = q3 = int(D(held) * r)
        for leg, p, q in (("SELL_1", s1, q1), ("SELL_2", s2, q2), ("SELL_3", s3, q3)):
            if q > 0:
                out.append(self._intent(ctx, "SELL", leg, p, q))
        return out
