"""A site's lockdown (ARCHITECTURE §9.6, decision 17), as a record: its scope, its reason, who started it and from where, each door's command,
and who ended it and why.

- **Start** (operators and up, `entry.lockdown`): the whole site or some doors, with a reason. One command per door to its controller
  (`tdc:LockDownDoor`): the controller holds the lockdown itself, with the cloud away, and ignores credentials, unlock schedules and remote
  unlocks until it is released. One lockdown at a time per site; starting one while one is on adds the doors that are not in it yet.
- **Leaving is always possible** (audit 2026-12-22, ENT-1): a locked-down controller also ignores an exit button or sensor that works through
  it. So only doors whose sign-off shows that people can leave without the controller are locked down (`rules.lockdown_block`). The others are
  left as they are and listed as `skipped`, with why; when none is left, the lockdown is refused.
- **One door out, and in again** (`release_doors`; the same capability, with a reason): somebody is stuck, or the police need one door. The door
  moves to `released` with who and why, is released at its controller, and the lockdown goes on at the others. Naming it in a new start puts it
  back; a start of "every door" never does, because somebody had a reason. The last door may be released too: a release is never refused.
- **End** (the same capability), with a reason: the same doors released.
- **Everyone at the site sees it** (the app's banner), and it is in the audit trail.
- The fire release is hardware and not PhotonEntry's (ARCHITECTURE §7.1).
- **A lockdown is a state, not a one-shot command** (audit 2026-11-17, ENT-A-5): a command lives five minutes, so the worker sends a door's
  lockdown again while the lockdown is active and the door has not confirmed it (its controller was offline, out of service, or refused it),
  and sends its release again until the door confirms that (`resend`). After a refusal it waits longer each time (`REFUSED_WAIT`). Until then the
  lockdown shows as `releasing` and stays on the banner. A door cannot be removed during a lockdown, or before it confirmed its release, and
  remote unlocks of a locked-down door need the emergency override (app/routes/actions.py).
- **What the app says is what the controller said, and when** (`view`): `offline_since` is with every door whose controller is away, because its
  answer is from before; a door that its own events show in another mode has left the lockdown by itself or at the controller's own page (`left`).
  That is reported and not undone: somebody at the door may have needed to get out.
- **A sign-off that changes during a lockdown counts at once** for a door that has not confirmed yet: it is not sent to a door that people might
  not be able to leave through (any more), which is then listed as `skipped`.

Responders who keep working during a lockdown, and a wired panic input on the controller, wait for the bench: Axis documents neither on the
VAPIX track (sim/reference/AXIS-LOCKDOWN.md).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import commissioning as rules
from app import locktests
from app.config import settings
from app.db import get_db
from app.deps import Ctx, require_somewhere, tenant_ctx
from app.link.pgstore import new_command, notify
from app.models import Controller, Door, DoorState, LinkCommand, Lockdown, Site, utcnow
from app.routes.actions import command
from app.routes.commissioning import _newest
from app.routes.common import log, problem, refusals, site_of
from app.routes.tenants import PARTNER_LABEL

router = APIRouter(prefix="/tenants/{tenant_id}")
LOCK = "entry.lockdown"
RELEASE_FOR = timedelta(days=90)         # a release is sent again for this long at most (the banner shows it until then)
SILENT = timedelta(minutes=2)            # to a controller not heard from for this long no release is sent: it goes when the controller is back
RESENT_BY = "PhotonEntry (sent again)"
LEFT_AFTER = timedelta(seconds=30)       # past a door's access time: its mode is not only on its way back from an emergency opening
REFUSED_WAIT = (15, 30, 60, 120, 300)    # seconds after the 1st, 2nd ... refusal by the controller, then every five minutes (audit ENT-7)


class LockdownIn(BaseModel):
    on: bool
    reason: str = Field(min_length=1, max_length=200)
    door_ids: Optional[List[uuid.UUID]] = Field(default=None, min_length=1)      # none: every door of the site

    @field_validator("reason")
    @classmethod
    def _said(cls, v: str) -> str:
        return said(v)


class ReleaseIn(BaseModel):
    """A call of its own, not `on: false` with doors: an API from before this would end the whole lockdown."""
    door_ids: List[uuid.UUID] = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=200)

    @field_validator("reason")
    @classmethod
    def _said(cls, v: str) -> str:
        return said(v)


def said(v: str) -> str:
    v = " ".join(v.split())
    if not v:
        raise ValueError("say why")
    return v


def _who(label: str, source: str) -> str:
    return PARTNER_LABEL if source in ("partner", "platform") else label


def _offline_since(c: Optional[Controller], now: datetime) -> Optional[str]:
    """Since when the door's controller is away: what it said about the door is from before then. None: it is there."""
    if c is None or c.last_seen is None or now - c.last_seen <= SILENT:
        return None
    return c.last_seen.isoformat()


