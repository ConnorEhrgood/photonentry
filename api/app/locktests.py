"""The lockdown somebody tries on one door before it is signed off (app/routes/lockdown_test.py), as everything else sees it (CRITICAL: it decides
whether a door that failed is ever locked down, and whether the app says that a test is over when it is not).

`entry-link` ends a test by itself, whatever happens to the cloud (acap/entry-link/app/doortest.h), and says how in an event (`note_end`). Until
that arrives, the app says `running`, and after its time `not_confirmed`: never that it is over.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Set

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.link.protocol import Event
from app.models import Controller, Door, LinkCommand, LockdownTest, utcnow

ENDED = "PhotonEntry/LockdownTest/Ended"
DELIVERY_S = 15                              # app/link/store.py COMMAND_TTL_S: it begins within this, or not at all
LATE_S = 15                                  # how much later than its time the controller's own ends come, and the news of it
MAY_HOLD = "the door may be locked down"       # entry-link's words when the controller stopped answering while a test began (doortest.c)
OPEN = ("waiting", "running", "not_confirmed")
# How a test ended when nobody at the door did it: whoever got out then has not tried a lockdown.
NEVER_BEGAN = ("refused", "not_delivered")
CUT_SHORT = {"released": "the door left the lockdown before its time was up", "restart": "the controller's app was started again",
             "app_stopped": "the controller's app was stopped", "settings": "new settings arrived at the controller",
             "lockdown": "a real lockdown began, which took the door over",
             "gone": "its controller went out of service"}


def note_end(db: Session, controller_id: uuid.UUID, e: Event, now: datetime) -> None:
    """The controller's word that a test is over (app/link/pgstore.py calls it for each such event)."""
    t = db.execute(select(LockdownTest).where(LockdownTest.command == e.data.get("Test", ""), LockdownTest.controller_id == controller_id)).scalar_one_or_none()
    if t is None:
        return
    after = e.data.get("OpenedAfter", "")
    t.ended_at, t.ended_why = now, e.data.get("Why", "")[:20]
    t.opened_after_s = int(after) if after.isdigit() and len(after) < 6 else None


def ends_by(t: LockdownTest) -> datetime:
    """When it is over at the latest, wherever it was asked to begin."""
    return t.started_at + timedelta(seconds=DELIVERY_S + t.seconds + LATE_S)


def state(db: Session, t: LockdownTest, now: datetime) -> str:
    """`waiting` (on its way), `running`, `ended`, `refused` (the controller did not begin it), `not_delivered`, or `not_confirmed`: its time is over and
    the controller has not said so."""
    if t.ended_at is not None:
        return t.ended_why if t.ended_why in NEVER_BEGAN else "ended"
    c = db.get(LinkCommand, t.command)
    if c.done and not c.ok and MAY_HOLD not in c.error:
        return "refused"
    end = db.get(LinkCommand, t.end_command) if t.end_command else None
    if end is not None and end.ok:
        return "ended"
    if c.delivered_at is None and c.expires_at <= now:
        return "not_delivered"
    if now > ends_by(t) or c.ok is False:
        return "not_confirmed"
    return "running" if c.done else "waiting"


def open_tests(db: Session, site_id: Optional[uuid.UUID] = None, now: Optional[datetime] = None) -> List[LockdownTest]:
    """The tests that may still hold a door, at one site or at all of them."""
    q = select(LockdownTest).where(LockdownTest.ended_at.is_(None))
    rows = db.execute(q.where(LockdownTest.site_id == site_id) if site_id is not None else q).scalars()
    return [t for t in rows if state(db, t, now or utcnow()) in OPEN]


def settle(db: Session, now: datetime) -> List[LockdownTest]:
    """The worker: note what became of every test that is over by other signs than the controller's word, and return those that may still hold a door."""
    waiting = []
    for t in db.execute(select(LockdownTest).where(LockdownTest.ended_at.is_(None))).scalars().all():
        s, ctl = state(db, t, now), db.get(Controller, t.controller_id)
        if s in NEVER_BEGAN:
            t.ended_at, t.ended_why = now, s
        elif s == "ended":                       # the release for it was confirmed
            t.ended_at, t.ended_why = now, "stopped"
        elif s == "not_confirmed" and (ctl is None or ctl.state == "disabled" or db.get(Door, t.door_id) is None):
            t.ended_at, t.ended_why = now, "gone"
        elif s == "not_confirmed":
            waiting.append(t)
    return waiting


def newest_answers(db: Session, doors: Iterable[Door]) -> Dict[uuid.UUID, LockdownTest]:
    """Per door, the newest test that somebody said the result of."""
    rows = db.execute(select(LockdownTest).where(LockdownTest.door_id.in_([d.id for d in doors]), LockdownTest.got_out.is_not(None)).order_by(LockdownTest.answered_at))
    return {t.door_id: t for t in rows.scalars()}


def here(t: LockdownTest, door: Door) -> bool:
    """Whether the door is still at the controller, and at the controller's door, where the test was made."""
    return (t.controller_id, t.controller_door) == (door.controller_id, door.controller_door)


def failed(db: Session, doors: Iterable[Door]) -> Set[uuid.UUID]:
    """The doors that somebody did not get out of at the last test: no lockdown locks them, and they are not signed off as if it worked. A new controller
    does not change that: whatever held the person back may be the door's. Only a test that somebody gets out of does."""
    return {door_id for door_id, t in newest_answers(db, doors).items() if not t.got_out}


def during(db: Session, door_id: uuid.UUID, at: datetime) -> bool:
    """Whether a test was on at the door then: a door that opens during one says "forced open", and that is what was wanted."""
    return any(t.started_at - timedelta(seconds=LATE_S) <= at <= (t.ended_at or ends_by(t)) + timedelta(seconds=LATE_S) for t in db.execute(
        select(LockdownTest).where(LockdownTest.door_id == door_id, LockdownTest.started_at > at - timedelta(hours=1))).scalars())


def how(t: LockdownTest, when: str) -> str:
    """The line the sign-off keeps."""
    return f"Tried {when} with a lockdown test of {t.seconds} s: {t.answered_by_label} got out; the door opened {t.opened_after_s} s into it"[:200]


def summary(t: LockdownTest) -> Dict[str, Any]:
    return {"id": str(t.id), "door_id": str(t.door_id), "exit_path": t.exit_path, "seconds": t.seconds, "why": t.ended_why, "opened_after_s": t.opened_after_s, "got_out": t.got_out,
            "started_at": t.started_at.isoformat(), "ends_by": ends_by(t).isoformat(), "cut_short": CUT_SHORT.get(t.ended_why, "") if t.opened_after_s is None else ""}
