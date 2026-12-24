"""PhotonEntry's data model.

1. **The directory copy** (organizations, sites, people, access), written by the sync only, as in every Photon product (suite §5). The
   organization is called a tenant here and holds the directory's organization id. No foreign keys between the four kinds: they arrive in any
   order.
2. **Controllers and the link**: claimed controllers, the settings versions published to them, the commands waiting for them, and their door
   events. Written by the link service (system role) and, for publishing and commands, by the API's routes (app role, under row-level security).
3. **The access configuration**: per site, its doors, schedules, holiday calendar and access groups; per organization, its cardholders and
   their credentials (card numbers and PINs sealed, with a keyed fingerprint so one card cannot have two holders).

Every tenant table has `tenant_id` and row-level security from migration 0001; tests/db/test_rls.py fails when a table has no policy.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, DateTime, Float, Index, Integer, LargeBinary, SmallInteger, String, Text,
                        UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


UUIDT = UUID(as_uuid=True)

# ---- 1. the directory copy ----


class Tenant(Base):
    __tablename__ = "tenant"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(63), default="", index=True)            # its address in every product: /org/<slug>/ (the directory's)
    former_slugs: Mapped[List[str]] = mapped_column(JSONB, default=list)            # slugs it had before, which redirect to /org/<slug>/
    partner_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    plan_key: Mapped[str] = mapped_column(String(60), default="")
    status: Mapped[str] = mapped_column(String(20), default="active")       # active | suspended | removed
    home_region: Mapped[str] = mapped_column(String(40), default="us-east")
    products: Mapped[List[str]] = mapped_column(JSONB, default=list)
    demo: Mapped[bool] = mapped_column(Boolean, default=False)                     # the directory's demo organization (photon-suite DEMO.md)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Site(Base):
    __tablename__ = "site"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    address: Mapped[str] = mapped_column(Text, default="")
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    latitude: Mapped[Optional[float]] = mapped_column(Float)
    longitude: Mapped[Optional[float]] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(20), default="active")


class Person(Base):
    __tablename__ = "person"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    sub: Mapped[Optional[str]] = mapped_column(String(200), unique=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(320), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Photon staff: the directory's `platform_admin`, or a member of the partner with slug "photon" (photonid projection.py).
    is_platform_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    partners: Mapped[List[Dict[str, Any]]] = mapped_column(JSONB, default=list)


class Access(Base):
    __tablename__ = "access"
    person_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, index=True)
    role: Mapped[str] = mapped_column(String(20))
    scope_all: Mapped[bool] = mapped_column(Boolean, default=True)
    site_ids: Mapped[List[uuid.UUID]] = mapped_column(ARRAY(UUIDT), default=list, server_default=text("'{}'"))
    source: Mapped[str] = mapped_column(String(10), default="direct")
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    others: Mapped[List[Dict[str, Any]]] = mapped_column(JSONB, default=list, server_default=text("'[]'"))


class SyncState(Base):
    __tablename__ = "sync_state"
    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    cursor: Mapped[int] = mapped_column(BigInteger, default=0)
    last_pull_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_ok_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    roles_published_hash: Mapped[str] = mapped_column(String(64), default="")


class AuditLog(Base):
    """Append-only (decision 18): the app and system roles may add and read rows, never change or delete them."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    tenant_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    site_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    actor_person_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    actor_label: Mapped[str] = mapped_column(String(320), default="")
    actor_source: Mapped[str] = mapped_column(String(10), default="direct")
    action: Mapped[str] = mapped_column(String(60))
    target_type: Mapped[str] = mapped_column(String(40), default="")
    target_id: Mapped[str] = mapped_column(String(80), default="")
    detail: Mapped[Dict[str, Any]] = mapped_column(JSONB, default=dict)
    __table_args__ = (Index("ix_audit_tenant_at", "tenant_id", "at"), {"implicit_returning": False})


# ---- 2. controllers and the link ----


