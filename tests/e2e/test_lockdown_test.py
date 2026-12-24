"""The installer's lockdown test, end to end: the real `entry-link` on the simulated controller. The door is really locked down, so the one thing that
matters is that it always ends: with the cloud away, with entry-link killed, hung or restarted, with its helper dead too, with clocks that jump."""
from __future__ import annotations

import glob
import json
import os
import signal
import subprocess
import time
from datetime import datetime, timedelta, timezone

import pytest

from test_end_to_end import DOOR1, DOOR2, ROOT, at, binary, carry_out, claim, front_and_side, health, lost, mode, send, until, walk_through, world  # noqa: F401

STARTED, ENDED = "PhotonEntry/LockdownTest/Started", "PhotonEntry/LockdownTest/Ended"


def ask(w, cid, seconds=60, door=DOOR2):
    cmd = w.cloud.store.command(cid, "lockdown_test", door, "Ann the installer", datetime.now(timezone.utc), seconds)
    until(lambda: w.cloud.store.command_state(cmd.id).done, "the answer to the test")
    return w.cloud.store.command_state(cmd.id)


def begin(w, cid, seconds=60, door=DOOR2):
    got = ask(w, cid, seconds, door)
    assert (got.ok, got.error, mode(w, door)) == (True, "", "LockedDown")
    return got.command.id


def helpers(w):
    """The helper processes that would end this world's test."""
    out = []
    for path in glob.glob("/proc/[0-9]*/cmdline"):
        try:
            args = open(path, "rb").read().split(b"\0")
        except OSError:
            continue
        if b"--end-test" in args and str(w.state).encode() in args:
            out.append(int(path.split("/")[2]))
    return out


def over(w, cid):
    return [e for e in w.cloud.store.events(cid) if e.topic == ENDED]


def clean(w):
    """Nothing of the test is left: on the controller, on disk, or running."""
    st = w.device.store
    assert "pe-t-test" not in st["Schedule"] and "pe-t-test" not in st["DoorScheduleConfiguration"]
    assert all(c["DoorScheduleConfiguration"] != "pe-t-test" for c in st["DoorConfiguration"].values())
    until(lambda: not helpers(w) and not (w.state / "lockdown-test.json").exists(), "the end of the helper")


def kill(*pids):
    for p in pids:
        os.kill(p, signal.SIGKILL)


def test_somebody_gets_out_and_that_ends_it(world):
    w = world
    cid = claim(w)
    test = begin(w, cid)
    assert w.device.store["DoorConfiguration"][DOOR2]["DoorScheduleConfiguration"] == "pe-t-test" and len(helpers(w)) == 1
    assert not w.device.access_door(DOOR2)                                          # an exit button through the controller does nothing
    time.sleep(1.2)
    walk_through(w, DOOR2)
    until(lambda: mode(w, DOOR2) == "Locked", "the end", timeout=3)
    until(lambda: over(w, cid), "the end in the cloud")
    said = over(w, cid)[0]
    assert (said.source, said.data["Test"], said.data["Why"]) == ({"DoorToken": DOOR2}, test, "opened") and 1 <= int(said.data["OpenedAfter"]) <= 3
    assert [e.data["Test"] for e in w.cloud.store.events(cid) if e.topic == STARTED] == [test]
    clean(w)


def test_it_ends_when_its_time_is_up_and_never_lasts_longer_than_two_minutes(world):
    w = world
    cid = claim(w)
    began = time.monotonic()
    begin(w, cid, seconds=3)
    until(lambda: mode(w, DOOR2) == "Locked", "the end", timeout=6)
    assert time.monotonic() - began >= 2
    until(lambda: over(w, cid), "the end in the cloud")
    assert over(w, cid)[0].data["Why"] == "time" and "OpenedAfter" not in over(w, cid)[0].data
    clean(w)
    assert "wait a few seconds" in ask(w, cid).error                                 # whoever is at the door gets through first
    time.sleep(5)
    real = w.cloud.store.due_commands                                                # whatever the cloud says
    w.cloud.store.due_commands = lambda c, now: [x.model_copy(update={"seconds": 86400}) for x in real(c, now)]
    begin(w, cid)
    w.cloud.store.due_commands = real
    ical = w.device.store["Schedule"]["pe-t-test"]["ScheduleDefinition"]
    a, b = (datetime.strptime(ical.split(k)[1][:15], "%Y%m%dT%H%M%S") for k in ("DTSTART:", "DTEND:"))
    assert b - a <= timedelta(seconds=120 + 38)
    assert open(f"/proc/{helpers(w)[0]}/cmdline", "rb").read().split(b"\0")[4] == b"120"
    assert carry_out(w, cid, "lockdown_release", DOOR2).ok and mode(w, DOOR2) == "Locked"        # "end it now" in the app
    until(lambda: len(over(w, cid)) == 2, "the end in the cloud")
    assert over(w, cid)[1].data["Why"] == "stopped"
    clean(w)


