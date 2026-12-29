from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import access, alerts, crypto, cuts, revocation, sitedoc
from app.access import Grant
from app.config import settings
from app.db import get_db
from app.deps import Ctx, Who, current_person, require_somewhere, tenant_ctx
from app.models import Access, Person, Site, SitePublication, Tenant, VisitorPass
from app.roles import ROLES
from app.routes.me import scope_json

router = APIRouter(prefix="/tenants/{tenant_id}")

# What the customer sees in place of a partner's staff member (suite §5: partner access is shown as "Partner support" and is not editable there).
PARTNER_LABEL = "Partner support"


def visible_sites(db: Session, ctx: Ctx, capability: str = "entry.view") -> List[Site]:
    """The organization's active sites where the person has `capability` (row-level security already hides the sites they do not reach)."""
    rows = db.execute(select(Site).where(Site.tenant_id == ctx.tenant_id, Site.status == "active").order_by(Site.name)).scalars().all()
    keep = access.visible_site_ids(ctx.grant, {s.id for s in rows})
    return [s for s in rows if s.id in keep and ctx.can(capability, s.id)]


@router.get("")
def get_tenant(ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    t = db.get(Tenant, ctx.tenant_id)
    return {"id": str(t.id), "name": t.name, "status": t.status, "home_region": t.home_region,
            "role": ctx.grant.role, "scope": scope_json(ctx.grant), "source": ctx.grant.source, "capabilities": sorted(ctx.capabilities)}


@router.get("/sites")
def list_sites(ctx: Ctx = Depends(require_somewhere("entry.view")), db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    return [{"id": str(s.id), "slug": s.slug, "name": s.name, "address": s.address, "timezone": s.timezone} for s in visible_sites(db, ctx)]


def _unpublished(db: Session, site: Site, published: Any) -> List[str]:
    try:
        now = sitedoc.build(db, site, values=False).model_dump(mode="json")
    except ValidationError:
        return ["settings"]                                       # it cannot be published as it is; publishing says why
    if published is None:                                         # nothing was ever published: worth saying once there is a door
        return ["doors"] if now["doors"] else []
    passes = {str(h) for h in db.execute(select(VisitorPass.cardholder_id).where(VisitorPass.site_id == site.id)).scalars()}
    return cuts.differences(crypto.open_json(published.document), now, passes)


@router.get("/changes")
def changes(ctx: Ctx = Depends(require_somewhere("entry.config.manage")), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """The sites whose setup or people were changed since the last publish, so the app can keep saying so (audit 2026-12-22, ENT-6): only sites the
    person may publish. `unpublished` names what a publish would change at the doors (app/cuts.py PARTS, or "settings" when the site cannot be
    published as it is). `cuts_at_once`: taking access away does not wait for a publish (app/cuts.py). `doors`: app/revocation.py `site_state`."""
    sites = visible_sites(db, ctx, "entry.config.manage")
    published = {p.site_id: p for p in db.execute(select(SitePublication).where(SitePublication.tenant_id == ctx.tenant_id)).scalars()}
    states = revocation.site_state(db, [s.id for s in sites])
    return {"cuts_at_once": settings.cuts_at_once, "sites": [
        {"site_id": str(s.id), "site": s.name, "slug": s.slug, "unpublished": _unpublished(db, s, published.get(s.id)), "doors": states[s.id],
         "published_at": published[s.id].published_at.isoformat() if s.id in published else None} for s in sites]}


@router.get("/alerts")
def list_alerts(ctx: Ctx = Depends(require_somewhere("entry.view")), db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    """What needs someone now, at the sites this person sees, oldest first (app/alerts.py: the worker finds it and mails the site's admins)."""
    return [alerts.view(a) for a in alerts.open_alerts(db, ctx.tenant_id) if ctx.can("entry.view", a.site_id)]


@router.get("/members")
def list_members(ctx: Ctx = Depends(require_somewhere("entry.members.view")), db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    """PhotonEntry's view of the people the directory says have access here. People are added, removed and given roles in the directory ("Manage
    organization"); phone users (people who only have a phone, without an account) are not built (ARCHITECTURE decision 25)."""
    rows = db.execute(select(Access, Person).join(Person, Person.id == Access.person_id).where(Access.tenant_id == ctx.tenant_id)).all()
    out = []
    for a, p in rows:
        if not p.active or not access.sees_member(ctx.grant, Grant.from_row(a), "entry.members.view"):
            continue
        partner = a.source == "partner"
        out.append({"person_id": str(p.id), "name": PARTNER_LABEL if partner else p.name, "email": "" if partner else p.email, "role": a.role,
                    "scope": scope_json(Grant.from_row(a)), "source": a.source, "pending": p.sub is None})
    return sorted(out, key=lambda m: (-ROLES[m["role"]].rank, m["name"].lower()))


catalog_router = APIRouter()


@catalog_router.get("/templates")
def site_templates(who: Who = Depends(current_person)) -> List[Dict[str, Any]]:
    """The site templates (app/templates.py): what each creates, for the setup wizard."""
    from app import templates
    return templates.catalog()


@catalog_router.get("/holidays/{kind}/{year}")
def holiday_list(kind: str, year: int, who: Who = Depends(current_person)) -> List[Dict[str, str]]:
    """The US business or federal holidays of a year, with weekend observance (app/templates.py), for adding to a site's calendar."""
    from fastapi import HTTPException
    from app import templates
    if kind not in ("us-business", "us-federal") or not 2000 <= year <= 2100:
        raise HTTPException(404, "Not found")
    return [{"day": d.isoformat(), "name": n} for d, n in templates.holidays(kind, year)]