def _left(d: Door, c: Optional[Controller], start: LinkCommand, mode: Optional[DoorState], now: datetime) -> bool:
    """Whether a door that confirmed its lockdown is in another mode since, by its own events. Their times are by the controller's clock."""
    if mode is None or mode.data.get("State") == "LockedDown":
        return False
    ahead = ((c.health or {}) if c is not None else {}).get("clock_ahead_s")
    at = mode.occurred_at - timedelta(seconds=ahead if isinstance(ahead, int) else 0)
    return start.created_at < at <= now - LEFT_AFTER - timedelta(seconds=d.access_time_s)


def view(db: Session, lk: Lockdown) -> Dict[str, Any]:
    """The lockdown with each door's state: `sent` (not confirmed yet), `done`, `failed` (the controller refused: see `error`), `expired`,
    `not_sent` (its controller is out of service), `left` (it was locked down, and is not any more: `_left`); and `offline_since`."""
    doors = {str(d.id): d for d in db.execute(select(Door).where(Door.site_id == lk.site_id)).scalars()}
    ids = [c for c in lk.start_commands + lk.end_commands + [x[k] for x in lk.released for k in ("start", "command")] if c]
    cmds = {c.id: c for c in db.execute(select(LinkCommand).where(LinkCommand.id.in_(ids))).scalars()} if ids else {}
    controllers = {c.id: c for c in db.execute(select(Controller).where(Controller.site_id == lk.site_id)).scalars()}
    modes = {(m.controller_id, m.door): m for m in db.execute(select(DoorState).where(
        DoorState.site_id == lk.site_id, DoorState.topic == "Door/State/DoorMode")).scalars()} if lk.ended_at is None else {}
    now = utcnow()

    def state(door_id: str, cid: str) -> Dict[str, Any]:
        d = doors.get(door_id)
        ctl = controllers.get(d.controller_id) if d is not None else None
        out = {"door_id": door_id, "door": d.name if d is not None else "(removed)", "error": "", "offline_since": _offline_since(ctl, now)}
        if not cid:
            return {**out, "state": "not_sent", "error": "Its controller is not in service"}
        c = cmds.get(cid)
        if c is None:
            return {**out, "state": "sent"}
        if c.done:
            gone = c.ok and d is not None and _left(d, ctl, c, modes.get((d.controller_id, d.controller_door)), now)
            return {**out, "state": "left" if gone else "done" if c.ok else "failed", "error": c.error}
        return {**out, "state": "expired" if c.expires_at <= now else "sent"}

    ending = bool(lk.end_commands)
    by_door = dict(zip(lk.door_ids, lk.end_commands if ending else lk.start_commands))
    site = db.get(Site, lk.site_id)
    door_states = [state(d, by_door.get(d, "")) for d in lk.door_ids]
    # Taken out while it was on. `was_locked_down`: the door had confirmed it, so until it confirms the release it is locked down still.
    released = [{**state(x["door_id"], x["command"]), "reason": x["reason"], "at": x["at"], "by": _who(x["by_label"], x["by_source"]),
                 "was_locked_down": bool(x["start"] in cmds and cmds[x["start"]].ok)} for x in lk.released]
    left = {s["door_id"] for s in lk.skipped} - {d["door_id"] for d in door_states if d["state"] == "done"}
    if lk.ended_at is None:                    # left alone since (its sign-off changed before it confirmed): only in `skipped`
        door_states = [d for d in door_states if d["door_id"] not in left]
    out_of_service = {str(d.id) for d in doors.values() if d.controller_id in controllers and controllers[d.controller_id].state == "disabled"}
    return {
        "id": str(lk.id), "site_id": str(lk.site_id), "site": site.name if site else "", "whole_site": lk.whole_site, "reason": lk.reason,
        "source": lk.source, "started_by": _who(lk.started_by_label, lk.started_by_source), "started_at": lk.started_at.isoformat(),
        "active": lk.ended_at is None, "ended_at": lk.ended_at.isoformat() if lk.ended_at else None,
        "ended_by": _who(lk.ended_by_label, lk.ended_by_source) if lk.ended_at else None, "end_reason": lk.end_reason or None,
        # Ended, but a door has not confirmed its release yet: it may still be locked down at the controller (unless that is out of service, and
        # so has nothing of ours any more).
        "releasing": lk.ended_at is not None and any(d["state"] != "done" and d["door"] != "(removed)" and d["door_id"] not in out_of_service
                                                     for d in door_states + released),
        "doors": door_states,
        "released": released,
        # Asked for, but not locked down: the operator must know, and send someone.
        "skipped": [{"door_id": s["door_id"], "door": doors[s["door_id"]].name if s["door_id"] in doors else "(removed)", "why": s["why"],
                     "detail": rules.LOCKDOWN_BLOCKS[s["why"]]} for s in lk.skipped if s["door_id"] in left],
    }