def test_it_ends_with_the_cloud_away(world):
    w = world
    cid = claim(w)
    begin(w, cid, seconds=4)
    w.cloud.stop()
    until(lambda: mode(w, DOOR2) == "Locked", "the end without the cloud", timeout=8)
    w.cloud.start()
    until(lambda: over(w, cid), "the end in the cloud, once it is back", timeout=40)


@pytest.mark.parametrize("how", [signal.SIGKILL, signal.SIGSTOP], ids=["dead", "hung"])
def test_it_ends_when_entry_link_is_dead_or_hangs(world, how):
    w = world
    cid = claim(w)
    begin(w, cid, seconds=3)
    w.proc.send_signal(how)
    until(lambda: mode(w, DOOR2) == "Locked", "the helper", timeout=10)
    until(lambda: "ended by the helper" in w.log_path.read_text(), "the helper's word")
    w.proc.send_signal(signal.SIGKILL)
    w.proc.wait(5)
    w.proc = w.start_link()
    until(lambda: over(w, cid), "the end in the cloud, after the next start")
    clean(w)


def test_it_ends_when_entry_link_and_its_helper_are_dead(world):
    """The controller's own schedule releases the door: nothing of ours runs any more."""
    w = world
    cid = claim(w)
    begin(w, cid, seconds=3)
    kill(w.proc.pid, *helpers(w))
    until(lambda: mode(w, DOOR2) == "Locked", "the controller's own end", timeout=14)
    w.proc.wait(5)
    w.proc = w.start_link()
    until(lambda: over(w, cid), "the end in the cloud")
    clean(w)


@pytest.mark.parametrize("dead", ["entry-link", "both"])
def test_a_restart_ends_it_at_once_and_it_does_not_begin_again(world, dead):
    """The cloud hands the command out again when it has no answer to it: after a restart nobody would remember that it was carried out."""
    w = world
    cid = claim(w)
    real, held = w.cloud.store.finish_command, []
    w.cloud.store.finish_command = lambda *a: held.append(a)                          # its answer is lost
    cmd = w.cloud.store.command(cid, "lockdown_test", DOOR2, "Ann", datetime.now(timezone.utc), 60)
    until(lambda: held, "the answer")
    assert mode(w, DOOR2) == "LockedDown"
    kill(w.proc.pid, *(helpers(w) if dead == "both" else []))
    w.proc.wait(5)
    assert mode(w, DOOR2) == "LockedDown"
    w.cloud.store.finish_command = real
    w.proc = w.start_link()
    until(lambda: mode(w, DOOR2) == "Locked", "the end at the next start", timeout=5)
    until(lambda: over(w, cid), "the end in the cloud")
    assert over(w, cid)[0].data == {"Test": cmd.id, "Why": "restart"}
    until(lambda: w.cloud.store.command_state(cmd.id).done, "the command, handed out again", timeout=25)
    got = w.cloud.store.command_state(cmd.id)
    assert (got.ok, got.error, mode(w, DOOR2)) == (False, "this test was ended by a restart", "Locked")
    clean(w)


def test_it_ends_when_the_app_is_stopped(world):
    w = world
    cid = claim(w)
    begin(w, cid)
    w.proc.send_signal(signal.SIGTERM)                                                # stopped, updated or removed at the controller's web page
    w.proc.wait(8)
    assert mode(w, DOOR2) == "Locked"
    clean(w)
    w.proc = w.start_link()
    until(lambda: over(w, cid), "the end in the cloud, after the next start")
    assert over(w, cid)[0].data["Why"] == "app_stopped"


def test_the_helper_ends_it_when_it_is_told_to_stop(world):
    """A controller that stops an app may end all of its processes at once."""
    w = world
    cid = claim(w)
    begin(w, cid)
    w.proc.send_signal(signal.SIGSTOP)
    os.kill(helpers(w)[0], signal.SIGTERM)
    until(lambda: mode(w, DOOR2) == "Locked", "the helper", timeout=4)
    w.proc.send_signal(signal.SIGCONT)
    until(lambda: over(w, cid), "the end in the cloud")
    assert over(w, cid)[0].data["Why"] == "released"
    clean(w)


