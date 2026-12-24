"""Telling a site's admins what needs someone (audit 2026-12-22, ENT-9). CRITICAL: the controllers decide alone, so when one cannot be reached or
does not take a change, only a person can do something about it, and only if they are told.

The worker looks every pass (`check`), keeps what it finds in `site_alert` (shown in the app and in the PhotonConsole feed), and mails it
(`send_mail`), never the request or the link:

| Kind | When | Who is mailed |
|---|---|---|
| `offline` | a controller has not been heard from for 10 minutes | admins |
| `not_applied` | settings sent 5 minutes ago are not at a controller: someone whose access was taken away may still get in | admins |
| `not_sent` | a removal could not even be stored for the controllers for 5 minutes (app/revocation.py `waiting`) | admins |
| `refused` | a controller refused its settings | admins |
| `clock` | a controller's clock is off by 30 seconds or more: schedules and remote opens go wrong | admins |
| `lockdown` | a lockdown, or a release, is not confirmed at a door after a minute; a door left the lockdown by itself; a lockdown test is not over | whoever may lock down |
| `forced` | a door was forced open | admins |
| `held_open` | a door has been held open for 5 minutes, or still stands open 5 minutes after it was forced | admins |
| `wrong_pins` | 5 wrong PINs within 5 minutes at one reader | admins |

"Admins" are the people with `entry.config.manage` at that site, partner staff included; "whoever may lock down" those with `entry.lockdown`.
Everything new at a site in one pass goes into one email per person. When it is over, those who were told are told that too, except for the
kinds that are a moment and not a state (`forced`, `wrong_pins`): those are shown, and not repeated, for 15 minutes.

**Our own outage is not theirs.** While the link service is down (`link_heartbeat`), and for 10 minutes after it is back, a silent controller is
not reported as offline. The demo organization is never mailed (app/mail.py `for_tenant`). Events that arrive more than a day late (a controller
that was cut off) raise nothing.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

import httpx
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app import access, doorindex, locktests, mail
from app.access import Grant
from app.config import settings
from app.events import normalize
from app.models import (Access, AlertCursor, Controller, Door, DoorEvent, DoorState, LinkHeartbeat, Lockdown, PendingRepublish, Person, Site,
                        SiteAlert, Tenant)

log = logging.getLogger("photonentry.alerts")

OFFLINE_AFTER = timedelta(minutes=10)
NOT_APPLIED_AFTER = timedelta(minutes=5)
UNCONFIRMED_AFTER = timedelta(minutes=1)
HELD_OPEN_AFTER = timedelta(minutes=5)
CLOCK_OFF = timedelta(seconds=30)
PINS, PINS_WITHIN = 5, timedelta(minutes=5)
MOMENT = timedelta(minutes=15)
LATE = timedelta(days=1)                    # an event older than this when it arrives raises nothing
STALE = timedelta(hours=1)                  # a moment that could not be mailed for this long is not mailed any more
LINK_DOWN_AFTER = timedelta(minutes=2)
KEPT = timedelta(days=90)                   # how long an alert that is over is kept


@dataclass(frozen=True)
class Kind:
    severity: str                           # as in the PhotonConsole feed: warning | critical
    capability: str = "entry.config.manage"
    moment: bool = False                    # something that happened, not something that is so


KINDS: Dict[str, Kind] = {
    "offline": Kind("critical"), "not_applied": Kind("critical"), "not_sent": Kind("critical"), "refused": Kind("warning"),
    "clock": Kind("critical"), "lockdown": Kind("critical", "entry.lockdown"), "forced": Kind("critical", moment=True),
    "held_open": Kind("warning"), "wrong_pins": Kind("warning", moment=True),
}


@dataclass(frozen=True)
class Finding:
    site_id: uuid.UUID
    kind: str
    subject: str
    title: str
    detail: str
    since: datetime

    @property
    def key(self) -> Tuple[uuid.UUID, str, str]:
        return (self.site_id, self.kind, self.subject)


@dataclass
class _World:
    """What one pass looks at: every served site with its controllers and doors."""
    now: datetime
    sites: Dict[uuid.UUID, Site]
    controllers: List[Controller]
    index: doorindex.DoorIndex
    doors: Dict[uuid.UUID, List[Door]] = field(default_factory=dict)          # by controller

    def names(self, c: Controller) -> str:
        return ", ".join(d.name for d in self.doors.get(c.id, [])) or "its doors"

    def at(self, site_id: uuid.UUID, t: datetime) -> str:
        return mail.site_time(self.sites[site_id].timezone, t)


def _look(db: Session, now: datetime) -> _World:
    sites = {s.id: s for s in db.execute(select(Site).join(Tenant, Tenant.id == Site.tenant_id).where(
        Site.status == "active", Tenant.status != "removed")).scalars()}
    controllers = [c for c in db.execute(select(Controller).where(Controller.state.notin_(("pending", "disabled"))).order_by(Controller.name)).scalars()
                   if c.site_id in sites]
    doors = [d for d in db.execute(select(Door).order_by(Door.name)).scalars() if d.site_id in sites]
    w = _World(now, sites, controllers, doorindex.DoorIndex(doors, controllers))
    for d in doors:
        w.doors.setdefault(d.controller_id, []).append(d)
    return w


# ---- what is so ----


def _time(v: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(v) if isinstance(v, str) else None
    except ValueError:
        return None


def _offline(db: Session, w: _World, already: Iterable[Tuple[uuid.UUID, str, str]]) -> List[Finding]:
    beat = db.get(LinkHeartbeat, 1, populate_existing=True)       # none: a release that does not keep it yet
    down = beat is not None and w.now - beat.at > LINK_DOWN_AFTER
    just_back = beat is not None and w.now - beat.since <= OFFLINE_AFTER
    if down:
        log.error("the link service has not been heard from since %s: no controller is reported as offline", beat.at.isoformat())
    out = []
    for c in w.controllers:
        if c.state != "claimed" or c.last_seen is None or w.now - c.last_seen <= OFFLINE_AFTER:
            continue
        refused = _time((c.health or {}).get("clock_refused_at"))
        if refused is not None and w.now - refused <= OFFLINE_AFTER:
            continue                                          # it is there, but its clock is too far off to be let in: `clock` says so
        key = (c.site_id, "offline", str(c.id))
        if (down or just_back) and key not in already:
            continue
        out.append(Finding(*key, f"{c.name} is offline", f"Not heard from since {w.at(c.site_id, c.last_seen)}. The doors keep working with the settings "
                           f"they have, but nothing you change reaches them until it is back: {w.names(c)}.", c.last_seen))
    return out


UNAPPLIED = text("SELECT sv.controller_id, min(sv.created_at) FROM settings_version sv JOIN controller c ON c.id = sv.controller_id "
                 "WHERE sv.version > c.applied_version GROUP BY sv.controller_id")


def _settings(db: Session, w: _World) -> List[Finding]:
    out = []
    unapplied = {cid: at for cid, at in db.execute(UNAPPLIED).all()}
    for c in w.controllers:
        sent = unapplied.get(c.id)
        if sent is None:
            continue
        if c.apply_error:
            out.append(Finding(c.site_id, "refused", str(c.id), f"{c.name} refused its settings",
                               f"It keeps the ones it had, so someone whose access was taken away may still open {w.names(c)}. "
                               f"It said: {c.apply_error[:300]}", sent))
        elif w.now - sent > NOT_APPLIED_AFTER:
            silent = c.last_seen is not None and w.now - c.last_seen > LINK_DOWN_AFTER
            out.append(Finding(c.site_id, "not_applied", str(c.id), f"A change has not reached {w.names(c)}"[:300],
                               f"Sent {w.at(c.site_id, sent)}, not applied yet{f'; {c.name} is offline since {w.at(c.site_id, c.last_seen)}' if silent else ''}. "
                               f"Until it is, someone whose access was taken away may still get in there.", sent))
    for p in db.execute(select(PendingRepublish).where(PendingRepublish.since < w.now - NOT_APPLIED_AFTER)).scalars():
        if p.site_id in w.sites:
            out.append(Finding(p.site_id, "not_sent", str(p.site_id), "A change cannot be sent to the doors",
                               f"Waiting since {w.at(p.site_id, p.since)}: {p.error or 'the settings could not be made'}. Someone whose access was taken away "
                               f"may still get in. Publish the site to see what is wrong.", p.since))
    return out


def clock_off(c: Controller) -> Optional[timedelta]:
    """How far the controller's clock was from ours when we last heard it (positive: ahead), or None when it has not said. `clock_ahead_s` is what
    the link noted itself, also for a request it refused because of the clock (ENT-2)."""
    noted = (c.health or {}).get("clock_ahead_s")
    if isinstance(noted, int):
        return timedelta(seconds=noted)
    try:
        said = datetime.fromisoformat(str((c.health or {}).get("clock", "")).replace("Z", "+00:00"))
        return said - c.last_seen if c.last_seen is not None else None
    except (ValueError, TypeError):
        return None


def _clocks(w: _World) -> List[Finding]:
    out = []
    for c in w.controllers:
        off = clock_off(c)
        if off is not None and abs(off) >= CLOCK_OFF:
            out.append(Finding(c.site_id, "clock", str(c.id), f"The clock of {c.name} is wrong",
                               f"It is {abs(int(off.total_seconds()))} seconds {'ahead' if off > timedelta(0) else 'behind'}. Schedules start and end at the wrong time "
                               f"and remote opening may fail at {w.names(c)}. Check the controller's time server.", c.last_seen))
    return out


def _lockdowns(db: Session, w: _World) -> List[Finding]:
    from app.routes.lockdown import RELEASE_FOR, view
    out = []

    def names(doors: List[Dict[str, Any]]) -> str:
        return ", ".join(d["door"] for d in doors if d["door"] != "(removed)")

    def found(lk: Lockdown, what: str, title: str, detail: str, since: datetime) -> None:
        out.append(Finding(lk.site_id, "lockdown", f"{lk.id}:{what}", title[:300], detail, since))
    for lk in db.execute(select(Lockdown).where(Lockdown.ended_at.is_(None) | (Lockdown.ended_at > w.now - RELEASE_FOR))).scalars():
        v = view(db, lk)
        if lk.site_id not in w.sites or not (v["active"] or v["releasing"]):   # the banner's rule too: nothing that still has to be released
            continue
        began = lk.ended_at or lk.started_at
        late = w.now - began > UNCONFIRMED_AFTER
        missing = names([d for d in v["doors"] if d["state"] not in ("done", "left")])
        if missing and late and lk.ended_at is None:
            found(lk, "start", f"Not locked down yet: {missing}", f"The lockdown began {w.at(lk.site_id, began)}, and these doors have not confirmed it. "
                  "Treat them as open to whoever has access, and send someone. It is sent again until they confirm.", began)
        elif missing and late:
            found(lk, "release", f"Still locked down: {missing}", f"The lockdown ended {w.at(lk.site_id, began)}, but these doors have not confirmed the release. "
                  "Cards may not work there. It is sent again until they confirm.", began)
        gone = names([d for d in v["doors"] if d["state"] == "left"])
        if gone:
            found(lk, "left", f"Not locked down any more: {gone}", "The controller says that the door left the lockdown, by itself or at the controller's own "
                  "page. It is not locked down again by itself: somebody there may have needed to get out. Send someone, or lock it down again on the Doors page.", began)
        for x in v["released"]:
            at = datetime.fromisoformat(x["at"])
            if x["state"] != "done" and x["door"] != "(removed)" and w.now - at > UNCONFIRMED_AFTER:
                found(lk, x["door_id"], f"Not released yet: {x['door']}", f"{x['by']} took it out of the lockdown {w.at(lk.site_id, at)} ({x['reason']}), but the door has "
                      "not confirmed it: it may still be locked down. If somebody is waiting there, send someone with a key. It is sent again until it confirms.", at)
    for t in locktests.open_tests(db, None, w.now):
        door = db.get(Door, t.door_id)
        if locktests.state(db, t, w.now) == "not_confirmed" and door is not None and t.site_id in w.sites:
            out.append(Finding(t.site_id, "lockdown", f"test:{t.id}", f"A lockdown test has not ended: {door.name}"[:300], f"It began {w.at(t.site_id, t.started_at)} for "
                               f"{t.seconds} seconds, and the controller has not said that it is over. It ends by itself there, but look at the door: if it is still locked down, "
                               "open it with the key and release it at the controller's own page. The release is sent again until the door confirms it.", t.started_at))
    return out


def _held_open(db: Session, w: _World) -> List[Finding]:
    out = []
    for s in db.execute(select(DoorState).where(DoorState.topic == "Door/State/DoorAlarm", DoorState.occurred_at < w.now - HELD_OPEN_AFTER)).scalars():
        door = w.index.door_of(s.controller_id, {"DoorToken": s.door})
        kind = normalize(s.topic, s.data).kind
        if door is not None and kind in ("held_open", "forced"):
            title = f"{door.name} is held open" if kind == "held_open" else f"{door.name} was forced open and has not closed"
            out.append(Finding(door.site_id, "held_open", str(door.id), title, f"Since {w.at(door.site_id, s.occurred_at)}.", s.occurred_at))
    return out


# ---- what happened ----


def is_wrong_pin(topic: str, data: Dict[str, str]) -> bool:
    """A PIN nobody has, or not the holder's (sim/reference/AXIS-PACS.md §8.2)."""
    return topic.startswith("AccessControl/Denied/") and (topic.endswith(("/PIN", "/InvalidPIN")) or normalize(topic, data).reason == "wrong_pin")


