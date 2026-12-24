"""Cardholders (people who open doors: PhotonEntry's own records, decision 10), their access groups, and their credentials; bulk import from CSV.

Cardholders belong to the organization, and **to the sites of their access groups**: a cardholder with groups at a site is changed (name, email,
account link, suspension, validity, cards and PINs, removal) only by someone who manages cardholders at every one of those sites, and seen only by
someone who may see cardholders at one of them (a cardholder with no groups yet opens nothing and is open to every admin). A cardholder joins a
site's access group only through an admin of that site. So a site-limited admin can never give anyone another site's doors, nor take them over
(audit 2026-11-17, ENT-A-1).
Credentials (`entry.credential.issue`, sensitive) are readable by admins only. Card numbers and PINs are sealed, never returned (a card shows
its last digits, a PIN nothing), and fingerprinted so that a card or PIN cannot belong to two cardholders of one organization.
"""
from __future__ import annotations

import csv
import io
import re
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime
from typing import AbstractSet, Any, Dict, Iterator, List, Literal, Optional, Set, Tuple

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, ValidationError, model_validator
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import crypto, passes, pins, revocation, standing
from app.db import SystemSession, get_db
from app.deps import Ctx, require_somewhere
from app.document import Card
from app.models import Access, AccessGroup, Cardholder, CardholderGroup, Credential, Site, utcnow
from app.routes.common import log, not_empty, not_found, problem, site_of
from app.throttle import Throttle

router = APIRouter(prefix="/tenants/{tenant_id}")
MAX_IMPORT_ROWS = 5000
# "That card or PIN already belongs to someone" tells the asker that a PIN is in use somewhere in the organization (audit 2026-11-17, ENT-A-3).
# Each such answer is in the audit trail, an import stops at the first one, and a person gets a few a day: then no card or PIN is checked.
clash_throttle = Throttle(limit=10, window_s=86400)


class Clash(HTTPException):
    """The answer "already belongs to someone": it stays counted (`_checking_credentials`)."""


@contextmanager
def _checking_credentials(ctx: Ctx) -> Iterator[None]:
    """Around whatever looks cards or PINs up. The clash is counted **before** it is answered and given back when there was none: requests sent at
    the same moment would otherwise all pass the limit together."""
    key = str(ctx.who.id)
    if not clash_throttle.allow(key):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many cards or PINs that were already taken today: try again tomorrow")
    try:
        yield
    except Clash:
        raise
    except BaseException:
        clash_throttle.give_back(key)
        raise
    clash_throttle.give_back(key)


def _clash(db: Session, ctx: Ctx, holder_id: Optional[uuid.UUID], kind: str, where: str, detail: Any, code: int = 409) -> Clash:
    """Record a clash (audit entry, in a transaction of its own so a refused request keeps it); the answer to raise."""
    db.rollback()
    log(db, ctx, "credential.clash", target_type="cardholder", target_id=holder_id or "", kind=kind, where=where)
    db.commit()
    return Clash(code, detail)


class CardholderIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    ref: Optional[str] = Field(default=None, min_length=1, max_length=80)
    email: str = Field(default="", max_length=320)
    person_id: Optional[uuid.UUID] = None
    suspended: bool = False
    valid_from: Optional[datetime] = None
    valid_to: Optional[datetime] = None


class CardholderPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    ref: Optional[str] = Field(default=None, min_length=1, max_length=80)
    email: Optional[str] = Field(default=None, max_length=320)
    person_id: Optional[uuid.UUID] = None
    suspended: Optional[bool] = None
    valid_from: Optional[datetime] = None
    valid_to: Optional[datetime] = None


class GroupsIn(BaseModel):
    group_ids: List[uuid.UUID] = Field(max_length=200)


