"""시세 유효성: 주말, 공휴일, 조기폐장, 장기 연휴, 임시 휴장, 서머타임, 수집 장애."""
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from src.core import market_calendar as cal
from src.core.quote_guard import QuoteInvalid, check_quote_session, last_completed_session
from src.data.market_data import MarketDataError, check_bar, snapshot_asof


def kst(y, m, d, hh=13, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=cal.SEOUL)


def code(asof, td, now, closures=()):
    try:
        check_quote_session(asof, td, now, closures)
        return "OK"
    except QuoteInvalid as e:
        return e.code


# (설명, 시세 기준일, 주문 대상일, 현재 시각, 기대)
CASES = [
    ("평일", date(2026, 12, 22), date(2026, 12, 23), kst(2026, 12, 23), "OK"),
    ("주말 뒤 월요일", date(2026, 12, 11), date(2026, 12, 14), kst(2026, 12, 14), "OK"),
    ("조기폐장+성탄절+주말", date(2026, 12, 24), date(2026, 12, 28), kst(2026, 12, 28), "OK"),
    ("위와 같고 예비 제출", date(2026, 12, 24), date(2026, 12, 28), kst(2026, 12, 28, 18, 45), "OK"),
    ("추수감사절 다음날", date(2026, 11, 25), date(2026, 11, 27), kst(2026, 11, 27), "OK"),
    ("추수감사절 조기폐장 뒤 월요일", date(2026, 11, 27), date(2026, 11, 30), kst(2026, 11, 30), "OK"),
    ("성금요일 연휴", date(2027, 3, 25), date(2027, 3, 29), kst(2027, 3, 29), "OK"),
    ("메모리얼데이 연휴(서머타임)", date(2027, 5, 28), date(2027, 6, 1), kst(2027, 6, 1), "OK"),
    ("독립기념일 대체휴일", date(2027, 7, 2), date(2027, 7, 6), kst(2027, 7, 6), "OK"),
    ("토요일에 미리 산출", date(2026, 12, 11), date(2026, 12, 14), kst(2026, 12, 12, 10), "OK"),
    ("한 세션 늦은 시세", date(2026, 12, 23), date(2026, 12, 28), kst(2026, 12, 28), "STALE"),
    ("월요일인데 목요일 시세", date(2026, 12, 10), date(2026, 12, 14), kst(2026, 12, 14), "STALE"),
    ("시세 없음", None, date(2026, 12, 14), kst(2026, 12, 14), "NO_QUOTE"),
    ("장중 봉", date(2026, 12, 23), date(2026, 12, 24), kst(2026, 12, 24, 1), "UNFINISHED"),
    ("폐장 직후 30분 이내", date(2026, 12, 23), date(2026, 12, 24), kst(2026, 12, 24, 6, 10), "UNFINISHED"),
    ("휴장일 대상 주문", date(2026, 12, 24), date(2026, 12, 25), kst(2026, 12, 25), "WRONG_DAY"),
    ("하루 건너뛴 대상일", date(2026, 12, 21), date(2026, 12, 23), kst(2026, 12, 22), "WRONG_DAY"),
    ("개장 뒤 주문", date(2026, 12, 22), date(2026, 12, 23), kst(2026, 12, 23, 23, 45), "SESSION_OPEN"),
]


@pytest.mark.parametrize("name,asof,td,now,want", CASES, ids=[c[0] for c in CASES])
def test_cases(name, asof, td, now, want):
    assert code(asof, td, now) == want


def test_unscheduled_closure_blocks_until_registered():
    """2025-01-09 국가 애도의 날 휴장: 달력이 모르면 막히고, 등록하면 통과."""
    asof, td, now = date(2025, 1, 8), date(2025, 1, 10), kst(2025, 1, 10)
    assert code(asof, td, now) == "STALE"
    assert code(asof, td, now, [date(2025, 1, 9)]) == "OK"


def test_every_pipeline_run_for_17_years():
    """제공처가 정상이면 모든 거래일의 모든 제출 시각에 통과, 한 세션이라도 늦으면 모두 차단."""
    d, n = date(2015, 1, 5), 0
    while d < date(2032, 1, 1):
        if cal.is_trading_day(d):
            prev = cal.prev_trading_day(d)
            for hh, mm in ((12, 30), (13, 0), (15, 30), (18, 30), (20, 0)):
                now = datetime(d.year, d.month, d.day, hh, mm, tzinfo=cal.SEOUL)
                assert code(prev, d, now) == "OK", (d, hh)
                assert code(cal.prev_trading_day(prev), d, now) == "STALE", (d, hh)
                n += 1
        d += timedelta(days=1)
    assert n > 20000


def test_dst_switch_days():
    # 2027-03-12(금, 표준시 폐장 21:00Z) -> 03-15(월, 서머타임)
    assert last_completed_session(datetime(2027, 3, 12, 21, 29, tzinfo=timezone.utc)) == date(2027, 3, 11)
    assert last_completed_session(datetime(2027, 3, 12, 21, 30, tzinfo=timezone.utc)) == date(2027, 3, 12)
    assert last_completed_session(datetime(2027, 3, 15, 20, 30, tzinfo=timezone.utc)) == date(2027, 3, 15)


def bars(*rows):
    df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"]).set_index("date")
    return df


GOOD = (date(2026, 12, 22), 38, 38.6, 35.8, 38.15, 240)


@pytest.mark.parametrize("row,msg", [
    ((date(2026, 12, 23), 36.5, 40.5, 36.1, np.nan, 180), "종가 없음"),
    ((date(2026, 12, 23), 36.5, 40.5, 36.1, 0.0, 180), "종가 이상"),
    ((date(2026, 12, 23), 36.5, 40.5, 36.1, 400.5, 180), "범위를 벗어남"),
    ((date(2026, 12, 23),) + GOOD[1:], "완전히 같음"),
])
def test_collection_failures(row, msg):
    with pytest.raises(MarketDataError, match=msg):
        snapshot_asof(bars(GOOD, row), date(2026, 12, 24))


def test_cached_old_file_is_stale():
    """제공처 접속 실패로 예전 캐시를 읽은 경우: 봉 자체는 정상이어도 세션 검사에서 막힌다."""
    _, asof = snapshot_asof(bars(GOOD), date(2026, 12, 28))
    assert code(asof, date(2026, 12, 28), kst(2026, 12, 28)) == "STALE"


def test_real_history_has_no_false_alarm():
    from src.core.config import ROOT
    df = pd.read_csv(ROOT / "data/market/SOXL_daily.csv", parse_dates=["date"]).set_index("date")
    for i in range(2, len(df) + 1):
        check_bar(df.iloc[i - 2:i])
