"""Taking access away in a site's setup (audit 2026-12-22, ENT-6). CRITICAL: it decides what a door stops accepting without a publish.

An admin's changes to groups, schedules, doors, holidays and intercoms are drafts until someone publishes. `cut` finds the part of them that
only takes access away and applies that, and nothing else, to the settings as last published (`site_publication`):
- an access group that is gone is dropped, with everybody's place in it; a rule loses the doors the group no longer opens;
- the hours of a rule, and of a door that unlocks on its own, become those **both** the published settings and the drafts allow;
- a new holiday counts at once (schedules that are off on holidays are off that day); a removed one waits;
- an intercom that is gone, or moved to another door, no longer opens the door it was at; a renewed relay password replaces the old one;
- a door that is gone keeps its place, with nobody's access and no unlock schedule, until the next publish: a controller must be told that a
  door no longer opens, and one with no doors in its settings is not told anything.
Whatever would open a door for longer, or for someone else, waits for the publish. Applying it again changes nothing.

`differences` says which parts of the drafts a publish would still change at the doors: the app shows it on every page of the site.

Pure functions over documents (app/sitedoc.py makes them); app/revocation.py sends the result.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from app.document import DAYS, SiteDocument, _minutes

_NAMES = uuid.UUID("5a0d6f0e-6c1f-4a43-9b57-1b7e0f0c1f11")        # for the ids of schedules made here: the same hours always get the same id
Hours = Tuple[Tuple[str, Tuple[Tuple[int, int], ...]], ...]


@dataclass(frozen=True)
class When:
    """The hours of each day (merged and in order; a day with none is left out), and whether holidays switch them off. None is "at all times"."""
    hours: Hours
    off_on_holidays: bool


ALWAYS: Optional[When] = None
NEVER = When((), True)


def _merged(spans: Iterable[Tuple[int, int]]) -> Tuple[Tuple[int, int], ...]:
    out: List[Tuple[int, int]] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return tuple(out)


def _week(spans: Dict[str, List[Tuple[int, int]]]) -> Hours:
    return tuple((d, _merged(spans[d])) for d in DAYS if spans.get(d))


def when(schedule: Dict[str, Any]) -> When:
    spans: Dict[str, List[Tuple[int, int]]] = {}
    for w in schedule["windows"]:
        for d in w["days"]:
            spans.setdefault(d, []).append((_minutes(w["start"]), _minutes(w["end"])))
    return When(_week(spans), schedule.get("on_holidays", "off") == "off")


def both(a: Optional[When], b: Optional[When]) -> Optional[When]:
    """The hours in both."""
    if a is None or b is None:
        return b if a is None else a
    other = dict(b.hours)
    spans = {d: [(max(s, s2), min(e, e2)) for s, e in mine for s2, e2 in other.get(d, ()) if max(s, s2) < min(e, e2)] for d, mine in a.hours}
    return When(_week(spans), a.off_on_holidays or b.off_on_holidays)


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def windows(w: When) -> List[Dict[str, Any]]:
    """The hours as a schedule's windows: days with the same hours together."""
    days: Dict[Tuple[int, int], List[str]] = {}
    for d, spans in w.hours:
        for span in spans:
            days.setdefault(span, []).append(d)
    return [{"days": ds, "start": _hhmm(s), "end": _hhmm(e)} for (s, e), ds in days.items()]


class _Schedules:
    """The schedules of the settings that go out: the published ones, narrowed to what the drafts still allow, and what changed rules need."""

    def __init__(self, published: List[Dict[str, Any]], drafts: List[Dict[str, Any]]) -> None:
        self.published, self.drafts = published, {s["id"]: s for s in drafts}
        self.was = {s["id"]: when(s) for s in published}
        self.now = {s["id"]: when(s) for s in drafts}
        self.final = {sid: both(w, self.now[sid]) if sid in self.now else w for sid, w in self.was.items()}
        self.added: Dict[str, Dict[str, Any]] = {}
        self.used: Set[str] = set()

    def narrowed(self, published: Optional[str], drafts: Set[Optional[str]]) -> List[Optional[str]]:
        """The schedules to use in place of `published`, when the drafts say any of `drafts` (none of them: the access is gone)."""
        before = self.was[published] if published else ALWAYS
        times = [both(before, self.now.get(d, NEVER) if d else ALWAYS) for d in sorted(drafts, key=lambda d: d or "")]
        if before in times:
            times = [before]
        names = [i for i in (published, *sorted(d for d in drafts if d)) if i]
        return [self._id(t, names) for t in dict.fromkeys(times) if t is ALWAYS or t.hours]

    def _id(self, t: Optional[When], names: List[str]) -> Optional[str]:
        if t is ALWAYS:
            return None
        found = next((i for i in names if self.final.get(i) == t), None)
        if found is None:
            found = next((i for i in names if i not in self.final and self.now.get(i) == t), None)
            if found is not None:                         # the drafts' own schedule, new since the publish
                self.added[found] = self.drafts[found]
            else:                                         # hours that no schedule has: a schedule of their own until the publish
                found = str(uuid.uuid5(_NAMES, repr(t)))
                if found not in self.final:
                    name = next(s["name"] for s in (*self.drafts.values(), *self.published) if s["id"] in names)
                    self.added[found] = {"id": found, "name": name, "windows": windows(t), "on_holidays": "off" if t.off_on_holidays else "normal"}
            self.final[found] = t
        self.used.add(found)
        return found

    def rows(self) -> List[Dict[str, Any]]:
        out = []
        for s in self.published:
            sid, t = s["id"], self.final[s["id"]]
            if not t.hours or (sid not in self.used and sid not in self.drafts):
                continue
            out.append(s if t == self.was[sid] else {**s, "windows": windows(t), "on_holidays": "off" if t.off_on_holidays else "normal"})
        return out + [self.added[k] for k in sorted(self.added)]


