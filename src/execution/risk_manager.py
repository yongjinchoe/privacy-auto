"""주문 전 안전 검증. 하나라도 실패하면 RiskViolation → 해당 실행의 주문 전체 중단."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from src.core import market_calendar as cal
from src.core.config import ROOT
from src.core.money import D, tick_size
from src.core.quote_guard import QuoteInvalid, check_quote_session
from src.strategy.base import AccountState, OrderIntent


class RiskViolation(Exception):
    pass


def _closures(risk_cfg: dict) -> frozenset:
    """달력에 없는 임시 휴장(국장 등). YAML 은 날짜를 date 로 읽지만 문자열도 받는다."""
    return frozenset(d if isinstance(d, date) else date.fromisoformat(str(d))
                     for d in risk_cfg.get("extra_market_closures") or [])


@dataclass
class RiskContext:
    trade_date: date
    account: AccountState
    reference_price: object            # 이상치 검증 기준가 (전일 종가 또는 직전 체결가)
    quote_time: datetime | None = None # 참고용(기록). 유효성은 quote_asof 의 거래 세션으로 판단
    open_sell_qty: int = 0             # 이미 걸려있는 미체결 매도 수량
    today_buy_amount: object = D(0)    # 당일 이미 접수된 매수 금액
    balance_matched: bool = True       # 대사 결과
    auth_ok: bool = True
    quote_asof: date | None = None     # 기준 시세(종가)의 거래 세션. 마지막 종료 세션과 다르면 차단


class RiskManager:
    def __init__(self, risk_cfg: dict, strategy_cfg: dict, root: Path = ROOT):
        self.cfg = risk_cfg
        self.scfg = strategy_cfg
        self.root = Path(root)
        self.skipped: list[OrderIntent] = []     # SKIP_ORDER 로 이번에 제출하지 않은 주문. 장부에는 남겨 다음 날 이어간다

    def kill_switch_on(self) -> bool:
        return (self.root / self.cfg["kill_switch_file"]).exists()

    def live_allowed(self) -> bool:
        if self.cfg.get("dry_run", True) or not self.cfg.get("live_enabled", False):
            return False
        if str(self.cfg.get("live_strategy", "PRIVACY")).upper() != "PRIVACY":   # 2026-12-27 LIVE 는 VR5.0 전용 → V8 경로 차단
            return False
        return (self.root / self.cfg["live_approval_file"]).exists()

    def check(self, intents: list[OrderIntent], ctx: RiskContext, now: datetime | None = None) -> list[OrderIntent]:
        now = now or datetime.now(timezone.utc)
        c = self.cfg
        if self.kill_switch_on():
            raise RiskViolation("Kill Switch 활성화 → 주문 중단")
        if not ctx.auth_ok:
            raise RiskViolation("API 인증 실패 → 주문 중단")
        if not ctx.balance_matched:
            raise RiskViolation("잔고 불일치 → 주문 중단")
        if not cal.is_trading_day(ctx.trade_date):
            raise RiskViolation(f"{ctx.trade_date} 는 NYSE 휴장일")
        if ctx.reference_price is None:
            raise RiskViolation("기준 시세 없음 → 추정 주문 금지")
        try:
            check_quote_session(ctx.quote_asof, ctx.trade_date, now, _closures(c))
        except QuoteInvalid as exc:
            raise RiskViolation(f"[{exc.code}] {exc}") from exc
        if ctx.account.account_type != self.scfg["account_type"]:
            raise RiskViolation(f"계좌 구분 불일치: 상태={ctx.account.account_type} 설정={self.scfg['account_type']}")

        ref = D(ctx.reference_price)
        from src.strategy.capital import privacy_daily_cap
        def _cap(key):
            v = str(c[key]).strip().upper()
            return privacy_daily_cap(self.scfg) if v == "STRATEGY" else D(c[key])
        daily_cap, single_cap = _cap("max_daily_buy_usd"), _cap("max_single_order_usd")
        fee = D(self.scfg["capital"].get("fee_rate", "0"))
        buffer = D(self.scfg["capital"].get("cash_buffer_usd", "0"))
        buy_total = D(ctx.today_buy_amount)
        sell_total = ctx.open_sell_qty
        seen = set()
        self.skipped = []
        if str(c.get("out_of_range_order", "BLOCK_ALL")).upper() == "SKIP_ORDER":
            limit = D(c["max_price_deviation_pct"])
            for i in intents:
                p = D(i.price)
                if i.side == "SELL" and p < ref * (1 - limit) or i.side == "BUY" and p > 0 and abs(p / ref - 1) > limit:
                    i.note = (i.note + f" 기준가 {ref} 대비 범위 밖 → 제외").strip()
                    self.skipped.append(i)
            intents = [i for i in intents if i not in self.skipped]
        for i in intents:
            key = (i.side, str(i.price), i.qty, i.leg)
            if key in seen:
                raise RiskViolation(f"동일 주문 중복: {key}")
            seen.add(key)
            if i.account_type and i.account_type != ctx.account.account_type:
                raise RiskViolation("다른 계좌용 주문 혼입")
            if i.side not in ("BUY", "SELL"):
                raise RiskViolation(f"매매구분 오류 {i.side}")
            if not isinstance(i.qty, int) or i.qty <= 0:
                raise RiskViolation(f"수량 오류 {i.qty}")
            if i.qty > int(c["max_order_qty"]):
                raise RiskViolation(f"주문수량 한도 초과 {i.qty}")
            p = D(i.price)
            if p <= 0:
                raise RiskViolation("가격 오류")
            if (p / tick_size(p)) % 1 != 0:
                raise RiskViolation(f"호가단위 위반 {p}")
            if i.side == "BUY":
                dev = abs(p / ref - 1)
                if dev > D(c["max_price_deviation_pct"]):
                    raise RiskViolation(f"매수가 이상치 {p} (기준 {ref}, 괴리 {dev:.2%})")
                if p * i.qty > single_cap:
                    raise RiskViolation(f"단일 주문금액 한도 초과 {p * i.qty}")
                buy_total += p * i.qty * (1 + fee)
            else:
                if p < ref * (1 - D(c["max_price_deviation_pct"])):
                    raise RiskViolation(f"매도가가 기준가보다 과도하게 낮음 {p}")
                sell_total += i.qty
        if buy_total > daily_cap:
            raise RiskViolation(f"일일 최대 매수금액 초과 {buy_total} (한도 {daily_cap})")
        if buy_total > D(ctx.account.cash) - buffer - D(c.get("min_cash_reserve_usd", "0")):
            if any(i.side == "BUY" for i in intents):
                raise RiskViolation(f"주문가능금액 초과 매수 (필요 {buy_total}, 가용 {ctx.account.cash})")
        if sell_total > ctx.account.qty:
            raise RiskViolation(f"미체결 매도 합계({sell_total})가 보유수량({ctx.account.qty}) 초과")
        new_qty = ctx.account.qty + sum(i.qty for i in intents if i.side == "BUY")
        if new_qty > int(c["max_holding_qty"]):
            raise RiskViolation("최대 보유수량 초과")
        return intents
