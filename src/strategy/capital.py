"""투자금(원금) 기준 결정.

LIVE: 사용자 지시(2026-12-08) → 자동매매 투자금액 = 계좌 전체 금액
      = 주문가능 USD + 보유수량 × 전일 종가 (매일 다시 계산).
하루 최대 매수: PRIVACY 매매 룰을 따른다 (별도 고정 달러 한도 없음).
  - NORMAL: 원금 × daily_buy_budget_ratio (PRIVACY 2025 관측 17.25%)
  - RECOVERY: PRIVACY 관측 매수금액(약 180 USD, REFERENCE 원금 10,000 기준)을
    계좌 규모에 비례 적용 (원금 × buy_budget_principal_ratio).
"""
from __future__ import annotations

from decimal import Decimal as D

ACCOUNT_TOTAL = "ACCOUNT_TOTAL"
FIXED = "FIXED"


def principal_source(cfg: dict, account_type: str) -> str:
    return (cfg["capital"].get("principal_source_by_account") or {}).get(account_type, FIXED)


def account_total(cash, qty: int, price) -> D:
    return (D(cash) + D(qty) * D(price)).quantize(D("0.01"))


def apply_capital(cfg: dict, account, ref_price) -> dict:
    """cfg 를 제자리에서 수정하고 적용 내역을 반환."""
    acct = account.account_type
    info = {"principal_source": principal_source(cfg, acct)}
    if info["principal_source"] == ACCOUNT_TOTAL:
        if ref_price is None:
            raise ValueError("계좌 전체 금액 계산에 전일 종가 필요")
        total = account_total(account.cash, account.qty, ref_price)
        if total <= 0:
            raise ValueError("계좌 전체 금액이 0 이하")
        cfg["capital"]["principal_usd"] = str(total)
        info["principal_usd"] = str(total)
    r = cfg["recovery"]
    mode_ = (r.get("buy_budget_by_account") or {}).get(acct)
    if mode_ == "SCALED":
        # PRIVACY 매수금액 × 계좌 규모 배율 (매도 수량 배율과 동일)
        f = D(((r.get("sell_qty_scale_by_account") or {}).get(acct) or {}).get("factor", "1"))
        b = (D(r["buy_budget_usd"]) * f).quantize(D("0.01"))
        r["buy_budget_usd"] = str(b)
        info["recovery_buy_budget_usd"] = str(b)
    elif mode_ == "PRINCIPAL_RATIO":
        b = (D(cfg["capital"]["principal_usd"]) * D(r["buy_budget_principal_ratio"])).quantize(D("0.01"))
        r["buy_budget_usd"] = str(b)
        info["recovery_buy_budget_usd"] = str(b)
    info["daily_buy_cap_usd"] = str(privacy_daily_cap(cfg))
    return info


def privacy_daily_cap(cfg: dict) -> D:
    """PRIVACY 룰상 하루 최대 매수금액 = 원금 × daily_buy_budget_ratio (모든 모드의 상한)."""
    return (D(cfg["capital"]["principal_usd"]) * D(cfg["normal"]["daily_buy_budget_ratio"])).quantize(D("0.01"))
