"""Shared helpers for the OAuth calendar integrations (Google, Microsoft)."""
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional, Tuple

WORKDAY_MINUTES = 480


def local_day_bounds_utc(tz_offset_minutes: int, now: Optional[datetime] = None) -> Tuple[datetime, datetime]:
    """Start/end of the user's *local* today, as aware UTC datetimes.

    tz_offset_minutes is minutes east of UTC (preferences.tz_offset, reported
    by the app). Using the UTC day dropped early-morning/evening meetings for
    users outside UTC.
    """
    now = now or datetime.now(timezone.utc)
    offset = timedelta(minutes=int(tz_offset_minutes or 0))
    local_now = now + offset
    local_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = local_midnight - offset
    return start, start + timedelta(days=1)


def summarize_intervals(intervals: Iterable[Tuple[datetime, datetime]]) -> dict:
    """Meeting-load aggregate for a list of (start, end) aware datetimes."""
    items = sorted((s, e) for s, e in intervals if e > s)
    meeting_minutes = 0
    back_to_back_count = 0
    prev_end = None
    for start, end in items:
        meeting_minutes += int((end - start).total_seconds() // 60)
        # < 10 min between the end of one meeting and the start of the next
        # (overlaps included) counts as back-to-back.
        if prev_end is not None and (start - prev_end).total_seconds() < 600:
            back_to_back_count += 1
        prev_end = max(prev_end, end) if prev_end else end
    return {
        "meeting_count": len(items),
        "meeting_minutes": meeting_minutes,
        "free_minutes": max(0, WORKDAY_MINUTES - meeting_minutes),
        "back_to_back": back_to_back_count > 0,
        "back_to_back_count": back_to_back_count,
    }


def unavailable() -> dict:
    """Returned when the calendar could not be read. Callers must not treat
    this as an empty day (the old code reported "0 meetings" on any error)."""
    return {"available": False}
