"""End to end, with no hardware: the real `entry-link` (C, host build) between the simulated Axis controller and the cloud's link service, each
over real HTTP. What a controller in the field does, in order: introduce itself, be claimed, report its doors, take settings, let the right
people in at the right times, send every event once and in order, carry out commands, ride out the cloud and itself going away."""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx
import pytest
import uvicorn

from app.compiler.axis import compile_controller, empty
from app.compiler.wiegand import card_data
from app.document import Card
from app.link.service import Link
from app.link.store import MemoryStore
from app.main import create_app
from axis_sim.device import Device
from axis_sim.server import SimClock, run
from app.events import normalize
from tests.fixtures.site import INTERCOM_SECRET, site

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BINARY = os.path.join(ROOT, "acap", "entry-link", "build", "entry-link")
MAC = "00408c184bdb"
DOOR1, DOOR2 = f"Axis-{MAC}:door1", f"Axis-{MAC}:door2"
R2IN = f"Axis-{MAC}:reader2in"
BOB = card_data(Card(format="w34", number=3735928559))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def until(check: Callable[[], Any], what: str, timeout: float = 15.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        got = check()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


class Cloud:
    """The link service on a real port, restartable on the same port with the same store (a cloud outage)."""

    def __init__(self) -> None:
        self.port = free_port()
        self.link = Link(store=MemoryStore(), wait_s=2.0, poll_s=0.05)
        self.server = None

    def start(self) -> None:
        self.server = uvicorn.Server(uvicorn.Config(create_app(self.link), host="127.0.0.1", port=self.port, log_level="warning"))
        threading.Thread(target=self.server.run, daemon=True).start()
        until(lambda: self.server.started, "the cloud to start")

    def stop(self) -> None:
        self.server.should_exit = True
        time.sleep(0.3)

    @property
    def store(self) -> MemoryStore:
        return self.link.store


@pytest.fixture(scope="module")
def binary():
    r = subprocess.run(["make", "-s", "-C", os.path.join(ROOT, "acap", "entry-link")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return BINARY


@pytest.fixture()
def world(binary, tmp_path):
    clock = SimClock()
    device = Device(mac=MAC, doors=2, tz="America/New_York", clock=clock)
    sim_port = free_port()
    sim_server, _ = run(device, port=sim_port, max_limit=2)        # small pages: entry-link must follow NextStartReference
    cloud = Cloud()
    cloud.start()
    state = tmp_path / "state"
    log = open(tmp_path / "entry-link.log", "w")
    local_port = free_port()
    env = dict(os.environ, ENTRY_LINK_CLOUD=f"http://127.0.0.1:{cloud.port}", ENTRY_LINK_STATE_DIR=str(state),
               ENTRY_LINK_LOCAL_BIND="127.0.0.1", ENTRY_LINK_LOCAL_PORT=str(local_port),
               ENTRY_LINK_VAPIX=f"http://127.0.0.1:{sim_port}", ENTRY_LINK_VAPIX_USER="root", ENTRY_LINK_VAPIX_PASS="pass",
               ENTRY_LINK_MODEL="AXIS A1610", ENTRY_LINK_SERIAL=MAC.upper(), ENTRY_LINK_FIRMWARE="12.6.1", ENTRY_LINK_EVENT_POLL_MS="100")
    procs = []

    def start_link(**more):
        p = subprocess.Popen([binary], env={**env, **more}, stdout=log, stderr=log)
        procs.append(p)
        return p

    w = type("World", (), {})()
    w.device, w.clock, w.cloud, w.start_link, w.state, w.log_path = device, clock, cloud, start_link, state, tmp_path / "entry-link.log"
    w.local_port = local_port
    w.proc = start_link()
    yield w
    for p in procs:
        if p.poll() is None:
            p.send_signal(signal.SIGTERM)
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
    cloud.stop()
    sim_server.should_exit = True
    log.close()
    if os.environ.get("KEEP_E2E_LOGS"):
        shutil.copy(tmp_path / "entry-link.log", os.path.join(ROOT, "entry-link-e2e.log"))


def at(w, local: str) -> None:
    from zoneinfo import ZoneInfo
    target = datetime.fromisoformat(local).replace(tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)
    w.clock.offset = target - datetime.now(timezone.utc)


def claim(w):
    pending = until(lambda: next((c for c in w.cloud.store._controllers.values() if c.state == "pending"), None), "a hello")
    assert pending.device["model"] == "AXIS A1610" and len(pending.claim_code) == 9
    c = w.cloud.store.claim(pending.claim_code, "tenant-a", "site-1", datetime.now(timezone.utc))
    until(lambda: w.cloud.store.get(c.id).inventory, "the inventory")
    return c.id


def publish(w, cid, **over):
    doors = [
        {"id": "front", "name": "Front door", "controller_id": cid, "controller_door": DOOR1, "unlock_schedule_id": "office"},
        {"id": "side", "name": "Side door", "controller_id": cid, "controller_door": DOOR2, "access_time_s": 4},
        {"id": "server", "name": "Server room", "controller_id": "another-controller", "controller_door": "door-b1"},
    ]
    settings = compile_controller(site(doors=doors, **over), cid, w.cloud.store.get(cid).inventory)
    version = w.cloud.store.publish(cid, settings)
    until(lambda: w.cloud.store.get(cid).applied_version == version, f"settings version {version} applied")
    return version


def present(w, value: str):
    with w.device.lock:
        w.device.tick()
        return w.device.present(R2IN, [{"Name": "Card", "Value": value}])


def topics(w, cid):
    return [e.topic for e in w.cloud.store.events(cid)]


def test_claim_settings_decisions_events_and_commands(world):
    w = world
    cid = claim(w)
    inv = w.cloud.store.get(cid).inventory
    assert {d.token: d.access_points for d in inv.doors} == {DOOR1: [f"Axis-{MAC}:ap1in", f"Axis-{MAC}:ap1out"], DOOR2: [f"Axis-{MAC}:ap2in"]}

    publish(w, cid)
    st = w.device.store
    assert {t for t in st["Credential"]} == {"pe-c-alice-card", "pe-c-alice-pin", "pe-c-bob-card", "pe-c-carol-card"}
    assert st["Door"][DOOR2]["AccessTime"] == "PT4S" and st["DoorConfiguration"][DOOR1]["DoorScheduleConfiguration"] == "pe-d-front"
    assert "standard_always" in st["Schedule"] and "CardOnly" in st["AuthenticationProfile"]           # Axis's own objects untouched

    at(w, "2026-11-16 10:00")                          # Monday, office hours
    assert present(w, BOB) == (True, "Granted")
    at(w, "2026-11-15 10:00")                          # Sunday
    assert present(w, BOB) == (False, "NotPermittedAtThisTime")
    until(lambda: topics(w, cid).count("AccessControl/Denied/Credential") == 1, "the denial in the cloud")
    granted = next(e for e in w.cloud.store.events(cid) if e.topic == "AccessControl/AccessGranted/Credential")
    assert granted.data["CredentialToken"] == "pe-c-bob-card" and granted.source["AccessPointToken"] == f"Axis-{MAC}:ap2in" and granted.ref

    cmd = w.cloud.store.command(cid, "access", DOOR2, "Jane at the front desk", datetime.now(timezone.utc))
    until(lambda: w.cloud.store.command_state(cmd.id).done, "the unlock command")
    assert w.cloud.store.command_state(cmd.id).ok
    assert w.device.runtime[DOOR2].mode == "Accessed"

    cmd = w.cloud.store.command(cid, "lockdown", DOOR2, "Jane", datetime.now(timezone.utc))
    until(lambda: w.cloud.store.command_state(cmd.id).done, "the lockdown")
    assert w.device.runtime[DOOR2].mode == "LockedDown"
    cmd = w.cloud.store.command(cid, "unlock", DOOR2, "Jane", datetime.now(timezone.utc))      # refused by the controller while locked down
    until(lambda: w.cloud.store.command_state(cmd.id).done, "the refused unlock")
    assert not w.cloud.store.command_state(cmd.id).ok and "Failure" in w.cloud.store.command_state(cmd.id).error
    cmd = w.cloud.store.command(cid, "lockdown_release", DOOR2, "Jane", datetime.now(timezone.utc))
    until(lambda: w.cloud.store.command_state(cmd.id).done, "the release")
    assert w.device.runtime[DOOR2].mode != "LockedDown"

    # Every event of the controller's log reached the cloud once, in order.
    until(lambda: len(w.cloud.store.events(cid)) == len(w.device.log), "every event")
    events = w.cloud.store.events(cid)
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    assert [e.ref for e in events] == [r["token"] for r in w.device.log]


def test_settings_change_and_removal(world):
    w = world
    cid = claim(w)
    publish(w, cid)
    at(w, "2026-11-16 10:00")
    assert present(w, BOB)[0] is True
    # Bob is suspended, Carol leaves, the side door gets a longer access time.
    doc = site()
    holders = [h.model_dump() for h in doc.cardholders if h.id != "carol"]
    for h in holders:
        if h["id"] == "bob":
            h["suspended"] = True
    v2 = publish(w, cid, cardholders=holders)
    assert v2 == 2
    assert present(w, BOB) == (False, "CredentialNotEnabled")
    assert "pe-c-carol-card" not in w.device.store["Credential"] and "pe-u-carol" not in w.device.store["User"]
    # Something made on the controller by hand is left alone (it is not ours).
    w.device.store["User"]["installer-test"] = {"token": "installer-test", "Name": "Test", "Attribute": []}
    publish(w, cid, cardholders=holders, holiday_calendar_id=None)
    assert "installer-test" in w.device.store["User"]


def test_settings_that_fail_are_reported_and_not_resent(world):
    w = world
    cid = claim(w)
    settings = compile_controller(site(doors=[
        {"id": "front", "name": "Front", "controller_id": cid, "controller_door": DOOR1},
        {"id": "side", "name": "Side", "controller_id": cid, "controller_door": DOOR2},
        {"id": "server", "name": "Server", "controller_id": "another-controller", "controller_door": "door-b1"}]), cid,
                                  w.cloud.store.get(cid).inventory)
    settings["access_profiles"][0]["AccessPolicy"][0]["AccessPoint"] = "no-such-access-point"   # the controller will refuse this
    version = w.cloud.store.publish(cid, settings)
    until(lambda: w.cloud.store.get(cid).apply_error, "the failure report")
    assert "InvalidAccessProfileFault" in w.cloud.store.get(cid).apply_error and w.cloud.store.get(cid).applied_version != version
    good = publish(w, cid)
    assert good == version + 1 and w.cloud.store.get(cid).apply_error == ""


def front_and_side(w, cid, *, front=True, office=True, **over):
    """Settings for this controller: the front door (unlocked in office hours, or not) and the side door, or the side door alone."""
    doors = [{"id": "side", "name": "Side door", "controller_id": cid, "controller_door": DOOR2},
             {"id": "front", "name": "Front door", "controller_id": cid if front else "another-controller", "controller_door": DOOR1 if front else "door-b2",
              "unlock_schedule_id": "office" if office else None},
             {"id": "server", "name": "Server room", "controller_id": "another-controller", "controller_door": "door-b1"}]
    return compile_controller(site(doors=doors, **over), cid, w.cloud.store.get(cid).inventory)


def send(w, cid, settings):
    version = w.cloud.store.publish(cid, settings)
    until(lambda: w.cloud.store.get(cid).applied_version == version, f"settings version {version} applied")


def carry_out(w, cid, kind, door, timeout=15.0):
    cmd = w.cloud.store.command(cid, kind, door, "Jane", datetime.now(timezone.utc))
    until(lambda: w.cloud.store.command_state(cmd.id).done, f"the {kind} command", timeout)
    return w.cloud.store.command_state(cmd.id)


def mode(w, door):
    with w.device.lock:
        w.device.tick()
        return w.device.runtime[door].mode


def walk_through(w, door):
    with w.device.lock:
        w.device.set_physical(door, "Open")
        w.device.set_physical(door, "Closed")


@pytest.mark.parametrize("change", [{"office": False}, {"front": False}], ids=["the schedule is removed", "the door is removed"])
def test_a_door_that_loses_its_unlock_schedule_in_open_hours_locks(world, change):
    """ENT-3: Axis door schedules have no exit action, so without the schedule nothing would ever lock the door again."""
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")                          # Monday, office hours
    send(w, cid, front_and_side(w, cid))
    assert mode(w, DOOR1) == "Unlocked"
    send(w, cid, front_and_side(w, cid, **change))
    assert mode(w, DOOR1) == "Locked"
    assert w.device.store["DoorConfiguration"][DOOR1]["DoorScheduleConfiguration"] == ""
    assert not any(t.startswith("pe-") for t in w.device.store["DoorScheduleConfiguration"])


def test_a_schedule_removed_during_a_lockdown_leaves_the_door_locked_down_and_then_locked(world):
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))
    assert carry_out(w, cid, "lockdown", DOOR1).ok
    send(w, cid, front_and_side(w, cid, office=False))
    assert mode(w, DOOR1) == "LockedDown"
    assert carry_out(w, cid, "lockdown_release", DOOR1).ok
    assert mode(w, DOOR1) == "Locked"


@pytest.mark.parametrize("released, then", [("2026-11-16 11:00", "Unlocked"), ("2026-11-16 20:00", "Locked")])
def test_after_a_lockdown_the_door_follows_its_schedule_again(world, released, then):
    """The controller ignores the schedule during a lockdown: a door locked down in open hours and released at night must not stand open."""
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))
    assert mode(w, DOOR1) == "Unlocked"
    assert carry_out(w, cid, "lockdown", DOOR1).ok
    at(w, released)
    assert mode(w, DOOR1) == "LockedDown"
    assert carry_out(w, cid, "lockdown_release", DOOR1).ok
    assert mode(w, DOOR1) == then