def _moments(db: Session, w: _World) -> List[Finding]:
    """Forced doors and guessed PINs in the events that came in since the last pass."""
    cursors = {k.controller_id: k for k in db.execute(select(AlertCursor)).scalars()}
    out: List[Finding] = []
    for c in w.controllers:
        cursor = cursors.get(c.id)
        if cursor is None:                                # new here: what it reported before is history
            db.add(AlertCursor(controller_id=c.id, tenant_id=c.tenant_id, seq=c.ack_seq))
            continue
        if c.ack_seq <= cursor.seq:
            continue
        new = [e for e in db.execute(select(DoorEvent).where(
            DoorEvent.controller_id == c.id, DoorEvent.seq > cursor.seq, DoorEvent.seq <= c.ack_seq,
            (DoorEvent.topic == "Door/State/DoorAlarm") | DoorEvent.topic.like("AccessControl/Denied/%")).order_by(DoorEvent.seq)).scalars()
            if w.now - e.occurred_at <= LATE]
        cursor.seq = c.ack_seq
        for e in new:
            door = w.index.door_of(c.id, e.source)
            if normalize(e.topic, e.data).kind == "forced" and door is not None and not locktests.during(db, door.id, e.occurred_at):
                out.append(Finding(door.site_id, "forced", str(door.id), f"{door.name} was forced open",
                                   f"At {w.at(door.site_id, e.occurred_at)}: it opened with nobody let in.", e.occurred_at))
        out += _guessed(db, w, c, [e for e in new if is_wrong_pin(e.topic, e.data)])
    return out