@pytest.mark.parametrize("jump", [timedelta(hours=3), timedelta(hours=-3), timedelta(days=-400)], ids=["forward", "back", "back to last year"])
def test_a_controller_whose_clock_jumps(world, jump):
    """Schedules follow the controller's clock: the test's own is left on either side, so a jump ends the test and never makes it longer."""
    w = world
    cid = claim(w)
    begin(w, cid)
    kill(w.proc.pid, *helpers(w))                                                     # only the controller is left
    w.clock.offset += jump
    until(lambda: mode(w, DOOR2) == "Locked", "the controller's own end", timeout=3)


@pytest.mark.parametrize("jump", [10800, -10800], ids=["forward", "back"])
def test_entry_links_own_clock_jumps(world, tmp_path, jump):
    """The time server may move the clock at any moment: the minute is counted by the clock that only goes up."""
    w = world
    lib, shift = tmp_path / "clockshift.so", tmp_path / "shift"
    subprocess.run(["gcc", "-shared", "-fPIC", "-O1", "-o", str(lib), os.path.join(ROOT, "tests", "e2e", "clockshift.c"), "-ldl"], check=True)
    shift.write_text("0")
    cid = claim(w)
    w.proc.kill()
    w.proc.wait(5)
    w.proc = w.start_link(LD_PRELOAD=str(lib), CLOCKSHIFT_FILE=str(shift))
    until(lambda: health(w, cid).get("uptime_s", 99) < 5, "a sync after the restart")
    begin(w, cid, seconds=6)
    began = time.monotonic()
    shift.write_text(str(jump))
    until(lambda: mode(w, DOOR2) == "Locked", "the end", timeout=9)
    assert time.monotonic() - began >= 2                                              # and not at once either
    shift.write_text("0")
    until(lambda: over(w, cid), "the end in the cloud", timeout=40)
    assert over(w, cid)[0].data["Why"] == "time"


def test_a_controller_that_does_not_answer_is_asked_until_it_does(world):
    w = world
    cid = claim(w)
    begin(w, cid, seconds=2)
    w.device.offline = True                                                           # its API: nobody can release the door through it
    time.sleep(5)
    with w.device.lock:
        assert w.device.runtime[DOOR2].sticky == "LockedDown"
    w.device.offline = False
    until(lambda: mode(w, DOOR2) == "Locked", "the end once it answers", timeout=4)
    until(lambda: over(w, cid), "the end in the cloud")
    clean(w)


def test_a_test_that_the_controller_ended_says_so(world):
    """Somebody who gets out after the door left the lockdown has tried nothing."""
    w = world
    cid = claim(w)
    begin(w, cid)
    with w.device.lock:
        w.device.door_action(DOOR2, "LockDownRelease")
        w.device.set_physical(DOOR2, "Open")
        w.device.set_physical(DOOR2, "Closed")
    until(lambda: over(w, cid), "the end in the cloud")
    assert over(w, cid)[0].data["Why"] == "released" and "OpenedAfter" not in over(w, cid)[0].data
    clean(w)


def test_a_door_released_a_moment_before_it_opens_is_no_way_out_of_a_lockdown(world, monkeypatch):
    """entry-link asks for the door's mode and then for the log: what happens in between counts in the log's order."""
    from axis_sim import server
    w = world
    cid = claim(w)
    begin(w, cid)
    real, done = server.Api.call, []

    def between(api, endpoint, body):
        out = real(api, endpoint, body)
        if "tdc:GetDoorState" in body and out["DoorState"]["DoorMode"] == "LockedDown" and not done:
            done.append(1)
            w.device.door_action(DOOR2, "LockDownRelease")
            w.device.set_physical(DOOR2, "Open")
            w.device.set_physical(DOOR2, "Closed")
        return out
    monkeypatch.setattr(server.Api, "call", between)
    until(lambda: over(w, cid), "the end in the cloud")
    assert done and over(w, cid)[0].data["Why"] == "released" and "OpenedAfter" not in over(w, cid)[0].data


