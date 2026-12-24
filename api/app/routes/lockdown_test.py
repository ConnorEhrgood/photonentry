"""Trying a lockdown on one door before it is signed off (reviews of ENT-1 and ENT-8, 2026-12-23). CRITICAL: it locks a door that nobody has shown yet
that people can leave through.

The sign-off asks whether people can leave during a lockdown, and a lockdown leaves every door alone that is not signed off. So the installer locks
that one door down for a minute (`TEST_S`), from the phone, standing at it:
- **Who:** an admin of the site (they sign the record). **Where:** a door that was never in service. At any other door people may be passing: a
  partner's installer needs the agreement of one of the organization's own admins (`allow`, for an hour); their own admins agree by starting it.
- **Not** where people leave by a button or sensor through the controller: a lockdown would lock them in, and that needs no trying. For a door in
  service its sign-off says how they leave, whatever the request says. Not during a real lockdown, not at a controller that is offline, one at a time at
  a site, and at most `PER_HOUR` an hour at a door.
- **It ends by itself**, at the controller, with this app, the link and the API gone (acap/entry-link/app/doortest.h), as soon as the door opens or
  when its time is up. `end` ends it sooner. If the controller has not said that it is over, the worker releases the door (`release_again`), and
  whoever may lock down is mailed (app/alerts.py).
- **What came of it** is the installer's word (`result`) and what the controller saw, both. Got out: only when the controller saw the door open while it
  was locked down (whoever pushed for a minute and got through when it was over has got out of nothing); the sign-off is filled in with it. Did not get
  out: always believed. The door is not signed off as if it worked, and no lockdown locks it, until a test there succeeds (app/locktests.py `failed`);
  and if a real lockdown holds it at that moment, it is taken out of it.
- **Off by default** (`LOCKDOWN_TESTS`) until the bench has shown on a real controller that it always ends; a simulated one (the demo) can be tried.
- **Tries that are refused** are in the audit trail too, as for the other remote actions.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import commissioning as rules
from app import locktests
from app.config import settings
from app.db import get_db
from app.deps import Ctx, tenant_ctx
from app.link.pgstore import new_command, notify
from app.models import Controller, Door, LinkCommand, Lockdown, LockdownTest, Site, utcnow
from app.routes import lockdown as real
from app.routes.actions import command
from app.routes.commissioning import _door, _newest, _signer
from app.routes.common import log, problem, refusals, site_of

router = APIRouter(prefix="/tenants/{tenant_id}/sites/{site_id}/doors/{door_id}/lockdown-test")
MANAGE, LOCK = "entry.config.manage", "entry.lockdown"
TEST_S = 60
PER_HOUR = 10
ALLOWED_FOR = timedelta(hours=1)
STUCK = "Somebody did not get out during a lockdown test"


class TestIn(BaseModel):
    __test__ = False                 # not a test class, whatever pytest thinks of its name
    exit_path: str                   # how people leave (rules.EXIT_PATHS), as it will be on the sign-off
    at_door: bool = False            # the installer is at the door, and nobody needs to pass for a minute
    way_out: bool = False            # there is another way out, or somebody with the key: the test may show that this one does not work


class ResultIn(BaseModel):
    test_id: uuid.UUID
    got_out: bool


def _latest(db: Session, door: Door) -> Optional[LockdownTest]:
    return db.execute(select(LockdownTest).where(LockdownTest.door_id == door.id).order_by(LockdownTest.started_at.desc()).limit(1)).scalar_one_or_none()


def _allowed_by(ctx: Ctx, door: Door, never: bool, now: datetime) -> Optional[str]:
    """Who agreed to a test at this door ("": nobody has to), or None: somebody still has to."""
    if never:
        return ""
    if ctx.source == "direct":
        return ctx.who.label[:200]
    return door.test_allowed_by if door.test_allowed_until is not None and door.test_allowed_until > now else None


def _switched_on(db: Session, door: Door) -> bool:
    return settings.lockdown_tests or db.get(Controller, door.controller_id).simulated


def view(db: Session, ctx: Ctx, site: Site, door: Door) -> Dict[str, Any]:
    """The door's newest test, and whether another may begin."""
    now = utcnow()
    t = _latest(db, door)
    never = _newest(db, [door.id]).get(door.id) is None
    shown = None
    if t is not None:
        c = db.get(LinkCommand, t.command)
        shown = {**locktests.summary(t), "state": locktests.state(db, t, now), "error": c.error if c.done and not c.ok else "",
                 "by": _signer(t.started_by_label, t.started_by_source), "here": locktests.here(t, door)}
    on = _switched_on(db, door)
    may = on and ctx.can(MANAGE, site.id)
    return {"on": on, "test": shown, "seconds": TEST_S, "in_use": not never, "may_start": may, "needs_consent": may and _allowed_by(ctx, door, never, now) is None,
            "may_allow": may and ctx.source == "direct" and not never,
            "allowed_until": door.test_allowed_until.isoformat() if door.test_allowed_until is not None and door.test_allowed_until > now else None}


