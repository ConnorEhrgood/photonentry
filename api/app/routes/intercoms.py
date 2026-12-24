"""A site's intercoms (ARCHITECTURE §3.4, BUILD-GUIDE §5): Akuvox intercoms at doors, set up by PhotonEntry's provisioning server.

Admins at the site add an intercom (its door, model and MAC address); PhotonEntry makes every secret it needs: the relay password entry-link
checks, the intercom's own admin password, and the token in its provisioning address. The **setup** view shows the installer what to type into
the intercom once (the provisioning address), and is audited.

The intercom reaches entry-link on its door's controller: at the address the controller reports (`local_endpoint` in its health), unless the
admin sets `relay_address` (a NAT, another port). A new intercom, or a changed relay password, reaches entry-link at the next publish.

**HTTPS to entry-link** (`relay_tls`, audits ENT-B-2) is switched on per intercom, and reaches the door's controller at once: it makes a certificate
and reports it; the intercom moves at its next hourly fetch; and from its first request over HTTPS the controller takes its key in no other way
(`relay_tls_seen_at`). Until then plain HTTP still opens the door, so nothing stops working on the way. The key was readable before: the app asks for
new secrets then. Switched off, plain HTTP counts again at once.

The SIP account is a PhotonVox door station's (`vox_station_id`, once the organization has connected PhotonVox: copied at once and every hour
after, docs/VOX.md), or typed in.
"""
from __future__ import annotations

import hashlib
import ipaddress
import re
import secrets
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import akuvox, crypto, vox
from app.config import settings
from app.db import SystemSession, get_db
from app.deps import Ctx, tenant_ctx
from app.models import Controller, Door, Intercom, Site, VoxLink, utcnow
from app.routes.common import log, not_found, problem, site_of, take_away_setup
from app.routes.integrations import get_vox_fetch

router = APIRouter(prefix="/tenants/{tenant_id}/sites/{site_id}")
MANAGE = "entry.config.manage"
PROVISION_PREV_FOR = timedelta(days=7)
_ADDRESS = r"^[A-Za-z0-9.-]{1,64}:\d{1,5}$"
_STATION = r"^$|^[A-Za-z0-9_-]{1,64}$"


def normal_mac(v: str) -> str:
    mac = "".join(c for c in v.upper() if c in "0123456789ABCDEF")
    if len(mac) != 12 or len(v) > 17:
        raise ValueError("a MAC address is 12 hex digits, with or without : or -")
    return mac


class IntercomIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    door_id: uuid.UUID
    model: str
    mac: str
    relay_address: str = Field(default="", pattern=f"^$|{_ADDRESS}")
    sip_server: str = Field(default="", max_length=255)
    sip_port: int = Field(default=5061, ge=1, le=65535)
    sip_transport: str = Field(default="tls", pattern="^(udp|tcp|tls)$")
    sip_user: str = Field(default="", max_length=64)
    sip_password: str = Field(default="", max_length=128)
    vox_station_id: str = Field(default="", pattern=_STATION)
    own_network: bool = False               # the installer: it is on a network of its own (its opening key crosses that network unencrypted)

    _mac = field_validator("mac")(normal_mac)

    @field_validator("model")
    @classmethod
    def _model(cls, v: str) -> str:
        if v not in akuvox.MODELS:
            raise ValueError(f"model is one of {', '.join(akuvox.MODELS)}")
        return v


class IntercomPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    door_id: Optional[uuid.UUID] = None
    model: Optional[str] = None
    mac: Optional[str] = None
    relay_address: Optional[str] = Field(default=None, pattern=f"^$|{_ADDRESS}")
    sip_server: Optional[str] = Field(default=None, max_length=255)
    sip_port: Optional[int] = Field(default=None, ge=1, le=65535)
    sip_transport: Optional[str] = Field(default=None, pattern="^(udp|tcp|tls)$")
    sip_user: Optional[str] = Field(default=None, max_length=64)
    sip_password: Optional[str] = Field(default=None, max_length=128)
    vox_station_id: Optional[str] = Field(default=None, pattern=_STATION)
    own_network: Optional[bool] = None
    relay_tls: Optional[str] = Field(default=None, pattern="^(off|on|pinned)$")

    @field_validator("mac")
    @classmethod
    def _mac(cls, v: Optional[str]) -> Optional[str]:
        return None if v is None else normal_mac(v)

    @field_validator("model")
    @classmethod
    def _model(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in akuvox.MODELS:
            raise ValueError(f"model is one of {', '.join(akuvox.MODELS)}")
        return v


def relay_target(db: Session, i: Intercom) -> str:
    """Where the intercom reaches entry-link: the admin's address, else what the door's controller reports. "" if neither is known yet."""
    if i.relay_address:
        return i.relay_address
    door = db.get(Door, i.door_id)
    c = db.get(Controller, door.controller_id) if door is not None else None
    reported = str(((c.health or {}) if c is not None else {}).get("local_endpoint", ""))
    return reported if lan_endpoint(reported) else ""


def certificate(db: Session, i: Intercom) -> str:
    """The certificate of entry-link on the controller of the intercom's door, as that reports it ("" until it has one)."""
    door = db.get(Door, i.door_id)
    c = db.get(Controller, door.controller_id) if door is not None else None
    return str(((c.inventory or {}) if c is not None else {}).get("certificate", ""))


def lan_endpoint(value: str) -> bool:
    """What a controller reports may become the host of the intercom's unlock address (audit ENT-B-5): only a private IP address and a port."""
    host, _, port = value.rpartition(":")
    if not re.fullmatch(_ADDRESS, value) or not port.isdigit() or not 0 < int(port) < 65536:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.version == 4 and (ip.is_private or ip.is_link_local)          # loopback counts as private (the simulators)


def provision_url(token: str) -> str:
    return f"{settings.provision_url.rstrip('/')}/provision/v1/{token}/"


def view(db: Session, i: Intercom, doors: Dict[uuid.UUID, Door], staff: bool = False) -> Dict[str, Any]:
    """`simulated` (the demo's intercoms) only for Photon staff."""
    door = doors.get(i.door_id)
    return {**({"simulated": i.simulated} if staff else {}), "id": str(i.id), "name": i.name, "door_id": str(i.door_id), "door": door.name if door else "", "model": i.model,
            "mac": ":".join(i.mac[n:n + 2] for n in range(0, 12, 2)), "relay_address": i.relay_address, "relay_target": relay_target(db, i),
            "sip_server": i.sip_server, "sip_port": i.sip_port, "sip_transport": i.sip_transport, "sip_user": i.sip_user,
            "sip_password_set": bool(i.sip_password_sealed), "sip_outbound_proxy": i.sip_outbound_proxy, "vox_station_id": i.vox_station_id,
            "sip_synced_at": i.sip_synced_at.isoformat() if i.sip_synced_at else None,
            "last_fetch_at": i.last_fetch_at.isoformat() if i.last_fetch_at else None, "last_fetch_ip": i.last_fetch_ip,
            # Its secrets were made new and it has not fetched from its new address yet (unlock from a call waits for that).
            "rotated_at": i.rotated_at.isoformat() if i.rotated_at else None, "awaiting_new_settings": _awaiting(i),
            # Its old address no longer serves it: somebody types the new one into it (ENT-12).
            "address_to_type": _awaiting(i) and not _old_address_works(i),
            "sip_seen_at": i.sip_seen_at.isoformat() if i.sip_seen_at else None, "own_network": i.own_network,
            "relay_tls": i.relay_tls, "relay_tls_state": _tls_state(db, i),
            # Its key could be read before it used HTTPS, and it is still the same one.
            "relay_key_was_readable": i.relay_tls_seen_at is not None and (i.rotated_at is None or i.rotated_at < i.relay_tls_seen_at)}


def _tls_state(db: Session, i: Intercom) -> str:
    """`off`; `controller`: waiting for the controller's certificate; `intercom`: waiting until the intercom has come over HTTPS; `used`."""
    if i.relay_tls == "off":
        return "off"
    return "used" if i.relay_tls_seen_at is not None else "intercom" if certificate(db, i) else "controller"


def _has_newest(i: Intercom) -> bool:
    """It has fetched since its secrets were last made new (from either address), or they never were."""
    return i.rotated_at is None or (i.last_fetch_at is not None and i.last_fetch_at > i.rotated_at)


def _awaiting(i: Intercom) -> bool:
    """Its secrets were made new and it has not fetched from its new address yet."""
    return i.provision_prev_hash is not None or not _has_newest(i)


def _old_address_works(i: Intercom) -> bool:
    return i.provision_prev_hash is not None and i.provision_prev_until > utcnow()


def _doors(db: Session, site: Site) -> Dict[uuid.UUID, Door]:
    return {d.id: d for d in db.execute(select(Door).where(Door.site_id == site.id)).scalars()}


def _door_at(doors: Dict[uuid.UUID, Door], door_id: uuid.UUID) -> Door:
    if door_id not in doors:
        raise problem({"code": "no_such_door", "detail": "That door is not one of this site's"})
    return doors[door_id]


def _intercom(db: Session, site: Site, intercom_id: uuid.UUID) -> Intercom:
    i = db.get(Intercom, intercom_id)
    if i is None or i.site_id != site.id:
        raise not_found()
    return i


def _station(db: Session, ctx: Ctx, i: Intercom, station_id: str, fetch: vox.Fetch) -> None:
    """Give the intercom a PhotonVox door station: its SIP account is copied now (and refreshed hourly by the worker)."""
    link = db.get(VoxLink, ctx.tenant_id)
    if link is None:
        raise problem({"code": "vox_not_connected", "detail": "Connect PhotonVox first (Settings > PhotonVox)"})
    try:
        found = {s.id: s for s in vox.stations(fetch, crypto.unseal(link.token_sealed), ctx.tenant_id)}
    except vox.VoxError as e:
        raise problem({"code": "vox_refused", "detail": str(e)}, 502)
    if station_id not in found:
        raise problem({"code": "no_such_station", "detail": "PhotonVox has no such door station in this organization"})
    vox.copy_sip(i, found[station_id], utcnow())


def _flush(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError:
        raise problem({"code": "intercom_exists", "detail": "An intercom with that MAC address is already set up"}, 409)


@router.get("/intercoms")
def list_intercoms(site_id: uuid.UUID, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    site = site_of(db, ctx, site_id, MANAGE)
    doors = _doors(db, site)
    return [view(db, i, doors, ctx.who.is_platform_admin) for i in db.execute(select(Intercom).where(Intercom.site_id == site.id).order_by(Intercom.name)).scalars()]


@router.post("/intercoms", status_code=201)
def add_intercom(site_id: uuid.UUID, body: IntercomIn, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db),
                 fetch: vox.Fetch = Depends(get_vox_fetch)) -> Dict[str, Any]:
    site = site_of(db, ctx, site_id, MANAGE)
    doors = _doors(db, site)
    _door_at(doors, body.door_id)
    token = secrets.token_urlsafe(24)
    i = Intercom(id=uuid.uuid4(), tenant_id=ctx.tenant_id, site_id=site.id, door_id=body.door_id, name=body.name, model=body.model, mac=body.mac,
                 relay_address=body.relay_address, own_network=body.own_network, sip_server=body.sip_server, sip_port=body.sip_port, sip_transport=body.sip_transport,
                 sip_user=body.sip_user, sip_password_sealed=crypto.seal(body.sip_password) if body.sip_password else "",
                 relay_secret_sealed=crypto.seal(akuvox.new_password()), admin_password_sealed=crypto.seal(akuvox.new_password()),
                 provision_token_sealed=crypto.seal(token),
                 provision_token_hash=akuvox.token_hash(token), created_by=ctx.who.id)
    if body.vox_station_id:
        _station(db, ctx, i, body.vox_station_id, fetch)
    db.add(i)
    _flush(db)
    log(db, ctx, "intercom.add", site_id=site.id, target_type="intercom", target_id=i.id, name=i.name, mac=i.mac, model=i.model)
    db.commit()
    return view(db, i, doors, ctx.who.is_platform_admin)


@router.patch("/intercoms/{intercom_id}")
def patch_intercom(site_id: uuid.UUID, intercom_id: uuid.UUID, body: IntercomPatch, ctx: Ctx = Depends(tenant_ctx),
                   db: Session = Depends(get_db), fetch: vox.Fetch = Depends(get_vox_fetch)) -> Dict[str, Any]:
    site = site_of(db, ctx, site_id, MANAGE)
    i = _intercom(db, site, intercom_id)
    doors = _doors(db, site)
    changes = body.model_dump(exclude_unset=True)
    empty = [k for k, v in changes.items() if v is None]
    if empty:
        raise problem({"code": "invalid", "detail": f"{empty[0]} cannot be empty"})
    if "door_id" in changes:
        _door_at(doors, body.door_id)
    password = changes.pop("sip_password", None)
    station = changes.pop("vox_station_id", None)
    was_tls, was_at = i.relay_tls != "off", doors[i.door_id].controller_id if i.door_id in doors else None
    if changes.get("relay_tls", i.relay_tls) != i.relay_tls:
        i.relay_tls_at = utcnow()
    for k, v in changes.items():
        setattr(i, k, v)
    if station:                                   # chosen (or chosen again: copied afresh)
        _station(db, ctx, i, station, fetch)
        changes["vox_station_id"] = station
    elif station == "":                           # let go: the SIP account stays as it is, typed in from now on
        i.vox_station_id = ""
        changes["vox_station_id"] = ""
    if password is not None:
        _new_sip_password(i, password)
    _flush(db)
    shown = {k: str(v) for k, v in changes.items()}
    if password is not None:
        shown["sip_password"] = "changed"
    log(db, ctx, "intercom.change", site_id=site.id, target_type="intercom", target_id=i.id, **shown)
    db.commit()
    if doors[i.door_id].controller_id != was_at:            # another controller, which has not seen it come over HTTPS and takes its key without
        with SystemSession() as s:
            s.get(Intercom, i.id).relay_tls_seen_at = None
            s.commit()
        db.refresh(i)
    if (i.relay_tls != "off") != was_tls:        # its controller makes a certificate, or takes plain HTTP again: now, not at the next publish
        from app import revocation
        with SystemSession() as s:
            if i.relay_tls == "off":
                s.get(Intercom, i.id).relay_tls_seen_at = None
            revocation.change_intercom(s, site.id, str(i.id), {"tls": i.relay_tls != "off"}, ctx.who.id, utcnow())
            s.commit()
        db.refresh(i)
    if "door_id" in changes:                     # its old door stops taking its openings at once; the new one starts at the next publish
        take_away_setup(ctx, site.id)
    return view(db, i, doors, ctx.who.is_platform_admin)


@router.delete("/intercoms/{intercom_id}", status_code=204)
def remove_intercom(site_id: uuid.UUID, intercom_id: uuid.UUID, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> None:
    site = site_of(db, ctx, site_id, MANAGE)
    i = _intercom(db, site, intercom_id)
    db.delete(i)
    log(db, ctx, "intercom.remove", site_id=site.id, target_type="intercom", target_id=i.id, name=i.name, mac=i.mac)
    db.commit()
    take_away_setup(ctx, site.id)


def _new_sip_password(i: Intercom, password: str) -> None:
    if password != (crypto.unseal(i.sip_password_sealed) if i.sip_password_sealed else ""):
        i.sip_seen_at = None
    i.sip_password_sealed = crypto.seal(password) if password else ""


class RotateIn(BaseModel):
    leaked: bool = False                    # somebody may have seen its address, its settings or its passwords
    sip_password: str = Field(default="", max_length=128)     # leaked, with a phone account typed in here: its new password


@router.post("/intercoms/{intercom_id}/rotate")
def rotate(site_id: uuid.UUID, intercom_id: uuid.UUID, body: Optional[RotateIn] = None, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db),
           fetch: vox.Fetch = Depends(get_vox_fetch)) -> Dict[str, Any]:
    """New secrets for the intercom (audit 2026-11-17, ENT-B-2): its relay key, its admin password and its provisioning address. The door's
    controller gets the new key's hash at once (the site's published settings, with only this changed). Until the intercom has the new settings,
    unlock from a call is refused there. There are two ways it gets them (audit 2026-12-22, ENT-12):
    - **routine:** by itself, at its next hourly fetch, from its old address, which serves it for a week. Not again before it has fetched: the
      only address it knows would be forgotten.
    - **leaked:** whoever saw the old address could fetch the new secrets there too, so it stops at once, and somebody types the new address into
      the intercom. Its phone password was in the same settings: PhotonVox's is copied afresh, a typed one is replaced by `sip_password`; until it
      really is another one, `sip_seen_at` says so."""
    site = site_of(db, ctx, site_id, MANAGE)
    i = _intercom(db, site, intercom_id)
    body, now = body or RotateIn(), utcnow()
    if not body.leaked and _old_address_works(i) and i.last_fetch_at is not None and not _has_newest(i):
        raise problem({"code": "not_fetched_yet", "detail": "The intercom has not fetched its last new secrets yet. Wait until it has (within the "
                       "hour), or, if somebody may have seen its address, choose that"}, 409)
    secret, token = akuvox.new_password(), secrets.token_urlsafe(24)
    i.provision_prev_hash, i.provision_prev_until = (None, None) if body.leaked else (i.provision_token_hash, now + PROVISION_PREV_FOR)
    if i.last_fetch_at is not None and (_has_newest(i) or not i.admin_password_prev_sealed):   # else its web page still takes the one before that
        i.admin_password_prev_sealed = i.admin_password_sealed
    i.relay_secret_sealed, i.admin_password_sealed = crypto.seal(secret), crypto.seal(akuvox.new_password())
    i.provision_token_sealed, i.provision_token_hash, i.rotated_at = crypto.seal(token), akuvox.token_hash(token), now
    if body.leaked and i.sip_password_sealed:
        i.sip_seen_at = now
        if i.vox_station_id:
            try:
                _station(db, ctx, i, i.vox_station_id, fetch)
            except HTTPException:
                pass                                                   # PhotonVox is away: the worker copies it within the hour
        elif body.sip_password:
            _new_sip_password(i, body.sip_password)
    log(db, ctx, "intercom.rotate", site_id=site.id, target_type="intercom", target_id=i.id, name=i.name, leaked=body.leaked)
    db.commit()
    from app import revocation
    with SystemSession() as s:
        doors = revocation.new_intercom_key(s, site.id, str(i.id), hashlib.sha256(secret.encode()).hexdigest(), ctx.who.id, now)
        s.commit()
    return {**view(db, i, _doors(db, site), ctx.who.is_platform_admin), "doors": doors or "not_published"}


@router.get("/intercoms/{intercom_id}/setup")
def setup(site_id: uuid.UUID, intercom_id: uuid.UUID, ctx: Ctx = Depends(tenant_ctx), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """What the installer types into the intercom once (its Autop page), its own admin password afterward, and the code that opens the door
    from a call. Audited: these are secrets."""
    site = site_of(db, ctx, site_id, MANAGE)
    i = _intercom(db, site, intercom_id)
    log(db, ctx, "intercom.setup_view", site_id=site.id, target_type="intercom", target_id=i.id, name=i.name)
    db.commit()
    return {"provision_url": provision_url(crypto.unseal(i.provision_token_sealed)), "unlock_code": akuvox.UNLOCK_CODE,
            "admin_user": akuvox.ADMIN_USER, "admin_password": crypto.unseal(i.admin_password_sealed),
            # What its web page takes until it has fetched the new settings.
            "admin_password_before": crypto.unseal(i.admin_password_prev_sealed) if i.admin_password_prev_sealed and not _has_newest(i) else None}
