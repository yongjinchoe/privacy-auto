"""일일 자동매매 스케줄 (한국시간 기준 5단계).

GitHub Actions cron 은 UTC 로만 설정되므로 workflow 에는 UTC 시각을 적고,
이 모듈이 실행 시각(KST)·NYSE 휴장일·서머타임·조기폐장을 판단해 각 단계를 실행/생략한다.

  단계       KST    UTC(cron)          대상 미국 거래일
  fills      08:30  23:30 (전날, 월~금)  KST 전날 = 방금 끝난 미국 정규장
  predict    12:30  03:30 (월~금)        KST 당일 = 오늘 밤 미국 정규장
  submit     13:00  04:00 (월~금)        KST 당일
  confirm    13:30  04:30 (월~금)        KST 당일
  recheck    15:30  06:30 (월~금)        KST 당일
  submit_late 18:30 09:30 (월~금)        KST 당일 (13:00 미접수 시에만 재제출)

한국은 서머타임이 없어 UTC cron 은 1년 내내 고정. 미국 서머타임은 개장 시각(KST 22:30/23:30)
계산에만 영향을 주며 zoneinfo 로 자동 처리한다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from src.core import market_calendar as cal

STEPS = {
    # name: (KST 예정시각, UTC cron, 허용 지연(분))
    "fills": (time(8, 30), "30 23 * * 1-5", 180),
    "predict": (time(12, 30), "30 3 * * 1-5", 90),
    "submit": (time(13, 0), "0 4 * * 1-5", 90),
    "confirm": (time(13, 30), "30 4 * * 1-5", 90),
    "recheck": (time(15, 30), "30 6 * * 1-5", 120),
    # 예비 제출: 13:00 제출이 거절/오류로 접수되지 않았을 때만 18:30 에 다시 제출 (사용자 지시 2026-12-09)
    "submit_late": (time(18, 30), "30 9 * * 1-5", 90),
}
CRON_TO_STEP = {v[1]: k for k, v in STEPS.items()}
# 주문 관련 단계는 미국 개장 이 시간(분) 전까지만 실행 (예약주문 제출·재점검 여유)
OPEN_MARGIN_MIN = 60


@dataclass
class Plan:
    step: str
    run: bool
    reason: str
    us_date: date
    now_kst: datetime
    session_open_kst: datetime | None = None
    session_close_kst: datetime | None = None
    early_close: bool = False
    dst: bool = False

    def summary(self) -> str:
        s = f"[{self.step}] KST {self.now_kst:%Y-%m-%d %H:%M} / 미국 거래일 {self.us_date}"
        if self.session_open_kst:
            s += (f" / 정규장 KST {self.session_open_kst:%m-%d %H:%M}~{self.session_close_kst:%m-%d %H:%M}"
                  f" ({'서머타임' if self.dst else '표준시'}{', 조기폐장' if self.early_close else ''})")
        return s + f" → {'실행' if self.run else '생략'}: {self.reason}"


def step_from_cron(cron: str | None) -> str | None:
    return CRON_TO_STEP.get((cron or "").strip())


def plan(step: str, now: datetime | None = None, scheduled: bool = True) -> Plan:
    """step 을 지금 실행할지 판단. scheduled=False(수동 실행)이면 지연 검사는 생략."""
    if step not in STEPS:
        raise ValueError(f"알 수 없는 단계 {step}")
    now = (now or datetime.now(timezone.utc)).astimezone(cal.SEOUL)
    kst_day = now.date()
    sched_t, _, max_late = STEPS[step]
    # fills 는 KST 아침에 방금 끝난(전날 날짜) 미국 정규장을 본다
    us_date = kst_day - timedelta(days=1) if step == "fills" else kst_day
    p = Plan(step, False, "", us_date, now)
    if cal.is_trading_day(us_date):
        o, c = cal.session_times(us_date)
        p.session_open_kst, p.session_close_kst = o.astimezone(cal.SEOUL), c.astimezone(cal.SEOUL)
        p.early_close = cal.is_early_close(us_date)
        p.dst = cal.is_dst(us_date)
    else:
        p.reason = f"{us_date} NYSE 휴장일/주말"
        return p
    if scheduled:
        late = (now - datetime.combine(kst_day, sched_t, cal.SEOUL)).total_seconds() / 60
        if late > max_late:
            p.reason = f"예정({sched_t:%H:%M})보다 {late:.0f}분 지연 → 안전을 위해 생략"
            return p
        if late < -30:
            p.reason = f"예정 시각({sched_t:%H:%M}) 이전 실행 → 생략"
            return p
    if step == "fills":
        if now < p.session_close_kst:
            p.reason = "미국 정규장이 아직 끝나지 않음"
            return p
    else:
        limit = p.session_open_kst - timedelta(minutes=OPEN_MARGIN_MIN)
        if now > limit:
            p.reason = f"미국 개장 {OPEN_MARGIN_MIN}분 전({limit:%H:%M}) 이후 → 주문 단계 생략"
            return p
    p.run = True
    p.reason = "정상"
    return p
