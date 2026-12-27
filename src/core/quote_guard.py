"""시세 유효성: '몇 분 지났나'가 아니라 '마지막으로 정상 종료된 미국 거래 세션의 시세인가'로 판단한다.

유효 조건 (모두 충족)
  1) 시세 기준일 = 지금 시각 기준 마지막으로 끝난 정규장 (주말·공휴일·조기폐장·서머타임은 거래소 달력으로 처리)
  2) 주문 대상 거래일 = 그 다음 거래일이고, 아직 개장 전
달력이 모르는 임시 휴장은 시세가 없으므로 STALE 로 막힌다(안전한 방향). risk.yaml extra_market_closures 에 날짜를 넣으면 풀린다.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from src.core import market_calendar as cal

SETTLE_MIN = 30          # 폐장 직후에는 종가가 확정되지 않았을 수 있다


class QuoteInvalid(ValueError):
    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code


def _is_session(d: date, closures) -> bool:
    return cal.is_trading_day(d) and d not in closures


def last_completed_session(now: datetime, closures=frozenset()) -> date:
    d = now.astimezone(cal.NY).date()
    while not (_is_session(d, closures) and cal.session_times(d)[1] + timedelta(minutes=SETTLE_MIN) <= now):
        d -= timedelta(days=1)
    return d


def next_session(d: date, closures=frozenset()) -> date:
    d += timedelta(days=1)
    while not _is_session(d, closures):
        d += timedelta(days=1)
    return d


def check_quote_session(quote_asof: date | None, trade_date: date, now: datetime, closures=frozenset()) -> date:
    """통과하면 기준 세션을 돌려주고, 아니면 QuoteInvalid."""
    if now.tzinfo is None:
        raise ValueError("now 는 시간대가 있어야 함")
    closures = frozenset(closures)
    if quote_asof is None:
        raise QuoteInvalid("NO_QUOTE", "시세 기준일 없음")
    want = last_completed_session(now, closures)
    if quote_asof > want:
        raise QuoteInvalid("UNFINISHED", f"아직 끝나지 않은 세션의 시세 (기준일 {quote_asof}, 마지막 종료 세션 {want})")
    if quote_asof < want:
        raise QuoteInvalid("STALE", f"오래된 시세 사용 차단 (기준일 {quote_asof}, 필요 {want})")
    nxt = next_session(want, closures)
    if trade_date != nxt:
        raise QuoteInvalid("WRONG_DAY", f"주문 대상일 {trade_date} 이 다음 거래일 {nxt} 과 다름")
    if now >= cal.session_times(trade_date)[0]:
        raise QuoteInvalid("SESSION_OPEN", f"{trade_date} 정규장이 이미 시작됨")
    return want
