"""Taking access away reaches the doors at once (audit 2026-11-17, ENT-A-2). CRITICAL: it decides what a controller stops accepting.

Adding access is a draft that an admin publishes (app/routes/config.py). Taking it away is not: when a cardholder is suspended, shortened,
removed from a group or removed, or a card or PIN is turned off or revoked, every site whose published settings carry that cardholder gets new
settings now. They are the site as last published (`site_publication`) with **only the removals** applied for those cardholders, so an
admin's other drafts never go out with them, and nothing that was taken away comes back without a publish:
- a cardholder that no longer exists, or is in none of the site's published groups any more, is dropped;
- groups shrink to those the cardholder is still in; `suspended` only turns on; the validity window only narrows;
- a card or PIN that no longer exists is dropped; `enabled` only turns off; its window only narrows.
What the site's setup takes away (a group, a door, a schedule's hours, an intercom) goes out the same way (audit 2026-12-22, ENT-6;
app/cuts.py says what counts), unless `CUTS_AT_ONCE` is off: then it waits for a publish, and the app says so.

The snapshot itself is updated (the removal counts as published), then the site's controllers get it with today's passes and commissioned doors
(`passes.republish`). This runs in the system's session: the person was checked by the route. When a site cannot take new settings now (a
controller with no inventory, for one), the site is marked in `pending_republish` and the worker tries again (`retry_pending`); the worker
also sweeps every published site, so a removal is never lost if the API stops between its commit and the republish (`sweep`).

`site_state` says, per site, whether the doors have the newest settings: `waiting` (not stored yet: the worker retries), `updating` (stored,
a controller has not applied it), `current`.
"""
from __future__ import annotations

import copy
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Set

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import crypto, cuts, passes, publishing, sitedoc
from app.config import settings
from app.models import (Cardholder, CardholderGroup, Controller, Credential, Door, PendingRepublish, SettingsVersion, Site, SitePublication,
                        VisitorPass)

log = logging.getLogger("photonentry.removals")


def _time(v: Any) -> Optional[datetime]:
    return datetime.fromisoformat(v) if isinstance(v, str) else v


def _later(published: Any, present: Optional[datetime]) -> Any:
    """The later start of the two (None is "always")."""
    if present is None:
        return published
    p = _time(published)
    return present.isoformat() if p is None or present > p else published


def _earlier(published: Any, present: Optional[datetime]) -> Any:
    """The earlier end of the two (None is "never")."""
    if present is None:
        return published
    p = _time(published)
    return present.isoformat() if p is None or present < p else published


def _reduced(entry: Dict[str, Any], holder: Optional[Cardholder], groups: Set[str], creds: Dict[str, Credential]) -> Optional[Dict[str, Any]]:
    """The published entry with only what the present state takes away, or None when the cardholder is gone from the site."""
    if holder is None:
        return None
    kept_groups = [g for g in entry.get("groups", []) if g in groups]
    if not kept_groups:
        return None
    out = dict(entry)
    out["groups"] = kept_groups
    out["suspended"] = bool(entry.get("suspended")) or holder.suspended
    out["valid_from"] = _later(entry.get("valid_from"), holder.valid_from)
    out["valid_to"] = _earlier(entry.get("valid_to"), holder.valid_to)
    kept = []
    for c in entry.get("credentials", []):
        now_c = creds.get(c["id"])
        if now_c is None:
            continue
        c = dict(c)
        c["enabled"] = bool(c.get("enabled", True)) and now_c.enabled
        c["valid_from"] = _later(c.get("valid_from"), now_c.valid_from)
        c["valid_to"] = _earlier(c.get("valid_to"), now_c.valid_to)
        kept.append(c)
    out["credentials"] = kept
    return out


