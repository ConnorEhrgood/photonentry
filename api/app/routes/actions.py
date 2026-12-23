"""Remote actions on doors, the site's lockdown, door events and the audit trail.

Remote actions are commands to the door's controller, delivered by the link within about a second and refused there once they expire
(a late unlock is worse than none). They are written in the acting person's own name, under row-level security, and audited. Lockdown is
app/routes/lockdown.py.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app import vox
from app.db import get_db
from app.events import normalize
from app.deps import Ctx, require, require_somewhere, tenant_ctx
from app.link.pgstore import new_command, notify
from app.models import AuditLog, CallMatch, Cardholder, Controller, Door, DoorEvent, LinkCommand, Lockdown, utcnow
from app.routes.common import log, not_found, problem, site_of
from app.routes.tenants import PARTNER_LABEL

router = APIRouter(prefix="/tenants/{tenant_id}")


class DoorAction(BaseModel):
    action: Literal["access", "unlock", "lock"] = "access"
    # Opening a locked-down door once: only with the emergency capability (owners), said explicitly, and audited (audit ENT-A-5, ENT-A-12).
    # A locked-down door ignores a plain opening, so this is a command of its own: entry-link releases the door, opens it for its access time
    # and locks it down again (audit 2026-12-22, ENT-7).
    override_lockdown: bool = False


def command(db: Session, ctx: Ctx, door: Door, kind: str) -> Dict[str, Any]:
    c = db.get(Controller, door.controller_id)
    if c is None or c.state != "claimed":
        raise problem({"code": "controller_not_in_service", "detail": "This door's controller is not in service"}, 409)
    cmd = new_command(kind, door.controller_door, ctx.who.label, utcnow())
    db.add(LinkCommand(id=cmd.id, tenant_id=ctx.tenant_id, site_id=door.site_id, controller_id=c.id, kind=kind, door=door.controller_door,
                       actor=ctx.who.label[:200], actor_person_id=ctx.who.id, expires_at=cmd.expires_at))
    notify(db, c.id)
    return {"id": cmd.id, "door_id": str(door.id), "kind": kind, "expires_at": cmd.expires_at.isoformat()}


@router.post("/doors/{door_id}/action", status_code=202)
def door_action(door_id: uuid.UUID, body: DoorAction, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    d = db.get(Door, door_id)
    if d is None or d.tenant_id != ctx.tenant_id:
        raise not_found()
    site_of(db, ctx, d.site_id, "entry.door.unlock")
    override = body.action in ("access", "unlock") and _may_open(db, ctx, d, body)
    out = command(db, ctx, d, "override_access" if override else body.action)
    log(db, ctx, f"door.{body.action}", site_id=d.site_id, target_type="door", target_id=d.id, command=out["id"],
        **({"override_lockdown": True} if override else {}))
    db.commit()
    return out


def _may_open(db: Session, ctx: Ctx, d: Door, body: DoorAction) -> bool:
    """The same door checks as the app's own unlock (app/unlock.py): a door not yet commissioned opens remotely only for its site's admins (the
    installer's test), and a locked-down door only with the emergency override, and only once: it is never left unlocked. Returns whether
    this is that override."""
    from app.sitedoc import in_service
    if not in_service(db, [d]) and not ctx.can("entry.config.manage", d.site_id):
        raise problem({"code": "not_commissioned", "detail": "This door is not in service yet: an admin of the site can test it"}, 409)
    locked = any(str(d.id) in lk.door_ids for lk in db.execute(select(Lockdown).where(Lockdown.site_id == d.site_id, Lockdown.ended_at.is_(None))).scalars())
    if locked and not (body.override_lockdown and body.action == "access" and ctx.can("entry.emergency.open", d.site_id)):
        raise problem({"code": "locked_down", "detail": "This door is locked down: end the lockdown, or an owner opens it once with the emergency "
                                                         "override"}, 409)
    return locked


@router.get("/commands/{command_id}")
def command_state(command_id: str, ctx: Ctx = Depends(require_somewhere("entry.view")), db: Session = Depends(get_db)) -> Dict[str, Any]:
    c = db.get(LinkCommand, command_id[:40])
    if c is None or c.tenant_id != ctx.tenant_id or not ctx.can("entry.view", c.site_id):
        raise not_found()
    return {"id": c.id, "kind": c.kind, "done": c.done, "ok": c.ok, "error": c.error, "delivered": c.delivered_at is not None,
            "expires_at": c.expires_at.isoformat()}


@router.get("/sites/{site_id}/events")
def events(site_id: uuid.UUID, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db), limit: int = Query(100, ge=1, le=1000),
           before: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """The site's door events, newest first, with the door and the cardholder each refers to where they can be worked out."""
    site = site_of(db, ctx, site_id, "entry.events.view")
    q = select(DoorEvent).where(DoorEvent.site_id == site.id)
    if before is not None:
        q = q.where(DoorEvent.occurred_at < before)
    rows = db.execute(q.order_by(DoorEvent.occurred_at.desc(), DoorEvent.seq.desc()).limit(limit)).scalars().all()
    doors = {(d.controller_id, d.controller_door): d for d in db.execute(select(Door).where(Door.site_id == site.id)).scalars()}
    points: Dict[Any, Door] = {}
    for c in db.execute(select(Controller).where(Controller.site_id == site.id)).scalars():
        for inv in (c.inventory or {}).get("doors", []):
            door = doors.get((c.id, inv["token"]))
            for ap in inv.get("access_points", []):
                if door is not None:
                    points[(c.id, ap)] = door
    holder_ids = set()
    for e in rows:
        name = e.data.get("CredentialHolderName", "")
        if name.startswith("pe-u-"):
            try:
                holder_ids.add(uuid.UUID(name[5:]))
            except ValueError:
                pass
    names = {}
    if holder_ids and ctx.can("entry.cardholders.view", site.id):
        names = {h.id: h.name for h in db.execute(select(Cardholder).where(Cardholder.id.in_(holder_ids))).scalars()}
    # Who answered the call a door was opened from (PhotonVox's call records, app/vox.py).
    opened = [(e.controller_id, e.seq) for e in rows if e.topic == vox.UNLOCK]
    matches = {}
    if opened:
        matches = {(m.controller_id, m.seq): m for m in db.execute(select(CallMatch).where(
            tuple_(CallMatch.controller_id, CallMatch.seq).in_(opened))).scalars()}
    out = []
    for e in rows:
        door = doors.get((e.controller_id, e.source.get("DoorToken", ""))) or points.get((e.controller_id, e.source.get("AccessPointToken", "")))
        holder = e.data.get("CredentialHolderName", "")
        hid = None
        if holder.startswith("pe-u-"):
            try:
                hid = uuid.UUID(holder[5:])
            except ValueError:
                hid = None
        n = normalize(e.topic, e.data)
        out.append({"controller_id": str(e.controller_id), "seq": e.seq, "occurred_at": e.occurred_at.isoformat(),
                    "kind": n.kind, "label": n.label, "severity": n.severity,
                    "received_at": e.received_at.isoformat(), "topic": e.topic, "door_id": str(door.id) if door else None,
                    "door": door.name if door else None, "cardholder_id": str(hid) if hid and hid in names else None,
                    "cardholder": names.get(hid) if hid else None, "reason": e.data.get("Reason"), "state": e.data.get("State"),
                    "answered_by": vox.answered(matches.get((e.controller_id, e.seq)))})
    return out


@router.get("/audit")
def audit_trail(ctx: Ctx = Depends(require("entry.audit.view")), db: Session = Depends(get_db), limit: int = Query(200, ge=1, le=1000),
                before: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Newest first. Partner staff are shown as "Partner support" (suite §5); who they were stays in the record for Photon."""
    q = select(AuditLog).where(AuditLog.tenant_id == ctx.tenant_id)
    if before is not None:
        q = q.where(AuditLog.at < before)
    rows = db.execute(q.order_by(AuditLog.at.desc(), AuditLog.id.desc()).limit(limit)).scalars().all()
    return [{"at": a.at.isoformat(), "actor": PARTNER_LABEL if a.actor_source in ("partner", "platform") else a.actor_label,
             "action": a.action, "site_id": str(a.site_id) if a.site_id else None, "target_type": a.target_type, "target_id": a.target_id,
             "detail": a.detail} for a in rows]
