"""The link service: what controllers talk to (CRITICAL: 100% branch coverage). Served on `link.entry.photonind.com`.

It never decides who may open a door. It hands each claimed controller its newest settings and its commands, and stores its events. A
controller that is pending (not yet claimed) learns only that; a disabled one learns only that; an unknown or badly signed request gets 401
with no detail (the reason goes to our log). A request that is signed right but at the wrong time gets 401 with `"code": "clock"`: the
controller then checks its time servers, and the app says that its clock is wrong (audit 2026-12-22, ENT-2). One on its way out of service ("retiring") goes on as if claimed until it has taken its last,
empty settings, but gets no commands (audit 2026-12-22, ENT-5).

Long-poll: a sync with `wait: true` and nothing to answer is held until there is something (new settings, a command, a state change) or
`wait_s` passes. The store's change counter (`mark`) is checked every `poll_s`: in memory for both stores (the Postgres store's is fed by
LISTEN/NOTIFY), so a held sync costs no database queries. Store calls run in the thread pool: they block (Postgres), the event loop must not.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.link import signing
from app.link.protocol import HelloRequest, HelloResponse, Settings, SyncRequest, SyncResponse
from app.link.store import Full, Store
from app.throttle import Throttle, client_key

log = logging.getLogger("photonentry.link")
MAX_BODY = 4 * 1024 * 1024
# Hellos per source address (audit 2026-11-17, ENT-B-1): a pending controller says hello every few seconds, so a site with a few new ones behind
# one address stays well under this; a stranger making up keys does not get far.
hello_throttle = Throttle(limit=120, window_s=60)
# Syncs per controller (audit ENT-B-9): entry-link sends at most a few a second, also when it catches up after an outage. By key, never by
# address: another device's noise must not cut off a controller.
sync_throttle = Throttle(limit=1200, window_s=60)
SERVED = ("claimed", "retiring")
NO_REPLAY_CHECK = signing.NoReplayCheck()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Link:
    store: Store
    nonces: signing.NonceCache = field(default_factory=signing.NonceCache)
    clock: Callable[[], datetime] = _utcnow
    wait_s: float = 25.0
    poll_s: float = 0.2
    idle_poll_ms: int = 0        # the pause a controller takes between syncs when it is idle (it waits with `wait` instead)


def _refuse(status: int, reason: str, state: Optional[str] = None) -> JSONResponse:
    log.info("link request refused: %s", reason)
    return JSONResponse({"state": state} if state else {"detail": "refused"}, status_code=status)


def _refuse_auth(e: signing.LinkAuthError) -> JSONResponse:
    log.info("link request refused: %s", e)
    return JSONResponse({"detail": "refused", **({"code": "clock"} if isinstance(e, signing.ClockError) else {})}, status_code=401)


async def _body(request: Request) -> Optional[bytes]:
    if int(request.headers.get("content-length") or 0) > MAX_BODY:
        return None
    body = await request.body()
    return body if len(body) <= MAX_BODY else None


def router(link: Link) -> APIRouter:
    r = APIRouter(prefix="/link/v1")

    @r.post("/hello")
    async def hello(request: Request):
        if not hello_throttle.allow(client_key(request)):
            return _refuse(429, "too many hellos from one address")
        body = await _body(request)
        if body is None:
            return _refuse(413, "body too large")
        try:
            msg = HelloRequest.model_validate_json(body)
            public = signing.unb64u(msg.public_key)
        except (ValidationError, ValueError):
            return _refuse(400, "malformed hello")
        if len(public) != 32:
            return _refuse(400, "public key is not 32 bytes")
        now = link.clock()
        try:
            # The key in the body must be the key that signed: a hello proves possession of the private key it names. A hello is harmless to
            # replay (it says "I exist, with this code"), so its nonce is not recorded: strangers' hellos cost the link no memory.
            kid = signing.verify(request.headers.get(signing.HEADER), "POST", request.url.path, body, lambda _k: public, NO_REPLAY_CHECK,
                                 int(now.timestamp()))
        except signing.LinkAuthError as e:
            if isinstance(e, signing.ClockError):
                await run_in_threadpool(link.store.wrong_clock, e.kid, e.ahead_s, now)
            return _refuse_auth(e)
        try:
            c = await run_in_threadpool(link.store.hello, kid, public, msg.claim_code, msg.device.model_dump(), now)
        except Full:
            return _refuse(503, "too many controllers waiting to be claimed")
        state = "claimed" if c.state in SERVED else c.state
        return HelloResponse(state=state, controller_id=c.id if state == "claimed" else None).model_dump(mode="json")

    @r.post("/sync")
    async def sync(request: Request):
        body = await _body(request)
        if body is None:
            return _refuse(413, "body too large")
        now = link.clock()

        def public_key_for(kid: str) -> Optional[bytes]:
            c = link.store.by_key(kid)
            return c.public_key if c else None

        try:
            kid = await run_in_threadpool(signing.verify, request.headers.get(signing.HEADER), "POST", request.url.path, body, public_key_for,
                                          link.nonces, int(now.timestamp()))
        except signing.LinkAuthError as e:
            if isinstance(e, signing.ClockError):
                await run_in_threadpool(link.store.wrong_clock, e.kid, e.ahead_s, now)
            return _refuse_auth(e)
        if not sync_throttle.allow(kid):
            return _refuse(429, "too many syncs from one controller")
        c = await run_in_threadpool(link.store.by_key, kid)
        assert c is not None   # verify() found it a moment ago and controllers are never deleted
        if c.state not in SERVED:
            return _refuse(403, f"controller {c.id} is {c.state}", state=c.state)
        try:
            msg = SyncRequest.model_validate(json.loads(body))
        except (ValidationError, ValueError):
            return _refuse(400, "malformed sync")

        ack = await run_in_threadpool(_record, link, c.id, msg, now)

        deadline = time.monotonic() + (link.wait_s if msg.wait and not msg.events else 0)
        while True:
            mark = link.store.mark(c.id)
            answer = await run_in_threadpool(_answer, link, c.id, msg.applied_version, msg.failed_version, ack)
            if answer.settings or answer.commands or time.monotonic() >= deadline:
                return answer.model_dump(mode="json")
            while link.store.mark(c.id) == mark and time.monotonic() < deadline:
                await asyncio.sleep(link.poll_s)
            state = (await run_in_threadpool(link.store.get, c.id)).state
            if state not in SERVED:
                return _refuse(403, f"controller {c.id} left service while waiting", state=state)

    return r


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _record(link: Link, controller_id: str, msg: SyncRequest, now: datetime) -> int:
    """What the controller told us: its health, inventory, applied version, command results and events. Returns the new ack."""
    health = msg.health.model_dump(mode="json")
    if msg.health.clock is not None:
        health["clock_ahead_s"] = round((_aware(msg.health.clock) - now).total_seconds())
    link.store.seen(controller_id, now, health)
    if msg.inventory is not None:
        link.store.set_inventory(controller_id, msg.inventory)
    link.store.set_applied(controller_id, msg.applied_version, msg.apply_error, msg.failed_version)
    for res in msg.results:
        link.store.finish_command(controller_id, res.id, res.ok, res.error)
    return link.store.add_events(controller_id, msg.events, now)


def _answer(link: Link, controller_id: str, applied_version: int, failed_version: int, ack: int) -> SyncResponse:
    latest = link.store.latest(controller_id)
    settings = None
    if latest and latest[0] not in (applied_version, failed_version):
        settings = Settings(version=latest[0], document=latest[1])
    commands = link.store.due_commands(controller_id, link.clock()) if link.store.get(controller_id).state == "claimed" else []
    return SyncResponse(ack_seq=ack, settings=settings, commands=commands, now=link.clock(), poll_after_ms=link.idle_poll_ms)
