"""Background jobs. `python -m app.worker` runs them; keep it a single process.

Now: keep the directory copy current (a periodic pull, so a lost notice delays a change and never loses it) and publish our role catalog to the
directory; find out about the door cards of people whose access ended (app/standing.py); tell the people at a site what needs them (app/notify.py lockdowns, app/alerts.py the rest); send the doors' events to PhotonGuard (app/guard.py); name who answered a door's call and keep the intercoms' SIP accounts as
PhotonVox has them (app/vox.py, hourly); keep the demo organization's events to 45 days (app/demo/keep.py, daily).
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import text

from app import alerts, guard, mail, notify, obs, publishing, revocation, standing, sync, vox
from app.demo import keep
from app.link.pgstore import forget_commands, forget_pending
from app.routes import lockdown as lockdown_route
from app.routes import lockdown_test as lockdown_test_route
from app.config import settings
from app.db import SystemSession
from app.deps import get_directory
from app.models import utcnow

log = logging.getLogger("photonentry.worker")

TICK_S = 15
PUBLISH_RETRY_S = 600
VOX_SYNC_S = 3600
DEMO_TRIM_S = 86400
SWEEP_S = 300
PRUNE_S = 3600
STANDING_S = 86400
HOSTS_S = 300                    # visitors' passes whose host lost their access: did they leave? (app/standing.py)
STUCK_S = 300
HEARTBEAT_FILE = os.environ.get("WORKER_HEARTBEAT_FILE", "/tmp/worker.ok")   # the container healthcheck reads its age


def run_job(what: str, job: Callable[[Any], Any]) -> Any:
    """Run one job in a session of its own. A job that fails, or leaves its transaction broken, cannot take the next job down with it."""
    with SystemSession() as db:
        try:
            return job(db)
        except Exception:  # noqa: BLE001 - housekeeping must never take the worker down
            log.exception("%s failed", what)
            db.rollback()
            return None


def tick(state: dict, clock: Callable[[], float] = time.monotonic) -> None:
    """One pass: whatever is due. `state` remembers when each job last ran."""
    now = clock()
    stored = run_job("removals", lambda db: revocation.retry_pending(db, utcnow()))
    if stored:
        log.info("removals: %d site(s) stored for their controllers", stored)
    if now - state.get("sweep", float("-inf")) >= SWEEP_S:
        state["sweep"] = now
        swept = run_job("removal sweep", lambda db: revocation.sweep(db, utcnow()))
        if swept:
            log.warning("removal sweep: %d site(s) still carried something taken away", swept)
    again = run_job("lockdown resend", lambda db: lockdown_route.resend(db, utcnow()))
    if again:
        log.warning("lockdown: sent %d command(s) again to doors that had not confirmed", again)
    released = run_job("lockdown tests", lambda db: lockdown_test_route.release_again(db, utcnow()))
    if released:
        log.warning("lockdown tests: released %d door(s) that had not said that their test was over", released)
    sent = run_job("guard", lambda db: sum(r.sent for r in guard.forward_all(db, guard.http_post, utcnow())))
    if sent:
        log.info("guard: sent %d event(s)", sent)
    notified = run_job("lockdown mail", lambda db: notify.notify_lockdowns(db, mail.send, utcnow()))
    if notified:
        log.info("lockdown mail: %d notice(s)", notified)
    opened = run_job("alerts", lambda db: alerts.check(db, utcnow()))
    if opened:
        log.warning("alerts: %d opened", opened)
    mailed = run_job("alert mail", lambda db: alerts.send_mail(db, mail.send, utcnow()))
    if mailed:
        log.info("alert mail: %d sent", mailed)
    if now - state.get("prune", float("-inf")) >= PRUNE_S:
        state["prune"] = now
        pruned = run_job("settings prune", publishing.prune)
        if pruned:
            log.info("settings: removed %d old version(s)", pruned)
        old = run_job("old commands", lambda db: forget_commands(db, utcnow()))
        if old:
            log.info("link: removed %d old command(s)", old)
        run_job("old alerts", lambda db: alerts.prune(db, utcnow()))
        forgotten = run_job("pending controllers", lambda db: forget_pending(db, utcnow()))
        if forgotten:
            log.info("link: forgot %d controller(s) never claimed", forgotten)
    if now - state.get("demo_trim", float("-inf")) >= DEMO_TRIM_S:
        state["demo_trim"] = now
        trimmed = run_job("demo trim", lambda db: keep.trim(db, utcnow()))
        if trimmed:
            log.info("demo: trimmed %d old event(s)", trimmed)
    sync_sip = now - state.get("vox_sync", float("-inf")) >= VOX_SYNC_S
    if sync_sip:
        state["vox_sync"] = now
    done = run_job("vox", lambda db: vox.run_all(db, vox.http_get, utcnow(), sync_sip))
    if done and any(done):
        log.info("vox: %d intercom(s) given a new SIP account, %d call(s) matched", *done)
    directory = get_directory()
    if directory is None:
        return
    if now - state.get("pull", float("-inf")) >= settings.directory_pull_every_s:
        state["pull"] = now
        result = run_job("directory pull", lambda db: sync.pull(db, directory, utcnow()))
        if result is not None and result.applied:
            log.info("directory: applied %d change(s)", result.applied)
    gone = run_job("lost access", lambda db: standing.settle(db, directory, utcnow()))
    if now - state.get("standing", float("-inf")) >= STANDING_S:
        state["standing"] = now
        gone = (gone or 0) + (run_job("who still belongs", lambda db: standing.daily(db, directory, utcnow())) or 0)
    if gone:
        log.warning("directory: suspended the cards of %d cardholder(s)", gone)
    if now - state.get("hosts", float("-inf")) >= HOSTS_S:
        state["hosts"] = now
        ended = run_job("hosts who left", lambda db: standing.hosts(db, directory, utcnow()))
        if ended:
            log.warning("directory: ended %d visitors' pass(es) whose host left", ended)
    if now >= state.get("publish", float("-inf")):
        sent = run_job("role catalog", lambda db: sync.publish_roles(db, directory))
        # Until the directory has accepted the catalog, try again in ten minutes; after that the hash makes an hourly check free.
        state["publish"] = now + (PUBLISH_RETRY_S if sent is None else 3600)
        if sent:
            log.info("directory: published the role catalog")


def check_config() -> None:
    """The worker refuses to start on an unsafe production configuration, as the API does."""
    problem = settings.production_safe()
    if problem:
        raise RuntimeError(f"Unsafe production configuration: {problem}")


def stuck() -> None:
    """A pass that takes longer than STUCK_S (audit 2026-12-22, ENT-13): removals and lockdowns wait behind it. Docker starts the worker again; a
    container that is only unhealthy it leaves alone. Every job commits as it goes, so nothing is lost."""
    log.critical("a pass takes longer than %d seconds: starting again", STUCK_S)
    logging.shutdown()
    os._exit(1)


def heartbeat() -> None:
    """The row /readyz reads (the API cannot see this container's file)."""
    with SystemSession() as db:
        db.execute(text("INSERT INTO worker_heartbeat (id, at) VALUES (1, now()) ON CONFLICT (id) DO UPDATE SET at = now()"))
        db.commit()


def main() -> None:
    obs.configure("worker")
    check_config()
    state: dict = {}
    while True:
        watchdog = threading.Timer(STUCK_S, stuck)
        watchdog.daemon = True
        watchdog.start()
        tick(state)
        run_job("heartbeat", lambda db: heartbeat())
        watchdog.cancel()
        try:
            Path(HEARTBEAT_FILE).touch()
        except OSError:
            log.exception("could not write the heartbeat file")
        time.sleep(TICK_S)


if __name__ == "__main__":  # pragma: no cover
    main()
