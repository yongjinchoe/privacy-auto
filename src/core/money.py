"""Decimal 기반 금액/호가 처리. float 사용 금지."""
from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
SUB_DOLLAR_TICK = Decimal("0.0001")


def D(value) -> Decimal:
    """안전한 Decimal 변환 (float 는 문자열 경유)."""
    if isinstance(value, Decimal):
        return value
    if value is None:
        raise ValueError("None 은 Decimal 로 변환할 수 없음")
    if isinstance(value, float):
        value = repr(value)
    try:
        return Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise ValueError(f"잘못된 숫자: {value!r}") from exc


def tick_size(price: Decimal) -> Decimal:
    """미국 주식 호가단위: $1 이상 0.01, $1 미만 0.0001 (Reg NMS Rule 612)."""
    return CENT if D(price) >= 1 else SUB_DOLLAR_TICK


def round_price(price, mode: str = "HALF_UP") -> Decimal:
    price = D(price)
    tick = tick_size(price)
    rounding = {"HALF_UP": ROUND_HALF_UP, "DOWN": ROUND_FLOOR, "UP": ROUND_CEILING}[mode]
    return (price / tick).to_integral_value(rounding=rounding) * tick


def round_buy_price(price) -> Decimal:
    """매수 지정가는 내림 (예산 초과 방지)."""
    return round_price(price, "DOWN")


def round_sell_price(price) -> Decimal:
    """매도 지정가는 올림."""
    return round_price(price, "UP")


def qty_from_budget(budget, price, rounding: str = "FLOOR") -> int:
    budget, price = D(budget), D(price)
    if price <= 0:
        raise ValueError("가격은 0보다 커야 함")
    if budget <= 0:
        return 0
    raw = budget / price
    mode = {"FLOOR": ROUND_DOWN, "CEIL": ROUND_CEILING, "ROUND": ROUND_HALF_UP}[rounding]
    return int(raw.to_integral_value(rounding=mode))


def money(value) -> Decimal:
    return D(value).quantize(CENT, rounding=ROUND_HALF_UP)
