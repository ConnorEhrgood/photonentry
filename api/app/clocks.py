"""Whether a site's schedules run at the right time (audit 2026-12-22, ENT-2). CRITICAL: schedules decide when doors unlock, and the controller
follows its own clock, in its own time zone.

- A site without a time zone cannot be published (`time_zone`). The directory fills in "UTC" for a site that has none, so UTC counts as none.
- A controller's clock is compared with ours at every sync (`problem`): a warning from 5 seconds, critical from 30. Remote openings expire after
  15 seconds, and from 5 minutes on the link refuses the controller: no removals, no lockdowns, no events.
- Holidays are a list of days: when it runs out, doors unlock on holidays. The app says so 60 days ahead (`holidays_end`).
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

WARN_S, ALERT_S = 5, 30
HOLIDAYS_AHEAD = timedelta(days=60)
NO_TIME_ZONE = ("This site has no time zone, so its doors would unlock at the wrong hours. Set the site's time zone in PhotonID, then publish.")


def time_zone(name: Optional[str]) -> Optional[str]:
    """The site's time zone, or None when it has none that can be used."""
    if not name or name in ("UTC", "Etc/UTC", "Etc/GMT", "GMT"):
        return None
    try:
        ZoneInfo(name)
    except (KeyError, ValueError, OSError):          # not a time zone; not even a name for one
        return None
    return name


def _span(seconds: int) -> str:
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = seconds // size
            return f"{n} {word}{'' if n == 1 else 's'}"
    return f"{seconds} seconds"


def problem(health: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """What is wrong with a controller's clock, from its last sync (or its last refused one): {severity, text}, or None."""
    h = health or {}
    ahead = h.get("clock_ahead_s")
    if not isinstance(ahead, int) or (abs(ahead) < WARN_S and not h.get("clock_refused_at")):
        return None
    text = f"Its clock is {_span(abs(ahead))} {'fast' if ahead > 0 else 'slow'}"
    if h.get("clock_refused_at"):
        return {"severity": "critical", "text": f"{text}, so it gets no changes, removals or lockdowns. Check that it can reach a time server"}
    if abs(ahead) >= ALERT_S:
        return {"severity": "critical", "text": f"{text}: schedules run at the wrong time. Check that it can reach a time server"}
    return {"severity": "warning", "text": text}


def holidays_end(days: List[Dict[str, Any]], today: date) -> Optional[str]:
    """What to say when the site's holidays run out within 60 days, or None. (A site that never had any is not reminded.)"""
    last = max((date.fromisoformat(d["day"]) for d in days), default=None)
    if last is None or last > today + HOLIDAYS_AHEAD:
        return None
    return (f"The last holiday in this list is {last:%B} {last.day}, {last.year}. After it, doors unlock and cards work on holidays as on any other day. "
            "Add the next year's holidays.")
