"""Door cards when somebody's PhotonID access changes (audit 2026-12-22, PID-12). CRITICAL: it decides whose card stops.

The directory's feed speaks of access to the PhotonEntry **app**. "Removed" there means that somebody has no role in the app any more: perhaps they
left, perhaps only that role was taken away, or ran out. Somebody who left one organization but has access in another is not even "removed". So a card
is never tied to the feed alone. The projection only notes that the access ended (`note_lost`); then the worker asks the directory whether the person
still belongs to the organization (`GET /v1/standing`, photonid directory contract):
- **left the organization, or disabled:** their cards and PINs there are suspended and taken off the doors at once, whatever the setting says;
- **still there, only the app access ended:** `LOST_ACCESS` decides. `ask` (the default): the card keeps working, and the People page asks the admin to
  suspend it or keep it. `suspend`: it is suspended. **Which of the two is Connor's decision, open;**
- **no answer:** nothing changes, the People page says that it is not known yet, and it is asked again every five minutes.
Once a day it asks for every cardholder linked to a person: somebody who had lost the app access before leaving sends no notice at all.

**Visitors' passes go with their host** (`hosts`): a pass is a way in like a card, and whoever may make them can make their own for next month. When the
host has left the organization or is disabled, the passes they made that are not over yet end at once. A host who only lost the app, or its role,
leaves them standing: they were given out rightly, and the front desk can end each.

An organization that switched PhotonEntry off is not asked about (the answer does not list it). If the daily look would suspend most of an
organization out of the blue (`MANY`: no removal in the feed said so), the directory is not believed: nobody is suspended and an error is logged. A
suspension is lifted by an admin only, and for somebody who left that stands (`kept`): the daily look does not lock them out again, until they are
back in the organization.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, passes, revocation
from app.config import settings
from app.models import Access, Cardholder, Person, Site, Tenant, VisitorPass
from photonid_directory_client import DirectoryError

log = logging.getLogger("photonentry.standing")
ASK_AGAIN = timedelta(minutes=5)
MANY = 5                            # from this many people at once, and more than half of them, "left" is not believed without a removal in the feed
PAGE = 100                          # ids the directory takes in one call
HOST_LEFT = "the host left the organization in PhotonID"
WHY = {"left": "left the organization in PhotonID", "app_access": "lost their access to PhotonEntry"}


def note_lost(db: Session, person_id: uuid.UUID, tenant_id: Optional[uuid.UUID], now: datetime) -> None:
    """The feed ended this person's access (in one organization, or everywhere): what it means for their cards is not known yet."""
    q = select(Cardholder).where(Cardholder.person_id == person_id, Cardholder.suspended.is_(False), Cardholder.access_lost_at.is_(None),
                                 Cardholder.access_lost_why != "kept")
    for h in db.execute(q if tenant_id is None else q.where(Cardholder.tenant_id == tenant_id)).scalars():
        h.access_lost_at, h.access_lost_why, h.access_asked_at = now, "unknown", None
        audit.record(db, actor_id=None, actor_label="PhotonID directory", actor_source="platform", action="cardholder.access_lost", tenant_id=h.tenant_id,
                     target_type="cardholder", target_id=h.id, name=h.name)


def note_back(db: Session, person_id: uuid.UUID, tenant_id: uuid.UUID) -> None:
    """They have access again: nothing to ask about. A suspension stays: an admin lifts it."""
    for h in db.execute(select(Cardholder).where(Cardholder.person_id == person_id, Cardholder.tenant_id == tenant_id,
                                                 Cardholder.access_lost_why != "")).scalars():
        clear(h)


def clear(h: Cardholder) -> None:
    h.access_lost_at, h.access_lost_why, h.access_asked_at = None, "", None


def decided(db: Session, h: Cardholder, suspended: bool) -> None:
    """An admin suspends somebody or lifts it. Lifting it for somebody who left (and has no access here again) stands."""
    keep = h.suspended_why == "left" and not suspended and db.get(Access, (h.person_id, h.tenant_id)) is None
    clear(h)
    h.suspended_why = ""
    if keep:
        h.access_lost_why = "kept"


def _ask(client: Any, person_ids: List[uuid.UUID]) -> Dict[str, Dict[str, Any]]:
    """`client.standing` of the reference client 1.2.0, for the 1.1.0 vendored here: use that once it is vendored again."""
    out: Dict[str, Dict[str, Any]] = {}
    for n in range(0, len(person_ids), PAGE):
        r = client._get("/v1/standing", {"person_id": [str(p) for p in person_ids[n:n + PAGE]]})
        if r.status_code != 200:
            raise DirectoryError(f"directory answered {r.status_code} to /v1/standing")
        out.update({p["person_id"]: p for p in r.json()["people"]})
    return out


def _is_gone(tenant_id: uuid.UUID, answer: Dict[str, Any]) -> bool:
    return answer["status"] != "active" or str(tenant_id) not in answer["organizations"]


