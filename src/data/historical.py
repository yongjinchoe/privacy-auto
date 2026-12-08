"""관측 데이터 CSV 로더. 관측(OBSERVED/APPROX)/미확인(UNKNOWN)/추정(ESTIMATED) 상태를 보존."""
from __future__ import annotations

import csv
from collections import OrderedDict
from datetime import date
from pathlib import Path

from src.core.config import ROOT
from src.core.money import D
from src.strategy.base import AccountState, Fill, OrderIntent

DATA = ROOT / "data"


def _rows(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def load_orders(account="REFERENCE", path=None) -> "OrderedDict[date, dict]":
    by_day: OrderedDict = OrderedDict()
    for r in _rows(path or DATA / "historical_orders.csv"):
        if r["account"] != account:
            continue
        d = date.fromisoformat(r["us_trade_date"])
        by_day.setdefault(d, {})[r["leg"]] = OrderIntent(
            side=r["side"], leg=r["leg"], price=D(r["price"]), qty=int(r["qty"]), account_type=account)
    return OrderedDict(sorted(by_day.items()))


def load_fills(account="REFERENCE", path=None) -> list[Fill]:
    out = []
    for r in _rows(path or DATA / "historical_executions.csv"):
        if r["account"] != account:
            continue
        price = D(r["price"]) if r["price"].strip() else None
        out.append(Fill(date.fromisoformat(r["us_trade_date"]), r["side"], price, int(r["qty"]), r["price_status"]))
    return sorted(out, key=lambda f: f.trade_date)


def load_balances(account="REFERENCE", path=None, include_estimated=False) -> list[AccountState]:
    out = []
    for r in _rows(path or DATA / "historical_balances.csv"):
        if r["account"] != account:
            continue
        if r["status"] != "CONFIRMED" and not include_estimated:
            continue
        out.append(AccountState(account, D(r["cash"]), int(r["qty"]),
                                D(r["avg_price"]) if r["avg_price"].strip() else None,
                                date.fromisoformat(r["asof_kst_date"]), r["status"]))
    return sorted(out, key=lambda b: b.asof)