class CredentialIn(BaseModel):
    kind: Literal["card", "pin"]
    card: Optional[Card] = None
    pin: Optional[str] = Field(default=None, max_length=8)        # which are allowed: app/pins.py
    enabled: bool = True
    valid_from: Optional[datetime] = None
    valid_to: Optional[datetime] = None

    @model_validator(mode="after")
    def _shape(self) -> "CredentialIn":
        if (self.kind == "card") != (self.card is not None) or (self.kind == "pin") != (self.pin is not None):
            raise ValueError("a card credential has a card, a PIN credential a PIN, and nothing else")
        found = pins.problem(self.pin) if self.pin is not None else None
        if found:
            raise ValueError(found)
        return self


class CredentialPatch(BaseModel):
    enabled: Optional[bool] = None
    valid_from: Optional[datetime] = None
    valid_to: Optional[datetime] = None


def holder_view(h: Cardholder, groups: List[uuid.UUID], doors: str = "current") -> Dict[str, Any]:
    """`doors`: whether the controllers of the cardholder's sites have the newest settings (app/revocation.py `site_state`): `current`,
    `updating` (sent, not applied yet) or `waiting` (not sent yet: the worker retries). A suspension or a revoked card works at the doors only once
    this is `current`."""
    return {"id": str(h.id), "name": h.name, "ref": h.ref, "email": h.email, "person_id": str(h.person_id) if h.person_id else None,
            "suspended": h.suspended, "suspended_why": h.suspended_why or None,
            # Their PhotonID access ended; whether their card should go on is asked (app/standing.py): "unknown" or "app_only".
            "access_lost_at": h.access_lost_at.isoformat() if h.access_lost_at else None, "access_lost_why": h.access_lost_why or None, "valid_from": h.valid_from.isoformat() if h.valid_from else None,
            "valid_to": h.valid_to.isoformat() if h.valid_to else None, "groups": sorted(str(g) for g in groups), "doors": doors}


def _view(db: Session, h: Cardholder, left: Set[uuid.UUID] = frozenset()) -> Dict[str, Any]:
    """`left`: sites the cardholder has just left, whose doors are still to hear of it."""
    members = _memberships(db, [h.id])[h.id]
    sites = {m.site_id for m in members} | set(left)
    states = revocation.site_state(db, sites)
    # `behind`: which doors, when some have not applied the newest settings (audit 2026-12-22, ENT-9).
    return {**holder_view(h, [m.group_id for m in members], revocation.worst(states.values())), "behind": revocation.doors_behind(db, sites, utcnow())}



def _take_away(ctx: Ctx, holder_ids: List[uuid.UUID]) -> None:
    """After a change is committed: whatever it took away reaches the doors now, at every site that has the cardholder (app/revocation.py)."""
    with SystemSession() as s:
        revocation.take_away(s, ctx.tenant_id, holder_ids, ctx.who.id, utcnow())
        passes.by_hand(s, holder_ids, by_id=ctx.who.id, by_label=ctx.who.label, actor_source=ctx.source, now=utcnow())


def credential_view(c: Credential, published: Set[str] = frozenset()) -> Dict[str, Any]:
    """`published`: it is on in the settings last published at every site of the cardholder: the doors know it (or are about to)."""
    return {"id": str(c.id), "published": str(c.id) in published, "kind": c.kind, "card_format": c.card_format, "card_facility": c.card_facility, "hint": c.hint, "enabled": c.enabled,
            "valid_from": c.valid_from.isoformat() if c.valid_from else None, "valid_to": c.valid_to.isoformat() if c.valid_to else None}


def _memberships(db: Session, holder_ids: List[uuid.UUID]) -> Dict[uuid.UUID, List[CardholderGroup]]:
    out: Dict[uuid.UUID, List[CardholderGroup]] = {h: [] for h in holder_ids}
    if holder_ids:
        for m in db.execute(select(CardholderGroup).where(CardholderGroup.cardholder_id.in_(holder_ids))).scalars():
            out[m.cardholder_id].append(m)
    return out


def _groups_of(db: Session, holder_ids: List[uuid.UUID]) -> Dict[uuid.UUID, List[uuid.UUID]]:
    return {h: [m.group_id for m in ms] for h, ms in _memberships(db, holder_ids).items()}


def sites_of(db: Session, holder_id: uuid.UUID) -> Set[uuid.UUID]:
    """The sites a cardholder belongs to: those of its access groups."""
    return {m.site_id for m in _memberships(db, [holder_id])[holder_id]}