def test_a_lockdown_or_release_sent_twice_is_done_not_refused(world):
    """ENT-7: the cloud sends a lockdown again until it hears that it worked. The controller refuses the second one: the door is locked down."""
    w = world
    cid = claim(w)
    for kind, wanted in (("lockdown", "LockedDown"), ("lockdown_release", "Locked")):
        for _ in range(2):
            got = carry_out(w, cid, kind, DOOR2)
            assert (got.ok, got.error, mode(w, DOOR2)) == (True, "", wanted)
    assert not carry_out(w, cid, "lockdown", "no-such-door").ok                     # still a refusal


def test_the_emergency_override_opens_a_locked_down_door_once_and_locks_it_down_again(world):
    """ENT-7: a locked-down door ignores a plain opening."""
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))                                             # the front door is unlocked by its schedule: the harder case
    assert carry_out(w, cid, "lockdown", DOOR1).ok
    assert not carry_out(w, cid, "access", DOOR1).ok and mode(w, DOOR1) == "LockedDown"
    assert carry_out(w, cid, "override_access", DOOR1).ok
    assert mode(w, DOOR1) == "Accessed"
    time.sleep(0.5)
    assert mode(w, DOOR1) == "Accessed"                                              # not cut short
    walk_through(w, DOOR1)
    until(lambda: mode(w, DOOR1) == "LockedDown", "the lockdown after the opening")
    until(lambda: json.loads((w.state / "state.json").read_text())["overrides"] == [], "entry-link to note that the opening is over")
    # Released while the door is open for the override: it is not locked down again.
    assert carry_out(w, cid, "override_access", DOOR1).ok
    assert carry_out(w, cid, "lockdown_release", DOOR1).ok
    walk_through(w, DOOR1)
    time.sleep(0.5)
    assert mode(w, DOOR1) == "Unlocked"


