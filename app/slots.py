"""
slots.py: the re-attempt calendar rules from the client brief, in one place.

Input:  "today" (in India time) and a requested day offset / slot.
Output: a valid (date, slot) or a reason why it is not allowed.

Rules (client brief + TMS docs):
  * date must be today .. today+3 days, in IST (India Standard Time)
  * never a Sunday
  * slot is one of: morning, afternoon, evening
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))  # fixed offset: India has no daylight saving
SLOTS = ("morning", "afternoon", "evening")
MAX_DAYS_AHEAD = 3


def today_ist(now: datetime | None = None) -> date:
    now = now or datetime.now(timezone.utc)
    return now.astimezone(IST).date()


def resolve(day_offset: int | None, slot: str | None, now: datetime | None = None) -> tuple[date | None, str | None]:
    """Validate a request. Returns (date, None) if OK or (None, problem) with problem in
    {"missing_day", "too_far", "past", "sunday"}. Slot is validated separately by the caller."""
    if day_offset is None:
        return None, "missing_day"
    if day_offset < 0:
        return None, "past"
    if day_offset > MAX_DAYS_AHEAD:
        return None, "too_far"
    d = today_ist(now) + timedelta(days=day_offset)
    if d.weekday() == 6:
        return None, "sunday"
    return d, None


def weekday_to_offset(weekday: int, now: datetime | None = None) -> int:
    """Monday=0 ... Sunday=6 -> days from today until that weekday (0 if it is today)."""
    return (weekday - today_ist(now).weekday()) % 7


def allowed_days(now: datetime | None = None) -> list[date]:
    """The dates a customer may choose right now (used to suggest options)."""
    t = today_ist(now)
    return [t + timedelta(days=i) for i in range(MAX_DAYS_AHEAD + 1) if (t + timedelta(days=i)).weekday() != 6]