def _guessed(db: Session, w: _World, c: Controller, new: List[DoorEvent]) -> List[Finding]:
    if not new:
        return []
    first, last = min(e.occurred_at for e in new) - PINS_WITHIN, max(e.occurred_at for e in new)
    times: Dict[str, List[datetime]] = {}
    for e in db.execute(select(DoorEvent).where(DoorEvent.site_id == c.site_id, DoorEvent.occurred_at >= first, DoorEvent.occurred_at <= last,
                                                DoorEvent.controller_id == c.id, DoorEvent.topic.like("AccessControl/Denied/%"))
                        .order_by(DoorEvent.occurred_at)).scalars():
        if is_wrong_pin(e.topic, e.data):
            times.setdefault(e.source.get("AccessPointToken", ""), []).append(e.occurred_at)
    out = []
    for reader, at in times.items():
        runs = [b for a, b in zip(at, at[PINS - 1:]) if b - a <= PINS_WITHIN]       # each run of PINS wrong ones that is quick enough
        if runs:
            door = w.index.door_of(c.id, {"AccessPointToken": reader})
            where = door.name if door is not None else c.name
            out.append(Finding(c.site_id, "wrong_pins", f"{c.id}:{reader}"[:120], f"Wrong PINs at {where}",
                               f"{PINS} or more within {int(PINS_WITHIN.total_seconds() // 60)} minutes at one reader, the last at {w.at(c.site_id, runs[-1])}. "
                               "Someone may be guessing.", runs[-1]))
    return out


