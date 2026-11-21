"""Publishing a site document to its controllers (CRITICAL): compile it for each controller with doors at the site and store a new settings
version wherever the settings changed; nothing is stored when any controller's settings cannot be compiled (a site is published whole or not at
all). Used by an admin's publish (app/routes/config.py) and by visitors' passes (app/passes.py)."""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app import crypto
from app.compiler.axis import CompileError, compile_controller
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


def store(db: Session, site: Site, doc: SiteDocument, created_by: Optional[uuid.UUID]) -> List[Dict[str, Any]]:
    """Each controller's {controller_id, version, changed}. Raises PublishError (nothing stored) when a controller's settings cannot be compiled."""
    lock_site(db, site.id)
    controllers = db.execute(select(Controller).where(Controller.site_id == site.id, Controller.state != "pending")
                             .order_by(Controller.name)).scalars().all()
    compiled, problems = [], []
    for c in controllers:
        if not any(d.controller_id == str(c.id) for d in doc.doors):
            continue                                 # a controller with no doors mapped yet gets nothing
        try:
            inv = Inventory.model_validate(c.inventory) if c.inventory is not None else None
            compiled.append((c, compile_controller(doc, str(c.id), inv)))
        except CompileError as e:
            problems += e.problems
    if problems:
        raise PublishError(sorted(set(problems)))
    out = []
    for c, settings in compiled:
        latest = db.execute(select(SettingsVersion).where(SettingsVersion.controller_id == c.id)
                            .order_by(SettingsVersion.version.desc()).limit(1)).scalar_one_or_none()
        if latest is not None and crypto.open_json(latest.document) == settings:
            out.append({"controller_id": str(c.id), "version": latest.version, "changed": False})
            continue
        version = (latest.version if latest else 0) + 1
        db.add(SettingsVersion(controller_id=c.id, version=version, tenant_id=site.tenant_id, site_id=site.id, document=crypto.seal_json(settings),
                               created_by=created_by))
        notify(db, c.id)
        out.append({"controller_id": str(c.id), "version": version, "changed": True})
    return out
