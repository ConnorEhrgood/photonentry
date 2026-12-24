"""A site's lockdown (ARCHITECTURE §9.6, decision 17), as a record: its scope, its reason, who started it and from where, each door's command,
and who ended it and why.

- **Start** (operators and up, `entry.lockdown`): the whole site or some doors, with a reason. One command per door to its controller
  (`tdc:LockDownDoor`): the controller holds the lockdown itself, with the cloud away, and ignores credentials, unlock schedules and remote
  unlocks until it is released. One lockdown at a time per site; starting one while one is on adds the doors that are not in it yet.
- **Leaving is always possible** (audit 2026-12-22, ENT-1): a locked-down controller also ignores an exit button or sensor that works through
  it. So only doors whose sign-off shows that people can leave without the controller are locked down (`rules.lockdown_block`). The others are
  left as they are and listed as `skipped`, with why; when none is left, the lockdown is refused.
- **End** (the same capability), with a reason: the same doors released.
- **Everyone at the site sees it** (the app's banner), and it is in the audit trail.
- The fire release is hardware and not PhotonEntry's (ARCHITECTURE §7.1).
- **A lockdown is a state, not a one-shot command** (audit 2026-11-17, ENT-A-5): a command lives five minutes, so the worker sends a door's
  lockdown again while the lockdown is active and the door has not confirmed it (its controller was offline, out of service, or refused it),
  and sends its release again until the door confirms that (`resend`). After a refusal it waits longer each time (`REFUSED_WAIT`). Until then the
  lockdown shows as `releasing` and stays on the banner. A door cannot be removed during a lockdown, or before it confirmed its release, and
  remote unlocks of a locked-down door need the emergency override (app/routes/actions.py).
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
from app.config import settings
from app.db import get_db
from app.deps import Ctx, require_somewhere, tenant_ctx
from app.link.pgstore import new_command, notify
from app.models import Controller, Door, LinkCommand, Lockdown, Site, utcnow
from app.routes.actions import command
from app.routes.commissioning import _newest
from app.routes.common import log, problem, refusals, site_of
from app.routes.tenants import PARTNER_LABEL

router = APIRouter(prefix="/tenants/{tenant_id}")
LOCK = "entry.lockdown"
RELEASE_FOR = timedelta(days=90)         # a release is sent again for this long at most (the banner shows it until then)
SILENT = timedelta(minutes=2)            # to a controller not heard from for this long no release is sent: it goes when the controller is back
RESENT_BY = "PhotonEntry (sent again)"
REFUSED_WAIT = (15, 30, 60, 120, 300)    # seconds after the 1st, 2nd ... refusal by the controller, then every five minutes (audit ENT-7)


class LockdownIn(BaseModel):
    on: bool
    reason: str = Field(min_length=1, max_length=200)
    door_ids: Optional[List[uuid.UUID]] = Field(default=None, min_length=1)      # none: every door of the site

    @field_validator("reason")
    @classmethod
    def _said(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("say why")
        return v


def _who(label: str, source: str) -> str:
    return PARTNER_LABEL if source in ("partner", "platform") else label


def view(db: Session, lk: Lockdown) -> Dict[str, Any]:
    """The lockdown with each door's state: `sent` (not confirmed yet), `done`, `failed` (the controller refused: see `error`), `expired`,
    `not_sent` (its controller is out of service)."""
    doors = {str(d.id): d for d in db.execute(select(Door).where(Door.site_id == lk.site_id)).scalars()}
    ids = [c for c in lk.start_commands + lk.end_commands if c]
    cmds = {c.id: c for c in db.execute(select(LinkCommand).where(LinkCommand.id.in_(ids))).scalars()} if ids else {}
    now = utcnow()

    def state(cid: str) -> Dict[str, Any]:
        if not cid:
            return {"state": "not_sent", "error": "Its controller is not in service"}
        c = cmds.get(cid)
        if c is None:
            return {"state": "sent", "error": ""}
        if c.done:
            return {"state": "done" if c.ok else "failed", "error": c.error}
        return {"state": "expired" if c.expires_at <= now else "sent", "error": ""}

    ending = bool(lk.end_commands)
    by_door = dict(zip(lk.door_ids, lk.end_commands if ending else lk.start_commands))
    site = db.get(Site, lk.site_id)
    door_states = [{"door_id": d, "door": doors[d].name if d in doors else "(removed)", **state(by_door.get(d, ""))} for d in lk.door_ids]
    left = {s["door_id"] for s in lk.skipped} - {d["door_id"] for d in door_states if d["state"] == "done"}
    if lk.ended_at is None:                    # left alone since (its sign-off changed before it confirmed): only in `skipped`
        door_states = [d for d in door_states if d["door_id"] not in left]
    disabled = set(db.execute(select(Controller.id).where(Controller.site_id == lk.site_id, Controller.state == "disabled")).scalars())
    out_of_service = {str(d.id) for d in doors.values() if d.controller_id in disabled}
    return {
        "id": str(lk.id), "site_id": str(lk.site_id), "site": site.name if site else "", "whole_site": lk.whole_site, "reason": lk.reason,
        "source": lk.source, "started_by": _who(lk.started_by_label, lk.started_by_source), "started_at": lk.started_at.isoformat(),
        "active": lk.ended_at is None, "ended_at": lk.ended_at.isoformat() if lk.ended_at else None,
        "ended_by": _who(lk.ended_by_label, lk.ended_by_source) if lk.ended_at else None, "end_reason": lk.end_reason or None,
        # Ended, but a door has not confirmed its release yet: it may still be locked down at the controller (unless that is out of service, and
        # so has nothing of ours any more).
        "releasing": lk.ended_at is not None and any(d["state"] != "done" and d["door"] != "(removed)" and d["door_id"] not in out_of_service
                                                     for d in door_states),
        "doors": door_states,
        # Asked for, but not locked down: the operator must know, and send someone.
        "skipped": [{"door_id": s["door_id"], "door": doors[s["door_id"]].name if s["door_id"] in doors else "(removed)", "why": s["why"],
                     "detail": rules.LOCKDOWN_BLOCKS[s["why"]]} for s in lk.skipped if s["door_id"] in left],
    }


def holds(db: Session, site_id: uuid.UUID, door_ids: Set[str], releasing: bool = True) -> bool:
    """Whether one of these doors is locked down; or, with `releasing`, was and has not confirmed its release: something still has to reach it."""
    since = utcnow() - RELEASE_FOR
    for lk in db.execute(select(Lockdown).where(Lockdown.site_id == site_id, (Lockdown.ended_at.is_(None)) | (Lockdown.ended_at > since))).scalars():
        if lk.ended_at is None:
            if door_ids & set(lk.door_ids):
                return True
        elif releasing and any(d["door_id"] in door_ids and d["state"] != "done" for d in view(db, lk)["doors"]):
            return True
    return False


def _split(db: Session, doors: List[Door]) -> Tuple[List[Door], List[Dict[str, str]]]:
    """The doors a lockdown may lock, and the ones it must leave alone, each with why (rules.LOCKDOWN_BLOCKS)."""
    records = _newest(db, [d.id for d in doors])
    lock: List[Door] = []
    skipped: List[Dict[str, str]] = []
    for d in doors:
        c = records.get(d.id)
        in_service = c is not None and rules.status(c.controller_door, c.voided_at is not None, d.controller_door).in_service
        why = rules.lockdown_block(in_service, c.exit_path if c else "", c.lock_type if c else "", c.special_locking if c else "",
                                   settings.lockdown_maglocks)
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
        doors = [d for d in doors if str(d.id) not in active.door_ids or str(d.id) in {s["door_id"] for s in active.skipped}]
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
        active.whole_site = active.whole_site or body.door_ids is None
        log(db, ctx, "site.lockdown_add", site_id=site.id, target_type="site", target_id=site.id, reason=body.reason, lockdown=str(active.id), doors=added)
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


def _again(db: Session, lk: Lockdown, sent: List[str], kind: str, since: datetime, now: datetime, newer: Dict[str, str]) -> Tuple[List[str], int]:
    """`sent` with a new command for each door whose last one was never sent, expired unconfirmed or was refused, where its controller is in
    service now; and how many are new. `newer`: the doors that a newer lockdown has, with the release it sent them ("": it is still on), which
    then counts for this one too."""
    doors = {str(d.id): d for d in db.execute(select(Door).where(Door.site_id == lk.site_id)).scalars()}
    cmds = {c.id: c for c in db.execute(select(LinkCommand).where(LinkCommand.id.in_([c for c in sent if c]))).scalars()}
    out, n = list(sent) + [""] * (len(lk.door_ids) - len(sent)), 0
    for i, door_id in enumerate(lk.door_ids):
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
                           actor=RESENT_BY, actor_person_id=lk.ended_by if kind == "lockdown_release" else lk.started_by, expires_at=cmd.expires_at,
                           created_at=now))
        notify(db, ctl.id)
        out[i] = cmd.id
        n += 1
    return out, n


def resend(db: Session, now: datetime) -> int:
    """The worker (system session): an active lockdown is sent again to every door that has not confirmed it, and a lockdown that ended is
    released again at every door that has not confirmed the release and is in no newer lockdown. Returns how many commands were sent."""
    sent = 0
    newer: Dict[uuid.UUID, Dict[str, str]] = {}
    for lk in db.execute(select(Lockdown).where(Lockdown.ended_at.is_(None)).with_for_update()).scalars().all():
        lk.start_commands, n = _again(db, lk, lk.start_commands, "lockdown", lk.started_at, now, {})
        newer[lk.site_id] = dict.fromkeys(lk.door_ids, "")
        sent += n
    for lk in db.execute(select(Lockdown).where(Lockdown.ended_at > now - RELEASE_FOR).order_by(Lockdown.ended_at.desc())).scalars().all():
        doors = newer.setdefault(lk.site_id, {})
        lk.end_commands, n = _again(db, lk, lk.end_commands, "lockdown_release", lk.ended_at, now, doors)
        newer[lk.site_id] = {**dict(zip(lk.door_ids, lk.end_commands)), **doors}
        sent += n
    db.commit()
    return sent