def test_a_restart_during_the_emergency_override_locks_the_door_down_again(world):
    w = world
    cid = claim(w)
    assert carry_out(w, cid, "lockdown", DOOR2).ok
    assert carry_out(w, cid, "override_access", DOOR2).ok
    w.proc.kill()
    w.proc.wait(5)
    assert mode(w, DOOR2) == "Accessed"
    w.cloud.stop()                                                                     # not needed for it
    w.proc = w.start_link()
    until(lambda: mode(w, DOOR2) == "LockedDown", "the lockdown after the restart")


def test_a_door_released_at_the_moment_its_schedule_ends_does_not_stand_open(world):
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))
    assert carry_out(w, cid, "lockdown", DOOR1).ok
    act, ended = w.device.door_action, []

    def late(door, action):
        if action == "Unlock" and not ended:                                           # the schedule ends, and locks the door, just before entry-link unlocks it
            ended.append(door)
            at(w, "2026-11-16 20:00")
            w.device.tick()
        act(door, action)
    w.device.door_action = late
    assert carry_out(w, cid, "lockdown_release", DOOR1).ok and ended == [DOOR1]
    assert mode(w, DOOR1) == "Locked"


def lost(w, cid, kind, door):
    """A command whose answer is lost on its way to the controller: handed out, and handed out again ten seconds later."""
    real = w.cloud.store.due_commands
    w.cloud.store.due_commands = lambda c, now: []
    cmd = w.cloud.store.command(cid, kind, door, "Jane", datetime.now(timezone.utc))
    assert cmd.id in {c.id for c in real(cid, datetime.now(timezone.utc))}
    w.cloud.store.due_commands = real
    time.sleep(1.1)                                                                    # what is asked for next is a second newer
    return cmd


@pytest.mark.parametrize("old, new", [("lockdown", "lockdown_release"), ("lockdown_release", "lockdown"), ("unlock", "lock")])
def test_an_old_order_that_arrives_after_a_newer_one_is_not_carried_out(world, old, new):
    """Before, a lost "lock down" came again after the release and locked the door down for good, with no lockdown on; a lost release opened a door in
    the middle of the next lockdown; and a lost "unlock" unlocked the door that somebody had just locked."""
    w = world
    cid = claim(w)
    cmd = lost(w, cid, old, DOOR2)
    assert carry_out(w, cid, new, DOOR2).ok
    until(lambda: w.cloud.store.command_state(cmd.id).done, "the old order to come again", timeout=25)
    got = w.cloud.store.command_state(cmd.id)
    assert (got.ok, got.error) == (False, "a newer command was carried out before it arrived")
    assert mode(w, DOOR2) == ("LockedDown" if new == "lockdown" else "Locked")


