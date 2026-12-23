"""Whether a site's schedules run at the right time (app/clocks.py; audit 2026-12-22, ENT-2)."""
from __future__ import annotations

from datetime import date

import pytest

from app import clocks


@pytest.mark.parametrize("name,usable", [("America/New_York", True), ("America/Indiana/Indianapolis", True), ("", False), (None, False), ("UTC", False),
                                         ("Etc/UTC", False), ("Mars/Olympus", False), ("../../etc/passwd", False)])
def test_a_site_needs_a_real_time_zone(name, usable):
    assert clocks.time_zone(name) == (name if usable else None)


@pytest.mark.parametrize("health,severity,text", [
    (None, None, ""), ({}, None, ""), ({"clock_ahead_s": None}, None, ""), ({"clock_ahead_s": 4}, None, ""), ({"clock_ahead_s": -4}, None, ""),
    ({"clock_ahead_s": 5}, "warning", "Its clock is 5 seconds fast"), ({"clock_ahead_s": -29}, "warning", "Its clock is 29 seconds slow"),
    ({"clock_ahead_s": 30}, "critical", "30 seconds fast: schedules run at the wrong time"),
    ({"clock_ahead_s": -60}, "critical", "1 minute slow: "), ({"clock_ahead_s": 299}, "critical", "4 minutes fast: "),
    ({"clock_ahead_s": -7300, "clock_refused_at": "2026-12-22T12:00:00+00:00"}, "critical", "2 hours slow, so it gets no changes, removals or lockdowns"),
    ({"clock_ahead_s": 172800, "clock_refused_at": "2026-12-22T12:00:00+00:00"}, "critical", "2 days fast"),
])
def test_what_is_wrong_with_a_controllers_clock(health, severity, text):
    got = clocks.problem(health)
    assert (got is None) if severity is None else (got["severity"] == severity and text in got["text"])


def test_holidays_running_out():
    today = date(2026, 11, 1)
    days = [{"day": "2026-12-25", "name": "Christmas"}, {"day": "2026-07-04", "name": "Independence Day"}]
    assert "December 25, 2026" in clocks.holidays_end(days, today)
    assert clocks.holidays_end(days + [{"day": "2027-01-01", "name": "New Year"}], today) is None
    assert "July 4, 2025" in clocks.holidays_end([{"day": "2025-07-04", "name": "x"}], today)              # ran out long ago
    assert clocks.holidays_end([], today) is None