class Controller(Base):
    """A door controller running entry-link. Pending ones (said hello, not claimed) belong to no organization and only the system role sees them."""
    __tablename__ = "controller"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    key_id: Mapped[str] = mapped_column(String(16), unique=True)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    claim_code: Mapped[str] = mapped_column(String(9), default="")
    state: Mapped[str] = mapped_column(String(10), default="pending")      # pending | claimed | disabled
    tenant_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT, index=True)
    site_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT, index=True)
    name: Mapped[str] = mapped_column(String(64), default="")
    device: Mapped[Dict[str, Any]] = mapped_column(JSONB, default=dict)
    inventory: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSONB)
    applied_version: Mapped[int] = mapped_column(Integer, default=0)
    failed_version: Mapped[int] = mapped_column(Integer, default=0)
    apply_error: Mapped[str] = mapped_column(Text, default="")
    ack_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    last_seen: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    health: Mapped[Dict[str, Any]] = mapped_column(JSONB, default=dict)
    claimed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)          # the demo's (docs/DEMO.md): set by the seed, never by a device


class SettingsVersion(Base):
    __tablename__ = "settings_version"
    controller_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    document: Mapped[Dict[str, Any]] = mapped_column(JSONB)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = ({"implicit_returning": False},)


class LinkCommand(Base):
    __tablename__ = "link_command"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    controller_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    kind: Mapped[str] = mapped_column(String(20))
    door: Mapped[str] = mapped_column(String(64))
    actor: Mapped[str] = mapped_column(String(200), default="")
    actor_person_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    done: Mapped[bool] = mapped_column(Boolean, default=False)
    ok: Mapped[Optional[bool]] = mapped_column(Boolean)
    error: Mapped[str] = mapped_column(Text, default="")
    seconds: Mapped[Optional[int]] = mapped_column(Integer)              # lockdown_test: how long at most
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = ({"implicit_returning": False},)


class DoorEvent(Base):
    """What a controller reported, exactly once per (controller, seq). Plain Postgres for now; a TimescaleDB hypertable when volume calls for it."""
    __tablename__ = "door_event"
    controller_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    topic: Mapped[str] = mapped_column(String(200))
    source: Mapped[Dict[str, str]] = mapped_column(JSONB, default=dict)
    data: Mapped[Dict[str, str]] = mapped_column(JSONB, default=dict)
    ref: Mapped[str] = mapped_column(String(64), default="")
    door_name: Mapped[str] = mapped_column(String(64), default="")            # the door's name when it arrived ("": no door of ours, or from before 0024)
    __table_args__ = (Index("ix_door_event_site_time", "site_id", "occurred_at"),)


class DoorEventPerson(Base):
    """Who a door event is about, by the name they had when it arrived: the log keeps saying it when somebody is renamed or removed. Apart from the
    event because not everybody who sees events sees names (operators and up; never the PhotonConsole feed)."""
    __tablename__ = "door_event_person"
    controller_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    cardholder_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    name: Mapped[str] = mapped_column(String(128))


class DoorState(Base):
    """The newest state of each kind (mode, position, alarm, tamper) a controller reported for each of its doors: kept as events arrive
    (app/link/pgstore.py), so nothing has to search the event log for it."""
    __tablename__ = "door_state"
    controller_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    door: Mapped[str] = mapped_column(String(64), primary_key=True)          # the controller's own token
    topic: Mapped[str] = mapped_column(String(200), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    data: Mapped[Dict[str, str]] = mapped_column(JSONB, default=dict)
    seq: Mapped[int] = mapped_column(BigInteger)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LinkHeartbeat(Base):
    """One row the link service touches while it runs (`since`: when it last started). See app/alerts.py."""
    __tablename__ = "link_heartbeat"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# ---- 3. the access configuration ----


class Door(Base):
    __tablename__ = "door"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    controller_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    controller_door: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(64))
    access_time_s: Mapped[int] = mapped_column(Integer, default=7)
    open_too_long_s: Mapped[int] = mapped_column(Integer, default=30)
    pre_alarm_s: Mapped[int] = mapped_column(Integer, default=5)
    unlock_schedule_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # One of the organization's own admins agreed that a door in use may be tried with a lockdown test, until then (app/routes/lockdown_test.py).
    test_allowed_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    test_allowed_by: Mapped[str] = mapped_column(String(200), default="")
    __table_args__ = (UniqueConstraint("controller_id", "controller_door", name="uq_door_controller_door"),)