def visible(ctx: Ctx, sites: Set[uuid.UUID], capability: str) -> bool:
    """A cardholder with no groups is everyone's; otherwise the person needs `capability` at one of its sites."""
    return not sites or any(ctx.can(capability, s) for s in sites)


def need_everywhere(ctx: Ctx, sites: Set[uuid.UUID], capability: str) -> None:
    """403 unless the person has `capability` at every site the cardholder belongs to."""
    for s in sorted(sites):
        ctx.need(capability, s)


def _holder(db: Session, ctx: Ctx, holder_id: uuid.UUID, capability: str = "entry.cardholders.view", change: bool = False) -> Cardholder:
    """The cardholder, if this organization's and seen by the person (404 otherwise); with `change`, also `capability` at all of its sites (403)."""
    h = db.get(Cardholder, holder_id)
    if h is None or h.tenant_id != ctx.tenant_id:
        raise not_found()
    sites = sites_of(db, h.id)
    if not visible(ctx, sites, "entry.cardholders.view"):
        raise not_found()
    if change:
        need_everywhere(ctx, sites, capability)
    elif not visible(ctx, sites, capability):
        raise not_found()
    return h


def _check_person(db: Session, ctx: Ctx, person_id: Optional[uuid.UUID], holder_id: Optional[uuid.UUID] = None) -> None:
    """A cardholder is linked only to a person who has PhotonEntry access in this organization (photonid: an active member with an Entry role),
    and a person to one cardholder of the organization at most (their app opens that record's doors)."""
    if person_id is None:
        return
    if db.execute(select(Access).where(Access.tenant_id == ctx.tenant_id, Access.person_id == person_id)).scalar_one_or_none() is None:
        raise problem({"code": "not_a_member", "detail": "That person has no PhotonEntry access in this organization"})
    with SystemSession() as s:                  # the whole organization's, also those this admin cannot see (at another site)
        other = s.execute(select(Cardholder).where(Cardholder.tenant_id == ctx.tenant_id, Cardholder.person_id == person_id,
                                                   Cardholder.id != (holder_id or uuid.uuid4()))).scalars().first()
    if other is not None:
        who = other.name if db.get(Cardholder, other.id) is not None else "someone at a site you cannot see"
        raise problem({"code": "person_linked", "detail": f"That person is already linked to {who}"}, 409)


def _check_validity(valid_from: Optional[datetime], valid_to: Optional[datetime]) -> None:
    for t in (valid_from, valid_to):
        if t is not None and t.tzinfo is None:
            raise problem({"code": "invalid", "detail": "Times need a time zone"})
    if valid_from and valid_to and valid_to <= valid_from:
        raise problem({"code": "invalid", "detail": "valid_to must be after valid_from"})


