from datetime import datetime, timezone

import pytest

from calendar_common import local_day_bounds_utc, summarize_intervals
from pattern_detector import bedtime_spread_minutes


@pytest.mark.parametrize("times,spread", [
    (["23:30", "00:30", "23:45"], 60),     # across midnight: was flagged before
    (["22:00", "22:30", "23:00"], 60),
    (["22:00", "01:00", "23:00"], 180),
    (["02:30", "01:30", "02:00"], 60),
    (["bad", "22:00", "23:00"], None),
])
def test_bedtime_spread(times, spread):
    assert bedtime_spread_minutes(times) == spread


def test_local_day_bounds_for_romania():
    # 2026-12-12 00:30 UTC is 02:30 local in Bucharest (UTC+2): local day
    # starts 2026-12-11 22:00 UTC.
    now = datetime(2026, 12, 12, 0, 30, tzinfo=timezone.utc)
    start, end = local_day_bounds_utc(120, now)
    assert start == datetime(2026, 12, 11, 22, 0, tzinfo=timezone.utc)
    assert (end - start).total_seconds() == 86400


def _t(h, m=0):
    return datetime(2026, 12, 12, h, m, tzinfo=timezone.utc)


def test_summarize_intervals_back_to_back_and_overlap():
    out = summarize_intervals([(_t(9), _t(10)), (_t(10, 5), _t(11)), (_t(14), _t(15))])
    assert out["meeting_count"] == 3
    assert out["meeting_minutes"] == 175
    assert out["back_to_back_count"] == 1 and out["back_to_back"] is True
    overlap = summarize_intervals([(_t(9), _t(11)), (_t(10), _t(10, 30))])
    assert overlap["back_to_back_count"] == 1


def test_summarize_empty_day():
    out = summarize_intervals([])
    assert out["meeting_count"] == 0 and out["free_minutes"] == 480