class Schedule(Base):
    __tablename__ = "schedule"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    name: Mapped[str] = mapped_column(String(64))
    windows: Mapped[List[Dict[str, Any]]] = mapped_column(JSONB)        # app/document.py Window
    on_holidays: Mapped[str] = mapped_column(String(10), default="off")


class HolidayCalendar(Base):
    """The site's calendar (one per site): the days its schedules are off when they say so."""
    __tablename__ = "holiday_calendar"
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    days: Mapped[List[Dict[str, Any]]] = mapped_column(JSONB, default=list)   # [{"day": "2026-12-25", "name": "Christmas"}]


class AccessGroup(Base):
    __tablename__ = "access_group"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    name: Mapped[str] = mapped_column(String(64))
    rules: Mapped[List[Dict[str, Any]]] = mapped_column(JSONB)          # [{"doors": [door id], "schedule_id": id or null}]
    for_visitors: Mapped[bool] = mapped_column(Boolean, default=False)  # visitors' passes may use it (an admin's choice)
    installer_test: Mapped[bool] = mapped_column(Boolean, default=False)  # the installer's test setup: works on doors not yet commissioned


class Cardholder(Base):
    """A person who can open doors (decision 10): PhotonEntry's own record, linked to a PhotonID person only when they will sign in."""
    __tablename__ = "cardholder"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    name: Mapped[str] = mapped_column(String(128))
    ref: Mapped[Optional[str]] = mapped_column(String(80))               # the customer's own id (employee number): bulk imports match on it
    email: Mapped[str] = mapped_column(String(320), default="")
    person_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    suspended: Mapped[bool] = mapped_column(Boolean, default=False)
    valid_from: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Their PhotonID person lost the access to PhotonEntry (app/standing.py): when; "unknown" until the directory says whether they left, then
    # "app_only" (still in the organization: the admin is asked); and when it was asked last.
    access_lost_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    access_lost_why: Mapped[str] = mapped_column(String(10), default="")          # unknown | app_only | kept (an admin lifted "left")
    access_asked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    suspended_why: Mapped[str] = mapped_column(String(10), default="")          # "left" | "app_access": suspended by PhotonEntry itself; "": by a person
    __table_args__ = (UniqueConstraint("tenant_id", "ref", name="uq_cardholder_ref"),)


class CardholderGroup(Base):
    __tablename__ = "cardholder_group"
    cardholder_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    group_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)


class Credential(Base):
    __tablename__ = "credential"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    cardholder_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    kind: Mapped[str] = mapped_column(String(10))                        # card | pin
    card_format: Mapped[Optional[str]] = mapped_column(String(10))       # h10301 | w34 | raw
    card_facility: Mapped[Optional[int]] = mapped_column(Integer)
    value_sealed: Mapped[str] = mapped_column(Text)                      # the card number or the PIN (app/crypto.py)
    fingerprint: Mapped[str] = mapped_column(String(64))
    hint: Mapped[str] = mapped_column(String(20), default="")            # what screens show: the last digits of a card, never of a PIN
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    valid_from: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("tenant_id", "fingerprint", name="uq_credential_fingerprint"),
                      CheckConstraint("kind in ('card', 'pin')", name="ck_credential_kind"))


# ---- 4. integrations: PhotonGuard and PhotonConsole ----


