"""Remote actions on doors, the site's lockdown, door events and the audit trail.

Remote actions are commands to the door's controller, delivered by the link within about a second and refused there once they expire
(a late unlock is worse than none). They are written in the acting person's own name, under row-level security, and audited. Lockdown is
app/routes/lockdown.py.
"""
from __future__ import annotations

import csv
import io
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from app import passes, revocation, vox, who
from app.db import SystemSession, get_db
from app.document import SiteDocument
from app.doorindex import DoorIndex
from app.events import normalize
from app.deps import Ctx, require, require_somewhere, tenant_ctx
from app.link.pgstore import new_command, notify
from app.models import AuditLog, CallMatch, Controller, Door, DoorEvent, DoorEventPerson, LinkCommand, Lockdown, Site, utcnow
from app.routes.common import log, not_found, problem, refusals, site_of
from app.routes.tenants import PARTNER_LABEL

router = APIRouter(prefix="/tenants/{tenant_id}")


class DoorAction(BaseModel):
    action: Literal["access", "unlock", "lock"] = "access"
    # Opening a locked-down door once: only with the emergency capability (owners), said explicitly, and audited (audit ENT-A-5, ENT-A-12).
    # A locked-down door ignores a plain opening, so this is a command of its own: entry-link releases the door, opens it for its access time
    # and locks it down again (audit 2026-12-22, ENT-7).
    override_lockdown: bool = False


def command(db: Session, ctx: Ctx, door: Door, kind: str, seconds: Optional[int] = None) -> Dict[str, Any]:
    c = db.get(Controller, door.controller_id)
    if c is None or c.state != "claimed":
        raise problem({"code": "controller_not_in_service", "detail": "This door's controller is not in service"}, 409)
    cmd = new_command(kind, door.controller_door, ctx.who.label, utcnow(), seconds)
    db.add(LinkCommand(id=cmd.id, tenant_id=ctx.tenant_id, site_id=door.site_id, controller_id=c.id, kind=kind, door=door.controller_door,
                       actor=ctx.who.label[:200], actor_person_id=ctx.who.id, expires_at=cmd.expires_at, seconds=seconds))
    notify(db, c.id)
    return {"id": cmd.id, "door_id": str(door.id), "kind": kind, "expires_at": cmd.expires_at.isoformat()}


