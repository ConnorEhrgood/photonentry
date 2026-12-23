"""Publishing a site document to its controllers (CRITICAL): compile it for each controller with doors at the site and store a new settings
version wherever the settings changed. An admin's publish (app/routes/config.py) and a new visitor's pass (app/passes.py) store nothing when any
controller's settings cannot be compiled: a site is published whole or not at all. Taking access away does not wait for that (`partial`)."""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app import crypto
from app.compiler.axis import CompileError, compile_controller, empty, only_less
from app.document import SiteDocument
from app.link.pgstore import notify
from app.link.protocol import Inventory
from app.models import Controller, SettingsVersion, Site


class PublishError(Exception):
    def __init__(self, problems: List[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


PRUNE = text(
    "DELETE FROM settings_version sv USING controller c WHERE sv.controller_id = c.id AND sv.version < LEAST("
    "(SELECT max(s2.version) FROM settings_version s2 WHERE s2.controller_id = c.id) - 1, "
    "CASE WHEN c.applied_version > 0 THEN c.applied_version ELSE 2147483647 END)")


def prune(db: Session) -> int:
    """The worker (system session): old settings versions are of no use, and each holds every card and PIN of its site. Keep each controller's
    newest, the one before it, and the one it has applied (audit 2026-11-17, ENT-A-4). Returns how many went."""
    n = db.execute(PRUNE).rowcount
    db.commit()
    return n


def lock_site(db: Session, site_id: uuid.UUID) -> None:
    """One writer of a site's settings at a time (audit 2026-11-17, ENT-A-6): an admin's publish, a pass, a commissioning sign-off and a removal
    each take this before reading what was published, and hold it until their transaction ends (it can be taken again in the same one)."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('publish:' || :s))"), {"s": str(site_id)})


def _latest(db: Session, controller_id: uuid.UUID) -> Tuple[int, Optional[Dict[str, Any]]]:
    row = db.execute(select(SettingsVersion).where(SettingsVersion.controller_id == controller_id)
                     .order_by(SettingsVersion.version.desc()).limit(1)).scalar_one_or_none()
    return (row.version, crypto.open_json(row.document)) if row else (0, None)


def _store_one(db: Session, c: Controller, site: Site, latest: Tuple[int, Optional[Dict[str, Any]]], settings: Dict[str, Any],
               created_by: Optional[uuid.UUID]) -> Dict[str, Any]:
    if latest[1] == settings:
        return {"controller_id": str(c.id), "version": latest[0], "changed": False}
    version = latest[0] + 1
    db.add(SettingsVersion(controller_id=c.id, version=version, tenant_id=site.tenant_id, site_id=site.id, document=crypto.seal_json(settings),
                           created_by=created_by))
    notify(db, c.id)
    return {"controller_id": str(c.id), "version": version, "changed": True}


def store(db: Session, site: Site, doc: SiteDocument, created_by: Optional[uuid.UUID], partial: bool = False) -> List[Dict[str, Any]]:
    """Each controller's {controller_id, version, changed}. Raises PublishError (nothing stored) when a controller's settings cannot be compiled.

    `partial`, for what takes access away (audit 2026-12-22, ENT-4): a controller with a problem must not keep a removed card working at the
    others. Everything that compiles is stored; the controller that does not gets its last settings with only access taken away, and its entry
    has the `problems` (the caller tries again later).

    A controller that has had settings before always gets some (ENT-5): with no door left, or out of service, empty ones, so that it does not
    go on opening doors for the cards it has."""
    lock_site(db, site.id)
    controllers = db.execute(select(Controller).where(Controller.site_id == site.id, Controller.state != "pending")
                             .order_by(Controller.name)).scalars().all()
    compiled: List[Tuple[Controller, Tuple[int, Optional[Dict[str, Any]]], Dict[str, Any], List[str]]] = []
    problems: List[str] = []
    for c in controllers:
        latest = _latest(db, c.id)
        if c.state != "claimed" or not any(d.controller_id == str(c.id) for d in doc.doors):
            if latest[1] is not None:                # else it never had anything: nothing to take away
                compiled.append((c, latest, empty(str(c.id), str(site.id), doc.timezone), []))
            continue
        try:
            inv = Inventory.model_validate(c.inventory) if c.inventory is not None else None
            compiled.append((c, latest, compile_controller(doc, str(c.id), inv), []))
        except CompileError as e:
            problems += e.problems
            compiled.append((c, latest, only_less(latest[1], doc) if latest[1] is not None else {}, e.problems))
    if problems and not partial:
        raise PublishError(sorted(set(problems)))
    out = []
    for c, latest, settings, wrong in compiled:
        done = _store_one(db, c, site, latest, settings, created_by) if settings else {"controller_id": str(c.id), "version": 0, "changed": False}
        out.append({**done, "problems": wrong} if wrong else done)
    return out


def retire(db: Session, c: Controller, site: Site, by: Optional[uuid.UUID]) -> bool:
    """Empty settings for a controller on its way out of service (audit ENT-5). False when it never had any: there is nothing to take away."""
    lock_site(db, site.id)
    latest = _latest(db, c.id)
    if latest[1] is None:
        return False
    _store_one(db, c, site, latest, empty(str(c.id), str(site.id), latest[1]["timezone"]), by)
    return True
