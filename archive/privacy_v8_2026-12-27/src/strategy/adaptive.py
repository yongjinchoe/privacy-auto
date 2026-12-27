"""모드별 전략 디스패처."""
from __future__ import annotations

from src.strategy.depleted import DepletedStrategy
from src.strategy.low_cash import LowCashStrategy
from src.strategy.normal import NormalStrategy
from src.strategy.recovery import RecoveryStrategy

STRATEGIES = {"NORMAL": NormalStrategy, "LOW_CASH": LowCashStrategy,
              "DEPLETED": DepletedStrategy, "RECOVERY": RecoveryStrategy}


def generate_orders(mode: str, ctx, config):
    if mode not in STRATEGIES:
        raise ValueError(f"알 수 없는 모드 {mode}")
    return STRATEGIES[mode](config).generate(ctx)