class GuardLink(Base):
    """An organization's connection to PhotonGuard: the ingest token its Guard admin made (scope guard:events:write), sealed. Guard's address is
    PhotonEntry's configuration (GUARD_API_URL), never the organization's, so the sender cannot be pointed anywhere else."""
    __tablename__ = "guard_link"
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    token_sealed: Mapped[str] = mapped_column(Text)
    token_hint: Mapped[str] = mapped_column(String(12), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_ok_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str] = mapped_column(Text, default="")
    last_error_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    sent: Mapped[int] = mapped_column(BigInteger, default=0)


class GuardCursor(Base):
    """How far each controller's events have been offered to Guard (the system's own bookkeeping)."""
    __tablename__ = "guard_cursor"
    controller_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    seq: Mapped[int] = mapped_column(BigInteger, default=0)


class DoorAlarm(Base):
    """A door alarm Guard was told has started (forced, held open, tampered with) and not yet that it ended: the end goes under the same key."""
    __tablename__ = "door_alarm"
    door_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)        # alarm | tamper
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    dedup_key: Mapped[str] = mapped_column(String(120))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SiteAlert(Base):
    """Something at a site that needs a person (app/alerts.py), from when it was noticed until it is over, and who has been mailed about each."""
    __tablename__ = "site_alert"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    kind: Mapped[str] = mapped_column(String(20))                    # app/alerts.py KINDS
    subject: Mapped[str] = mapped_column(String(120))                # what it is about: a controller, a door, a reader, a lockdown
    title: Mapped[str] = mapped_column(String(300))
    detail: Mapped[str] = mapped_column(Text, default="")
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    notified_to: Mapped[List[str]] = mapped_column(JSONB, default=list)
    closed_notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    closed_notified_to: Mapped[List[str]] = mapped_column(JSONB, default=list)


class AlertCursor(Base):
    """How far each controller's events have been read for alerts (the worker's own bookkeeping)."""
    __tablename__ = "alert_cursor"
    controller_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    seq: Mapped[int] = mapped_column(BigInteger, default=0)


class ConsoleFeedToken(Base):
    """A PhotonConsole data source's token (`pent_...`): made by an admin, shown once, stored hashed, revocable; names the Console tenant it is
    for (Console refuses a document that names another, as with PhotonBoard's and PhotonEdge's feeds)."""
    __tablename__ = "console_feed_token"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    console_tenant_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    name: Mapped[str] = mapped_column(String(100))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


# ---- 5. intercoms (Step 5) ----


