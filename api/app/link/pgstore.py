"""The link's store on Postgres (CRITICAL). Same interface and the same rules as MemoryStore (app/link/store.py), and the same tests
(tests/unit/test_store.py runs against both).

It works as the system role: the link finds controllers by their key, not by a person, so there is no person for row-level security to
apply to. Everything it writes is scoped by the controller row it found.

Concurrency: a controller syncs from two threads (control and events), so every change to a controller's bookkeeping takes its row lock first
(SELECT ... FOR UPDATE); commands are handed out with SKIP LOCKED so two syncs never get the same one at the same moment.

Waking a held sync: anything new for a controller (settings, a command, a change of state) sends `NOTIFY entry_link, '<controller id>'` in the
same transaction. One listener thread per process turns notices into in-memory counters (`mark`), which the long-poll watches. If the listener
loses its connection it wakes everyone when it is back (a missed notice must not leave a sync asleep for its whole wait).
"""
from __future__ import annotations

import logging
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

import psycopg
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app import crypto, doorindex, locktests
from app.link.protocol import Command, Event, Inventory
from app.link.store import (CLAIM_TTL_S, COMMAND_TTL_S, MAX_PENDING, OVERTAKEN, REDELIVER_S, Ambiguous, Controller, Full, NotFound, StoredCommand,
                            overtaken)
from app.models import Controller as ControllerRow
from app.models import Cardholder, DoorEvent, DoorEventPerson, DoorState, Intercom, LinkCommand, SettingsVersion

log = logging.getLogger("photonentry.link")
CHANNEL = "entry_link"
BEAT_S = 15.0                            # how often the running link says so (app/alerts.py: a silent link is our outage, not the controllers')
INTERCOM_ENCRYPTED = "PhotonEntry/Intercom/Encrypted"      # an intercom that is to use HTTPS did, for the first time (app/routes/intercoms.py)
DOOR_STATES = {"Door/State/DoorMode", "Door/State/DoorPhysicalState", "Door/State/DoorAlarm", "Door/State/DoorTamper"}


def notify(db: Session, controller_id: Any) -> None:
    """Wake any sync held for this controller, when the current transaction commits."""
    db.execute(text("SELECT pg_notify(:c, :p)"), {"c": CHANNEL, "p": str(controller_id)})


BEAT = ("INSERT INTO link_heartbeat (id, at, since) VALUES (1, now(), now()) ON CONFLICT (id) DO UPDATE SET at = now(), "
        "since = CASE WHEN %s THEN now() ELSE link_heartbeat.since END")


class Listener:
    """LISTEN entry_link on its own connection, in a thread; counts notices per controller, and keeps the link's heartbeat."""

    def __init__(self, conninfo: str) -> None:
        self.conninfo = conninfo
        self.marks: Dict[str, int] = {}
        self.epoch = 0
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, name="entry-link-listener", daemon=True)

    def start(self) -> "Listener":
        self.thread.start()
        self.ready.wait(10)
        return self

    def stop(self) -> None:
        self.stopping.set()
        self.thread.join(5)

    def mark(self, controller_id: str) -> int:
        with self.lock:
            return self.marks.get(controller_id, 0) + self.epoch

    def _run(self) -> None:
        while not self.stopping.is_set():
            try:
                with psycopg.connect(self.conninfo, autocommit=True) as conn:
                    conn.execute(f"LISTEN {CHANNEL}")
                    with self.lock:
                        self.epoch += 1          # (re)connected: anything may have been missed, so every held sync looks again
                    conn.execute(BEAT, (True,))
                    beat = time.monotonic()
                    self.ready.set()
                    while not self.stopping.is_set():
                        if time.monotonic() - beat >= BEAT_S:
                            conn.execute(BEAT, (False,))
                            beat = time.monotonic()
                        for n in conn.notifies(timeout=1.0, stop_after=100):
                            with self.lock:
                                self.marks[n.payload] = self.marks.get(n.payload, 0) + 1
            except psycopg.Error as e:
                log.warning("link listener lost its connection: %s", e)
                self.ready.set()
                time.sleep(1)


def _controller(row: ControllerRow) -> Controller:
    return Controller(id=str(row.id), key_id=row.key_id, public_key=bytes(row.public_key), claim_code=row.claim_code, device=dict(row.device or {}),
                      state=row.state, tenant_id=str(row.tenant_id) if row.tenant_id else None, site_id=str(row.site_id) if row.site_id else None,
                      inventory=Inventory.model_validate(row.inventory) if row.inventory is not None else None,
                      applied_version=row.applied_version, failed_version=row.failed_version, apply_error=row.apply_error, ack_seq=row.ack_seq, last_seen=row.last_seen,
                      health=dict(row.health or {}))