@router.post("/doors/{door_id}/action", status_code=202)
def door_action(door_id: uuid.UUID, body: DoorAction, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    d = db.get(Door, door_id)
    if d is None or d.tenant_id != ctx.tenant_id:
        raise not_found()
    with refusals(ctx, f"door.{body.action}", site_id=d.site_id, target_type="door", target_id=d.id, **({"override_lockdown": True} if body.override_lockdown else {})):
        return _door_action(db, ctx, d, body)


def _door_action(db: Session, ctx: Ctx, d: Door, body: DoorAction) -> Dict[str, Any]:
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


def _shown(db: Session, ctx: Ctx, site_id: uuid.UUID, rows: List[DoorEvent]) -> List[Dict[str, Any]]:
    """Events as people read them. The names are the ones the door and the person had when the event arrived (audit 2026-12-22, ENT-16): renaming or
    removing them changes nothing here."""
    doors = {d.id: d for d in db.execute(select(Door).where(Door.site_id == site_id)).scalars()}
    index = DoorIndex(doors.values(), db.execute(select(Controller).where(Controller.site_id == site_id)).scalars().all())
    keys = [(e.controller_id, e.seq) for e in rows]
    people: Dict[Any, DoorEventPerson] = {}
    if keys and ctx.can("entry.cardholders.view", site_id):
        people = {(p.controller_id, p.seq): p for p in db.execute(select(DoorEventPerson).where(
            tuple_(DoorEventPerson.controller_id, DoorEventPerson.seq).in_(keys))).scalars()}
    # Who answered the call a door was opened from (PhotonVox's call records, app/vox.py).
    opened = [(e.controller_id, e.seq) for e in rows if e.topic == vox.UNLOCK]
    matches = {}
    if opened:
        matches = {(m.controller_id, m.seq): m for m in db.execute(select(CallMatch).where(
            tuple_(CallMatch.controller_id, CallMatch.seq).in_(opened))).scalars()}
    out = []
    for e in rows:
        door = index.door_of(e.controller_id, e.source)
        person = people.get((e.controller_id, e.seq))
        n = normalize(e.topic, e.data)
        out.append({"controller_id": str(e.controller_id), "seq": e.seq, "occurred_at": e.occurred_at.isoformat(),
                    "kind": n.kind, "label": n.label, "severity": n.severity,
                    "received_at": e.received_at.isoformat(), "topic": e.topic, "door_id": str(door.id) if door else None,
                    "door": e.door_name or (door.name if door else None), "cardholder_id": str(person.cardholder_id) if person else None,
                    "cardholder": person.name if person else None, "reason": e.data.get("Reason"), "state": e.data.get("State"),
                    "answered_by": vox.answered(matches.get((e.controller_id, e.seq)))})
    return out


@router.get("/sites/{site_id}/events")
def events(site_id: uuid.UUID, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db), limit: int = Query(100, ge=1, le=1000),
           before: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """The site's door events, newest first, with the door and the cardholder each refers to where they can be worked out."""
    site = site_of(db, ctx, site_id, "entry.events.view")
    q = select(DoorEvent).where(DoorEvent.site_id == site.id)
    if before is not None:
        q = q.where(DoorEvent.occurred_at < before)
    return _shown(db, ctx, site.id, list(db.execute(q.order_by(DoorEvent.occurred_at.desc(), DoorEvent.seq.desc()).limit(limit)).scalars()))


EXPORT_DAYS, EXPORT_ROWS, EXPORT_PAGE = 366, 50_000, 1000
COLUMNS = ("Time at the site", "Time (UTC)", "Received (UTC)", "Door", "What happened", "Person", "Cardholder id", "Answered by", "Reason", "State",
           "Controller", "Event number", "Controller's topic")


def _cell(v: Any) -> str:
    """A spreadsheet runs a cell that begins like a formula: a name never may."""
    text_ = "" if v is None else str(v)
    return f"'{text_}" if text_[:1] in ("=", "+", "-", "@", "\t", "\r") else text_


@router.get("/sites/{site_id}/events.csv")
def export_events(site_id: uuid.UUID, first: date = Query(alias="from"), last: date = Query(alias="to"), door_id: Optional[uuid.UUID] = None,
                  cardholder_id: Optional[uuid.UUID] = None, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Response:
    """The site's door events from one day to another (both whole days at the site), oldest first, for one door or one person if asked: for an
    investigation or an insurer (ARCHITECTURE §7.4). Every event the controllers sent is in it, with its number at its controller, so that a missing
    one shows. Recorded in the audit trail."""
    site = site_of(db, ctx, site_id, "entry.events.view")
    if cardholder_id is not None:
        ctx.need("entry.cardholders.view", site.id)
    if last < first or (last - first).days > EXPORT_DAYS:
        raise problem({"code": "bad_period", "detail": f"Choose a period of at most {EXPORT_DAYS} days that ends after it starts"})
    zone = ZoneInfo(site.timezone or "UTC")
    begin, end = (datetime.combine(d, time(0), tzinfo=zone) for d in (first, last + timedelta(days=1)))
    q = select(DoorEvent).where(DoorEvent.site_id == site.id, DoorEvent.occurred_at >= begin, DoorEvent.occurred_at < end)
    if cardholder_id is not None:
        q = q.join(DoorEventPerson, (DoorEventPerson.controller_id == DoorEvent.controller_id) & (DoorEventPerson.seq == DoorEvent.seq)).where(
            DoorEventPerson.site_id == site.id, DoorEventPerson.cardholder_id == cardholder_id)
    if door_id is not None:
        door = db.get(Door, door_id)
        if door is None or door.site_id != site.id:
            raise not_found()
        points = {ap for c in db.execute(select(Controller).where(Controller.id == door.controller_id)).scalars()
                  for d in (c.inventory or {}).get("doors", []) if d.get("token") == door.controller_door for ap in d.get("access_points", [])}
        q = q.where(DoorEvent.controller_id == door.controller_id, (DoorEvent.source["DoorToken"].astext == door.controller_door)
                    | DoorEvent.source["AccessPointToken"].astext.in_(points))
    n = db.execute(select(func.count()).select_from(q.subquery())).scalar_one()
    if n > EXPORT_ROWS:
        raise problem({"code": "too_many", "detail": f"{n:,} events: choose a shorter period or one door (at most {EXPORT_ROWS:,} in one file)"})
    controllers = {str(c.id): c.name for c in db.execute(select(Controller).where(Controller.site_id == site.id)).scalars()}
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(COLUMNS)
    q = q.order_by(DoorEvent.occurred_at, DoorEvent.controller_id, DoorEvent.seq)
    for start in range(0, n, EXPORT_PAGE):
        for e in _shown(db, ctx, site.id, list(db.execute(q.offset(start).limit(EXPORT_PAGE)).scalars())):
            at, received = datetime.fromisoformat(e["occurred_at"]), datetime.fromisoformat(e["received_at"])
            w.writerow([_cell(v) for v in (
                f"{at.astimezone(zone):%Y-%m-%d %H:%M:%S %Z}", f"{at.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S}",
                f"{received.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S}", e["door"], e["label"], e["cardholder"], e["cardholder_id"], e["answered_by"], e["reason"],
                e["state"], controllers.get(e["controller_id"], e["controller_id"]), e["seq"], e["topic"])])
    log(db, ctx, "events.export", site_id=site.id, target_type="site", target_id=site.id, first=first.isoformat(), last=last.isoformat(), rows=n,
        **{k: str(v) for k, v in (("door", door_id), ("cardholder", cardholder_id)) if v is not None})
    db.commit()
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="{site.slug or "site"}-events-{first.isoformat()}-to-{last.isoformat()}.csv"', "Cache-Control": "no-store"})


@router.get("/sites/{site_id}/doors/{door_id}/who")
def who_can_open(site_id: uuid.UUID, door_id: uuid.UUID, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Who can open this door right now (app/who.py): from what the doors were sent, never from drafts. `behind`: the door's controller has not taken
    the newest of it, or could not be sent it yet, so somebody who is not listed may still get in. `locked_down`: the door has confirmed it, and
    has not confirmed a release since."""
    site = site_of(db, ctx, site_id, "entry.cardholders.view")
    d = db.get(Door, door_id)
    if d is None or d.site_id != site.id:
        raise not_found()
    now = utcnow()
    with SystemSession() as s:                                   # operators may not read the published settings themselves (they hold every card)
        try:
            doc = SiteDocument.model_validate(passes.current_document(s, s.get(Site, site.id), now))
        except passes.PassError:
            raise problem({"code": "not_published", "detail": "This site has never been published: its doors have no settings from here"}, 409)
    from app.routes.lockdown import view as lockdown_view
    active = [lockdown_view(db, lk) for lk in db.execute(select(Lockdown).where(Lockdown.site_id == site.id, Lockdown.ended_at.is_(None))).scalars()]
    locked = any(x["door_id"] == str(d.id) and x["state"] == "done" for v in active for x in v["doors"]) or any(
        x["door_id"] == str(d.id) and x["was_locked_down"] and x["state"] != "done" for v in active for x in v["released"])
    behind = revocation.site_state(db, [site.id])[site.id] == "waiting" or any(b["door_id"] == str(d.id) for b in revocation.doors_behind(db, [site.id], now))
    return {"door": d.name, "at": now.isoformat(), "people": who.can_open(doc, str(d.id), now), "unlocked": who.unlocked(doc, str(d.id), now),
            "locked_down": locked, "behind": behind}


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