class Intercom(Base):
    """An intercom at a door (ARCHITECTURE §3.4): it reads cards for the door's controller by Wiegand, takes calls through PhotonVox, and opens
    the door from a call through `entry-link` on that controller ("web relay"). Its settings come from our provisioning server
    (app/akuvox.py): the device fetches `<MAC>.cfg` from its own address, which holds `provision_token`. Every secret is random, made here, and
    sealed (app/crypto.py); admins at the site see them, nobody else."""
    __tablename__ = "intercom"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    door_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    name: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(32))                              # app/akuvox.py MODELS
    mac: Mapped[str] = mapped_column(String(12), unique=True)                   # 12 upper-case hex digits
    relay_address: Mapped[str] = mapped_column(String(80), default="")          # entry-link as the intercom reaches it; "" = the controller's report
    sip_server: Mapped[str] = mapped_column(String(255), default="")
    sip_port: Mapped[int] = mapped_column(Integer, default=5061)
    sip_transport: Mapped[str] = mapped_column(String(3), default="tls")        # udp | tcp | tls
    sip_user: Mapped[str] = mapped_column(String(64), default="")
    sip_password_sealed: Mapped[str] = mapped_column(Text, default="")
    sip_outbound_proxy: Mapped[str] = mapped_column(String(80), default="")      # "host:port" from PhotonVox, when the domain does not resolve
    relay_secret_sealed: Mapped[str] = mapped_column(Text)                      # the web relay's password, also the action URLs' key
    admin_password_sealed: Mapped[str] = mapped_column(Text)                    # the intercom's web page (user admin)
    provision_token_sealed: Mapped[str] = mapped_column(Text)
    provision_token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    # After its secrets are made new (audit ENT-B-2): the previous provisioning address still serves it for a week, so it can fetch the file
    # that moves it to the new one; forgotten as soon as it fetches from the new one.
    provision_prev_hash: Mapped[Optional[str]] = mapped_column(String(64))
    provision_prev_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    rotated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    admin_password_prev_sealed: Mapped[str] = mapped_column(Text, default="")   # what its web page still takes, until it has fetched the new settings
    sip_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))   # its phone password was seen by someone and is still in use
    own_network: Mapped[bool] = mapped_column(Boolean, default=False)          # the installer: it is on a network of its own (ARCHITECTURE §7.6)
    # HTTPS to entry-link (ENT-B-2): off | on | pinned (it accepts only its controller's certificate); since when; and when entry-link saw it used.
    relay_tls: Mapped[str] = mapped_column(String(6), default="off")
    relay_tls_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    relay_tls_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)                     # the demo's (docs/DEMO.md)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_fetch_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_fetch_ip: Mapped[str] = mapped_column(String(64), default="")
    # Its door station in PhotonVox (docs/VOX.md): when set, the SIP account above is PhotonVox's, copied at once and every hour (app/vox.py).
    vox_station_id: Mapped[str] = mapped_column(String(64), default="")
    sip_synced_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    __table_args__ = (CheckConstraint("sip_transport in ('udp', 'tcp', 'tls')", name="ck_intercom_transport"),
                      CheckConstraint("mac ~ '^[0-9A-F]{12}$'", name="ck_intercom_mac"))


class VoxLink(Base):
    """An organization's connection to PhotonVox (docs/VOX.md): the integration token its PhotonVox admin made (scope vox:entry), sealed.
    PhotonVox's address is PhotonEntry's configuration (VOX_API_URL), never the organization's."""
    __tablename__ = "vox_link"
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    token_sealed: Mapped[str] = mapped_column(Text)
    token_hint: Mapped[str] = mapped_column(String(12), default="")
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_ok_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str] = mapped_column(Text, default="")
    last_error_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class CallMatch(Base):
    """Who answered the call a door was opened from (an "Opened from the intercom" event), as PhotonVox's call records say. `found`: answered_*
    are set; `none`: PhotonVox had no answered call then; asked again until it is settled (app/vox.py match_calls)."""
    __tablename__ = "call_match"
    controller_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    state: Mapped[str] = mapped_column(String(10))                       # found | none
    call_id: Mapped[str] = mapped_column(String(128), default="")
    extension: Mapped[str] = mapped_column(String(32), default="")
    name: Mapped[str] = mapped_column(String(128), default="")
    person_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    matched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Lockdown(Base):
    """A site's lockdown (ARCHITECTURE §9.6, decision 17): its scope (the whole site or some doors), why, who started it and how, and who ended it
    and why. At most one is active per site. The doors are locked down by the controller itself (`tdc:LockDownDoor`, one command per door,
    `start_commands`), so it holds with the cloud away; ending it releases the same doors (`end_commands`). Only doors whose sign-off shows
    that people can always leave are locked down (ARCHITECTURE §7.1): the others are in `skipped`, with why. A door released while the lockdown is
    on moves from `door_ids` to `released`, and back when somebody puts it back."""
    __tablename__ = "lockdown"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    door_ids: Mapped[List[str]] = mapped_column(JSONB, default=list)              # the doors locked down
    skipped: Mapped[List[Dict[str, str]]] = mapped_column(JSONB, default=list)    # the doors asked for and left alone: {"door_id", "why"}
    # {"door_id", "start" and "command" (its lockdown's and its release's), "at", "by", "by_label", "by_source", "reason"}
    released: Mapped[List[Dict[str, Any]]] = mapped_column(JSONB, default=list)
    whole_site: Mapped[bool] = mapped_column(Boolean, default=True)
    reason: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(10), default="app")                # app | input
    started_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    started_by_label: Mapped[str] = mapped_column(String(200), default="")
    started_by_source: Mapped[str] = mapped_column(String(10), default="direct")  # direct | partner | platform (the audit trail's words)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    start_commands: Mapped[List[str]] = mapped_column(JSONB, default=list)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    ended_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    ended_by_label: Mapped[str] = mapped_column(String(200), default="")
    ended_by_source: Mapped[str] = mapped_column(String(10), default="")
    end_reason: Mapped[str] = mapped_column(String(200), default="")
    end_commands: Mapped[List[str]] = mapped_column(JSONB, default=list)
    start_notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))   # mailed to the site's admins and operators (app/notify.py)
    end_notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    start_notified_to: Mapped[List[str]] = mapped_column(JSONB, default=list)     # who has had each notice (app/notify.py): never twice
    end_notified_to: Mapped[List[str]] = mapped_column(JSONB, default=list)