@router.get("/cardholders")
def list_cardholders(ctx: Ctx = Depends(require_somewhere("entry.cardholders.view")), db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    rows = db.execute(select(Cardholder).where(Cardholder.tenant_id == ctx.tenant_id).order_by(Cardholder.name)).scalars().all()
    members = _memberships(db, [h.id for h in rows])
    states = revocation.site_state(db, {m.site_id for ms in members.values() for m in ms})
    return [holder_view(h, [m.group_id for m in members[h.id]], revocation.worst(states[m.site_id] for m in members[h.id])) for h in rows
            if visible(ctx, {m.site_id for m in members[h.id]}, "entry.cardholders.view")]


@router.post("/cardholders", status_code=201)
def add_cardholder(body: CardholderIn, ctx: Ctx = Depends(require_somewhere("entry.cardholders.manage")), db: Session = Depends(get_db)) -> Dict[str, Any]:
    _check_validity(body.valid_from, body.valid_to)
    _check_person(db, ctx, body.person_id)
    h = Cardholder(id=uuid.uuid4(), tenant_id=ctx.tenant_id, **body.model_dump())
    db.add(h)
    try:
        db.flush()
    except IntegrityError:
        raise problem({"code": "ref_exists", "detail": "Another cardholder has that reference"}, 409)
    log(db, ctx, "cardholder.add", target_type="cardholder", target_id=h.id, name=h.name)
    db.commit()
    return holder_view(h, [])


@router.get("/cardholders/{holder_id}")
def get_cardholder(holder_id: uuid.UUID, ctx: Ctx = Depends(require_somewhere("entry.cardholders.view")), db: Session = Depends(get_db)) -> Dict[str, Any]:
    return _view(db, _holder(db, ctx, holder_id))


@router.patch("/cardholders/{holder_id}")
def patch_cardholder(holder_id: uuid.UUID, body: CardholderPatch, ctx: Ctx = Depends(require_somewhere("entry.cardholders.manage")),
                     db: Session = Depends(get_db)) -> Dict[str, Any]:
    h = _holder(db, ctx, holder_id, "entry.cardholders.manage", change=True)
    changes = not_empty(body.model_dump(exclude_unset=True), "name", "email", "suspended")
    if changes.get("person_id", h.person_id) != h.person_id:      # the same link again is no new link: it may have lost its access since
        _check_person(db, ctx, changes["person_id"], h.id)
        standing.clear(h)
        h.suspended_why = ""                                       # it was about the person before
    if changes.get("suspended", h.suspended) != h.suspended:
        standing.decided(db, h, changes["suspended"])
    for k, v in changes.items():
        setattr(h, k, v)
    _check_validity(h.valid_from, h.valid_to)
    try:
        db.flush()
    except IntegrityError:
        raise problem({"code": "ref_exists", "detail": "Another cardholder has that reference"}, 409)
    log(db, ctx, "cardholder.change", target_type="cardholder", target_id=h.id, fields=sorted(changes))
    db.commit()
    _take_away(ctx, [h.id])
    return _view(db, h)


@router.post("/cardholders/{holder_id}/keep")
def keep_cards(holder_id: uuid.UUID, ctx: Ctx = Depends(require_somewhere("entry.cardholders.manage")), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Their access to the app ended, and an admin decides that their cards go on working (audit 2026-12-22, PID-12)."""
    h = _holder(db, ctx, holder_id, "entry.cardholders.manage", change=True)
    if h.access_lost_at is not None:
        standing.clear(h)
        log(db, ctx, "cardholder.keep", target_type="cardholder", target_id=h.id, name=h.name)
        db.commit()
    return _view(db, h)


@router.delete("/cardholders/{holder_id}", status_code=204)
def remove_cardholder(holder_id: uuid.UUID, ctx: Ctx = Depends(require_somewhere("entry.cardholders.manage")), db: Session = Depends(get_db)) -> None:
    h = _holder(db, ctx, holder_id, "entry.cardholders.manage", change=True)   # a site-limited admin cannot take away another site's access
    memberships = db.execute(select(CardholderGroup).where(CardholderGroup.cardholder_id == h.id)).scalars().all()
    sites = {m.site_id for m in memberships}
    for m in memberships:
        db.delete(m)
    if db.execute(select(Credential.id).where(Credential.cardholder_id == h.id)).first():
        if not (all(ctx.can("entry.credential.issue", s) for s in sites) and ctx.can_somewhere("entry.credential.issue")):
            raise problem({"code": "not_allowed", "detail": "Removing this cardholder revokes their credentials"}, 403)
        for c in db.execute(select(Credential).where(Credential.cardholder_id == h.id)).scalars():
            db.delete(c)
    db.delete(h)
    log(db, ctx, "cardholder.remove", target_type="cardholder", target_id=h.id, name=h.name)
    db.commit()
    _take_away(ctx, [h.id])


@router.put("/cardholders/{holder_id}/groups")
def set_groups(holder_id: uuid.UUID, body: GroupsIn, ctx: Ctx = Depends(require_somewhere("entry.cardholders.manage")),
               db: Session = Depends(get_db)) -> Dict[str, Any]:
    """The cardholder's access groups, all sites together. Every group added or removed must be at a site where the person manages cardholders."""
    h = _holder(db, ctx, holder_id)
    current = {m.group_id: m for m in db.execute(select(CardholderGroup).where(CardholderGroup.cardholder_id == h.id)).scalars()}
    wanted = set(body.group_ids)
    added, removed, left = [], [], set()
    for gid in wanted - set(current):
        g = db.get(AccessGroup, gid)
        if g is None or g.tenant_id != ctx.tenant_id:
            raise problem({"code": "no_such_group", "detail": "One of the groups does not exist"})
        ctx.need("entry.cardholders.manage", g.site_id)
        db.add(CardholderGroup(cardholder_id=h.id, group_id=g.id, tenant_id=ctx.tenant_id, site_id=g.site_id))
        added.append(str(g.id))
    for gid in set(current) - wanted:
        ctx.need("entry.cardholders.manage", current[gid].site_id)
        left.add(current[gid].site_id)
        db.delete(current[gid])
        removed.append(str(gid))
    log(db, ctx, "cardholder.groups", target_type="cardholder", target_id=h.id, added=sorted(added), removed=sorted(removed))
    db.commit()
    if removed:
        _take_away(ctx, [h.id])
    return _view(db, h, left)


# ---- credentials ----


def _seal(body: CredentialIn) -> Tuple[str, str, str]:
    """(sealed value, fingerprint, hint)."""
    if body.card is not None:
        number = str(body.card.number)
        return (crypto.seal(number), crypto.fingerprint("card", f"{body.card.format}:{body.card.facility}:{number}"), "…" + number[-3:])
    return crypto.seal(body.pin or ""), crypto.fingerprint("pin", body.pin or ""), ""


@router.get("/cardholders/{holder_id}/credentials")
def list_credentials(holder_id: uuid.UUID, ctx: Ctx = Depends(require_somewhere("entry.credential.issue")),
                     db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    h = _holder(db, ctx, holder_id, "entry.credential.issue")
    with SystemSession() as s:
        published = revocation.published_credentials(s, sites_of(db, h.id))
    return [credential_view(c, published) for c in db.execute(select(Credential).where(Credential.cardholder_id == h.id).order_by(Credential.created_at)).scalars()]


@router.post("/cardholders/{holder_id}/credentials", status_code=201)
def add_credential(holder_id: uuid.UUID, body: CredentialIn, ctx: Ctx = Depends(require_somewhere("entry.credential.issue")),
                   db: Session = Depends(get_db)) -> Dict[str, Any]:
    h = _holder(db, ctx, holder_id, "entry.credential.issue", change=True)
    _check_validity(body.valid_from, body.valid_to)
    c = _new_credential(ctx, h, body)
    with _checking_credentials(ctx):
        db.add(c)
        try:
            db.flush()
        except IntegrityError:
            raise _clash(db, ctx, holder_id, body.kind, "add",
                         {"code": "credential_exists", "detail": "That card or PIN already belongs to someone in this organization"})
        log(db, ctx, "credential.issue", target_type="credential", target_id=c.id, cardholder=str(h.id), kind=c.kind, hint=c.hint)
        db.commit()
    return credential_view(c)


def _new_credential(ctx: Ctx, h: Cardholder, body: CredentialIn) -> Credential:
    sealed, fingerprint, hint = _seal(body)
    return Credential(id=uuid.uuid4(), tenant_id=ctx.tenant_id, cardholder_id=h.id, kind=body.kind,
                      card_format=body.card.format if body.card else None, card_facility=body.card.facility if body.card else None,
                      value_sealed=sealed, fingerprint=fingerprint, hint=hint, enabled=body.enabled, valid_from=body.valid_from,
                      valid_to=body.valid_to)


def _credential(db: Session, ctx: Ctx, holder_id: uuid.UUID, credential_id: uuid.UUID) -> Credential:
    _holder(db, ctx, holder_id, "entry.credential.issue", change=True)
    c = db.get(Credential, credential_id)
    if c is None or c.tenant_id != ctx.tenant_id or c.cardholder_id != holder_id:
        raise not_found()
    return c


@router.patch("/cardholders/{holder_id}/credentials/{credential_id}")
def patch_credential(holder_id: uuid.UUID, credential_id: uuid.UUID, body: CredentialPatch,
                     ctx: Ctx = Depends(require_somewhere("entry.credential.issue")),
                     db: Session = Depends(get_db)) -> Dict[str, Any]:
    c = _credential(db, ctx, holder_id, credential_id)
    changes = not_empty(body.model_dump(exclude_unset=True), "enabled")
    for k, v in changes.items():
        setattr(c, k, v)
    _check_validity(c.valid_from, c.valid_to)
    log(db, ctx, "credential.change", target_type="credential", target_id=c.id, fields=sorted(changes))
    db.commit()
    _take_away(ctx, [holder_id])
    return credential_view(c)


@router.delete("/cardholders/{holder_id}/credentials/{credential_id}", status_code=204)
def revoke_credential(holder_id: uuid.UUID, credential_id: uuid.UUID, ctx: Ctx = Depends(require_somewhere("entry.credential.issue")),
                      db: Session = Depends(get_db)) -> None:
    c = _credential(db, ctx, holder_id, credential_id)
    db.delete(c)
    log(db, ctx, "credential.revoke", target_type="credential", target_id=c.id, kind=c.kind, hint=c.hint)
    db.commit()
    _take_away(ctx, [holder_id])


# ---- bulk import ----


class ImportIn(BaseModel):
    site_id: uuid.UUID = Field(description="The site whose access groups the `groups` column names")
    csv: str = Field(max_length=2_000_000)
    dry_run: bool = True


COLUMNS = {"name", "ref", "email", "card_format", "card_facility", "card_number", "pin", "groups"}


@router.post("/cardholders/import")
def import_cardholders(body: ImportIn, ctx: Ctx = Depends(require_somewhere("entry.cardholders.manage")), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Cardholders from a spreadsheet: columns `name` (required), `ref`, `email`, `card_format` (h10301, w34, raw; default h10301),
    `card_facility`, `card_number`, `pin`, `groups` (names of the site's access groups, separated by `;`).

    A row with a `ref` that already exists updates that cardholder (name, email; groups and credentials are added, never removed). Every row is
    checked first; if any row has a problem nothing is written and every problem is listed with its line. `dry_run` (the default) only checks."""
    site = site_of(db, ctx, body.site_id, "entry.cardholders.manage")
    issue = ctx.can("entry.credential.issue", site.id)
    reader = csv.DictReader(io.StringIO(body.csv.lstrip("\ufeff")))
    headers = {(h or "").strip().lower() for h in _first_line(reader)}
    if "name" not in headers or headers - COLUMNS:
        raise problem({"code": "bad_columns", "detail": f"Columns must include name and may be: {', '.join(sorted(COLUMNS))}"})
    if not body.dry_run and not db.execute(text("SELECT pg_try_advisory_xact_lock(hashtext('import:' || :t))"), {"t": str(ctx.tenant_id)}).scalar():
        raise problem({"code": "import_running", "detail": "Another import into this organization is running: try again when it is done"}, 409)
    with _checking_credentials(ctx) if issue and headers & {"card_number", "pin"} else nullcontext():
        return _import(db, ctx, site, reader, issue, body.dry_run)


def _first_line(reader: csv.DictReader) -> List[str]:
    try:
        return list(reader.fieldnames or [])
    except csv.Error as e:
        raise problem({"code": "bad_file", "detail": f"This is not a CSV file: {e}"})


def _taken(db: Session, ctx: Ctx, issue: bool) -> Tuple[Set[str], Set[str], Set[str]]:
    """The references and the cards and PINs that somebody in the organization has, also people this admin cannot see (at another site); and which of the
    cards and PINs are those people's. Read under row-level security they were missing: the import then broke at the insert, uncounted, and that alone
    said that somebody has them."""
    seen = set(db.execute(select(Credential.fingerprint).where(Credential.tenant_id == ctx.tenant_id)).scalars()) if issue else set()
    with SystemSession() as s:
        refs = set(s.execute(select(Cardholder.ref).where(Cardholder.tenant_id == ctx.tenant_id, Cardholder.ref.is_not(None))).scalars())
        prints = set(s.execute(select(Credential.fingerprint).where(Credential.tenant_id == ctx.tenant_id)).scalars()) if issue else set()
    return refs, prints, prints - seen


def _import(db: Session, ctx: Ctx, site: Site, reader: csv.DictReader, issue: bool, dry_run: bool) -> Dict[str, Any]:
    groups = {g.name.lower(): g for g in db.execute(select(AccessGroup).where(AccessGroup.site_id == site.id)).scalars()}
    existing = {h.ref: h for h in db.execute(select(Cardholder).where(Cardholder.tenant_id == ctx.tenant_id, Cardholder.ref.is_not(None))).scalars()}
    known_refs, known_prints, hidden_prints = _taken(db, ctx, issue)
    plan: List[Dict[str, Any]] = []
    errors: List[str] = []
    seen_refs, seen_prints = set(), set()
    try:
        for line, raw in enumerate(reader, start=2):
            if line - 1 > MAX_IMPORT_ROWS:
                raise problem({"code": "too_many_rows", "detail": f"At most {MAX_IMPORT_ROWS} rows per import"})
            try:
                planned = _plan_row(_cells(raw), groups, existing, issue, known_refs, known_prints, seen_refs, seen_prints, hidden_prints)
                if planned["holder"] is not None:
                    _may_update(db, ctx, planned["holder"], bool(planned["credentials"]))
                plan.append(planned)
            except Taken as e:
                # Stop at the first card, PIN or reference that somebody holds: each such answer says that it is in use (ENT-A-3).
                # Not the line, and not the problems before it, when it is the PIN of somebody this admin cannot see: whoever knows a PIN opens that door.
                # A file of 5,000 guesses would else name one that opens another building, ten times a day.
                problems = [str(e)] if e.secret else errors + [f"line {line}: {e}; nothing after this line was checked"]
                detail = {"code": "invalid_rows", "problems": problems}
                raise problem(detail) if e.kind == "ref" else _clash(db, ctx, None, e.kind, f"import line {line}", detail, 422)
            except ValueError as e:
                errors.append(f"line {line}: {e}")
    except csv.Error as e:
        raise problem({"code": "bad_file", "detail": f"This is not a CSV file: {e}"})
    if errors:
        raise problem({"code": "invalid_rows", "problems": errors})
    summary = {"rows": len(plan), "new": sum(1 for p in plan if p["holder"] is None), "updated": sum(1 for p in plan if p["holder"] is not None),
               "credentials": sum(len(p["credentials"]) for p in plan)}
    if dry_run:
        if summary["credentials"]:
            log(db, ctx, "cardholder.import_check", site_id=site.id, target_type="site", target_id=site.id, **summary)
            db.commit()
        return {"dry_run": True, **summary}
    try:
        for p in plan:
            h = p["holder"]
            if h is None:
                h = Cardholder(id=uuid.uuid4(), tenant_id=ctx.tenant_id, name=p["name"], ref=p["ref"], email=p["email"])
                db.add(h)
                db.flush()
            else:
                h.name, h.email = p["name"], p["email"] or h.email
            have = {m.group_id for m in db.execute(select(CardholderGroup).where(CardholderGroup.cardholder_id == h.id)).scalars()}
            for g in p["groups"]:
                if g.id not in have:
                    db.add(CardholderGroup(cardholder_id=h.id, group_id=g.id, tenant_id=ctx.tenant_id, site_id=site.id))
            for cred in p["credentials"]:
                db.add(_new_credential(ctx, h, cred))
        db.flush()
    except IntegrityError as e:
        # Somebody was given that reference, card or PIN by hand after the check above. Nothing of the import stays.
        raise _lost_the_race(db, ctx, e)
    log(db, ctx, "cardholder.import", site_id=site.id, target_type="site", target_id=site.id, **summary)
    db.commit()
    return {"dry_run": False, **summary}


def _lost_the_race(db: Session, ctx: Ctx, e: IntegrityError) -> Exception:
    what = getattr(getattr(e.orig, "diag", None), "constraint_name", None)
    if what == "uq_credential_fingerprint":
        return _clash(db, ctx, None, "import", "import", {"code": "credential_exists", "detail": "A card or PIN in the file was given to someone a moment "
                                                          "ago. Nothing was imported: try again to see which line"})
    if what == "uq_cardholder_ref":
        return problem({"code": "ref_exists", "detail": "A reference in the file was given to someone a moment ago. Nothing was imported: try again to see "
                                                        "which line"}, 409)
    return e


def _cells(raw: Dict[Optional[str], Any]) -> Dict[str, str]:
    """A line's cells by column. A spreadsheet may leave empty ones past the last column; one with something in it belongs nowhere."""
    if any(cell.strip() for cell in raw.get(None) or []):
        raise ValueError("more cells than columns")
    return {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k is not None}


class Taken(ValueError):
    """A card, PIN or reference (`kind`) of the file that someone in the organization already holds. `secret`: which one is not said."""
    def __init__(self, kind: str, message: str, secret: bool = False) -> None:
        super().__init__(message)
        self.kind, self.secret = kind, secret


def _may_update(db: Session, ctx: Ctx, h: Cardholder, credentials: bool) -> None:
    """An import updates an existing cardholder only where the person could change it by hand (every site it belongs to)."""
    for site_id in sites_of(db, h.id):
        if not ctx.can("entry.cardholders.manage", site_id) or (credentials and not ctx.can("entry.credential.issue", site_id)):
            raise ValueError(f"ref {h.ref} is someone with access at a site where you do not manage cardholders")


def _plan_row(row: Dict[str, str], groups: Dict[str, AccessGroup], existing: Dict[str, Cardholder], issue: bool, known_refs: set,
              known_prints: set, seen_refs: set, seen_prints: set, hidden_prints: AbstractSet[str] = frozenset()) -> Dict[str, Any]:
    name = row.get("name", "")
    if not name or len(name) > 128:
        raise ValueError("a name is required (at most 128 characters)")
    ref = row.get("ref") or None
    if ref:
        if ref in seen_refs:
            raise ValueError(f"ref {ref} appears twice")
        if ref in known_refs and ref not in existing:
            raise Taken("ref", f"ref {ref} already belongs to someone at a site you cannot see")
        seen_refs.add(ref)
    names = list(dict.fromkeys(g.strip().lower() for g in (row.get("groups") or "").split(";") if g.strip()))
    missing = [n for n in names if n not in groups]
    if missing:
        raise ValueError(f"no access group named {', '.join(missing)} at this site")
    creds: List[CredentialIn] = []
    try:
        if row.get("card_number"):
            facility = row.get("card_facility") or None
            creds.append(CredentialIn(kind="card", card=Card(format=row.get("card_format") or "h10301",
                                                             facility=int(facility) if facility else None, number=int(row["card_number"]))))
        if row.get("pin"):
            creds.append(CredentialIn(kind="pin", pin=row["pin"]))
    except (ValidationError, ValueError) as e:
        raise ValueError(_first_error(e)) from e
    if creds and not issue:
        raise ValueError("you may not issue credentials")
    for c in creds:
        _, fp, _ = _seal(c)
        what = "card" if c.kind == "card" else "PIN"
        if fp in seen_prints:
            raise ValueError(f"that {what} is on another line of this file")
        if fp in hidden_prints and c.kind == "pin":
            raise Taken("pin", "A PIN in this file already belongs to someone at a site you cannot see, and we do not say which. Leave the pin column empty, and "
                               "give each person a PIN on their own page (Suggest one)", secret=True)
        if fp in known_prints:
            raise Taken(c.kind, f"that {what} already belongs to someone")
        seen_prints.add(fp)
    return {"name": name, "ref": ref, "email": row.get("email", ""), "holder": existing.get(ref) if ref else None,
            "groups": [groups[n] for n in names], "credentials": creds}


def _first_error(e: Exception) -> str:
    if isinstance(e, ValidationError):
        msg = e.errors()[0]["msg"]
        return re.sub(r"^Value error, ", "", msg)
    return "a number is not a number"