def test_a_real_lockdown_takes_over_and_nothing_of_the_test_ends_it(world):
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))                                              # the front door: unlocked by its schedule, the harder case
    begin(w, cid, seconds=4, door=DOOR1)
    seen = []
    act = w.device.door_action
    w.device.door_action = lambda door, action: (seen.append(action), act(door, action))
    assert carry_out(w, cid, "lockdown", DOOR1).ok and mode(w, DOOR1) == "LockedDown"
    assert "LockDownRelease" not in seen and "Unlock" not in seen                     # not open for a moment in between
    clean(w)
    at(w, "2026-11-16 10:05")
    time.sleep(8)                                                                     # past every end the test had
    assert mode(w, DOOR1) == "LockedDown"
    until(lambda: over(w, cid), "the end in the cloud")
    assert over(w, cid)[0].data["Why"] == "lockdown"
    assert "locked down already" in ask(w, cid, door=DOOR1).error                     # and a test never touches a real one
    assert mode(w, DOOR1) == "LockedDown"
    assert carry_out(w, cid, "lockdown_release", DOOR1).ok and mode(w, DOOR1) == "Unlocked"
    assert w.device.store["DoorConfiguration"][DOOR1]["DoorScheduleConfiguration"] == "pe-d-front"


def test_no_test_at_a_door_that_the_emergency_override_has_open(world):
    """It is out of its lockdown for a moment, and the end of a test would release it for good."""
    w = world
    cid = claim(w)
    assert carry_out(w, cid, "lockdown", DOOR2).ok and carry_out(w, cid, "override_access", DOOR2).ok
    assert mode(w, DOOR2) == "Accessed" and "locked down already" in ask(w, cid).error
    walk_through(w, DOOR2)
    until(lambda: mode(w, DOOR2) == "LockedDown", "the lockdown after the opening")


def test_a_controller_that_stops_answering_while_a_test_begins(world, monkeypatch):
    """Nobody knows whether the door is locked down: it is released until the controller says so, and the app is told that it may be locked down."""
    from axis_sim import server
    w = world
    cid = claim(w)
    real, cut = server.Api.call, []

    def dies(api, endpoint, body):
        if "tdc:LockDownDoor" in body:
            real(api, endpoint, body)
            cut.append(1)
        if len(cut) == 1:
            raise server.Fault("env:Receiver", "ter:Action", "ter:Failure", "busy", "Failure")
        return real(api, endpoint, body)
    monkeypatch.setattr(server.Api, "call", dies)
    got = ask(w, cid)
    assert not got.ok and got.error.startswith("the door may be locked down until the controller answers")
    with w.device.lock:
        assert w.device.runtime[DOOR2].sticky == "LockedDown"
    cut.append(1)
    until(lambda: mode(w, DOOR2) == "Locked", "the end once it answers", timeout=5)
    until(lambda: over(w, cid), "the end in the cloud")
    clean(w)


def test_a_real_lockdown_waits_for_a_test_that_cannot_be_put_away(world):
    """The test's schedule at the controller would release the real lockdown as well: refused, and the cloud sends it again."""
    w = world
    cid = claim(w)
    begin(w, cid)
    from axis_sim.server import Api, Fault
    real = Api._set

    def refuse(api, kind, msg):
        if kind == "DoorConfiguration":
            raise Fault("env:Receiver", "ter:Action", "ter:Failure", "busy", "Failure")
        return real(api, kind, msg)
    Api._set = refuse
    try:
        got = carry_out(w, cid, "lockdown", DOOR2)
    finally:
        Api._set = real
    assert not got.ok and "a lockdown test there is not over yet" in got.error
    assert carry_out(w, cid, "lockdown", DOOR2).ok and mode(w, DOOR2) == "LockedDown"
    clean(w)


def test_new_settings_end_it_and_the_doors_own_schedule_comes_back(world):
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))
    begin(w, cid, door=DOOR1)
    send(w, cid, front_and_side(w, cid, holiday_calendar_id=None))                     # taking access away does not wait for a test
    assert mode(w, DOOR1) == "Unlocked"
    until(lambda: over(w, cid), "the end in the cloud")
    assert over(w, cid)[0].data["Why"] == "settings"
    assert w.device.store["DoorConfiguration"][DOOR1]["DoorScheduleConfiguration"] == "pe-d-front"
    clean(w)


@pytest.mark.parametrize("missing, why", [("NoAction", "InvalidDoorScheduleFault"), ("helper", "helper"), ("disk", "disk"), ("log", "FetchEvents"), ("clock", "what time it is"),
                                          ("lockdown", "did not lock the door down")])