class LockdownTest(Base):
    """A lockdown somebody tried on one door, for a minute, before signing it off (app/routes/lockdown_test.py): who, how it ended (`ended_*` and
    `opened_after_s`: the controller's word, app/locktests.py), and whether they got out."""
    __tablename__ = "lockdown_test"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    door_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    controller_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    controller_door: Mapped[str] = mapped_column(String(64))
    exit_path: Mapped[str] = mapped_column(String(12))
    seconds: Mapped[int] = mapped_column(Integer)
    allowed_by: Mapped[str] = mapped_column(String(200), default="")             # at a door in use: whoever agreed
    command: Mapped[str] = mapped_column(String(40))
    started_by: Mapped[uuid.UUID] = mapped_column(UUIDT)
    started_by_label: Mapped[str] = mapped_column(String(200))
    started_by_source: Mapped[str] = mapped_column(String(10), default="direct")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    end_command: Mapped[str] = mapped_column(String(40), default="")             # the newest release sent for it
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    ended_why: Mapped[str] = mapped_column(String(20), default="")               # opened | time | stopped | app/locktests.py CUT_SHORT
    opened_after_s: Mapped[Optional[int]] = mapped_column(Integer)
    got_out: Mapped[Optional[bool]] = mapped_column(Boolean)
    answered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    answered_by_label: Mapped[str] = mapped_column(String(200), default="")


# ---- 6. commissioning (Step 6; ARCHITECTURE §7.2, §7.7) ----


class License(Base):
    """An installer's or a firm's license for a state (ARCHITECTURE §7.7): the partner's (shared by every customer it serves) or, for an
    organization that installs its own doors, the organization's. Exactly one of partner_id and tenant_id is set."""
    __tablename__ = "license"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    partner_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT, index=True)
    tenant_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT, index=True)
    state: Mapped[str] = mapped_column(String(2))                     # PA | OH | WV
    kind: Mapped[str] = mapped_column(String(40))                     # app/commissioning.py LICENSE_KINDS
    holder: Mapped[str] = mapped_column(String(128))                  # the technician or the firm, as on the license
    number: Mapped[str] = mapped_column(String(64))
    expires_on: Mapped[Optional[date]] = mapped_column(Date)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    removed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))     # kept: commissioning records name it