def _rules(published: List[Dict[str, Any]], drafts: List[Dict[str, Any]], times: _Schedules) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for r in published:
        kept: Dict[Optional[str], List[str]] = {}
        for door in r["doors"]:
            for sid in times.narrowed(r.get("schedule_id"), {n.get("schedule_id") for n in drafts if door in n["doors"]}):
                kept.setdefault(sid, []).append(door)
        out += [{"doors": doors, "schedule_id": sid} for sid, doors in kept.items()]
    return out


def _by_id(rows: Optional[List[Dict[str, Any]]]) -> Dict[str, Dict[str, Any]]:
    return {r["id"]: r for r in rows or []}


def cut(published: Dict[str, Any], drafts: Dict[str, Any]) -> Dict[str, Any]:
    """`published` (a site document) with only what `drafts` (app/sitedoc.py `structure`) takes away. Equal to `published` when that is nothing."""
    times = _Schedules(published.get("schedules", []), drafts["schedules"])
    groups, doors, intercoms, people = [], [], [], []
    now_groups, now_doors, now_intercoms = _by_id(drafts["access_groups"]), _by_id(drafts["doors"]), _by_id(drafts["intercoms"])
    for g in published.get("access_groups", []):
        now = now_groups.get(g["id"])
        rules = _rules(g["rules"], now["rules"], times) if now else []
        if rules:
            groups.append({**g, "rules": rules, "installer_test": bool(g.get("installer_test")) and now["installer_test"]})
    for d in published.get("doors", []):
        unlock = d.get("unlock_schedule_id")
        if unlock is not None:
            now_unlock = now_doors.get(d["id"], {}).get("unlock_schedule_id")
            unlock = next(iter(times.narrowed(unlock, {now_unlock} if now_unlock else set())), None)
        doors.append({**d, "unlock_schedule_id": unlock})
    for i in published.get("intercoms", []):
        now = now_intercoms.get(i["id"])
        if now is not None and now["door_id"] == i["door_id"]:
            intercoms.append({**i, "secret_sha256": now["secret_sha256"]})
    left = {g["id"] for g in groups}
    for c in published.get("cardholders", []):
        kept = [g for g in c.get("groups", []) if g in left]
        if kept:
            people.append({**c, "groups": kept})
    out = {**published, "schedules": times.rows(), "access_groups": groups, "doors": doors, "intercoms": intercoms, "cardholders": people}
    out.update(_holidays(published, drafts))
    return {k: v for k, v in out.items() if v or k in published}


def _days(document: Dict[str, Any]) -> List[Dict[str, Any]]:
    calendar = _by_id(document.get("holiday_calendars")).get(document.get("holiday_calendar_id") or "")
    return list(calendar["days"]) if calendar else []


def _holidays(published: Dict[str, Any], drafts: Dict[str, Any]) -> Dict[str, Any]:
    """The published holidays and the drafts' new ones (a schedule that is off on holidays is then off on more days)."""
    days = _days(published)
    have = {d["day"] for d in days}
    new = [d for d in _days(drafts) if d["day"] not in have]
    if not new:
        return {}
    return {"holiday_calendar_id": "site", "holiday_calendars": [{"id": "site", "name": "Holidays", "days": sorted(days + new, key=lambda d: d["day"])}]}


# ---- what a publish would still change ----

PARTS = ("access", "holidays", "doors", "people", "intercoms", "time_zone")          # "access": the groups, their doors and hours


def _effect(document: Dict[str, Any], passes: Set[str]) -> Dict[str, Any]:
    """What a document means at the doors, so that two documents that say the same in other words compare equal."""
    doc = SiteDocument.model_validate(document)
    times = {s["id"]: when(s) for s in (x.model_dump() for x in doc.schedules)}

    def at(sid: Optional[str]) -> Optional[When]:
        return times[sid] if sid else ALWAYS

    return {
        "access": {g.id: (g.name, g.installer_test, frozenset((d, at(r.schedule_id)) for r in g.rules for d in r.doors)) for g in doc.access_groups},
        "holidays": {str(d["day"]) for d in _days(doc.model_dump())},
        "doors": {d.id: (d.model_copy(update={"unlock_schedule_id": None}), at(d.unlock_schedule_id) if d.unlock_schedule_id else NEVER)
                  for d in doc.doors},
        "people": {c.id: (c.name, frozenset(c.groups), c.suspended, _utc(c.valid_from), _utc(c.valid_to),
                          frozenset((k.id, k.enabled, _utc(k.valid_from), _utc(k.valid_to)) for k in c.credentials))
                   for c in doc.cardholders if c.id not in passes},
        "intercoms": {i.id: i for i in doc.intercoms},
        "time_zone": doc.timezone,
    }


def _utc(t: Optional[datetime]) -> Optional[float]:
    return None if t is None else t.timestamp()


def differences(published: Dict[str, Any], drafts: Dict[str, Any], passes: Set[str] = frozenset()) -> List[str]:
    """Which PARTS a publish would change at the doors. `passes`: the cardholders of visitors' passes, which never wait for a publish."""
    was, now = _effect(published, passes), _effect(drafts, passes)
    return [p for p in PARTS if was[p] != now[p]]
