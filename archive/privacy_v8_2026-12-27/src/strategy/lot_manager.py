"""내부 가상 장부(LOT). 증권사 평단가와 별개로 매수 회차별 잔여수량·목표가·실현손익을 관리."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Optional

from src.core.money import D, money


@dataclass
class Lot:
    lot_id: str
    opened: str
    reserved_price: Optional[str]
    fill_price: Optional[str]          # None = 체결가 미확인
    initial_qty: int
    remaining_qty: int
    target_price: Optional[str]
    mode: str
    target_history: list = field(default_factory=list)
    rotations: int = 0
    realized_pnl: str = "0"
    price_status: str = "OBSERVED"


class LotLedger:
    """policy: LIFO(최근 매수분부터 매도) | FIFO | TARGET(목표가 ≤ 체결가인 회차 우선)."""

    def __init__(self, policy: str = "LIFO"):
        self.policy = policy
        self.lots: list[Lot] = []
        self.mode_history: list = []
        self.seq = 0

    # ----- 기록 -----
    def open_lot(self, d: date, qty: int, fill_price, reserved_price=None, target_price=None,
                 mode="", price_status="OBSERVED") -> Lot:
        self.seq += 1
        lot = Lot(lot_id=f"L{self.seq:04d}", opened=d.isoformat(),
                  reserved_price=None if reserved_price is None else str(reserved_price),
                  fill_price=None if fill_price is None else str(fill_price),
                  initial_qty=qty, remaining_qty=qty,
                  target_price=None if target_price is None else str(target_price),
                  mode=mode, price_status=price_status)
        if target_price is not None:
            lot.target_history.append({"date": d.isoformat(), "target": str(target_price)})
        self.lots.append(lot)
        return lot

    def set_target(self, lot_id: str, d: date, target) -> None:
        lot = self.get(lot_id)
        lot.target_price = str(target)
        lot.target_history.append({"date": d.isoformat(), "target": str(target)})

    def get(self, lot_id: str) -> Lot:
        for lot in self.lots:
            if lot.lot_id == lot_id:
                return lot
        raise KeyError(lot_id)

    def open_lots(self) -> list[Lot]:
        return [l for l in self.lots if l.remaining_qty > 0]

    def total_qty(self) -> int:
        return sum(l.remaining_qty for l in self.lots)

    def apply_sell(self, d: date, qty: int, price) -> Decimal:
        if qty > self.total_qty():
            raise ValueError(f"장부 보유수량({self.total_qty()}) 초과 매도 {qty}")
        lots = self.open_lots()
        if self.policy == "LIFO":
            order = list(reversed(lots))
        elif self.policy == "FIFO":
            order = lots
        elif self.policy == "TARGET":
            hit = [l for l in lots if l.target_price and D(l.target_price) <= D(price)]
            order = sorted(hit, key=lambda l: D(l.target_price)) + [l for l in reversed(lots) if l not in hit]
        else:
            raise ValueError(self.policy)
        left, pnl = qty, D(0)
        for lot in order:
            if left == 0:
                break
            take = min(lot.remaining_qty, left)
            lot.remaining_qty -= take
            left -= take
            lot.rotations += 1
            if lot.fill_price is not None and price is not None:
                p = (D(price) - D(lot.fill_price)) * take
                lot.realized_pnl = str(money(D(lot.realized_pnl) + p))
                pnl += p
        return money(pnl)

    def record_mode(self, d: date, mode: str, reason: str = "") -> None:
        if not self.mode_history or self.mode_history[-1]["mode"] != mode:
            self.mode_history.append({"date": d.isoformat(), "mode": mode, "reason": reason})

    # ----- 영속화 -----
    def to_dict(self) -> dict:
        return {"policy": self.policy, "seq": self.seq, "lots": [asdict(l) for l in self.lots],
                "mode_history": self.mode_history}

    @classmethod
    def from_dict(cls, data: dict) -> "LotLedger":
        led = cls(data.get("policy", "LIFO"))
        led.seq = data.get("seq", 0)
        led.lots = [Lot(**l) for l in data.get("lots", [])]
        led.mode_history = data.get("mode_history", [])
        return led

    def save(self, path: Path) -> None:
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "LotLedger":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