class Commissioning(Base):
    """A door's commissioning record (ARCHITECTURE §7.2, decision 16), signed by name. Append-only: the newest record of a door says whether it
    is in service; `voided_at` (with a reason) returns the door to "needs commissioning"."""
    __tablename__ = "commissioning"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    door_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    controller_door: Mapped[str] = mapped_column(String(64))          # the door's controller door when signed: a change voids the record
    jurisdiction: Mapped[str] = mapped_column(String(2))              # PA | OH | WV | ZZ (elsewhere)
    lock_type: Mapped[str] = mapped_column(String(40))
    failure_state: Mapped[str] = mapped_column(String(12))            # fail_secure | fail_safe
    egress: Mapped[str] = mapped_column(String(200))
    exit_path: Mapped[str] = mapped_column(String(12), default="")    # mechanical | power_cut | controller; "": not recorded (rules.EXIT_PATHS)
    special_locking: Mapped[str] = mapped_column(String(20))          # none | delayed_egress | controlled_egress | sensor_release
    fire_release: Mapped[str] = mapped_column(String(12))             # tested | none_present
    fire_tested_on: Mapped[Optional[date]] = mapped_column(Date)
    fire_tested_by: Mapped[str] = mapped_column(String(128), default="")
    rex_checked: Mapped[bool] = mapped_column(Boolean)
    contact_checked: Mapped[bool] = mapped_column(Boolean)
    # The installer tried it: people can leave with the power off, with the controller off, during a lockdown. NULL: signed before this was asked.
    exit_power_off: Mapped[Optional[bool]] = mapped_column(Boolean)
    exit_controller_off: Mapped[Optional[bool]] = mapped_column(Boolean)
    exit_lockdown: Mapped[Optional[bool]] = mapped_column(Boolean)
    lockdown_test_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)      # the lockdown test that showed it, and in words; "": the installer's word
    exit_lockdown_how: Mapped[str] = mapped_column(String(200), default="")
    state_reason: Mapped[str] = mapped_column(String(300), default="")   # why the state is not the one in the site's address
    reader_ul_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    ahj_reference: Mapped[str] = mapped_column(String(128))
    installer: Mapped[str] = mapped_column(String(128))
    license_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)
    license_text: Mapped[str] = mapped_column(String(200), default="")   # the license as it was when signed ("WV SP-LV 12345, Ann Lee, to 2027-06-30")
    notes: Mapped[str] = mapped_column(Text, default="")
    signed_by: Mapped[uuid.UUID] = mapped_column(UUIDT)
    signed_by_label: Mapped[str] = mapped_column(String(200))
    signed_by_source: Mapped[str] = mapped_column(String(10), default="direct")
    signed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    voided_by_label: Mapped[str] = mapped_column(String(200), default="")
    void_reason: Mapped[str] = mapped_column(String(200), default="")



# ---- 7. visitors' passes (Step 6) ----


class SitePublication(Base):
    """The site document as it was last published (app/sitedoc.py): visitors' passes are published from it, so a pass never publishes an
    admin's unpublished changes."""
    __tablename__ = "site_publication"
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    document: Mapped[Dict[str, Any]] = mapped_column(JSONB)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    published_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUIDT)


class VisitorPass(Base):
    """A visitor's pass (ARCHITECTURE §10.2): a cardholder of its own, in one access group an admin opened to visitors, valid for a window,
    with a PIN and a card number (for a QR code). The visitor sees it at a link holding `token` (only its hash is looked up)."""
    __tablename__ = "visitor_pass"
    id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    cardholder_id: Mapped[uuid.UUID] = mapped_column(UUIDT, unique=True)
    group_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    visitor_name: Mapped[str] = mapped_column(String(128))
    visitor_email: Mapped[str] = mapped_column(String(320), default="")
    host_person_id: Mapped[uuid.UUID] = mapped_column(UUIDT)
    host_label: Mapped[str] = mapped_column(String(200))
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_sealed: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    emailed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    revoked_by_label: Mapped[str] = mapped_column(String(200), default="")


# ---- 8. removals that have not reached the doors yet (audit 2026-11-17, ENT-A-2; app/revocation.py) ----


class PendingRepublish(Base):
    """A site whose settings had to change (a card revoked, a cardholder suspended) but could not be stored for its controllers yet. The worker
    tries again; the app shows the people concerned as not yet at the doors."""
    __tablename__ = "pending_republish"
    site_id: Mapped[uuid.UUID] = mapped_column(UUIDT, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUIDT, index=True)
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    error: Mapped[str] = mapped_column(Text, default="")