# ---- keeping them ----


def check(db: Session, now: datetime) -> int:
    """One pass: open what is new, close what is over. Returns how many alerts were opened. Commits."""
    is_open = {(a.site_id, a.kind, a.subject): a for a in db.execute(select(SiteAlert).where(SiteAlert.closed_at.is_(None))).scalars()}
    w = _look(db, now)
    states = _offline(db, w, is_open) + _settings(db, w) + _clocks(w) + _lockdowns(db, w) + _held_open(db, w)
    opened = 0
    for f in states + _moments(db, w):
        a = is_open.get(f.key)
        if a is None:
            is_open[f.key] = SiteAlert(id=uuid.uuid4(), tenant_id=w.sites[f.site_id].tenant_id, site_id=f.site_id, kind=f.kind, subject=f.subject,
                                       title=f.title, detail=f.detail, since=f.since, opened_at=now, notified_to=[], closed_notified_to=[])
            db.add(is_open[f.key])
            opened += 1
        elif not KINDS[f.kind].moment:
            a.title, a.detail = f.title, f.detail
    so = {f.key for f in states}
    for key, a in is_open.items():
        over = now - a.opened_at > MOMENT if KINDS[a.kind].moment else key not in so
        if over:
            a.closed_at = now
    db.commit()
    return opened