def _suspend(db: Session, h: Cardholder, why: str) -> None:
    h.suspended, h.suspended_why = True, why
    clear(h)
    audit.record(db, actor_id=None, actor_label="PhotonID directory", actor_source="platform", action="cardholder.suspend", tenant_id=h.tenant_id,
                 target_type="cardholder", target_id=h.id, name=h.name, reason=WHY[why])


def _decide(db: Session, holders: List[Cardholder], client: Any, now: datetime) -> int:
    """Ask about these people and act on it. Returns how many were suspended. Commits."""
    try:
        answers = _ask(client, sorted({h.person_id for h in holders}))
    except (DirectoryError, KeyError, TypeError, ValueError) as e:
        log.warning("could not ask the directory who still belongs where: %s", e)
        answers = {}
    by_tenant: Dict[uuid.UUID, List[Cardholder]] = {}
    for h in holders:
        h.access_asked_at = now
        if str(h.person_id) in answers:
            by_tenant.setdefault(h.tenant_id, []).append(h)
    suspended: Dict[uuid.UUID, List[uuid.UUID]] = {}
    for tenant_id, asked in by_tenant.items():
        gone = [h for h in asked if _is_gone(tenant_id, answers[str(h.person_id)])]
        quiet = [h for h in asked if h.access_lost_why == ""]
        silent = [h for h in gone if h in quiet]
        if len(silent) >= MANY and len(silent) * 2 > len(quiet):
            log.error("organization %s: the directory says that %d of %d people are gone, and its feed said nothing: not believed", tenant_id, len(silent), len(quiet))
            gone = [h for h in gone if h not in silent]
        for h in asked:
            if h.access_lost_why == "kept":
                if h not in gone:
                    clear(h)                                     # back in the organization: leaving it again counts again
                continue
            if h in gone:
                _suspend(db, h, "left")
            elif h.access_lost_why == "unknown" and settings.lost_access == "suspend":
                _suspend(db, h, "app_access")
            elif h.access_lost_why == "unknown":
                h.access_lost_why = "app_only"
                continue
            else:
                continue
            suspended.setdefault(tenant_id, []).append(h.id)
    db.commit()
    for tenant_id, ids in suspended.items():
        revocation.take_away(db, tenant_id, ids, None, now)
    return sum(len(ids) for ids in suspended.values())


def _served() -> Any:
    return select(Cardholder).join(Tenant, Tenant.id == Cardholder.tenant_id).where(
        Tenant.status != "removed", Cardholder.person_id.is_not(None), Cardholder.suspended.is_(False))


def settle(db: Session, make_client: Any, now: datetime) -> int:
    """The worker, every pass: people whose access ended and whose cards wait for an answer."""
    holders = list(db.execute(_served().where(Cardholder.access_lost_why == "unknown", Cardholder.access_asked_at.is_(None) |
                                              (Cardholder.access_asked_at < now - ASK_AGAIN))).scalars())
    return _decide(db, holders, make_client(None), now) if holders else 0


def daily(db: Session, make_client: Any, now: datetime) -> int:
    """The worker, once a day: everybody with a card and a PhotonID person."""
    holders = list(db.execute(_served()).scalars())
    return _decide(db, holders, make_client(None), now) if holders else 0


def hosts(db: Session, make_client: Any, now: datetime) -> int:
    """The worker, every few minutes: visitors' passes, not over yet, whose host has no access to PhotonEntry any more. The directory says whether the
    host still belongs to the organization; if not, the passes end. No answer: they stay, and it is asked again. Returns how many ended."""
    rows = db.execute(select(VisitorPass).join(Tenant, Tenant.id == VisitorPass.tenant_id)
                      .outerjoin(Access, (Access.person_id == VisitorPass.host_person_id) & (Access.tenant_id == VisitorPass.tenant_id))
                      .outerjoin(Person, Person.id == VisitorPass.host_person_id)
                      .where(VisitorPass.revoked_at.is_(None), VisitorPass.valid_to > now, Tenant.status != "removed",
                             Access.person_id.is_(None) | Person.id.is_(None) | Person.active.is_(False))).scalars().all()
    if not rows:
        return 0
    try:
        answers = _ask(make_client(None), sorted({p.host_person_id for p in rows}))
    except (DirectoryError, KeyError, TypeError, ValueError) as e:
        log.warning("could not ask the directory whether the hosts of %d visitors' passes left: %s", len(rows), e)
        return 0
    by_site: Dict[uuid.UUID, List[VisitorPass]] = {}
    for p in rows:
        if str(p.host_person_id) in answers and _is_gone(p.tenant_id, answers[str(p.host_person_id)]):
            by_site.setdefault(p.site_id, []).append(p)
    for site_id, ended in by_site.items():
        passes.revoke_all(db, ended, db.get(Site, site_id), by_id=None, by_label="PhotonID directory", actor_source="platform", now=now, reason=HOST_LEFT)
        db.commit()
    return sum(len(ended) for ended in by_site.values())