def test_an_override_that_arrives_after_the_lockdown_does_not_lock_the_door_down(world):
    w = world
    cid = claim(w)
    assert carry_out(w, cid, "lockdown", DOOR2).ok
    cmd = lost(w, cid, "override_access", DOOR2)
    assert carry_out(w, cid, "lockdown_release", DOOR2).ok
    until(lambda: w.cloud.store.command_state(cmd.id).done, "the override to come again", timeout=25)
    walk_through(w, DOOR2)
    time.sleep(0.5)
    assert mode(w, DOOR2) == "Locked"


def test_a_restarted_controller_locks_its_doors_down_again(world):
    """Axis does not say whether a lockdown outlives a restart. Without it the door would follow its unlock schedule in the middle of an incident, while
    the app says that the lockdown is confirmed."""
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))

    def restart():
        w.proc.kill()
        w.proc.wait(5)
        with w.device.lock:
            w.device.runtime[DOOR1].sticky = w.device.runtime[DOOR1].schedule_state = None
        assert mode(w, DOOR1) == "Unlocked"
        w.proc = w.start_link()
    assert carry_out(w, cid, "lockdown", DOOR1).ok
    w.cloud.stop()                                                                     # not needed for it
    restart()
    until(lambda: mode(w, DOOR1) == "LockedDown", "the lockdown after the restart")
    w.cloud.start()
    assert carry_out(w, cid, "lockdown_release", DOOR1).ok
    restart()                                                                          # and a lockdown that ended stays ended
    time.sleep(1)
    assert mode(w, DOOR1) == "Unlocked"


def test_one_door_released_from_a_lockdown_stays_released_and_the_others_locked_down(world):
    """The controller keeps the lockdown by itself while the cloud is away, and gives one door back when it hears of it. A restart changes neither."""
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))
    assert carry_out(w, cid, "lockdown", DOOR1).ok and carry_out(w, cid, "lockdown", DOOR2).ok
    w.cloud.stop()
    time.sleep(2.5)                                                                       # a held sync still gets its answer
    cmd = w.cloud.store.command(cid, "lockdown_release", DOOR1, "Jane", datetime.now(timezone.utc))
    time.sleep(1.5)
    assert (mode(w, DOOR1), mode(w, DOOR2)) == ("LockedDown", "LockedDown")               # asked for, and not so: the app says "not confirmed"
    w.cloud.start()
    until(lambda: w.cloud.store.command_state(cmd.id).done, "the release once the cloud is back", timeout=40)
    assert (mode(w, DOOR1), mode(w, DOOR2)) == ("Unlocked", "LockedDown")
    w.proc.kill()
    w.proc.wait(5)
    w.proc = w.start_link()
    until(lambda: w.log_path.read_text().count("is locked down again") == 1, "the other door's lockdown after the restart")
    time.sleep(0.5)
    assert (mode(w, DOOR1), mode(w, DOOR2)) == ("Unlocked", "LockedDown")
    assert carry_out(w, cid, "lockdown", DOOR1).ok and mode(w, DOOR1) == "LockedDown"      # put back


def test_a_door_locks_even_when_its_other_settings_are_refused(world):
    """ENT-3: a door time the controller does not take must not keep the door on the unlock schedule it lost."""
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))
    settings = front_and_side(w, cid, office=False)
    settings["doors"][0]["AccessTime"] = "seven seconds"
    version = w.cloud.store.publish(cid, settings)
    until(lambda: w.cloud.store.get(cid).failed_version == version, "the failure report")
    assert "bad duration" in w.cloud.store.get(cid).apply_error and mode(w, DOOR1) == "Locked"


def test_a_removed_card_goes_even_when_other_settings_are_refused(world):
    """ENT-3: taking a card away must not wait for an unlock schedule the controller refuses. Every refusal is reported."""
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))
    assert present(w, BOB)[0] is True
    settings = front_and_side(w, cid, cardholders=[h.model_dump() for h in site().cardholders if h.id != "bob"])
    settings["door_schedules"][0]["DoorSchedule"][0]["ScheduledState"][0]["ScheduleToken"] = ["no-such-schedule"]
    settings["users"].append({"token": "pe-u-" + "x" * 70, "Name": "Too long", "Description": "", "Attribute": []})
    version = w.cloud.store.publish(cid, settings)
    until(lambda: w.cloud.store.get(cid).failed_version == version, "the failure report")
    error = w.cloud.store.get(cid).apply_error
    assert "InvalidDoorScheduleFault" in error and "token longer than 64" in error
    assert present(w, BOB) == (False, "InvalidCredential")
    assert "pe-c-bob-card" not in w.device.store["Credential"] and "pe-u-bob" not in w.device.store["User"]
    assert mode(w, DOOR1) == "Unlocked"                                          # what was not refused still applies


def test_a_suspended_card_stops_even_when_another_card_is_refused(world):
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))
    holders = [{**h.model_dump(), "suspended": h.id == "bob" or h.suspended} for h in site().cardholders]
    settings = front_and_side(w, cid, cardholders=holders)
    settings["credentials"].append({"token": "pe-c-new", "UserToken": "", "IdData": [{"Name": "Card", "Value": "77"}],
                                    "CredentialAccessProfile": [{"AccessProfile": "no-such-profile"}]})
    version = w.cloud.store.publish(cid, settings)
    until(lambda: w.cloud.store.get(cid).failed_version == version, "the failure report")
    assert "InvalidCredentialFault" in w.cloud.store.get(cid).apply_error
    assert present(w, BOB) == (False, "CredentialNotEnabled")


def test_a_very_long_fault_does_not_stop_the_sync(world):
    """A command's error is at most 500 characters in the protocol: a longer one, or one cut inside a character, refuses the whole sync."""
    w = world
    cid = claim(w)
    for door in ("x" + "\u00fc" * 600, "xx" + "\u00fc" * 600):             # one of the two is cut inside a character
        assert "ter:NotFound" in carry_out(w, cid, "access", door).error
    assert carry_out(w, cid, "access", DOOR2).ok