def prune(db: Session, now: datetime) -> int:
    n = db.execute(delete(SiteAlert).where(SiteAlert.closed_at < now - KEPT)).rowcount
    db.commit()
    return n


# ---- telling people ----


def _people(db: Session, tenant_id: uuid.UUID) -> List[Tuple[str, Grant]]:
    return sorted(((p.email.lower(), Grant.from_row(a)) for a, p in db.execute(
        select(Access, Person).join(Person, Person.id == Access.person_id).where(Access.tenant_id == tenant_id)).all() if p.active and p.email),
        key=lambda x: x[0])


def message(site: Site, new: List[SiteAlert], over: List[SiteAlert]) -> Tuple[str, str]:
    if len(new) == 1:
        subject = f"{site.name}: {new[0].title}"
    elif new:
        subject = f"{site.name}: {len(new)} things need someone"
    else:
        subject = f"{site.name}: over now: {over[0].title}" if len(over) == 1 else f"{site.name}: {len(over)} things are over now"
    parts = [f"{a.title}\n{a.detail}" for a in new]
    if over:
        parts.append("Over now:\n" + "\n".join(f"- {a.title} (since {mail.site_time(site.timezone, a.since)})" for a in over))
    return subject[:200], "\n\n".join(parts) + f"\n\n{settings.web_url.rstrip('/')}/overview?site={site.id}\n"


def send_mail(db: Session, send: mail.Sender, now: datetime) -> int:
    """Mail what has not been mailed; returns how many emails went. Each person is recorded as theirs goes, so a mail service that fails partway
    sends nobody the same one twice; what could not go is tried again next pass."""
    by_site: Dict[uuid.UUID, List[SiteAlert]] = {}
    for a in db.execute(select(SiteAlert).where(SiteAlert.notified_at.is_(None) | (SiteAlert.closed_at.is_not(None) & SiteAlert.closed_notified_at.is_(None)))
                        .order_by(SiteAlert.opened_at)).scalars():
        by_site.setdefault(a.site_id, []).append(a)
    sent = 0
    for site_id, alerts in by_site.items():
        site = db.get(Site, site_id)
        if site is None or site.status != "active":                    # a site we no longer serve: nobody to tell
            for a in alerts:
                a.notified_at, a.closed_notified_at = a.notified_at or now, now
            db.commit()
            continue
        new = [a for a in alerts if a.notified_at is None and (now - a.opened_at <= STALE if KINDS[a.kind].moment else a.closed_at is None)]
        over = [a for a in alerts if a.closed_at is not None and a.closed_notified_at is None and not KINDS[a.kind].moment]
        to = mail.for_tenant(db, site.tenant_id, send)                 # the demo organization: logged, never sent
        done = True
        for email, grant in _people(db, site.tenant_id):
            mine = [a for a in new if email not in a.notified_to and access.allowed(grant, KINDS[a.kind].capability, now, site_id)]
            ended = [a for a in over if email in a.notified_to and email not in a.closed_notified_to]
            if not mine and not ended:
                continue
            outcome = mail.attempt(to, email, *message(site, mine, ended))
            if outcome == "off":
                break                                                  # no mail service (or the demo): marked, never sent later
            if outcome == "down":
                return sent                                            # no waiting for it once per person: the loop has removals to retry (ENT-13)
            if outcome == "failed":
                done = False
                break
            sent += outcome == "sent"
            for a in mine:
                a.notified_to = [*a.notified_to, email]
            for a in ended:
                a.closed_notified_to = [*a.closed_notified_to, email]
            db.commit()
        if done:
            for a in alerts:
                a.notified_at = a.notified_at or now
                if a.closed_at is not None:
                    a.closed_notified_at = now
            db.commit()
    return sent


# ---- for the app and the feed ----


def view(a: SiteAlert) -> Dict[str, Any]:
    return {"id": str(a.id), "site_id": str(a.site_id), "kind": a.kind, "severity": KINDS[a.kind].severity, "title": a.title, "detail": a.detail,
            "since": a.since.isoformat(), "subject": a.subject}


def open_alerts(db: Session, tenant_id: uuid.UUID) -> List[SiteAlert]:
    return list(db.execute(select(SiteAlert).where(SiteAlert.tenant_id == tenant_id, SiteAlert.closed_at.is_(None)).order_by(SiteAlert.since)).scalars())
