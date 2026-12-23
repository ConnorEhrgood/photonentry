"""Who can open a door right now (ARCHITECTURE §7.4; audit 2026-12-22, ENT-16). CRITICAL: it is read after an incident, and must not leave anybody out.

It answers from what the doors were **sent** (the settings as last published, with today's visitors' passes and today's sign-offs: `passes.
current_document`), never from an admin's drafts, and says it when a controller has not taken the newest of them (`behind`). For each person: the
groups that open the door at this moment and the cards and PINs that work now. Rules are the controller's own (app/compiler/axis.py): a schedule
that is active in the site's time and not off for a holiday, everybody's and every credential's validity, and only the installer's test groups on a
door that is not signed off.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from app.document import Cardholder, Credential, SiteDocument
from app.unlock import schedule_active


def _now(valid_from: Optional[datetime], valid_to: Optional[datetime], at: datetime) -> bool:
    return (valid_from is None or valid_from <= at) and (valid_to is None or at < valid_to)


def active(doc: SiteDocument, schedule_id: Optional[str], at: datetime) -> bool:
    if schedule_id is None:
        return True
    s = next(s for s in doc.schedules if s.id == schedule_id)
    calendar = next((c for c in doc.holiday_calendars if c.id == doc.holiday_calendar_id), None)
    holidays = {h.day for h in calendar.days} if calendar is not None else set()
    return schedule_active([w.model_dump() for w in s.windows], s.on_holidays, holidays, at.astimezone(ZoneInfo(doc.timezone)))


def _works(c: Cardholder, at: datetime) -> List[Credential]:
    if c.suspended or not _now(c.valid_from, c.valid_to, at):
        return []
    return [k for k in c.credentials if k.enabled and _now(k.valid_from, k.valid_to, at)]


def can_open(doc: SiteDocument, door_id: str, at: datetime) -> List[Dict[str, Any]]:
    """[{"id", "name", "groups": [names], "cards": n, "pins": n}], by name."""
    held = doc.commissioned_doors is not None and door_id not in doc.commissioned_doors
    groups = {g.id: g.name for g in doc.access_groups if (g.installer_test or not held)
              and any(door_id in r.doors and active(doc, r.schedule_id, at) for r in g.rules)}
    out = []
    for c in doc.cardholders:
        mine, works = sorted(groups[g] for g in c.groups if g in groups), _works(c, at)
        if mine and works:
            out.append({"id": c.id, "name": c.name, "groups": mine, "cards": sum(k.kind == "card" for k in works), "pins": sum(k.kind == "pin" for k in works)})
    return sorted(out, key=lambda p: (p["name"].lower(), p["id"]))


def unlocked(doc: SiteDocument, door_id: str, at: datetime) -> bool:
    """The door stands unlocked by its schedule at this moment: anybody can open it."""
    door = next((d for d in doc.doors if d.id == door_id), None)
    held = doc.commissioned_doors is not None and door_id not in doc.commissioned_doors
    return door is not None and door.unlock_schedule_id is not None and not held and active(doc, door.unlock_schedule_id, at)
