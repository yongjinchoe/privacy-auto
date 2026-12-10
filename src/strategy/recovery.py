"""RECOVERY 모드 (2026-11~12 관측 기반 가설): 매수1 + 하단/중단/상단 매도."""
from __future__ import annotations

from datetime import date, timedelta

from src.core import market_calendar as cal
from src.core.money import D, qty_from_budget, round_buy_price, round_price, round_sell_price
from src.strategy.base import (MissingDataError, Strategy, StrategyContext, affordable_qty,
                               cap_sells_to_holding)

SELL_PRIORITY = ["SELL_LOWER", "SELL_MIDDLE", "SELL_UPPER"]


def decay_steps(prev_date: date, today: date, rule: str) -> int:
    """상단 목표가 하향 횟수.
    DAILY: 직전 주문일 이후 주문일마다 1회.
    MON_HOLD_TUE_DOUBLE: 관측 패턴(월요일 유지, 화요일 2회) 가설. 직전 주문일과 오늘 사이 평일 수 기반으로
      월요일은 0, 이후 첫 거래일에 누락분을 함께 반영.
    """
    if prev_date is None:
        return 1
    if rule == "DAILY":
        return 1
    if rule == "MON_HOLD_TUE_DOUBLE":
        if today.weekday() == 0:
            return 0
        prev = prev_date
        if prev.weekday() == 0 and (today - prev).days == 1:
            return 2
        return 1
    raise ValueError(f"알 수 없는 weekday rule: {rule}")


class RecoveryStrategy(Strategy):
    name = "RECOVERY"
    include_buy = True

    def center_price(self, ctx: StrategyContext):
        r = self.config["recovery"]
        kind = r["center_price"]
        last = ctx.last_fill()
        close = ctx.market.prev_close
        if kind == "LAST_FILL":
            if last is None:
                raise MissingDataError("직전 체결가 없음 → 중심가격 산출 불가")
            return D(last.price)
        if kind == "PREV_CLOSE":
            if close is None:
                raise MissingDataError("전일 종가 없음")
            return D(close)
        if kind == "WEIGHTED":
            if last is None or close is None:
                raise MissingDataError("가중 중심가격용 데이터 없음")
            w = D(r["weighted_close_weight"])
            return D(close) * w + D(last.price) * (1 - w)
        raise MissingDataError(f"알 수 없는 중심가격 방식 {kind}")

    def spreads(self, ctx, center):
        r = self.config["recovery"]
        if r.get("spread_model", "FIXED") == "ATR":
            if ctx.market.atr is None:
                raise MissingDataError("ATR 없음")
            s = D(ctx.market.atr) * D(r["atr_multiplier"]) / center
            return s, s
        return D(r["buy_spread_pct"]), D(r["sell_spread_pct"])

    def buy_qty(self, ctx, price):
        r = self.config["recovery"]
        cap = self.config["capital"]
        model = r["buy_qty_model"]
        rounding = r.get("qty_rounding", "FLOOR")
        if model == "FIXED_BUDGET":
            q = qty_from_budget(r["buy_budget_usd"], price, rounding)
        elif model == "CASH_RATIO":
            q = qty_from_budget(D(ctx.account.cash) * D(r["buy_cash_ratio"]), price, rounding)
        elif model == "PREV_SELL_PROCEEDS":
            s = ctx.last_fill("SELL")
            q = qty_from_budget(D(s.price) * s.qty, price, rounding) if s else 0
        else:
            raise MissingDataError(f"알 수 없는 매수수량 모델 {model}")
        afford = affordable_qty(ctx.account.cash, price, D(cap.get("fee_rate", "0")), D(cap.get("cash_buffer_usd", "0")))
        return min(q, afford)

    def _scale(self, ctx):
        sc = (self.config["recovery"].get("sell_qty_scale_by_account") or {}).get(ctx.account.account_type)
        return sc

    def _carry_qty(self, ctx, prev_qty):
        sc = self._scale(ctx)
        if sc and ctx.prev_order_date and ctx.prev_order_date < date.fromisoformat(sc["from_date"]):
            return max(1, int((D(prev_qty) * D(sc["factor"])).to_integral_value(rounding="ROUND_HALF_UP")))
        return prev_qty

    def lower_sell_qty(self, ctx):
        r = self.config["recovery"]
        m = r["lower_sell_qty_model"]
        if m == "LAST_BUY_FILL":
            b = ctx.last_fill("BUY", known_price=False)
            if b:
                return b.qty
            sc = self._scale(ctx)
            base = int(r.get("lower_sell_fixed_qty", 0))
            return int((D(base) * D(sc["factor"])).to_integral_value(rounding="ROUND_HALF_UP")) if sc else base
        if m == "HOLDING_RATIO":
            return int(D(ctx.account.qty) * D(r["lower_sell_holding_ratio"]))
        if m == "FIXED":
            return int(r["lower_sell_fixed_qty"])
        raise MissingDataError(f"알 수 없는 하단매도 수량 모델 {m}")

    def upper(self, ctx):
        r = self.config["recovery"]
        prev = ctx.prev_orders.get("SELL_UPPER")
        if prev is None:
            return None
        steps = decay_steps(ctx.prev_order_date, ctx.trade_date, r["upper_weekday_rule"])
        price = round_price(D(prev.price) * D(r["upper_decay_factor"]) ** steps)
        qty = self._carry_qty(ctx, prev.qty)
        return price, qty

    def middle(self, ctx, upper_price):
        r = self.config["recovery"]
        prev = ctx.prev_orders.get("SELL_MIDDLE")
        if prev is None:
            return None
        m = r["middle_decay_model"]
        if m == "RATIO_OF_UPPER":
            if upper_price is None:
                return None
            price = round_price(upper_price * D(r["middle_upper_ratio"]))
        elif m == "PREV_RATIO":
            # 직전 (중단/상단) 비율을 유지하며 상단과 함께 하향 (walk-forward 최선 후보 M2)
            up_prev = ctx.prev_orders.get("SELL_UPPER")
            if upper_price is None or up_prev is None:
                return None
            price = round_price(upper_price * D(prev.price) / D(up_prev.price))
        elif m == "LINEAR":
            price = round_price(D(prev.price) - D(r["middle_linear_decay"]))
        else:
            raise MissingDataError(f"알 수 없는 중단 하향 모델 {m}")
        if r["middle_sell_qty_model"] == "HOLDING_RATIO":
            qty = int(D(ctx.account.qty) * D(r["middle_sell_holding_ratio"]))
        else:
            qty = self._carry_qty(ctx, prev.qty)
        return price, qty

    def generate(self, ctx: StrategyContext):
        center = self.center_price(ctx)
        bs, ss = self.spreads(ctx, center)
        intents = []
        if self.include_buy:
            bp = round_buy_price(center * (1 - bs))
            q = self.buy_qty(ctx, bp)
            if q > 0:
                intents.append(self._intent(ctx, "BUY", "BUY", bp, q, f"center={center}"))
        lp = round_sell_price(center * (1 + ss))
        lq = self.lower_sell_qty(ctx)
        if lq > 0:
            intents.append(self._intent(ctx, "SELL", "SELL_LOWER", lp, lq))
        up = self.upper(ctx)
        mid = self.middle(ctx, up[0] if up else None)
        if mid and mid[1] > 0:
            intents.append(self._intent(ctx, "SELL", "SELL_MIDDLE", *mid))
        if up and up[1] > 0:
            intents.append(self._intent(ctx, "SELL", "SELL_UPPER", *up))
        return cap_sells_to_holding(intents, ctx.account.qty, SELL_PRIORITY)