def holds(db: Session, site_id: uuid.UUID, door_ids: Set[str], releasing: bool = True) -> bool:
    """Whether one of these doors is locked down; or, with `releasing`, was and has not confirmed its release: something still has to reach it. A
    lockdown test counts as well."""
    if releasing and any(str(t.door_id) in door_ids for t in locktests.open_tests(db, site_id)):
        return True
    since = utcnow() - RELEASE_FOR
    for lk in db.execute(select(Lockdown).where(Lockdown.site_id == site_id, (Lockdown.ended_at.is_(None)) | (Lockdown.ended_at > since))).scalars():
        if lk.ended_at is None and door_ids & set(lk.door_ids):
            return True
        if releasing:
            v = view(db, lk)
            if any(d["door_id"] in door_ids and d["state"] != "done" for d in v["released"] + (v["doors"] if lk.ended_at is not None else [])):
                return True
    return False


def _split(db: Session, doors: List[Door]) -> Tuple[List[Door], List[Dict[str, str]]]:
    """The doors a lockdown may lock, and the ones it must leave alone, each with why (rules.LOCKDOWN_BLOCKS)."""
    records, failed = _newest(db, [d.id for d in doors]), locktests.failed(db, doors)
    lock: List[Door] = []
    skipped: List[Dict[str, str]] = []
    for d in doors:
        c = records.get(d.id)
        in_service = c is not None and rules.status(c.controller_door, c.voided_at is not None, d.controller_door).in_service
        why = rules.lockdown_block(in_service, c.exit_path if c else "", c.lock_type if c else "", c.special_locking if c else "",
                                   settings.lockdown_maglocks, d.id in failed)
        if why:
            skipped.append({"door_id": str(d.id), "why": why})
        else:
            lock.append(d)
    return lock, skipped


def _send(db: Session, ctx: Ctx, door: Door, kind: str) -> Dict[str, Any]:
    """A lockdown never fails as a whole: a door whose controller is out of service is reported (its id ""), the others still lock down."""
    try:
        return command(db, ctx, door, kind)
    except HTTPException:
        return {"id": "", "door_id": str(door.id), "kind": kind, "expires_at": None}


def _active(db: Session, site_id: uuid.UUID) -> Optional[Lockdown]:
    return db.execute(select(Lockdown).where(Lockdown.site_id == site_id, Lockdown.ended_at.is_(None)).with_for_update()).scalar_one_or_none()