def test_the_cloud_away_loses_nothing(world):
    w = world
    cid = claim(w)
    publish(w, cid)
    at(w, "2026-11-16 10:00")
    w.cloud.stop()
    for _ in range(25):
        assert present(w, BOB)[0] is True                  # the controller decides alone
        with w.device.lock:
            w.device.set_physical(DOOR2, "Open")
            w.device.set_physical(DOOR2, "Closed")
    time.sleep(1.0)
    w.cloud.start()
    until(lambda: len(w.cloud.store.events(cid)) == len(w.device.log), "every event after the outage", timeout=40)
    assert [e.seq for e in w.cloud.store.events(cid)] == list(range(1, len(w.device.log) + 1))


def test_a_restart_keeps_identity_queue_and_settings(world):
    w = world
    cid = claim(w)
    publish(w, cid)
    until(lambda: len(w.cloud.store.events(cid)) == len(w.device.log), "the first events")
    w.cloud.stop()
    at(w, "2026-11-16 10:00")
    present(w, BOB)
    time.sleep(0.5)                                       # read into the queue, not delivered
    w.proc.send_signal(signal.SIGTERM)
    w.proc.wait(5)
    queued = (w.state / "queue.jsonl").read_text().strip().splitlines()
    assert queued, "events were queued on disk"
    w.cloud.start()
    w.proc = w.start_link()
    until(lambda: len(w.cloud.store.events(cid)) == len(w.device.log), "the queued events after the restart")
    assert [e.seq for e in w.cloud.store.events(cid)] == list(range(1, len(w.device.log) + 1))
    assert len(w.cloud.store._controllers) == 1                   # the same key: not a new controller
    assert w.cloud.store.get(cid).applied_version == 1


def test_the_controller_away_and_back(world):
    w = world
    cid = claim(w)
    publish(w, cid)
    w.device.offline = True
    at(w, "2026-11-16 10:00")
    present(w, BOB)                                       # the device decides; only its API is unreachable
    time.sleep(0.5)
    w.device.offline = False
    until(lambda: len(w.cloud.store.events(cid)) == len(w.device.log), "the events after the controller's API returns")


def test_a_disabled_controller_stops_syncing(world):
    w = world
    cid = claim(w)
    w.cloud.store.disable(cid)
    w.cloud.store._marks[cid] = w.cloud.store.mark(cid) + 1
    time.sleep(3.0)
    seen = w.cloud.store.get(cid).last_seen
    time.sleep(2.0)
    assert w.cloud.store.get(cid).last_seen == seen                    # no more syncs, only hellos (which do not count as syncs)
    assert "disabled" in w.log_path.read_text()


def test_a_controller_leaving_service_gives_up_its_cards_and_locks_its_doors_first(world):
    """ENT-5: only cut off, it would go on opening doors for every card it has, for good."""
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))
    assert present(w, BOB)[0] is True and mode(w, DOOR1) == "Unlocked"
    w.device.store["User"]["installer-test"] = {"token": "installer-test", "Name": "Test", "Attribute": []}
    w.cloud.store.retire(cid)
    w.cloud.store.publish(cid, empty(cid, "site-1", "America/New_York"))
    until(lambda: w.cloud.store.get(cid).state == "disabled", "the controller to be out of service")
    assert present(w, BOB) == (False, "InvalidCredential") and mode(w, DOOR1) == "Locked"
    assert {t for store in w.device.store.values() for t in store if t.startswith("pe-")} == set()
    assert "installer-test" in w.device.store["User"]                                 # not ours


# ---- the controller's clock (ENT-2) ----


def health(w, cid):
    return w.cloud.store.get(cid).health


def test_the_controller_is_put_in_the_sites_time_zone_before_any_schedule(world):
    """Before: a controller left on UTC unlocked an 8:00 door at 3:00 in the morning, and nobody was told."""
    w = world
    w.device.tz = "UTC"
    cid = claim(w)
    send(w, cid, front_and_side(w, cid))
    assert w.device.tz == "America/New_York"
    calls = w.device.calls
    assert calls.index("time.cgi:setTimeZone") < calls.index("axsch:SetSchedule")
    at(w, "2026-11-16 07:00")
    assert mode(w, DOOR1) == "Locked"
    at(w, "2026-11-16 10:00")
    assert mode(w, DOOR1) == "Unlocked"
    until(lambda: health(w, cid).get("timezone") == "America/New_York", "the time zone in the health report")
    n = calls.count("time.cgi:setTimeZone")
    send(w, cid, front_and_side(w, cid, office=False))
    assert calls.count("time.cgi:setTimeZone") == n                                    # only when it differs


def test_with_the_wrong_time_zone_only_access_is_taken_away(world):
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))
    schedules = dict(w.device.store["Schedule"])
    holders = [{**h.model_dump(), "suspended": True} if h.id == "bob" else h.model_dump() for h in site().cardholders if h.id != "carol"]
    settings = front_and_side(w, cid, cardholders=holders, holiday_calendar_id=None, office=False)
    settings["timezone"] = "Mars/Olympus"                                              # the controller refuses it
    alice = next(c for c in settings["credentials"] if c["token"] == "pe-c-alice-card")
    assert mode(w, DOOR1) == "Unlocked" and len(alice["CredentialAccessProfile"]) > 1
    kept = alice["CredentialAccessProfile"] = alice["CredentialAccessProfile"][:1]
    alice["ValidTo"] = "2026-11-16T12:00:00Z"
    version = w.cloud.store.publish(cid, settings)
    until(lambda: w.cloud.store.get(cid).failed_version == version, "the failure report")
    assert "setTimeZone: HTTP 200 Invalid parameter" in w.cloud.store.get(cid).apply_error
    assert w.device.store["Schedule"] == schedules                                     # no schedule goes out
    assert present(w, BOB) == (False, "CredentialNotEnabled") and "pe-c-carol-card" not in w.device.store["Credential"]
    now = w.device.store["Credential"]["pe-c-alice-card"]                               # one group less, and an earlier end
    assert (now["CredentialAccessProfile"], now["ValidTo"], now["Enabled"]) == (kept, "2026-11-16T12:00:00Z", True)
    assert mode(w, DOOR1) == "Locked"                                                   # and a door without its unlock schedule locks