def test_without_every_way_to_end_it_the_door_is_not_locked_down(world, missing, why, monkeypatch):
    """A test lockdown that might not end must not be possible."""
    from axis_sim import server
    w = world
    cid = claim(w)
    down = []
    act = w.device.door_action
    w.device.door_action = lambda door, action: (down.append(action), act(door, action) if missing != "lockdown" or action != "LockDown" else None)
    if missing == "NoAction":                                                         # the controller does not take the schedule that would release the door
        real = server.Api._validate

        def strict(api, kind, obj, staged):
            if kind == "DoorScheduleConfiguration":
                raise server.Fault("env:Sender", "ter:InvalidArgVal", "ter:InvalidDoorScheduleFault", "LockDownRelease is no enter action here")
            return real(api, kind, obj, staged)
        monkeypatch.setattr(server.Api, "_validate", strict)
    elif missing == "helper":                                                         # it cannot reach the controller by itself
        w.device.store["DoorConfiguration"][DOOR2]["marked"] = True
        real_call = server.Api.call

        def deaf(api, endpoint, body):
            if "tdc:GetDoorState" in body and w.device.store["DoorConfiguration"][DOOR2]["DoorScheduleConfiguration"] == "pe-t-test" and not down:
                raise server.Fault("env:Receiver", "ter:Action", "ter:Failure", "no", "Failure")
            return real_call(api, endpoint, body)
        monkeypatch.setattr(server.Api, "call", deaf)
    elif missing == "disk":
        (w.state / "lockdown-test.json.tmp").mkdir()
    elif missing == "log":
        w.proc.kill()
        w.proc.wait(5)
        w.proc = w.start_link(ENTRY_LINK_EVENT_POLL_MS="600000")                      # else its own reading of the log would fail as well
        real_method = server.Api._method
        monkeypatch.setattr(server.Api, "_method", lambda api, e, m, msg: None if m == "FetchEvents" else real_method(api, e, m, msg))
    elif missing == "clock":
        real_cgi = server.cgi
        monkeypatch.setattr(server, "cgi", lambda dev, name, body: {"error": {"message": "no"}} if name == "time.cgi" else real_cgi(dev, name, body))
    got = ask(w, cid)
    assert not got.ok and why in got.error
    assert "LockDown" not in down or missing == "lockdown"
    assert mode(w, DOOR2) == "Locked"
    until(lambda: all(c["DoorScheduleConfiguration"] != "pe-t-test" for c in w.device.store["DoorConfiguration"].values()) and not helpers(w), "nothing left of it")
    assert carry_out(w, cid, "access", DOOR2).ok


@pytest.mark.parametrize("what", ["clock", "schedule"])
def test_a_test_that_does_not_begin_leaves_the_doors_own_schedule_alone(world, what, monkeypatch):
    """Found in review: a test refused before it had looked at the door's schedule "put back" none, and the door stayed locked in open hours, up to an hour."""
    from axis_sim import server
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))
    assert mode(w, DOOR1) == "Unlocked"
    if what == "clock":
        real_cgi = server.cgi
        monkeypatch.setattr(server, "cgi", lambda dev, name, body: {"error": {"message": "no"}} if name == "time.cgi" else real_cgi(dev, name, body))
    else:
        real = server.Api._set

        def refuse(api, kind, msg):
            if kind == "Schedule":
                raise server.Fault("env:Receiver", "ter:Action", "ter:Failure", "full", "Failure")
            return real(api, kind, msg)
        monkeypatch.setattr(server.Api, "_set", refuse)
    assert not ask(w, cid, door=DOOR1).ok
    assert mode(w, DOOR1) == "Unlocked" and w.device.store["DoorConfiguration"][DOOR1]["DoorScheduleConfiguration"] == "pe-d-front"
    clean(w)


def test_settings_that_arrive_while_a_test_cannot_be_ended_stay(world, monkeypatch):
    """Found in review: when the controller let the door go again, the test put the door's old schedule back: hours that somebody had taken away meanwhile.
    With that schedule gone from the controller the test was never over, and the settings were never checked again."""
    from axis_sim import server
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))
    begin(w, cid, door=DOOR1)
    real, stuck = server.Api.call, [1]

    def holds(api, endpoint, body):
        if stuck and "tdc:LockDownReleaseDoor" in body:
            raise server.Fault("env:Receiver", "ter:Action", "ter:Failure", "busy", "Failure")
        return real(api, endpoint, body)
    monkeypatch.setattr(server.Api, "call", holds)
    send(w, cid, front_and_side(w, cid, office=False))                                 # the door has no open hours any more
    assert mode(w, DOOR1) == "LockedDown" and w.device.store["DoorConfiguration"][DOOR1]["DoorScheduleConfiguration"] == ""
    stuck.clear()
    until(lambda: over(w, cid), "the end in the cloud")                                # at once, not when the minute is over
    assert over(w, cid)[0].data["Why"] == "settings"
    assert mode(w, DOOR1) == "Locked" and w.device.store["DoorConfiguration"][DOOR1]["DoorScheduleConfiguration"] == ""
    clean(w)


