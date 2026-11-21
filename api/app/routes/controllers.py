"""Controllers: claim one by the code it shows, see them, rename, take out of service and back.

A controller that has said hello belongs to no organization until an admin of a site claims it with its code (ARCHITECTURE §3.2). Pending
controllers are visible to the system role only, so the claim goes through the link store, after this route has checked the person's right to
manage controllers at the site they name.
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import Ctx, require_somewhere, tenant_ctx
from app.link.pgstore import notify
from app.link.store import Ambiguous, NotFound
from app.models import Controller, SettingsVersion, Tenant, utcnow
from app.routes.common import log, not_found, problem, site_of
from app.routes.tenants import visible_sites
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


def view(c: Controller, latest: Optional[int], staff: bool = False) -> Dict[str, Any]:
    """`simulated` (the demo's controllers) only for Photon staff: a prospect looking at the demo sees a controller like any other."""
    return {**({"simulated": c.simulated} if staff else {}), "id": str(c.id), "site_id": str(c.site_id), "name": c.name, "state": c.state, "device": c.device, "inventory": c.inventory,
            "settings": {"latest": latest or 0, "applied": c.applied_version, "error": c.apply_error,
                         "current": (latest or 0) == c.applied_version},
            "last_seen": c.last_seen.isoformat() if c.last_seen else None, "health": c.health}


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
    if body.in_service is not None:
        wanted = "claimed" if body.in_service else "disabled"
        if wanted != c.state:
            c.state = wanted
            notify(db, c.id)                       # a held sync learns at once
            log(db, ctx, "controller.enable" if body.in_service else "controller.disable", site_id=c.site_id, target_type="controller",
                target_id=c.id)
    if body.name is not None:
        log(db, ctx, "controller.rename", site_id=c.site_id, target_type="controller", target_id=c.id, name=body.name)
    db.commit()
    return view(c, _latest(db, c.id), ctx.who.is_platform_admin)