def reduce_document(db: Session, site_id: uuid.UUID, document: Dict[str, Any], holder_ids: Optional[Set[uuid.UUID]] = None) -> Dict[str, Any]:
    """`document` (a published site document) with the removals of `holder_ids` applied; when None, those of every cardholder in it and of the
    site's setup. Visitors' passes are left to app/passes.py."""
    if holder_ids is None and settings.cuts_at_once:
        document = cuts.cut(document, sitedoc.structure(db, site_id))
    entries = document.get("cardholders", [])
    ids = {uuid.UUID(e["id"]) for e in entries}
    ids -= set(db.execute(select(VisitorPass.cardholder_id).where(VisitorPass.site_id == site_id)).scalars())
    if holder_ids is not None:
        ids &= holder_ids
    if not ids:
        return document
    holders = {h.id: h for h in db.execute(select(Cardholder).where(Cardholder.id.in_(ids))).scalars()}
    groups: Dict[uuid.UUID, Set[str]] = {}
    for m in db.execute(select(CardholderGroup).where(CardholderGroup.cardholder_id.in_(ids), CardholderGroup.site_id == site_id)).scalars():
        groups.setdefault(m.cardholder_id, set()).add(str(m.group_id))
    creds: Dict[uuid.UUID, Dict[str, Credential]] = {}
    for c in db.execute(select(Credential).where(Credential.cardholder_id.in_(ids))).scalars():
        creds.setdefault(c.cardholder_id, {})[str(c.id)] = c
    out: List[Dict[str, Any]] = []
    for e in entries:
        hid = uuid.UUID(e["id"])
        if hid not in ids:
            out.append(e)
            continue
        r = _reduced(e, holders.get(hid), groups.get(hid, set()), creds.get(hid, {}))
        if r is not None:
            out.append(r)
    doc = copy.copy(document)
    doc["cardholders"] = out
    return doc


def _republish(db: Session, site: Site, by: Optional[uuid.UUID], now: datetime) -> str:
    """Store the site's (already updated) snapshot for its controllers. "sent", or "waiting" when it cannot be stored now."""
    try:
        with db.begin_nested():
            passes.republish(db, site, by, now)
    except passes.PassError as e:
        row = db.get(PendingRepublish, site.id)
        if row is None:
            db.add(PendingRepublish(site_id=site.id, tenant_id=site.tenant_id, since=now, error=e.detail[:500]))
        else:
            row.error = e.detail[:500]
        return "waiting"
    row = db.get(PendingRepublish, site.id)
    if row is not None:
        db.delete(row)
    return "sent"


def apply_site(db: Session, site_id: uuid.UUID, holder_ids: Optional[Set[uuid.UUID]], by: Optional[uuid.UUID], now: datetime) -> Optional[str]:
    """Apply the removals at one site (caller commits). None when the site's published settings did not carry anything to take away."""
    publishing.lock_site(db, site_id)
    snap = db.get(SitePublication, site_id)
    site = db.get(Site, site_id)
    if snap is None or site is None:
        return None
    published = crypto.open_json(snap.document)
    doc = reduce_document(db, site_id, published, holder_ids)
    if doc == published:
        return None
    snap.document = crypto.seal_json(doc)
    db.flush()
    return _republish(db, site, by, now)


def new_intercom_key(db: Session, site_id: uuid.UUID, intercom_id: str, secret_sha256: str, by: Optional[uuid.UUID], now: datetime) -> Optional[str]:
    """An intercom's relay key was made new (app/routes/intercoms.py `rotate`): the old one stops opening the door at once. The site's published
    settings get only the new hash; "sent", "waiting", or None when the site has never been published with this intercom."""
    publishing.lock_site(db, site_id)
    snap, site = db.get(SitePublication, site_id), db.get(Site, site_id)
    if snap is None or site is None:
        return None
    doc = crypto.open_json(snap.document)
    entries = doc.get("intercoms", [])
    if not any(e.get("id") == intercom_id for e in entries):
        return None
    doc = {**doc, "intercoms": [{**e, "secret_sha256": secret_sha256} if e.get("id") == intercom_id else e for e in entries]}
    snap.document = crypto.seal_json(doc)
    db.flush()
    return _republish(db, site, by, now)


def take_away_setup(db: Session, site_id: uuid.UUID, by: Optional[uuid.UUID], now: datetime) -> Optional[str]:
    """After a change to a site's setup is committed: whatever it took away reaches the doors now (ENT-6). Commits. None: nothing to take away."""
    state = apply_site(db, site_id, None, by, now)
    db.commit()
    return state


def sites_carrying(db: Session, tenant_id: uuid.UUID, holder_ids: Iterable[uuid.UUID]) -> List[uuid.UUID]:
    """The sites whose published settings name one of these cardholders."""
    wanted = {str(h) for h in holder_ids}
    out = [snap.site_id for snap in db.execute(select(SitePublication).where(SitePublication.tenant_id == tenant_id)).scalars()
           if wanted & {e["id"] for e in crypto.open_json(snap.document).get("cardholders", [])}]
    return sorted(out)