def test_a_controller_without_a_time_server_gets_one_and_a_working_one_is_left_alone(world):
    w = world
    cid = claim(w)
    until(lambda: health(w, cid).get("time_synced"), "the time servers in the health report")
    assert w.device.ntp["staticServers"] == ["time.cloudflare.com", "time.nist.gov"] and w.device.ntp["serversSource"] == "static"
    assert health(w, cid)["time_servers"] == "time.cloudflare.com time.nist.gov"
    w.proc.send_signal(signal.SIGTERM)
    w.proc.wait(5)
    w.device.ntp.update(serversSource="DHCP", advertisedServers=["10.152.0.1"], staticServers=[], synced=True)
    w.proc = w.start_link()
    until(lambda: health(w, cid).get("time_servers") == "10.152.0.1", "the network's time server in the health report")
    assert w.device.ntp["serversSource"] == "DHCP"


def test_a_controller_whose_clock_is_wrong_is_told_and_its_time_servers_are_checked(world):
    w = world
    cid = claim(w)
    until(lambda: health(w, cid).get("time_synced"), "the first time servers")
    w.device.ntp.update(serversSource="DHCP", advertisedServers=["10.152.0.1"], staticServers=[], synced=False)      # one that does not answer
    w.cloud.link.clock = lambda: datetime.now(timezone.utc) - timedelta(hours=2)
    until(lambda: health(w, cid).get("clock_refused_at"), "the refusal on the controller's record")
    assert 7190 <= health(w, cid)["clock_ahead_s"] <= 7210
    until(lambda: w.device.ntp["serversSource"] == "static", "our time servers instead of the one that does not work")
    assert "clock is wrong" in w.log_path.read_text()
    w.cloud.link.clock = lambda: datetime.now(timezone.utc)
    until(lambda: "clock_refused_at" not in health(w, cid), "a sync once the clock is right", timeout=40)
    assert w.cloud.store.get(cid).state == "claimed"


def test_a_command_is_timed_by_the_clouds_clock_not_the_controllers(world):
    """A controller 40 seconds fast refused every opening from the app: they expire after 15 seconds."""
    w = world
    cid = claim(w)
    slow = lambda: datetime.now(timezone.utc) - timedelta(seconds=40)  # noqa: E731
    w.proc.kill()
    w.proc.wait(5)
    w.cloud.link.clock = slow
    w.proc = w.start_link()
    until(lambda: health(w, cid).get("clock_ahead_s", 0) >= 39, "a sync by the cloud's clock")
    cmd = w.cloud.store.command(cid, "access", DOOR2, "Jane", slow())
    until(lambda: w.cloud.store.command_state(cmd.id).done, "the opening")
    assert w.cloud.store.command_state(cmd.id).ok and mode(w, DOOR2) == "Accessed"


def test_a_late_command_is_refused_by_a_controller_whose_clock_is_slow(world):
    """The other way around: by its own clock, 40 seconds slow, a command that ran out on its way here still looks good."""
    w = world
    cid = claim(w)
    fast = lambda: datetime.now(timezone.utc) + timedelta(seconds=40)  # noqa: E731
    w.cloud.link.clock = fast
    until(lambda: health(w, cid).get("clock_ahead_s", 0) <= -39, "a sync by the cloud's clock")
    cmd = w.cloud.store.command(cid, "access", DOOR2, "Jane", fast() - timedelta(seconds=20))            # ran out five seconds ago
    real = w.cloud.store.due_commands
    w.cloud.store.due_commands = lambda c, now: real(c, now - timedelta(seconds=20))                     # and yet it arrives
    until(lambda: w.cloud.store.command_state(cmd.id).done, "the refusal")
    got = w.cloud.store.command_state(cmd.id)
    assert (got.ok, got.error, mode(w, DOOR2)) == (False, "expired before it arrived", "Locked")


class SlowLine:
    """A line to the cloud on which answers that carry a command hang for a while."""

    def __init__(self, port: int, hold_s: float) -> None:
        self.to, self.hold_s = port, hold_s
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                near, _ = self.server.accept()
            except OSError:
                return
            far = socket.create_connection(("127.0.0.1", self.to))
            threading.Thread(target=self._pump, args=(near, far, 0.0), daemon=True).start()
            threading.Thread(target=self._pump, args=(far, near, self.hold_s), daemon=True).start()

    @staticmethod
    def _pump(a: socket.socket, b: socket.socket, hold_s: float) -> None:
        try:
            while True:
                data = a.recv(65536)
                if hold_s and b'"kind":"access"' in data:
                    time.sleep(hold_s)
                if not data:
                    b.shutdown(socket.SHUT_WR)
                    return
                b.sendall(data)
        except OSError:
            pass


def test_an_opening_that_hung_on_its_way_is_not_carried_out(world):
    """An answer says when it was written, not when it arrives: an opening asked for 20 seconds ago would open a door that nobody stands at any more."""
    w = world
    cid = claim(w)
    w.proc.kill()
    w.proc.wait(5)
    line = SlowLine(w.cloud.port, 20)
    w.proc = w.start_link(ENTRY_LINK_CLOUD=f"http://127.0.0.1:{line.port}")
    seen = w.cloud.store.get(cid).last_seen
    until(lambda: w.cloud.store.get(cid).last_seen > seen, "a sync over the slow line")
    assert carry_out(w, cid, "lock", DOOR2).ok                                             # an answer has arrived: it knows the cloud's time
    got = carry_out(w, cid, "access", DOOR2, timeout=60)
    assert (got.ok, got.error, mode(w, DOOR2)) == (False, "expired before it arrived", "Locked")
    line.server.close()


def test_nothing_is_written_while_nothing_happens(world):
    """ENT-14: the state was written to the controller's flash after every poll, once a second for years."""
    w = world
    cid = claim(w)
    publish(w, cid)
    until(lambda: len(w.cloud.store.events(cid)) == len(w.device.log), "the first events")
    time.sleep(1)
    before = (w.state / "state.json").stat().st_mtime_ns
    time.sleep(1.5)                                                                                      # fifteen polls
    assert (w.state / "state.json").stat().st_mtime_ns == before
    with w.device.lock:
        w.device.set_physical(DOOR2, "Open")
    until(lambda: (w.state / "state.json").stat().st_mtime_ns != before, "the state after a new event")


# ---- PINs at the readers (ENT-10) ----


def with_pin(pin):
    return [{**h.model_dump(), "credentials": [{"id": "bob-pin", "kind": "pin", "pin": pin}]} if h.id == "bob" else h.model_dump() for h in site().cardholders]