@router.get("")
def get_test(site_id: uuid.UUID, door_id: uuid.UUID, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    site = site_of(db, ctx, site_id, "entry.view")
    return view(db, ctx, site, _door(db, site, door_id))


@router.post("/allow", status_code=201)
def allow(site_id: uuid.UUID, door_id: uuid.UUID, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """One of the organization's own admins agrees that a door in use may be tried, by whoever installs there, for an hour."""
    site = site_of(db, ctx, site_id, MANAGE)
    door = _door(db, site, door_id)
    if ctx.source != "direct":
        raise problem({"code": "not_theirs", "detail": "One of the organization's own admins has to agree"}, 403)
    door.test_allowed_until, door.test_allowed_by = utcnow() + ALLOWED_FOR, ctx.who.label[:200]
    log(db, ctx, "door.lockdown_test_allow", site_id=site.id, target_type="door", target_id=door.id, door=door.name)
    db.commit()
    return view(db, ctx, site, door)


@router.post("", status_code=202)
def start(site_id: uuid.UUID, door_id: uuid.UUID, body: TestIn, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    site = site_of(db, ctx, site_id, "entry.view")
    with refusals(ctx, "door.lockdown_test", site_id=site.id, target_type="door", target_id=door_id):
        return _start(site_id, door_id, body, ctx, db)


def _start(site_id: uuid.UUID, door_id: uuid.UUID, body: TestIn, ctx: Ctx, db: Session) -> Dict[str, Any]:
    site = site_of(db, ctx, site_id, MANAGE)
    ctx.need(LOCK, site.id)
    door, now = _door(db, site, door_id), utcnow()
    if not _switched_on(db, door):
        raise problem({"code": "off", "detail": "Trying a lockdown from the app is not switched on yet: it has not been tried on a real controller. Try it by hand"}, 409)
    record = _newest(db, [door.id]).get(door.id)
    if record is not None and rules.status(record.controller_door, record.voided_at is not None, door.controller_door).in_service:
        why = rules.lockdown_block(True, record.exit_path, record.lock_type, record.special_locking, True)
        if why:                                  # a lockdown never locks this door, so there is nothing to try
            raise problem({"code": why, "detail": f"No lockdown locks this door, so there is nothing to try. {rules.LOCKDOWN_BLOCKS[why]}"}, 409)
        if body.exit_path != record.exit_path:
            raise problem({"code": "not_as_recorded", "detail": "Its sign-off says that people leave another way. If that has changed, the door needs commissioning again"}, 409)
    if body.exit_path == "controller":
        raise problem({"code": "exit_controller", "detail": "People leave this door by a button or sensor through the controller: a lockdown would lock them in. "
                                                              "Wire it to cut the lock's power directly first"})
    if body.exit_path not in rules.EXIT_PATHS:
        raise problem({"code": "exit_unknown", "detail": "Say how people leave through this door first"})
    if not (body.at_door and body.way_out):
        raise problem({"code": "not_ready", "detail": "Be at the door, with nobody else who needs it, and with another way out or somebody with the key"})
    allowed = _allowed_by(ctx, door, record is None, now)
    if allowed is None:
        raise problem({"code": "needs_consent", "detail": "People may be using this door: one of the organization's own admins has to agree to a test first"}, 409)
    if locktests.open_tests(db, site.id, now):
        raise problem({"code": "test_running", "detail": "A lockdown test at this site is not over yet"}, 409)
    if real._active(db, site.id) is not None or real.holds(db, site.id, {str(door.id)}):
        raise problem({"code": "locked_down", "detail": "There is a lockdown at this site, or this door has not confirmed that one ended: no test now"}, 409)
    if db.execute(select(func.count()).select_from(LockdownTest).where(LockdownTest.door_id == door.id, LockdownTest.started_at > now - timedelta(hours=1))).scalar_one() >= PER_HOUR:
        raise problem({"code": "too_many", "detail": f"{PER_HOUR} tests at this door within an hour: wait a while"}, 429)
    c = db.get(Controller, door.controller_id)
    if c.last_seen is None or now - c.last_seen > real.SILENT:
        raise problem({"code": "offline", "detail": "This door's controller is offline"}, 409)
    cmd = command(db, ctx, door, "lockdown_test", TEST_S)
    db.add(LockdownTest(id=uuid.uuid4(), tenant_id=ctx.tenant_id, site_id=site.id, door_id=door.id, controller_id=door.controller_id, controller_door=door.controller_door,
                        exit_path=body.exit_path, seconds=TEST_S, allowed_by=allowed, command=cmd["id"], started_by=ctx.who.id,
                        started_by_label=ctx.who.label[:200], started_by_source=ctx.source, started_at=now))
    log(db, ctx, "door.lockdown_test", site_id=site.id, target_type="door", target_id=door.id, door=door.name, seconds=TEST_S, **({"allowed_by": allowed} if allowed else {}))
    db.commit()
    return view(db, ctx, site, door)


def _end(db: Session, ctx: Ctx, door: Door, t: LockdownTest) -> None:
    lk = real._active(db, door.site_id)
    if lk is not None and str(door.id) in lk.door_ids:
        raise problem({"code": "locked_down", "detail": "A real lockdown began at this door meanwhile: it ended the test"}, 409)
    t.end_command = command(db, ctx, door, "lockdown_release")["id"]


@router.post("/end", status_code=202)
def end(site_id: uuid.UUID, door_id: uuid.UUID, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """End it now, as often as somebody asks: whoever may end a lockdown."""
    site = site_of(db, ctx, site_id, "entry.view")
    with refusals(ctx, "door.lockdown_test_end", site_id=site.id, target_type="door", target_id=door_id):
        return _end_now(site_id, door_id, ctx, db)


def _end_now(site_id: uuid.UUID, door_id: uuid.UUID, ctx: Ctx, db: Session) -> Dict[str, Any]:
    site = site_of(db, ctx, site_id, LOCK)
    door = _door(db, site, door_id)
    t = _latest(db, door)
    if t is None or locktests.state(db, t, utcnow()) not in locktests.OPEN:
        raise problem({"code": "not_running", "detail": "No lockdown test is on at this door"}, 409)
    _end(db, ctx, door, t)
    log(db, ctx, "door.lockdown_test_end", site_id=site.id, target_type="door", target_id=door.id, door=door.name)
    db.commit()
    return view(db, ctx, site, door)


@router.post("/result")
def result(site_id: uuid.UUID, door_id: uuid.UUID, body: ResultIn, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    site = site_of(db, ctx, site_id, MANAGE)
    door = _door(db, site, door_id)
    t = _latest(db, door)
    now = utcnow()
    if t is None or t.id != body.test_id or t.got_out is not None:
        raise problem({"code": "not_this_test", "detail": "That is not this door's newest test, or somebody answered already"}, 409)
    state = locktests.state(db, t, now)
    if state not in ("running", "ended", "not_confirmed"):
        raise problem({"code": "not_tried", "detail": "The door was not locked down: there is nothing to say about it"}, 409)
    if body.got_out:
        cut = locktests.summary(t)["cut_short"]
        if state != "ended" or cut:
            raise problem({"code": "not_tried", "detail": f"This test says nothing: {cut}. Try it again" if cut else "The test is not over yet"}, 409)
        if t.opened_after_s is None:             # it opened afterward, or somebody else opened it, or its contact does not work
            raise problem({"code": "not_seen", "detail": "The controller did not see the door open while it was locked down, so this shows nothing. Check the door "
                                                          "contact, and try it again"}, 409)
    else:
        lk = real._active(db, site.id)
        if lk is not None and str(door.id) in lk.door_ids:
            real.take_out(db, ctx, lk, [str(door.id)], STUCK)           # a lockdown that began meanwhile holds a door that people cannot leave through
        elif state != "ended":                   # somebody is stuck: now, not when the minute is over (and the answer counts if nothing can be sent now)
            t.end_command = real._send(db, ctx, door, "lockdown_release")["id"] or t.end_command
    t.got_out, t.answered_at, t.answered_by_label = body.got_out, now, _signer(ctx.who.label, ctx.source)[:200]
    log(db, ctx, "door.lockdown_test_result", site_id=site.id, target_type="door", target_id=door.id, door=door.name, got_out=body.got_out,
        **({"opened_after_s": t.opened_after_s} if t.opened_after_s is not None else {}))
    db.commit()
    return view(db, ctx, site, door)


def release_again(db: Session, now: datetime) -> int:
    """The worker (system session): a test whose time is over, and whose controller has not said that it ended, is released like a lockdown, until the
    door confirms it. The controller has ended it by itself long before; this is for the case that all of that failed. Returns how many were sent."""
    sent = 0
    for t in locktests.settle(db, now):
        if any(str(t.door_id) in lk.door_ids for lk in db.execute(select(Lockdown).where(Lockdown.site_id == t.site_id, Lockdown.ended_at.is_(None))).scalars()):
            continue                             # a real one began: its own release will do
        last = db.get(LinkCommand, t.end_command) if t.end_command else None
        if last is not None and (not real._wait_over(db, last, t.started_at, now) if last.done else last.expires_at > now):
            continue
        ctl = db.get(Controller, t.controller_id)
        if ctl.state != "claimed" or ctl.last_seen is None or now - ctl.last_seen > real.SILENT:
            continue
        cmd = new_command("lockdown_release", t.controller_door, real.RESENT_BY, now)
        db.add(LinkCommand(id=cmd.id, tenant_id=t.tenant_id, site_id=t.site_id, controller_id=ctl.id, kind=cmd.kind, door=cmd.door, actor=real.RESENT_BY,
                           actor_person_id=t.started_by, expires_at=cmd.expires_at, created_at=now))
        notify(db, ctl.id)
        t.end_command = cmd.id
        sent += 1
    db.commit()
    return sent