def test_an_end_that_the_controller_refuses_is_tried_until_it_works(world, monkeypatch):
    """Found in review: "I cannot get out", and the controller busy at that moment: nobody tried again before the minute was over."""
    from axis_sim import server
    w = world
    cid = claim(w)
    begin(w, cid)
    real, busy = server.Api.call, [1]

    def refuses(api, endpoint, body):
        if busy and "tdc:LockDownReleaseDoor" in body:
            raise server.Fault("env:Receiver", "ter:Action", "ter:Failure", "busy", "Failure")
        return real(api, endpoint, body)
    monkeypatch.setattr(server.Api, "call", refuses)
    assert not carry_out(w, cid, "lockdown_release", DOOR2).ok and mode(w, DOOR2) == "LockedDown"
    busy.clear()
    until(lambda: mode(w, DOOR2) == "Locked", "the end as soon as it can", timeout=5)
    until(lambda: over(w, cid), "the end in the cloud")
    assert over(w, cid)[0].data["Why"] == "stopped"
    clean(w)
    time.sleep(5)
    begin(w, cid)                                                                      # the next one is not ended for the last one's reason
    time.sleep(2)
    assert mode(w, DOOR2) == "LockedDown"


def test_a_doors_schedule_that_is_gone_after_a_test_comes_back_with_the_settings(world):
    """Somebody removed it at the controller's own page: the test is over all the same, and the settings are applied again at once, not in an hour."""
    w = world
    cid = claim(w)
    at(w, "2026-11-16 10:00")
    send(w, cid, front_and_side(w, cid))
    begin(w, cid, door=DOOR1)
    with w.device.lock:
        w.device.store["DoorScheduleConfiguration"].pop("pe-d-front")
    walk_through(w, DOOR1)
    until(lambda: over(w, cid), "the end in the cloud")
    assert mode(w, DOOR1) != "LockedDown"
    until(lambda: w.device.store["DoorConfiguration"][DOOR1]["DoorScheduleConfiguration"] == "pe-d-front" and mode(w, DOOR1) == "Unlocked", "the settings again")
    clean(w)


def test_a_controller_too_slow_for_its_own_end_locks_nothing_down(world, monkeypatch):
    """Its own end counts from before everything was ready. Over before the door is locked down, it would end nothing."""
    from axis_sim import server
    w = world
    cid = claim(w)
    real, asked = server.Api.call, []

    def slow(api, endpoint, body):
        asked.append(next(iter(body)))
        if "axsch:SetSchedule" in body and "pe-t-test" in str(body):
            time.sleep(5.5)
        return real(api, endpoint, body)
    monkeypatch.setattr(server.Api, "call", slow)
    got = ask(w, cid, seconds=2)
    assert not got.ok and "too slowly" in got.error and "tdc:LockDownDoor" not in asked
    assert mode(w, DOOR2) == "Locked"
    clean(w)


def test_an_open_door_or_a_late_or_lost_command_is_no_test(world):
    w = world
    cid = claim(w)
    with w.device.lock:
        w.device.set_physical(DOOR2, "Open")
    assert "close it first" in ask(w, cid).error and mode(w, DOOR2) != "LockedDown"
    with w.device.lock:
        w.device.set_physical(DOOR2, "Closed")
    assert "ter:NotFound" in ask(w, cid, door="no-such-door").error
    # Its command hung on the way, and somebody pressed "End it now" meanwhile: it must not begin afterward.
    real = w.cloud.store.due_commands
    old = lost(w, cid, "lockdown_test", DOOR2)
    assert carry_out(w, cid, "lockdown_release", DOOR2).ok
    until(lambda: w.cloud.store.command_state(old.id).done, "the old command again", timeout=25)
    assert w.cloud.store.command_state(old.id).error == "a newer command was carried out before it arrived" and mode(w, DOOR2) == "Locked"
    w.cloud.store.due_commands = real
    begin(w, cid)                                                                     # a new one right after an end is not mistaken for an old one
    # Neither the app nor an intercom opens the door meanwhile: as in a real lockdown.
    assert not carry_out(w, cid, "access", DOOR2).ok
    assert json.loads((w.state / "state.json").read_text())["locked_down"] == []       # nobody locks it down again after a restart