def type_pin(w, pin, reader=R2IN):
    with w.device.lock:
        w.device.tick()
        return w.device.present(reader, [{"Name": "PIN", "Value": pin}])


def test_the_readers_take_the_pins_people_get(world):
    """Axis's own setup writes readers for four digits: at the fourth the controller looked for "4821", and no PIN of six ever opened a door."""
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    assert type_pin(w, "482190") == (False, "InvalidCredential") and "pins" not in w.cloud.store.get(cid).inventory.model_dump(exclude_none=True)["doors"][0]
    send(w, cid, front_and_side(w, cid, cardholders=with_pin("482190")))
    assert type_pin(w, "482190") == (True, "Granted")
    r = w.device.store["IdPoint"]
    assert {(x["MinPINSize"], x["MaxPINSize"], x["EndOfPIN"], x["Timeout"], x["Name"]) for x in r.values()} == {
        (4, 8, "#", "PT3S", f"Reader {n}") for n in ("1 in", "1 out", "2 in")}                                 # and nothing else of them
    until(lambda: all(d.pins and (d.pins.min, d.pins.max, d.pins.end) == (4, 8, "#") for d in w.cloud.store.get(cid).inventory.doors), "what the readers take")
    n = w.device.calls.count("axtid:SetIdPoint")
    assert n == 3
    r[R2IN].update(MinPINSize=6, MaxPINSize=6, EndOfPIN="")                                                   # somebody changed it at the controller
    send(w, cid, front_and_side(w, cid, cardholders=with_pin("482190"), holiday_calendar_id=None))
    assert (r[R2IN]["MinPINSize"], r[R2IN]["MaxPINSize"], r[R2IN]["EndOfPIN"]) == (4, 8, "#") and w.device.calls.count("axtid:SetIdPoint") == n + 1
    # Every PIN six digits long: the sixth is enough, without the end key.
    settings = front_and_side(w, cid, cardholders=with_pin("482190"))
    settings["pin_digits"] = {"min": 6, "max": 6}
    send(w, cid, settings)
    assert {(x["MinPINSize"], x["MaxPINSize"]) for x in r.values()} == {(6, 6)} and type_pin(w, "482190") == (True, "Granted")
    until(lambda: all((d.pins.min, d.pins.max, d.pins.end) == (6, 6, "") for d in w.cloud.store.get(cid).inventory.doors), "what the readers take")


def test_readers_that_are_not_ours_to_set_are_reported(world, monkeypatch):
    """An Aperio lock's PIN length is in its maker's program as well, and must be the same; and a controller may refuse. Neither holds back settings."""
    from axis_sim import server
    w = world
    cid = claim(w)
    st = w.device.store
    front, side = f"Axis-{MAC}:reader1in", R2IN
    st["IdPointConfiguration"][front]["Configuration"] = [{"Name": "IdPoint.RS-485HD.Protocol", "Value": "AADP"}]
    st["AccessPoint"][f"Axis-{MAC}:ap1out"]["AuthenticationProfile"] = ["CardOnly"]                           # this one takes no PIN
    real = server.Api._set

    def refuse(api, kind, msg):
        if kind == "IdPoint":
            raise server.Fault("env:Receiver", "ter:ActionNotSupported", "ter:NotSupported", "Not allowed to modify the IdPoint")
        return real(api, kind, msg)
    monkeypatch.setattr(server.Api, "_set", refuse)
    send(w, cid, front_and_side(w, cid))
    assert w.cloud.store.get(cid).apply_error == "" and w.device.calls.count("axtid:SetIdPoint") == 1          # only the side door's was tried
    until(lambda: all(d.pins for d in w.cloud.store.get(cid).inventory.doors), "what the readers take")
    assert [(d.pins.min, d.pins.max, d.pins.end) for d in w.cloud.store.get(cid).inventory.doors] == [(4, 4, "")] * 2
    # A size that the cloud does not take: reported as the most it does. It would refuse every word from this controller otherwise, a lockdown's answer too.
    st["IdPoint"][front]["MaxPINSize"], st["IdPoint"][front]["MinPINSize"] = 4096, -1
    st["AccessPoint"][f"Axis-{MAC}:ap2in"]["AuthenticationProfile"] = ["CardOnly", "REXOnly"]
    send(w, cid, front_and_side(w, cid, holiday_calendar_id=None))
    until(lambda: [d.pins.max for d in w.cloud.store.get(cid).inventory.doors] == [99, 0], "a door that takes no PIN")
    assert st["IdPoint"][side]["MaxPINSize"] == 4 and carry_out(w, cid, "lock", DOOR1).ok


# ---- the intercoms' endpoint (BUILD-GUIDE §5): unlock from a call, action URLs ----


def local(w, path: str, auth=None):
    r = httpx.get(f"http://127.0.0.1:{w.local_port}{path}", auth=auth, timeout=5)
    return r.status_code, r.text


def raw(w, data: bytes) -> str:
    with socket.create_connection(("127.0.0.1", w.local_port), timeout=5) as c:
        c.sendall(data)
        return c.recv(200).decode(errors="replace").split("\r\n")[0]