class PgStore:
    def __init__(self, sessions: Callable[[], Session], listener: Optional[Listener] = None) -> None:
        self.sessions = sessions
        self.listener = listener

    # -- controllers ---------------------------------------------------------------------------------------------------------------------------

    def _row(self, db: Session, controller_id: str, lock: bool = False) -> ControllerRow:
        try:
            cid = uuid.UUID(str(controller_id))
        except ValueError as e:                      # a malformed id is simply not found
            raise NotFound(controller_id) from e
        q = select(ControllerRow).where(ControllerRow.id == cid)
        row = db.execute(q.with_for_update() if lock else q).scalar_one_or_none()
        if row is None:
            raise NotFound(controller_id)
        return row

    def hello(self, key_id: str, public_key: bytes, claim_code: str, device: Dict[str, str], now: datetime) -> Controller:
        with self.sessions() as db:
            known = db.execute(select(ControllerRow.id).where(ControllerRow.key_id == key_id)).first() is not None
            if not known and db.execute(select(func.count()).select_from(ControllerRow).where(ControllerRow.state == "pending")).scalar() >= MAX_PENDING:
                raise Full()
            db.execute(insert(ControllerRow).values(id=uuid.uuid4(), key_id=key_id, public_key=public_key, claim_code=claim_code, device=device,
                                                    last_seen=now).on_conflict_do_nothing(index_elements=["key_id"]))
            row = db.execute(select(ControllerRow).where(ControllerRow.key_id == key_id).with_for_update()).scalar_one()
            if row.state == "pending":
                row.claim_code = claim_code
            row.device, row.last_seen = dict(device), now
            db.commit()
            return _controller(row)

    def claim(self, claim_code: str, tenant_id: str, site_id: str, now: datetime) -> Controller:
        with self.sessions() as db:
            rows = db.execute(select(ControllerRow).where(
                ControllerRow.state == "pending", ControllerRow.claim_code == claim_code.upper(),
                ControllerRow.last_seen >= now - timedelta(seconds=CLAIM_TTL_S)).with_for_update()).scalars().all()
            if not rows:
                raise NotFound("no controller is waiting with that code")
            if len(rows) > 1:
                raise Ambiguous()
            row = rows[0]
            row.state, row.tenant_id, row.site_id, row.claim_code, row.claimed_at = "claimed", tenant_id, site_id, "", now
            notify(db, row.id)
            db.commit()
            return _controller(row)

    def disable(self, controller_id: str) -> None:
        with self.sessions() as db:
            self._row(db, controller_id, lock=True).state = "disabled"
            notify(db, controller_id)
            db.commit()

    def retire(self, controller_id: str) -> None:
        with self.sessions() as db:
            self._row(db, controller_id, lock=True).state = "retiring"
            notify(db, controller_id)
            db.commit()

    def by_key(self, key_id: str) -> Optional[Controller]:
        with self.sessions() as db:
            row = db.execute(select(ControllerRow).where(ControllerRow.key_id == key_id)).scalar_one_or_none()
            return _controller(row) if row else None

    def get(self, controller_id: str) -> Controller:
        with self.sessions() as db:
            return _controller(self._row(db, controller_id))

    def seen(self, controller_id: str, now: datetime, health: Dict[str, Any]) -> None:
        with self.sessions() as db:
            db.execute(update(ControllerRow).where(ControllerRow.id == controller_id).values(last_seen=now, health=health))
            db.commit()

    def wrong_clock(self, key_id: str, ahead_s: int, now: datetime) -> None:
        with self.sessions() as db:
            row = db.execute(select(ControllerRow).where(ControllerRow.key_id == key_id).with_for_update()).scalar_one_or_none()
            if row is not None:               # one that never said a good hello is not known yet
                row.health = {**(row.health or {}), "clock_ahead_s": ahead_s, "clock_refused_at": now.isoformat()}
                db.commit()

    def set_inventory(self, controller_id: str, inventory: Inventory) -> None:
        with self.sessions() as db:
            db.execute(update(ControllerRow).where(ControllerRow.id == controller_id).values(inventory=inventory.model_dump(mode="json")))
            db.commit()

    def set_applied(self, controller_id: str, version: int, error: str, failed_version: int = 0) -> None:
        with self.sessions() as db:
            db.execute(update(ControllerRow).where(ControllerRow.id == controller_id).values(applied_version=version, apply_error=error,
                                                                                              failed_version=failed_version))
            # On its way out of service, and it has taken its last, empty settings: nothing of ours is on it any more (audit ENT-5).
            newest = select(func.coalesce(func.max(SettingsVersion.version), 0)).where(SettingsVersion.controller_id == controller_id).scalar_subquery()
            done = db.execute(update(ControllerRow).where(ControllerRow.id == controller_id, ControllerRow.state == "retiring", newest == version)
                              .values(state="disabled"))
            if done.rowcount:
                notify(db, controller_id)
            db.commit()

    # -- settings ----------------------------------------------------------------------------------------------------------------------------

    def publish(self, controller_id: str, document: Dict[str, Any], created_by: Optional[Any] = None) -> int:
        with self.sessions() as db:
            row = self._row(db, controller_id, lock=True)
            version = (db.execute(select(func.max(SettingsVersion.version)).where(SettingsVersion.controller_id == row.id)).scalar() or 0) + 1
            db.add(SettingsVersion(controller_id=row.id, version=version, tenant_id=row.tenant_id, site_id=row.site_id,
                                   document=crypto.seal_json(document), created_by=created_by))
            notify(db, controller_id)
            db.commit()
            return version

    def latest(self, controller_id: str) -> Optional[Tuple[int, Dict[str, Any]]]:
        with self.sessions() as db:
            row = db.execute(select(SettingsVersion).where(SettingsVersion.controller_id == controller_id)
                             .order_by(SettingsVersion.version.desc()).limit(1)).scalar_one_or_none()
            return (row.version, crypto.open_json(row.document)) if row else None

    # -- events ------------------------------------------------------------------------------------------------------------------------------

    def add_events(self, controller_id: str, events: List[Event], now: datetime) -> int:
        with self.sessions() as db:
            row = self._row(db, controller_id, lock=True)
            ack = row.ack_seq
            states: Dict[Tuple[str, str], Event] = {}
            # Names as they are now, kept with the event: the log is evidence (audit 2026-12-22, ENT-16).
            index = doorindex.for_controllers(db, [row]) if events else None
            who = {h for h in (doorindex.cardholder_id(e.data) for e in events) if h is not None}
            names = {h.id: h.name for h in db.execute(select(Cardholder).where(Cardholder.id.in_(who), Cardholder.tenant_id == row.tenant_id)).scalars()} if who else {}
            for e in sorted(events, key=lambda e: e.seq):
                if e.seq <= ack:
                    continue
                if e.seq != ack + 1:
                    break
                door = index.door_of(row.id, e.source)
                db.add(DoorEvent(controller_id=row.id, seq=e.seq, tenant_id=row.tenant_id, site_id=row.site_id, occurred_at=e.occurred_at,
                                 received_at=now, topic=e.topic, source=e.source, data=e.data, ref=e.ref, door_name=door.name if door is not None else ""))
                person = doorindex.cardholder_id(e.data)
                if person in names:
                    db.add(DoorEventPerson(controller_id=row.id, seq=e.seq, tenant_id=row.tenant_id, site_id=row.site_id, cardholder_id=person, name=names[person]))
                if e.topic == locktests.ENDED:
                    locktests.note_end(db, row.id, e, now)
                if e.topic == INTERCOM_ENCRYPTED:
                    _encrypted(db, row, e, now)
                if e.topic in DOOR_STATES and e.source.get("DoorToken"):
                    states[(e.source["DoorToken"][:64], e.topic)] = e           # in order: the last one stands
                ack = e.seq
            for (token, topic), e in states.items():
                values = {"tenant_id": row.tenant_id, "site_id": row.site_id, "data": e.data, "seq": e.seq, "occurred_at": e.occurred_at}
                db.execute(insert(DoorState).values(controller_id=row.id, door=token, topic=topic, **values)
                           .on_conflict_do_update(index_elements=["controller_id", "door", "topic"], set_=values))
            row.ack_seq = ack
            db.commit()
            return ack

    def events(self, controller_id: str) -> List[Event]:
        with self.sessions() as db:
            rows = db.execute(select(DoorEvent).where(DoorEvent.controller_id == controller_id).order_by(DoorEvent.seq)).scalars()
            return [Event(seq=r.seq, occurred_at=r.occurred_at, topic=r.topic, source=r.source, data=r.data, ref=r.ref) for r in rows]

    # -- commands ----------------------------------------------------------------------------------------------------------------------------

    def command(self, controller_id: str, kind: str, door: str, actor: str, now: datetime, seconds: Optional[int] = None) -> Command:
        with self.sessions() as db:
            row = self._row(db, controller_id)
            if row.state != "claimed":
                raise NotFound("the controller is not in service")
            cmd = new_command(kind, door, actor, now, seconds)
            db.add(LinkCommand(id=cmd.id, tenant_id=row.tenant_id, site_id=row.site_id, controller_id=row.id, kind=kind, door=door, actor=actor, seconds=seconds,
                               expires_at=cmd.expires_at, created_at=now))
            notify(db, controller_id)
            db.commit()
            return cmd

    def due_commands(self, controller_id: str, now: datetime) -> List[Command]:
        with self.sessions() as db:
            rows = db.execute(select(LinkCommand).where(
                LinkCommand.controller_id == controller_id, LinkCommand.done.is_(False), LinkCommand.expires_at > now,
                (LinkCommand.delivered_at.is_(None)) | (LinkCommand.delivered_at <= now - timedelta(seconds=REDELIVER_S)),
            ).order_by(LinkCommand.created_at).with_for_update(skip_locked=True)).scalars().all()
            out = []
            for r, old in zip(rows, overtaken([(r.kind, r.door) for r in rows])):
                if old:
                    r.done, r.ok, r.error = True, False, OVERTAKEN
                    continue
                r.delivered_at = now
                out.append(_command(r))
            db.commit()
            return out

    def finish_command(self, controller_id: str, command_id: str, ok: bool, error: str) -> None:
        with self.sessions() as db:
            db.execute(update(LinkCommand).where(LinkCommand.id == command_id, LinkCommand.controller_id == controller_id,
                                                 LinkCommand.done.is_(False)).values(done=True, ok=ok, error=error[:2000]))
            db.commit()

    def command_state(self, command_id: str) -> StoredCommand:
        with self.sessions() as db:
            r = db.get(LinkCommand, command_id[:40])
            if r is None:
                raise NotFound(command_id)
            return StoredCommand(command=_command(r),
                                 controller_id=str(r.controller_id), delivered_at=r.delivered_at, done=r.done, ok=r.ok, error=r.error)

    def mark(self, controller_id: str) -> int:
        if self.listener is None:
            return 0                     # no listener: a held sync simply runs to its end (development without LISTEN)
        return self.listener.mark(str(controller_id))


