"""DEPLETED: 매수 생략, 기존 단계별 매도 유지 (반등 시 현금 확보)."""
from __future__ import annotations

from src.strategy.recovery import RecoveryStrategy


class DepletedStrategy(RecoveryStrategy):
    name = "DEPLETED"
    include_buy = False