def test_unlock_from_an_intercom_call_and_its_events(world):
    w = world
    cid = claim(w)
    at(w, "2026-11-15 10:00")                          # Sunday: the front door is locked (its unlock schedule is office hours)
    publish(w, cid)
    assert w.device.runtime[DOOR1].mode == "Locked"
    assert local(w, "/health") == (200, "entry-link 0.1.0")
    until(lambda: w.cloud.store.get(cid).health.get("local_endpoint") == f"127.0.0.1:{w.local_port}", "the endpoint in the health report")

    # The wrong key, an unknown intercom, no login: refused, and the door stays locked.
    assert local(w, "/v1/relay", ("ic-front", "not-the-secret"))[0] == 401
    assert local(w, "/v1/relay", ("ic-side", INTERCOM_SECRET))[0] == 401
    assert local(w, "/v1/relay")[0] == 401
    assert w.device.runtime[DOOR1].mode == "Locked"

    # The right key, but no call the intercom placed: refused (audit ENT-B-2, ENT-B-3).
    assert local(w, "/v1/relay", ("ic-front", INTERCOM_SECRET)) == (403, "no call from this intercom")
    assert w.device.runtime[DOOR1].mode == "Locked"
    # Akuvox's web relay during a call the intercom placed: the intercom's id and key as the login. The controller opens the door for its
    # access time.
    assert local(w, f"/v1/event?intercom=ic-front&key={INTERCOM_SECRET}&kind=call_start&remote=101")[0] == 200
    assert local(w, "/v1/relay?remote=sip%3A101%40pbx", ("ic-front", INTERCOM_SECRET)) == (200, "opened")
    assert w.device.runtime[DOOR1].mode == "Accessed"
    # Action URLs: the key as a parameter.
    assert local(w, f"/v1/event?intercom=ic-front&key={INTERCOM_SECRET}&kind=tamper")[0] == 200
    assert local(w, f"/v1/event?intercom=ic-front&key={INTERCOM_SECRET}&kind=call_end&remote=101")[0] == 200
    assert local(w, "/v1/relay", ("ic-front", INTERCOM_SECRET))[0] == 403                # the call is over
    assert local(w, f"/v1/event?intercom=ic-front&key={INTERCOM_SECRET}&kind=reboot")[0] == 400
    assert local(w, "/v1/nothing")[0] == 404

    want = ["PhotonEntry/Intercom/Refused", "PhotonEntry/Intercom/Unlock", "PhotonEntry/Intercom/Tamper", "PhotonEntry/Intercom/CallStarted"]
    until(lambda: all(t in topics(w, cid) for t in want) and sum(e.data.get("Reason") == "no_call" for e in w.cloud.store.events(cid)) == 2,
          "the intercom's events in the cloud")
    events = w.cloud.store.events(cid)
    assert [e.seq for e in events] == list(range(1, len(events) + 1))            # numbered with the controller's own, once, in order
    refused = [e for e in events if e.topic == "PhotonEntry/Intercom/Refused"]
    assert sum("Reason" not in e.data for e in refused) == 1                         # three wrong keys in a minute: one event
    assert [e.data["Reason"] for e in refused if "Reason" in e.data] == ["no_call", "no_call"]
    unlock = next(e for e in events if e.topic == "PhotonEntry/Intercom/Unlock")
    assert unlock.source == {"DoorToken": DOOR1, "IntercomId": "ic-front"} and unlock.data == {"Caller": "sip:101@pbx", "Result": "ok"}
    n = normalize(unlock.topic, unlock.data)
    assert (n.kind, n.method, n.label) == ("granted", "intercom", "Opened from the intercom")
    assert normalize("PhotonEntry/Intercom/Tamper", {}).kind == "intercom_tamper"

    # Requests that are not what an intercom sends.
    assert raw(w, b"POST /v1/relay HTTP/1.1\r\n\r\n") == "HTTP/1.1 405 Method Not Allowed"
    assert raw(w, b"GET /v1/relay HTTP/1.1\r\nX: " + b"a" * 5000 + b"\r\n\r\n") == "HTTP/1.1 431 Request Header Fields Too Large"
    assert raw(w, b"nonsense\r\n\r\n") == "HTTP/1.1 400 Bad Request"
    assert raw(w, b"GET /v1/relay?key=%zz HTTP/1.1\r\n\r\n") == "HTTP/1.1 400 Bad Request"

    # Ten refusals in a minute from one address: that address is refused for the rest of it, but never a request with the right key
    # (another device's noise must not lock the real intercom out: ENT-B-6).
    for _ in range(10):
        local(w, "/v1/relay", ("ic-front", "guess"))
    assert local(w, "/v1/relay", ("ic-front", "guess"))[0] == 429
    assert local(w, f"/v1/event?intercom=ic-front&key={INTERCOM_SECRET}&kind=call_start")[0] == 200
    assert local(w, "/v1/relay", ("ic-front", INTERCOM_SECRET))[0] == 200


def test_unlock_from_a_call_needs_no_cloud(world):
    w = world
    cid = claim(w)
    at(w, "2026-11-15 10:00")
    publish(w, cid)
    w.cloud.stop()
    assert local(w, f"/v1/event?intercom=ic-front&key={INTERCOM_SECRET}&kind=call_start")[0] == 200
    assert local(w, "/v1/relay", ("ic-front", INTERCOM_SECRET)) == (200, "opened")
    assert w.device.runtime[DOOR1].mode == "Accessed"
    w.cloud.start()
    until(lambda: "PhotonEntry/Intercom/Unlock" in topics(w, cid), "the unlock, once the cloud is back")


def test_a_controller_fault_is_reported_to_the_intercom_and_the_cloud(world):
    w = world
    cid = claim(w)
    at(w, "2026-11-15 10:00")
    publish(w, cid)
    with w.device.lock:
        w.device.access_door(DOOR1)                    # warm-up: the door works
    cmd = w.cloud.store.command(cid, "lockdown", DOOR1, "Jane", datetime.now(timezone.utc))
    until(lambda: w.cloud.store.command_state(cmd.id).done, "the lockdown")
    assert local(w, f"/v1/event?intercom=ic-front&key={INTERCOM_SECRET}&kind=call_start")[0] == 200
    assert local(w, "/v1/relay", ("ic-front", INTERCOM_SECRET))[0] == 503         # locked down: the controller refuses, and so do we
    until(lambda: any(e.topic == "PhotonEntry/Intercom/Unlock" and e.data.get("Result") == "failed" for e in w.cloud.store.events(cid)),
          "the failed unlock in the cloud")


def test_entry_link_refuses_a_plain_http_cloud(tmp_path, binary):
    """ENT-B-12: the cloud hands out every credential and every unlock; plain HTTP only to this machine (the test cloud)."""
    env = dict(os.environ, ENTRY_LINK_CLOUD="http://link.example.com", ENTRY_LINK_STATE_DIR=str(tmp_path / "s"))
    run = subprocess.run([binary], env=env, capture_output=True, text=True, timeout=10)
    assert run.returncode == 2 and "must be an https://" in run.stderr + run.stdout
    env["ENTRY_LINK_CLOUD"] = "http://127.0.0.1.example.com"
    assert subprocess.run([binary], env=env, capture_output=True, text=True, timeout=10).returncode == 2