def take_away(db: Session, tenant_id: uuid.UUID, holder_ids: Iterable[uuid.UUID], by: Optional[uuid.UUID], now: datetime) -> Dict[str, str]:
    """After a removal is committed: apply it at every site that carries these cardholders, one site per transaction. {site_id: sent|waiting}."""
    ids = set(holder_ids)
    out: Dict[str, str] = {}
    for site_id in sites_carrying(db, tenant_id, ids):
        state = apply_site(db, site_id, ids, by, now)
        db.commit()
        if state is not None:
            out[str(site_id)] = state
    return out


def retry_pending(db: Session, now: datetime) -> int:
    """The worker: sites whose settings could not be stored. Returns how many were stored now."""
    done = 0
    for site_id in list(db.execute(select(PendingRepublish.site_id)).scalars()):
        publishing.lock_site(db, site_id)
        site = db.get(Site, site_id)
        if site is None or db.get(SitePublication, site_id) is None:
            db.delete(db.get(PendingRepublish, site_id))
        elif _republish(db, site, None, now) == "sent":
            done += 1
        db.commit()
    return done


def sweep(db: Session, now: datetime) -> int:
    """The worker's backstop: every published site, with every removal applied. Returns how many sites changed. A site that cannot be worked out
    is logged and does not hold up the others'."""
    changed = 0
    for site_id in list(db.execute(select(SitePublication.site_id)).scalars()):
        try:
            if apply_site(db, site_id, None, None, now) is not None:
                changed += 1
            db.commit()
        except Exception:  # noqa: BLE001 - one site's data must not keep another customer's removals from the doors
            log.exception("removal sweep: site %s failed", site_id)
            db.rollback()
    return changed


def site_state(db: Session, site_ids: Iterable[uuid.UUID]) -> Dict[uuid.UUID, str]:
    """Per site: `waiting` (settings not stored yet), `updating` (a controller has not applied the newest), or `current`."""
    ids = set(site_ids)
    if not ids:
        return {}
    out = {s: "current" for s in ids}
    newest = dict(db.execute(select(SettingsVersion.controller_id, func.max(SettingsVersion.version))
                             .where(SettingsVersion.site_id.in_(ids)).group_by(SettingsVersion.controller_id)).all())
    for c in db.execute(select(Controller).where(Controller.site_id.in_(ids), Controller.state == "claimed")).scalars():
        if c.applied_version < newest.get(c.id, 0):
            out[c.site_id] = "updating"
    for s in db.execute(select(PendingRepublish.site_id).where(PendingRepublish.site_id.in_(ids))).scalars():
        out[s] = "waiting"
    return out


def published_credentials(db: Session, site_ids: Iterable[uuid.UUID]) -> Set[str]:
    """The cards and PINs that are on in the published settings of every one of these sites (system session): only those are known to the doors
    (audit 2026-12-22, ENT-15: a new card is no working card before the publish that sends it)."""
    ids = set(site_ids)
    known = [{k["id"] for c in crypto.open_json(p.document).get("cardholders", []) if not c.get("suspended") for k in c.get("credentials", []) if k.get("enabled", True)}
             for p in db.execute(select(SitePublication).where(SitePublication.site_id.in_(ids))).scalars()]
    return set.intersection(*known) if known and len(known) == len(ids) else set()


OFFLINE_AFTER = timedelta(minutes=2)          # as the app shows it (web controllerState, app/consolefeed.py)


def doors_behind(db: Session, site_ids: Iterable[uuid.UUID], now: datetime) -> List[Dict[str, Any]]:
    """The doors whose controller has not applied the newest settings, by name, with since when it is offline (null: it is not): "Back door: not
    applied, offline since 14:02" (ARCHITECTURE §5)."""
    ids = set(site_ids)
    newest = dict(db.execute(select(SettingsVersion.controller_id, func.max(SettingsVersion.version))
                             .where(SettingsVersion.site_id.in_(ids)).group_by(SettingsVersion.controller_id)).all())
    late = {c.id: c for c in db.execute(select(Controller).where(Controller.site_id.in_(ids), Controller.state.notin_(("pending", "disabled")))).scalars()
            if c.applied_version < newest.get(c.id, 0)}
    out = []
    for d in db.execute(select(Door).where(Door.controller_id.in_(late)).order_by(Door.name)).scalars():
        seen = late[d.controller_id].last_seen
        offline = seen is not None and now - seen > OFFLINE_AFTER
        out.append({"door_id": str(d.id), "door": d.name, "site_id": str(d.site_id), "offline_since": seen.isoformat() if offline else None})
    return out


def worst(states: Iterable[str]) -> str:
    order = {"current": 0, "updating": 1, "waiting": 2}
    return max(states, key=lambda s: order[s], default="current")
