"""NYSE 거래일/휴장일/조기폐장 및 서머타임 처리 (외부 의존성 없음).

규칙 기반 계산이므로 NYSE 가 임시 휴장(국장 등)을 선포하면 config 의 extra_holidays 로 추가해야 한다.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
SEOUL = ZoneInfo("Asia/Seoul")

EXTRA_HOLIDAYS: set[date] = set()   # 임시 휴장 수동 추가용


def _nth_weekday(year, month, weekday, n):
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year, month, weekday):
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _easter(year):
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed(d: date) -> date:
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@lru_cache(maxsize=64)
def nyse_holidays(year: int) -> frozenset:
    h = set()
    ny = date(year, 1, 1)
    if ny.weekday() == 6:
        h.add(date(year, 1, 2))
    elif ny.weekday() != 5:      # 토요일 신정은 대체휴일 없음(NYSE 규칙)
        h.add(ny)
    h.add(_nth_weekday(year, 1, 0, 3))      # MLK
    h.add(_nth_weekday(year, 2, 0, 3))      # Presidents
    h.add(_easter(year) - timedelta(days=2))  # Good Friday
    h.add(_last_weekday(year, 5, 0))        # Memorial
    if year >= 2022:
        h.add(_observed(date(year, 6, 19)))  # Juneteenth
    h.add(_observed(date(year, 7, 4)))
    h.add(_nth_weekday(year, 9, 0, 1))      # Labor
    h.add(_nth_weekday(year, 11, 3, 4))     # Thanksgiving
    h.add(_observed(date(year, 12, 25)))
    return frozenset(h)


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in nyse_holidays(d.year) and d not in EXTRA_HOLIDAYS


def is_early_close(d: date) -> bool:
    if not is_trading_day(d):
        return False
    thanksgiving = _nth_weekday(d.year, 11, 3, 4)
    if d == thanksgiving + timedelta(days=1):
        return True
    if d.month == 12 and d.day == 24:
        return True
    if d.month == 7 and d.day == 3:
        return True
    return False


def next_trading_day(d: date) -> date:
    d += timedelta(days=1)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


def prev_trading_day(d: date) -> date:
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def trading_days_between(a: date, b: date) -> int:
    """(a, b] 구간의 거래일 수."""
    n, d = 0, a
    while d < b:
        d += timedelta(days=1)
        if is_trading_day(d):
            n += 1
    return n


def session_times(d: date):
    """정규장 개장/폐장 시각 (뉴욕 기준 tz-aware)."""
    open_ = datetime.combine(d, time(9, 30), NY)
    close = datetime.combine(d, time(13, 0) if is_early_close(d) else time(16, 0), NY)
    return open_, close


def us_trade_date_for_kst(now_kst: datetime) -> date:
    """한국시간 낮 주문 게시 → 같은 날짜의 미국 정규장(한국시간 당일 밤)과 연결."""
    return now_kst.astimezone(SEOUL).date()


def is_dst(d: date) -> bool:
    return bool(datetime.combine(d, time(12), NY).dst())