@router.post("/sites/{site_id}/lockdown", status_code=202)
def lockdown(site_id: uuid.UUID, body: LockdownIn, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    site = site_of(db, ctx, site_id, "entry.view")
    with refusals(ctx, "site.lockdown" if body.on else "site.lockdown_end", site_id=site.id, target_type="site", target_id=site.id, reason=body.reason,
                  **({"doors": [str(d) for d in body.door_ids]} if body.door_ids is not None else {})):
        return _lockdown(site_id, body, ctx, db)


def _lockdown(site_id: uuid.UUID, body: LockdownIn, ctx: Ctx, db: Session) -> Dict[str, Any]:
    site = site_of(db, ctx, site_id, LOCK)
    site_name = site.name
    active = _active(db, site.id)
    now = utcnow()                             # before the commands: `_wait_over` counts those since the lockdown began or ended
    if not body.on:
        if active is None:
            raise problem({"code": "not_locked_down", "detail": f"{site.name} is not locked down"}, 409)
        doors = {str(d.id): d for d in db.execute(select(Door).where(Door.site_id == site.id)).scalars()}
        cmds = [_send(db, ctx, doors[d], "lockdown_release") if d in doors else {"id": "", "door_id": d, "kind": "lockdown_release", "expires_at": None}
                for d in active.door_ids]
        active.ended_at, active.ended_by, active.ended_by_label, active.ended_by_source = now, ctx.who.id, ctx.who.label[:200], ctx.source
        active.end_reason, active.end_commands = body.reason, [c["id"] for c in cmds]
        log(db, ctx, "site.lockdown_end", site_id=site.id, target_type="site", target_id=site.id, reason=body.reason, lockdown=str(active.id))
        db.commit()
        return {"lockdown": view(db, active), "commands": cmds}
    doors = db.execute(select(Door).where(Door.site_id == site.id).order_by(Door.name)).scalars().all()
    if body.door_ids is not None:
        wanted = set(body.door_ids)
        doors = [d for d in doors if d.id in wanted]
        if len(doors) != len(wanted):
            raise problem({"code": "no_such_door", "detail": "A door is not this site's"})
    if not doors:
        raise problem({"code": "no_doors", "detail": f"{site.name} has no doors to lock down"})
    if active is not None:
        v = view(db, active)
        again = {s["door_id"] for s in active.skipped} | {x["door_id"] for x in v["doors"] if x["state"] == "left"}
        out = {x["door_id"] for x in active.released} if body.door_ids is None else set()          # those go back only by name
        doors = [d for d in doors if (str(d.id) not in active.door_ids or str(d.id) in again) and str(d.id) not in out]
        if not doors:
            raise problem({"code": "already_locked_down", "detail": f"{site.name} is already locked down: end that lockdown first"}, 409)
    names = {str(d.id): d.name for d in doors}
    doors, skipped = _split(db, doors)
    if not doors:
        why = "; ".join(f"{names[s['door_id']]}: {rules.LOCKDOWN_BLOCKS[s['why']]}" for s in skipped)
        raise problem({"code": "cannot_lock_down", "detail": "Not locked down: people might not be able to leave. " + why,
                       "skipped": [{**s, "door": names[s["door_id"]], "detail": rules.LOCKDOWN_BLOCKS[s["why"]]} for s in skipped]}, 409)
    cmds = [_send(db, ctx, d, "lockdown") for d in doors]
    if active is not None:
        added = [str(d.id) for d in doors]
        sent = {**dict(zip(active.door_ids, active.start_commands)), **dict(zip(added, (c["id"] for c in cmds)))}
        active.door_ids, active.start_commands = list(sent), list(sent.values())
        active.skipped = [s for s in active.skipped if s["door_id"] not in names] + skipped
        back = [x["door_id"] for x in active.released if x["door_id"] in added]
        active.released = [x for x in active.released if x["door_id"] not in added]
        active.whole_site = active.whole_site or body.door_ids is None
        log(db, ctx, "site.lockdown_add", site_id=site.id, target_type="site", target_id=site.id, reason=body.reason, lockdown=str(active.id), doors=added,
            **({"back": back} if back else {}))
        db.commit()
        return {"lockdown": view(db, active), "commands": cmds}
    lk = Lockdown(id=uuid.uuid4(), tenant_id=ctx.tenant_id, site_id=site.id, door_ids=[str(d.id) for d in doors], skipped=skipped,
                  whole_site=body.door_ids is None,
                  reason=body.reason, source="app", started_by=ctx.who.id, started_by_label=ctx.who.label[:200], started_by_source=ctx.source,
                  started_at=now, start_commands=[c["id"] for c in cmds])
    db.add(lk)
    try:
        db.flush()
    except IntegrityError:                     # another lockdown started at this site a moment ago: its commands stand, these are dropped
        name = site_name
        db.rollback()
        raise problem({"code": "already_locked_down", "detail": f"{name} is already locked down"}, 409)
    log(db, ctx, "site.lockdown", site_id=site.id, target_type="site", target_id=site.id, reason=body.reason, lockdown=str(lk.id),
        doors=[str(d.id) for d in doors], **({"skipped": skipped} if skipped else {}))
    db.commit()
    return {"lockdown": view(db, lk), "commands": cmds}


@router.post("/sites/{site_id}/lockdown/release", status_code=202)
def release_doors(site_id: uuid.UUID, body: ReleaseIn, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Take some doors out of the lockdown that is on. A door that is out already is left as it is: its release is sent again by itself."""
    site = site_of(db, ctx, site_id, "entry.view")
    with refusals(ctx, "door.lockdown_release", site_id=site.id, target_type="site", target_id=site.id, reason=body.reason, doors=[str(d) for d in body.door_ids]):
        return _release_doors(site_id, body, ctx, db)


def _release_doors(site_id: uuid.UUID, body: ReleaseIn, ctx: Ctx, db: Session) -> Dict[str, Any]:
    site = site_of(db, ctx, site_id, LOCK)
    active = _active(db, site.id)
    if active is None:
        raise problem({"code": "not_locked_down", "detail": f"{site.name} is not locked down"}, 409)
    start = dict(zip(active.door_ids, active.start_commands))
    wanted = [d for d in dict.fromkeys(str(x) for x in body.door_ids)]
    if any(d not in start and d not in {x["door_id"] for x in active.released} for d in wanted):
        raise problem({"code": "not_in_lockdown", "detail": "A door is not in this lockdown"}, 409)
    wanted = [d for d in wanted if d in start]
    if not wanted:
        raise problem({"code": "already_released", "detail": "Released already"}, 409)
    cmds = take_out(db, ctx, active, wanted, body.reason)
    db.commit()
    return {"lockdown": view(db, active), "commands": cmds}


def take_out(db: Session, ctx: Ctx, active: Lockdown, wanted: List[str], reason: str) -> List[Dict[str, Any]]:
    """Release these doors of a lockdown that is on (`wanted`: all of them in it). The caller commits."""
    start = dict(zip(active.door_ids, active.start_commands))
    doors = {str(d.id): d for d in db.execute(select(Door).where(Door.site_id == active.site_id)).scalars()}      # a door in a lockdown cannot be removed
    now = utcnow()
    cmds = [_send(db, ctx, doors[d], "lockdown_release") for d in wanted]
    active.released = active.released + [
        {"door_id": d, "start": start[d], "command": c["id"], "at": now.isoformat(), "by": str(ctx.who.id), "by_label": ctx.who.label[:200],
         "by_source": ctx.source, "reason": reason} for d, c in zip(wanted, cmds)]
    active.door_ids, active.start_commands = [d for d in start if d not in wanted], [c for d, c in start.items() if d not in wanted]
    active.skipped = [s for s in active.skipped if s["door_id"] not in wanted]
    for d in wanted:                           # one entry per door: the audit trail and the door's page name it
        log(db, ctx, "door.lockdown_release", site_id=active.site_id, target_type="door", target_id=d, door=doors[d].name, reason=reason, lockdown=str(active.id))
    return cmds


@router.get("/sites/{site_id}/lockdowns")
def site_lockdowns(site_id: uuid.UUID, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    """The site's lockdowns, newest first (the active one, if any, first of all)."""
    site = site_of(db, ctx, site_id, "entry.view")
    rows = db.execute(select(Lockdown).where(Lockdown.site_id == site.id).order_by(Lockdown.started_at.desc()).limit(20)).scalars().all()
    return [view(db, lk) for lk in rows]


@router.get("/lockdowns/active")
def active_lockdowns(ctx: Ctx = Depends(require_somewhere("entry.view")), db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    """Every site of the organization this person reaches that is locked down now, or whose lockdown ended but is not released at every door
    yet (`releasing`): the app's banner on every page."""
    since = utcnow() - RELEASE_FOR
    rows = db.execute(select(Lockdown).where(Lockdown.tenant_id == ctx.tenant_id, (Lockdown.ended_at.is_(None)) | (Lockdown.ended_at > since))
                      .order_by(Lockdown.started_at)).scalars().all()
    views = [view(db, lk) for lk in rows if ctx.can("entry.view", lk.site_id)]
    return [v for v in views if v["active"] or v["releasing"]]


def _wait_over(db: Session, c: LinkCommand, since: datetime, now: datetime) -> bool:
    """The controller refused `c`: has the wait after that many refusals (since the lockdown began, or ended) passed?"""
    tries = db.execute(select(func.count()).select_from(LinkCommand).where(LinkCommand.controller_id == c.controller_id, LinkCommand.door == c.door,
                                                                           LinkCommand.kind == c.kind, LinkCommand.created_at >= since)).scalar_one()
    return now >= c.created_at + timedelta(seconds=REFUSED_WAIT[min(max(tries, 1), len(REFUSED_WAIT)) - 1])


def _again(db: Session, lk: Lockdown, door_ids: List[str], sent: List[str], kind: str, since: datetime, by: Optional[uuid.UUID], now: datetime,
           newer: Dict[str, str]) -> Tuple[List[str], int]:
    """`sent` (one command for each of `door_ids`) with a new command for each door whose last one was never sent, expired unconfirmed or was
    refused, where its controller is in service now; and how many are new. `newer`: the doors that a newer lockdown has, with the release it sent
    them ("": it is still on), which then counts for this one too."""
    doors = {str(d.id): d for d in db.execute(select(Door).where(Door.site_id == lk.site_id)).scalars()}
    cmds = {c.id: c for c in db.execute(select(LinkCommand).where(LinkCommand.id.in_([c for c in sent if c]))).scalars()}
    out, n = list(sent) + [""] * (len(door_ids) - len(sent)), 0
    for i, door_id in enumerate(door_ids):
        door, cid = doors.get(door_id), out[i]
        c = cmds.get(cid)
        if door is None or (cid and (c is None or c.ok)):
            continue                                   # removed, or confirmed
        if door_id in newer:
            out[i] = newer[door_id] or cid
            continue
        if c is not None and (not _wait_over(db, c, since, now) if c.done else c.expires_at > now):
            continue                                   # refused a moment ago, or still on its way
        ctl = db.get(Controller, door.controller_id)
        if ctl is None or ctl.state != "claimed":
            continue
        if kind == "lockdown":
            left = _split(db, [door])[1]               # signed off otherwise since: people might not be able to leave
            lk.skipped = [s for s in lk.skipped if s["door_id"] != door_id] + left
            if left:
                continue
        elif ctl.last_seen is None or now - ctl.last_seen > SILENT:
            continue
        cmd = new_command(kind, door.controller_door, RESENT_BY, now)
        db.add(LinkCommand(id=cmd.id, tenant_id=lk.tenant_id, site_id=lk.site_id, controller_id=ctl.id, kind=kind, door=door.controller_door,
                           actor=RESENT_BY, actor_person_id=by, expires_at=cmd.expires_at, created_at=now))
        notify(db, ctl.id)
        out[i] = cmd.id
        n += 1
    return out, n


def _released_again(db: Session, lk: Lockdown, now: datetime, newer: Dict[str, str]) -> int:
    """The same for the doors that were released while the lockdown was on."""
    out, n = [], 0
    for x in lk.released:
        (command_id,), one = _again(db, lk, [x["door_id"]], [x["command"]], "lockdown_release", datetime.fromisoformat(x["at"]), uuid.UUID(x["by"]), now, newer)
        out.append({**x, "command": command_id})
        n += one
    if out != lk.released:
        lk.released = out
    return n


def resend(db: Session, now: datetime) -> int:
    """The worker (system session): an active lockdown is sent again to every door that has not confirmed it, and a lockdown that ended, or that a
    door was taken out of, is released again at every door that has not confirmed the release and is in no newer lockdown. Returns how many
    commands were sent."""
    sent = 0
    newer: Dict[uuid.UUID, Dict[str, str]] = {}
    for lk in db.execute(select(Lockdown).where(Lockdown.ended_at.is_(None)).with_for_update()).scalars().all():
        lk.start_commands, n = _again(db, lk, lk.door_ids, lk.start_commands, "lockdown", lk.started_at, lk.started_by, now, {})
        sent += n + _released_again(db, lk, now, {})
        newer[lk.site_id] = {**dict.fromkeys(lk.door_ids, ""), **{x["door_id"]: x["command"] for x in lk.released}}
    for lk in db.execute(select(Lockdown).where(Lockdown.ended_at > now - RELEASE_FOR).order_by(Lockdown.ended_at.desc())).scalars().all():
        doors = newer.setdefault(lk.site_id, {})
        lk.end_commands, n = _again(db, lk, lk.door_ids, lk.end_commands, "lockdown_release", lk.ended_at, lk.ended_by, now, doors)
        sent += n + _released_again(db, lk, now, doors)
        newer[lk.site_id] = {**dict(zip(lk.door_ids, lk.end_commands)), **{x["door_id"]: x["command"] for x in lk.released}, **doors}
    db.commit()
    return sent
