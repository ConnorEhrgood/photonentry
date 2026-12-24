"""Controllers: claim one by the code it shows, see them, rename, take out of service and back.

A controller that has said hello belongs to no organization until an admin of a site claims it with its code (ARCHITECTURE §3.2). Pending
controllers are visible to the system role only, so the claim goes through the link store, after this route has checked the person's right to
manage controllers at the site they name.

**Out of service** (audit 2026-12-22, ENT-5): a controller decides alone, so one that is only cut off goes on opening doors for the cards it has.
It is `retiring` until it has taken empty settings (no cards, no unlock schedules), and `disabled` then. While it cannot be reached, `warning`
says so. An admin who has wiped or destroyed it says that (`wiped`), and it is `disabled` at once.

**Replaced** by another controller: its doors move to the new one, which gets only the installer's test setup until each door is signed off
again; the old one goes out of service.
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import clocks, crypto, passes, publishing
from app.db import SystemSession, get_db
from app.deps import Ctx, require_somewhere, tenant_ctx
from app.link.pgstore import notify
from app.link.store import Ambiguous, NotFound
from app.models import Commissioning, Controller, Door, Intercom, SettingsVersion, Site, SitePublication, Tenant, utcnow
from app.routes.common import log, not_found, problem, site_of
from app.routes.tenants import visible_sites
from app.routes import lockdown as lockdowns
from app.throttle import Throttle

router = APIRouter(prefix="/tenants/{tenant_id}")
claim_throttle = Throttle(limit=10, window_s=60)          # per person (audit ENT-B-4)


def get_link(request: Request):
    return request.app.state.link


class ClaimIn(BaseModel):
    code: str = Field(pattern=r"^[0-9A-Za-z]{4}-?[0-9A-Za-z]{4}$")
    site_id: uuid.UUID
    name: str = Field(default="", max_length=64)


class ControllerPatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=64)
    in_service: Optional[bool] = None
    wiped: bool = False           # with in_service false: it was factory reset or destroyed, so it needs no last settings


class ReplaceIn(BaseModel):
    by: uuid.UUID                 # the new controller, claimed at the same site
    doors: Dict[uuid.UUID, str]   # every door of the old one -> the new controller's door
    wiped: bool = False


UNREACHABLE_AFTER = timedelta(minutes=5)


def _warning(c: Controller) -> Optional[str]:
    """While a controller on its way out of service still opens doors for its cards."""
    if c.state != "retiring":
        return None
    if c.last_seen is None or c.last_seen < utcnow() - UNREACHABLE_AFTER:
        return ("This controller cannot be reached, so it still opens its doors for the cards it has. Connect it again, or reset it to factory "
                "settings and say that it is wiped.")
    return "This controller still has its cards. It is out of service as soon as it confirms that they are gone."


def view(c: Controller, latest: Optional[int], staff: bool = False) -> Dict[str, Any]:
    """`simulated` (the demo's controllers) only for Photon staff: a prospect looking at the demo sees a controller like any other."""
    return {**({"simulated": c.simulated} if staff else {}), "id": str(c.id), "site_id": str(c.site_id), "name": c.name, "state": c.state, "warning": _warning(c), "device": c.device, "inventory": c.inventory,
            "settings": {"latest": latest or 0, "applied": c.applied_version, "error": c.apply_error,
                         "current": (latest or 0) == c.applied_version},
            "last_seen": c.last_seen.isoformat() if c.last_seen else None, "health": c.health, "clock": clocks.problem(c.health)}


def _latest(db: Session, controller_id: uuid.UUID) -> Optional[int]:
    return db.execute(select(func.max(SettingsVersion.version)).where(SettingsVersion.controller_id == controller_id)).scalar()


@router.get("/controllers")
def list_controllers(ctx: Ctx = Depends(require_somewhere("entry.view")), db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    sites = {s.id for s in visible_sites(db, ctx)}
    rows = db.execute(select(Controller).where(Controller.tenant_id == ctx.tenant_id).order_by(Controller.name)).scalars().all()
    return [view(c, _latest(db, c.id), ctx.who.is_platform_admin) for c in rows if c.site_id in sites]


@router.post("/controllers/claim", status_code=201)
def claim(body: ClaimIn, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db), link=Depends(get_link)) -> Dict[str, Any]:
    if not claim_throttle.allow(str(ctx.who.id)):
        raise problem({"code": "too_many", "detail": "Too many tries: wait a minute"}, 429)
    tenant = db.get(Tenant, ctx.tenant_id)
    if tenant is not None and tenant.demo:
        # The demo organization runs on its simulators only (DEMO.md rule 1): its seed claims them (app/demo/seed.py).
        raise problem({"code": "demo_organization", "detail": "The demo organization takes only its simulated controllers"}, 409)
    return claim_as(body, ctx, db, link)


def claim_as(body: ClaimIn, ctx: Ctx, db: Session, link: Any) -> Dict[str, Any]:
    """The claim itself (the route above, and the demo seed for its simulators)."""
    site = site_of(db, ctx, body.site_id, "entry.controller.manage")
    try:
        claimed = link.store.claim(code_of(body.code), str(ctx.tenant_id), str(site.id), utcnow())
    except NotFound:
        raise problem({"code": "no_such_controller", "detail": "No controller is waiting with that code. Check the code on the controller."}, 404)
    except Ambiguous:
        # Anyone can say hello with a code they saw (audit ENT-B-4): never guess which controller is the real one.
        raise problem({"code": "code_shown_twice", "detail": "Two controllers show that code. Restart the controller to get a new code, "
                       "and claim it with that one."}, 409)
    c = db.get(Controller, uuid.UUID(claimed.id))
    if body.name:
        c.name = body.name
    log(db, ctx, "controller.claim", site_id=site.id, target_type="controller", target_id=c.id, model=c.device.get("model", ""),
        serial=c.device.get("serial", ""))
    db.commit()
    return view(c, None, ctx.who.is_platform_admin)


def code_of(raw: str) -> str:
    code = raw.upper().replace("-", "")
    return f"{code[:4]}-{code[4:]}"


def _controller(db: Session, ctx: Ctx, controller_id: uuid.UUID, capability: str) -> Controller:
    c = db.get(Controller, controller_id)
    if c is None or c.tenant_id != ctx.tenant_id:
        raise not_found()
    site_of(db, ctx, c.site_id, capability)
    return c


@router.get("/controllers/{controller_id}")
def get_controller(controller_id: uuid.UUID, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    c = _controller(db, ctx, controller_id, "entry.view")
    return view(c, _latest(db, c.id), ctx.who.is_platform_admin)


@router.patch("/controllers/{controller_id}")
def patch_controller(controller_id: uuid.UUID, body: ControllerPatch, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    c = _controller(db, ctx, controller_id, "entry.controller.manage")
    if body.name is not None:
        c.name = body.name
    enabled = body.in_service is True and c.state != "claimed"
    if enabled:
        c.state = "claimed"
        log(db, ctx, "controller.enable", site_id=c.site_id, target_type="controller", target_id=c.id)
    if body.in_service is False:
        _out_of_service(db, ctx, c, body.wiped)
    if body.name is not None:
        log(db, ctx, "controller.rename", site_id=c.site_id, target_type="controller", target_id=c.id, name=body.name)
    notify(db, c.id)                               # a held sync learns at once
    db.commit()
    if enabled:
        _send_published(ctx, c.site_id)            # it had empty settings: it gets the site as last published again
    return view(c, _latest(db, c.id), ctx.who.is_platform_admin)


def _out_of_service(db: Session, ctx: Ctx, c: Controller, wiped: bool) -> None:
    if c.state == "disabled" or (c.state == "retiring" and not wiped):
        return
    _not_locked_down(db, c, wiped)
    had_settings = publishing.retire(db, c, db.get(Site, c.site_id), ctx.who.id)
    c.state = "retiring" if had_settings and not wiped else "disabled"
    log(db, ctx, "controller.disable", site_id=c.site_id, target_type="controller", target_id=c.id, **({"wiped": True} if wiped else {}))


def _not_locked_down(db: Session, c: Controller, wiped: bool) -> None:
    """A controller out of service gets no commands, so a door locked down at it could never be released. One that is wiped has nothing to release,
    but while the lockdown is on, the app would go on saying that its doors are locked down."""
    mine = {str(d) for d in db.execute(select(Door.id).where(Door.controller_id == c.id)).scalars()}
    if lockdowns.holds(db, c.site_id, mine, releasing=not wiped):
        raise problem({"code": "locked_down", "detail": "A door of this controller is locked down: end the lockdown, and wait until the doors "
                                                         "confirm it"}, 409)


def _send_published(ctx: Ctx, site_id: uuid.UUID) -> None:
    """The site as last published, to every controller that can take it, in the system's session (a site never published has nothing to send)."""
    with SystemSession() as s:
        publishing.lock_site(s, site_id)
        if s.get(SitePublication, site_id) is not None:
            passes.republish_or_wait(s, s.get(Site, site_id), ctx.who.id, utcnow())
        s.commit()


@router.post("/controllers/{controller_id}/replace")
def replace_controller(controller_id: uuid.UUID, body: ReplaceIn, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Move every door of a controller to another one at the same site, and take the old one out of service. Each door needs a new sign-off."""
    old = _controller(db, ctx, controller_id, "entry.controller.manage")
    ctx.need("entry.config.manage", old.site_id)
    new = db.get(Controller, body.by)
    if new is None or new.site_id != old.site_id or new.id == old.id or new.state != "claimed":
        raise problem({"code": "no_such_controller", "detail": "Choose another controller of this site that is in service"}, 409)
    doors = db.execute(select(Door).where(Door.controller_id == old.id).order_by(Door.name)).scalars().all()
    if {d.id for d in doors} != set(body.doors):
        raise problem({"code": "doors_missing", "detail": "Say where each door of the old controller goes: " + ", ".join(d.name for d in doors)})
    there = {d["token"] for d in (new.inventory or {}).get("doors", [])}
    taken = set(db.execute(select(Door.controller_door).where(Door.controller_id == new.id)).scalars())
    wanted = list(body.doors.values())
    if len(set(wanted)) != len(wanted) or not set(wanted) <= there - taken:
        raise problem({"code": "no_such_door", "detail": "Each door needs a door of the new controller that no other door uses"})
    _not_locked_down(db, old, body.wiped)
    for d in doors:
        d.controller_id, d.controller_door = new.id, body.doors[d.id]
        for r in db.execute(select(Commissioning).where(Commissioning.door_id == d.id, Commissioning.voided_at.is_(None))).scalars():
            r.voided_at, r.voided_by_label, r.void_reason = utcnow(), ctx.who.label[:200], "Its controller was replaced"
    log(db, ctx, "controller.replace", site_id=old.site_id, target_type="controller", target_id=old.id, by=str(new.id),
        doors={str(k): v for k, v in body.doors.items()})
    _out_of_service(db, ctx, old, body.wiped)
    notify(db, old.id)
    db.commit()
    with SystemSession() as s:                     # the published copy names the old controller: passes and removals are sent from it
        publishing.lock_site(s, new.site_id)
        # The new one has not seen their intercoms come over HTTPS, and takes their keys without until then.
        s.execute(update(Intercom).where(Intercom.door_id.in_(list(body.doors))).values(relay_tls_seen_at=None))
        snap = s.get(SitePublication, new.site_id)
        if snap is not None:
            doc = crypto.open_json(snap.document)
            moved = {str(k): {"controller_id": str(new.id), "controller_door": v} for k, v in body.doors.items()}
            snap.document = crypto.seal_json({**doc, "doors": [{**d, **moved.get(d["id"], {})} for d in doc["doors"]]})
        s.commit()
    _send_published(ctx, new.site_id)
    return {"old": view(old, _latest(db, old.id), ctx.who.is_platform_admin), "new": view(new, _latest(db, new.id), ctx.who.is_platform_admin)}