def _encrypted(db: Session, row: ControllerRow, e: Event, now: datetime) -> None:
    try:
        i = db.get(Intercom, uuid.UUID(e.source.get("IntercomId", "")))
    except ValueError:
        return
    if i is not None and i.site_id == row.site_id and i.relay_tls != "off":
        i.relay_tls_seen_at = now


def forget_pending(db: Session, now: datetime) -> int:
    """The worker: controllers that said hello and were never claimed, not heard from for a day (their code no longer works), are forgotten.
    A real one says hello again and is back at once."""
    n = db.execute(delete(ControllerRow).where(ControllerRow.state == "pending", ControllerRow.last_seen < now - timedelta(seconds=CLAIM_TTL_S))).rowcount
    db.commit()
    return n


COMMANDS_KEPT = timedelta(days=30)


def forget_commands(db: Session, now: datetime) -> int:
    """The worker: commands finished or expired more than 30 days ago (the audit trail keeps who sent what). A lockdown's are kept: its record
    shows each door's answer."""
    n = db.execute(delete(LinkCommand).where(LinkCommand.created_at < now - COMMANDS_KEPT, LinkCommand.kind.notin_(("lockdown", "lockdown_release", "lockdown_test")),
                                              (LinkCommand.done.is_(True)) | (LinkCommand.expires_at < now))).rowcount
    db.commit()
    return n


def new_command(kind: str, door: str, actor: str, now: datetime, seconds: Optional[int] = None) -> Command:
    return Command(id=f"cmd_{secrets.token_hex(8)}", kind=kind, door=door, actor=actor, expires_at=now + timedelta(seconds=COMMAND_TTL_S[kind]), seconds=seconds)


def _command(r: LinkCommand) -> Command:
    return Command(id=r.id, kind=r.kind, door=r.door, expires_at=r.expires_at, actor=r.actor, seconds=r.seconds)


def conninfo(sqlalchemy_url: str) -> str:
    """A psycopg connection string from a SQLAlchemy URL (postgresql+psycopg://... -> postgresql://...)."""
    from sqlalchemy.engine import make_url
    url = make_url(sqlalchemy_url).set(drivername="postgresql")
    return url.render_as_string(hide_password=False)
