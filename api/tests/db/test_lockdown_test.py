"""Trying a lockdown on one door before it is signed off: who may, where, what ends it, and what its result does to the sign-off and to real lockdowns.
How it ends at the controller is tested with the real entry-link (tests/e2e/test_lockdown_test.py)."""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from app import alerts, locktests
from app.link.protocol import Event
from app.models import AuditLog, Commissioning, Door, LinkCommand, LockdownTest
from app.routes import commissioning as signing
from app.routes import lockdown_test as route
from tests.db.conftest import as_person, auth, commission_site
from tests.db.test_commissioning import RECORD, lic
from tests.db.test_lockdown import lock
from tests.db.test_routes import setup_site

READY = {"exit_path": "mechanical", "at_door": True, "way_out": True}
NOW = lambda: datetime.now(timezone.utc)  # noqa: E731


@pytest.fixture()
def ids(client, world, link):
    out = setup_site(client, world, link, commissioned=False)
    link.store.seen(out["controller"], NOW(), {})
    return out


def url(world, ids, door="side", what=""):
    return f"/tenants/{world.a}/sites/{world.a1}/doors/{ids[door]}/lockdown-test{what}"


def start(client, world, ids, who="tech", door="side", **over):
    return client.post(url(world, ids, door), headers=auth(who), json={**READY, **over})


def look(client, world, ids, who="tech", door="side"):
    return client.get(url(world, ids, door), headers=auth(who)).json()


def answer(client, world, ids, got_out, who="tech", door="side", test_id=None):
    test_id = test_id or look(client, world, ids, door=door)["test"]["id"]
    return client.post(url(world, ids, door, "/result"), headers=auth(who), json={"test_id": test_id, "got_out": got_out})


class Controller:
    """What the door's controller does with the commands it gets, and says about a test."""

    def __init__(self, link, ids) -> None:
        self.link, self.id, self.seq = link, ids["controller"], 0

    def take(self, ok=True, error=""):
        due = self.link.store.due_commands(self.id, NOW())
        for c in due:
            self.link.store.finish_command(self.id, c.id, ok, error)
        return due

    def says(self, topic, door="door2", at=None, **data):
        self.seq += 1
        self.link.store.add_events(self.id, [Event(seq=self.seq, occurred_at=at or NOW(), topic=topic, source={"DoorToken": door}, data=data)], NOW())

    def run(self, why="opened", **data):
        """A whole test: begun, and over."""
        (cmd,) = self.take()
        self.says(locktests.ENDED, Test=cmd.id, Why=why, **data)
        return cmd


@pytest.fixture()
def ctl(link, ids):
    return Controller(link, ids)


def code(r):
    return r.json()["detail"]["code"]


def later(db, seconds):
    """As if every test here had begun that much earlier."""
    db.execute(text("UPDATE lockdown_test SET started_at = started_at - make_interval(secs => :s)"), {"s": seconds})
    db.execute(text("UPDATE link_command SET created_at = created_at - make_interval(secs => :s), expires_at = expires_at - make_interval(secs => :s)"), {"s": seconds})
    db.commit()


def test_an_installer_tries_a_door_before_signing_it_off_and_the_record_says_so(client, world, ids, ctl, db, monkeypatch):
    monkeypatch.setattr(signing, "_today", lambda: date(2026, 11, 14))
    at = look(client, world, ids)
    assert at == {"on": True, "test": None, "seconds": 60, "in_use": False, "may_start": True, "needs_consent": False, "may_allow": False, "allowed_until": None}
    # Only with somebody at the door and another way out, and only where a lockdown would not lock people in anyway.
    assert code(start(client, world, ids, at_door=False)) == code(start(client, world, ids, way_out=False)) == "not_ready"
    assert code(start(client, world, ids, exit_path="controller")) == "exit_controller" and code(start(client, world, ids, exit_path="")) == "exit_unknown"
    assert start(client, world, ids, who="a-op").status_code == 403
    r = start(client, world, ids)
    assert r.status_code == 202, r.text
    t = r.json()["test"]
    assert (t["state"], t["by"], t["seconds"], t["got_out"], t["here"], t["error"]) == ("waiting", "Partner support", 60, None, True, "")
    assert answer(client, world, ids, False).json()["detail"]["code"] == "not_tried"                   # nothing happened at the door yet
    (cmd,) = ctl.take()
    assert (cmd.kind, cmd.door, cmd.seconds, (cmd.expires_at - NOW()).total_seconds() <= 15) == ("lockdown_test", "door2", 60, True)
    assert look(client, world, ids, who="a-viewer")["test"]["state"] == "running"
    assert code(answer(client, world, ids, True)) == "not_tried"                                       # not before it is over
    ctl.says(locktests.ENDED, Test=cmd.id, Why="opened", After="12", OpenedAfter="12")
    t = look(client, world, ids)["test"]
    assert (t["state"], t["why"], t["opened_after_s"], t["cut_short"]) == ("ended", "opened", 12, "")
    r = answer(client, world, ids, True)
    assert r.status_code == 200 and r.json()["test"]["got_out"] is True
    assert code(answer(client, world, ids, False)) == "not_this_test"                                  # answered once
    # The sign-off names it, in words that stay.
    base = f"/tenants/{world.a}/sites/{world.a1}/doors/{ids['side']}/commissioning"
    body = {**RECORD, "license_id": lic(client, world).json()["id"]}
    assert client.post(base, headers=auth("tech"), json={**body, "lockdown_test_id": str(uuid.uuid4())}).json()["detail"]["code"] == "no_such_test"
    r = client.post(base, headers=auth("tech"), json={**body, "lockdown_test_id": t["id"]})
    assert r.status_code == 201, r.text
    how = r.json()["record"]["exit_lockdown_how"]
    assert how.startswith("Tried ") and how.endswith("with a lockdown test of 60 s: Partner support got out; the door opened 12 s into it")
    assert str(db.execute(select(Commissioning.lockdown_test_id)).scalar_one()) == t["id"]
    trail = [a.action for a in db.execute(select(AuditLog).order_by(AuditLog.id)).scalars() if "lockdown_test" in a.action]
    assert trail == ["door.lockdown_test_refused", "door.lockdown_test", "door.lockdown_test_result"]    # the operator's try too


def test_it_is_off_until_a_real_controller_has_shown_that_it_ends(client, world, ids, ctl, db, monkeypatch):
    from app.config import Settings, settings
    assert Settings.model_fields["lockdown_tests"].default is False
    monkeypatch.setattr(settings, "lockdown_tests", False)
    at = look(client, world, ids)
    assert (at["on"], at["may_start"], at["may_allow"]) == (False, False, False)
    assert code(start(client, world, ids)) == "off" and ctl.take() == []
    db.execute(text("UPDATE controller SET simulated = true"))                                          # the demo's: nobody stands behind that door
    db.commit()
    assert look(client, world, ids)["on"] is True and start(client, world, ids).status_code == 202


def test_a_door_in_use_needs_the_agreement_of_one_of_their_own_admins(client, world, ids, ctl, db):
    commission_site(world.a1)
    at = look(client, world, ids)
    assert (at["in_use"], at["needs_consent"], at["may_allow"]) == (True, True, False)
    assert code(start(client, world, ids)) == "needs_consent"
    assert client.post(url(world, ids, what="/allow"), headers=auth("tech")).status_code == 403          # not for themselves
    assert client.post(url(world, ids, what="/allow"), headers=auth("a-op")).status_code == 403
    r = client.post(url(world, ids, what="/allow"), headers=auth("a-admin"))
    assert r.status_code == 201 and r.json()["allowed_until"] and r.json()["may_allow"]
    assert look(client, world, ids, door="front")["needs_consent"] is True                               # that door only
    assert start(client, world, ids).status_code == 202
    assert db.execute(select(LockdownTest.allowed_by)).scalar_one() == "A Admin"
    ctl.run()
    db.execute(text("UPDATE door SET test_allowed_until = now() - interval '1 second'"))
    db.commit()
    assert code(start(client, world, ids)) == "needs_consent"                                           # an hour, not for good
    assert start(client, world, ids, who="a-admin").status_code == 202                                  # their own admin agrees by starting it
    ctl.run()
    db.execute(text("UPDATE commissioning SET voided_at = now(), void_reason = 'New lock'"))
    db.commit()
    assert look(client, world, ids)["needs_consent"] is True                                            # people use it, whatever its record says


def test_when_no_test_may_begin(client, world, ids, ctl, link, db):
    assert start(client, world, ids).status_code == 202
    assert code(start(client, world, ids)) == code(start(client, world, ids, door="front")) == "test_running"        # one at a time at a site
    ctl.run()
    link.store.seen(ids["controller"], NOW() - timedelta(minutes=5), {})
    assert code(start(client, world, ids)) == "offline"
    db.execute(text("UPDATE controller SET last_seen = NULL"))
    db.commit()
    assert code(start(client, world, ids)) == "offline"
    link.store.seen(ids["controller"], NOW(), {})
    for _ in range(route.PER_HOUR - 1):
        assert start(client, world, ids).status_code == 202
        ctl.run()
    assert start(client, world, ids).status_code == 429
    assert start(client, world, ids, door="front").status_code == 202
    ctl.run()
    commission_site(world.a1)
    lock(client, world, door_ids=[ids["front"]])
    assert code(start(client, world, ids, who="a-admin", door="front")) == "locked_down"               # a real one is on at the site


def test_ending_it_sooner_and_a_real_lockdown_meanwhile(client, world, ids, ctl, db):
    assert client.post(url(world, ids, what="/end"), headers=auth("a-op")).json()["detail"]["code"] == "not_running"
    start(client, world, ids)
    ctl.take()
    assert client.post(url(world, ids, what="/end"), headers=auth("a-viewer")).status_code == 403
    assert client.post(url(world, ids, what="/end"), headers=auth("a-op")).status_code == 202            # whoever may end a lockdown
    assert [c.kind for c in ctl.take()] == ["lockdown_release"]
    assert look(client, world, ids)["test"]["state"] == "ended"
    assert client.post(url(world, ids, what="/end"), headers=auth("a-op")).json()["detail"]["code"] == "not_running"
    # A real lockdown of that door: nobody ends it by ending the test.
    commission_site(world.a1)
    start(client, world, ids, who="a-admin")
    ctl.take()
    lock(client, world, door_ids=[ids["side"]])
    assert client.post(url(world, ids, what="/end"), headers=auth("a-op")).json()["detail"]["code"] == "locked_down"
    assert [c.kind for c in ctl.take()] == ["lockdown"]


def test_somebody_does_not_get_out(client, world, ids, ctl, db, monkeypatch):
    """Released at once; not signed off as if it worked; and no lockdown locks that door, also not one that was signed off before."""
    monkeypatch.setattr(signing, "_today", lambda: date(2026, 11, 14))
    start(client, world, ids)
    ctl.take()
    assert answer(client, world, ids, False).status_code == 200
    (end,) = ctl.take()
    assert (end.kind, end.door) == ("lockdown_release", "door2")
    base = f"/tenants/{world.a}/sites/{world.a1}/doors/{ids['side']}/commissioning"
    body = {**RECORD, "license_id": lic(client, world).json()["id"]}
    r = client.post(base, headers=auth("tech"), json=body)
    assert r.status_code == 422 and r.json()["detail"]["problems"] == ["Somebody did not get out during this door's last lockdown test: put the door right and try it again"]
    test_id = look(client, world, ids)["test"]["id"]
    commission_site(world.a1)
    lk = lock(client, world).json()["lockdown"]
    assert [d["door"] for d in lk["doors"]] == ["Front door"] and [(s["door"], s["why"]) for s in lk["skipped"]] == [("Side door", "test_failed")]
    assert "did not get out" in lk["skipped"][0]["detail"]
    client.post(f"/tenants/{world.a}/sites/{world.a1}/lockdown", headers=auth("a-op"), json={"on": False, "reason": "Clear"})
    ctl.take()
    # Put right and tried again: the newest answer counts. At another door of the controller it says nothing.
    assert start(client, world, ids, who="a-admin").status_code == 202
    ctl.run(OpenedAfter="4")
    assert answer(client, world, ids, True, test_id=test_id).json()["detail"]["code"] == "not_this_test"
    assert answer(client, world, ids, True, who="a-admin").status_code == 200
    assert lock(client, world).json()["lockdown"]["skipped"] == []


def sign(client, world, ids, test_id, **over):
    body = {**RECORD, "license_id": lic(client, world).json()["id"], "lockdown_test_id": test_id, **over}
    return client.post(f"/tenants/{world.a}/sites/{world.a1}/doors/{ids['side']}/commissioning", headers=auth("tech"), json=body)


@pytest.mark.parametrize("moved", ["controller_door = 'door3'", "controller_id = gen_random_uuid()"], ids=["another door of it", "another controller"])
def test_getting_out_counts_where_it_was_tried_and_not_getting_out_everywhere(client, world, ids, ctl, db, moved, monkeypatch):
    """A new controller has other wiring, so an old success shows nothing. An old failure stands: whatever held the person back may be the door's."""
    monkeypatch.setattr(signing, "_today", lambda: date(2026, 11, 14))
    start(client, world, ids)
    ctl.run(OpenedAfter="4")
    test_id = look(client, world, ids)["test"]["id"]
    assert answer(client, world, ids, True).status_code == 200
    side = lambda: db.get(Door, uuid.UUID(ids["side"]))  # noqa: E731
    was = (side().controller_id, side().controller_door)
    db.execute(text(f"UPDATE door SET {moved} WHERE id = :d"), {"d": ids["side"]})
    db.commit()
    db.expire_all()
    assert look(client, world, ids)["test"]["here"] is False and code(sign(client, world, ids, test_id)) == "old_test"
    db.execute(text("UPDATE door SET controller_id = :c, controller_door = :t WHERE id = :d"), {"c": was[0], "t": was[1], "d": ids["side"]})
    db.commit()
    start(client, world, ids)
    ctl.run(OpenedAfter="4")
    answer(client, world, ids, False)
    db.execute(text(f"UPDATE door SET {moved} WHERE id = :d"), {"d": ids["side"]})
    db.commit()
    db.expire_all()
    assert locktests.failed(db, [side()]) == {side().id}


def test_a_record_names_only_a_test_of_the_door_as_it_is_now(client, world, ids, ctl, db, monkeypatch):
    """Found in review: a success from before the lock was changed, or by another way out, went into the new record as "Tried ... got out"."""
    monkeypatch.setattr(signing, "_today", lambda: date(2026, 11, 14))
    start(client, world, ids)
    ctl.run(OpenedAfter="4")
    test_id = look(client, world, ids)["test"]["id"]
    answer(client, world, ids, True)
    assert code(sign(client, world, ids, test_id, lock_type="strike_fail_safe", failure_state="fail_safe", exit_path="power_cut")) == "old_test"
    assert sign(client, world, ids, test_id).status_code == 201
    assert sign(client, world, ids, test_id).status_code == 201                                         # signed again: nothing changed at the door
    base = f"/tenants/{world.a}/sites/{world.a1}/doors/{ids['side']}/commissioning"
    assert client.post(f"{base}/void", headers=auth("tech"), json={"reason": "New lock"}).status_code == 200
    r = sign(client, world, ids, test_id)
    assert r.status_code == 409 and code(r) == "old_test"
    assert start(client, world, ids, who="a-admin").status_code == 202
    ctl.run(OpenedAfter="6")
    new = look(client, world, ids)["test"]["id"]
    answer(client, world, ids, True, who="a-admin")
    assert sign(client, world, ids, new).status_code == 201


@pytest.mark.parametrize("record, asked, why", [
    ({"exit_path": "controller"}, "mechanical", "exit_controller"), ({"special_locking": "delayed_egress", "exit_path": "power_cut"}, "power_cut", "special_locking"),
    ({"exit_path": ""}, "mechanical", "exit_unknown"), ({"exit_path": "power_cut", "lock_type": "maglock", "special_locking": "sensor_release"}, "mechanical", "not_as_recorded"),
    ({"exit_path": "power_cut", "lock_type": "maglock", "special_locking": "sensor_release"}, "power_cut", None)])
def test_a_door_in_service_is_tried_only_as_its_sign_off_says_people_leave(client, world, ids, ctl, db, record, asked, why):
    """Never where people leave through the controller: the record says so, not the request."""
    commission_site(world.a1)
    db.execute(text("UPDATE commissioning SET reader_ul_verified = true, " + ", ".join(f"{k} = :{k}" for k in record)), record)
    db.commit()
    r = start(client, world, ids, who="a-admin", exit_path=asked)
    if why is None:                                      # a magnetic lock may be tried: whether a lockdown locks it is a setting (LOCKDOWN_MAGLOCKS)
        assert r.status_code == 202, r.text
        return
    assert r.status_code == 409 and code(r) == why
    assert ctl.take() == [] and [a.detail["why"] for a in db.execute(select(AuditLog).where(AuditLog.action == "door.lockdown_test_refused")).scalars()] == [why]


@pytest.mark.parametrize("why, said", [("released", "the door left the lockdown before its time was up"), ("restart", "the controller's app was started again"),
                                       ("settings", "new settings arrived at the controller")])
def test_a_test_that_was_cut_short_shows_nothing(client, world, ids, ctl, why, said):
    start(client, world, ids)
    ctl.run(why=why)
    assert look(client, world, ids)["test"]["cut_short"] == said
    r = answer(client, world, ids, True)
    assert code(r) == "not_tried" and said in r.json()["detail"]["detail"]
    assert answer(client, world, ids, False).status_code == 200                                        # that one did not get out counts in any case


@pytest.mark.parametrize("why, data", [("time", {"OpenedAfter": "soon"}), ("time", {}), ("stopped", {})])
def test_got_out_counts_only_when_the_controller_saw_the_door_open(client, world, ids, ctl, db, why, data):
    """Found in review: whoever pushes for a minute, and gets through when the door is released, "got out". The door was then signed off and locked down."""
    start(client, world, ids)
    ctl.run(why=why, **data)
    r = answer(client, world, ids, True)
    assert code(r) == "not_seen" and "shows nothing" in r.json()["detail"]["detail"]
    assert db.execute(select(LockdownTest.got_out)).scalar_one() is None
    assert answer(client, world, ids, False).status_code == 200                                        # that somebody did not is always believed
    commission_site(world.a1)
    assert [(s["door"], s["why"]) for s in lock(client, world).json()["lockdown"]["skipped"]] == [("Side door", "test_failed")]


def test_somebody_who_is_stuck_when_a_real_lockdown_took_the_door_over(client, world, ids, ctl, db):
    """Found in review: the answer was refused, or kept and the door left locked down for as long as the lockdown lasts."""
    commission_site(world.a1)
    start(client, world, ids, who="a-admin")
    (cmd,) = ctl.take()
    lock(client, world)
    ctl.says(locktests.ENDED, Test=cmd.id, Why="lockdown")
    assert sorted((c.kind, c.door) for c in ctl.take()) == [("lockdown", "door1"), ("lockdown", "door2")]
    assert code(answer(client, world, ids, True, who="a-admin")) == "not_tried"
    assert answer(client, world, ids, False, who="a-admin").status_code == 200
    assert [(c.kind, c.door) for c in ctl.take()] == [("lockdown_release", "door2")]                    # that door, and no other
    lk = client.get(f"/tenants/{world.a}/lockdowns/active", headers=auth("a-viewer")).json()[0]
    assert ([d["door"] for d in lk["doors"]], [(x["door"], x["reason"], x["state"]) for x in lk["released"]]) == (
        ["Front door"], [("Side door", route.STUCK, "done")])
    trail = db.execute(select(AuditLog).where(AuditLog.action == "door.lockdown_release")).scalar_one()
    assert (trail.target_id, trail.detail["reason"]) == (ids["side"], route.STUCK)
    # Nobody locks it down again by mistake: not with the other doors, and not by name.
    assert lock(client, world, door_ids=[ids["side"]]).json()["detail"]["code"] == "cannot_lock_down"


def test_the_answer_of_somebody_who_is_stuck_counts_also_when_nothing_can_be_sent(client, world, ids, ctl, db):
    start(client, world, ids)
    ctl.take()
    db.execute(text("UPDATE controller SET state = 'disabled'"))
    db.commit()
    assert answer(client, world, ids, False).status_code == 200
    assert locktests.failed(db, [db.get(Door, uuid.UUID(ids["side"]))]) == {uuid.UUID(ids["side"])}


def test_a_test_the_controller_refused_or_never_got_locked_nothing(client, world, ids, ctl, link, db):
    start(client, world, ids)
    ctl.take(ok=False, error="unknown command")                                                        # an entry-link from before this
    t = look(client, world, ids)["test"]
    assert (t["state"], t["error"]) == ("refused", "unknown command")
    assert code(answer(client, world, ids, True)) == "not_tried"
    assert start(client, world, ids).status_code == 202                                                # it holds nobody up
    later(db, 20)
    assert look(client, world, ids)["test"]["state"] == "not_delivered" and link.store.due_commands(ids["controller"], NOW()) == []
    later(db, 600)
    assert route.release_again(db, NOW()) == 0                                                          # nothing to release
    assert sorted(db.execute(select(LockdownTest.ended_why)).scalars()) == ["not_delivered", "refused"]
    assert look(client, world, ids)["test"]["state"] == "not_delivered"


def test_a_controller_that_stopped_answering_while_a_test_began(client, world, ids, ctl, db):
    """entry-link does not know whether the door is locked down, and goes on releasing it: the app must not say that nothing happened."""
    source = open(os.path.join(os.path.dirname(__file__), "..", "..", "..", "acap", "entry-link", "app", "doortest.c")).read()
    assert f'"{locktests.MAY_HOLD} until the controller answers: ' in source
    start(client, world, ids)
    (cmd,) = ctl.take(ok=False, error=f"{locktests.MAY_HOLD} until the controller answers: tdc:LockDownDoor: Timeout was reached")
    assert look(client, world, ids)["test"]["state"] == "not_confirmed"
    ctl.says(locktests.ENDED, Test=cmd.id, Why="time")
    assert look(client, world, ids)["test"]["state"] == "ended"


def test_a_test_nobody_heard_the_end_of(client, world, ids, ctl, link, db):
    """The controller ends it by itself. Until it says so, the app does not say that it is over: somebody is mailed, and the door is released again."""
    h = auth("a-admin")
    start(client, world, ids)
    ctl.take()
    told = lambda: [a["title"] for a in client.get(f"/tenants/{world.a}/alerts", headers=auth("a-op")).json()]  # noqa: E731
    alerts.check(db, NOW())
    assert told() == [] and route.release_again(db, NOW()) == 0
    later(db, 95)
    assert look(client, world, ids)["test"]["state"] == "not_confirmed"
    link.store.seen(ids["controller"], NOW(), {})
    db.expire_all()
    alerts.check(db, NOW())
    assert told() == ["A lockdown test has not ended: Side door"]
    assert code(answer(client, world, ids, True)) == "not_tried"
    client.put(f"/tenants/{world.a}/sites/{world.a1}/groups/{ids['staff']}", headers=h, json={"name": "Staff", "rules": [{"doors": [ids["front"]], "schedule_id": None}]})
    door = f"/tenants/{world.a}/sites/{world.a1}/doors/{ids['side']}"
    assert client.delete(door, headers=h).json()["detail"]["code"] == "door_locked_down"
    # Nobody there to send it to; then sent, once; refused, and after a while again.
    link.store.seen(ids["controller"], NOW() - timedelta(minutes=9), {})
    db.expire_all()
    assert route.release_again(db, NOW()) == 0
    link.store.seen(ids["controller"], NOW(), {})
    db.expire_all()
    assert route.release_again(db, NOW()) == 1 and route.release_again(db, NOW()) == 0
    assert [(c.kind, c.door) for c in ctl.take(ok=False, error="Failure")] == [("lockdown_release", "door2")]
    db.expire_all()
    assert route.release_again(db, NOW()) == 0 and route.release_again(db, NOW() + timedelta(seconds=40)) == 1
    ctl.take()
    db.expire_all()
    assert look(client, world, ids)["test"]["state"] == "ended" and route.release_again(db, NOW()) == 0
    assert db.execute(select(LockdownTest.ended_why)).scalar_one() == "stopped"
    alerts.check(db, NOW())
    assert told() == []
    assert client.delete(door, headers=h).status_code == 204


def test_a_test_at_a_controller_that_went_away_for_good_holds_nobody_up(client, world, ids, ctl, db):
    start(client, world, ids)
    ctl.take()
    ctl_url = f"/tenants/{world.a}/controllers/{ids['controller']}"
    assert client.patch(ctl_url, headers=auth("a-admin"), json={"in_service": False}).json()["detail"]["code"] == "locked_down"
    assert client.patch(ctl_url, headers=auth("a-admin"), json={"in_service": False, "wiped": True}).json()["state"] == "disabled"
    later(db, 95)
    assert route.release_again(db, NOW()) == 0
    t = look(client, world, ids)["test"]
    assert (t["state"], t["why"], t["cut_short"]) == ("ended", "gone", "its controller went out of service")


def test_a_real_lockdown_that_began_is_not_released_for_a_test(client, world, ids, ctl, link, db):
    commission_site(world.a1)
    start(client, world, ids, who="a-admin")
    ctl.take()
    lock(client, world, door_ids=[ids["side"]])
    ctl.take()
    later(db, 95)
    link.store.seen(ids["controller"], NOW(), {})
    db.expire_all()
    assert route.release_again(db, NOW()) == 0


def test_a_door_forced_open_during_a_test_is_what_was_wanted(client, world, ids, ctl, db):
    alerts.check(db, NOW())                                                                          # what came before is history
    start(client, world, ids)
    ctl.take()
    ctl.says("Door/State/DoorAlarm", State="DoorForcedOpen")
    ctl.says("Door/State/DoorAlarm", door="door1", State="DoorForcedOpen")
    db.expire_all()
    alerts.check(db, NOW())
    titles = [a["title"] for a in client.get(f"/tenants/{world.a}/alerts", headers=auth("a-op")).json()]
    assert titles == ["Front door was forced open"]
    # Neither is it an incident in PhotonGuard, which may call the police. The other door is.
    from tests.db.test_integrations import FakeGuard, connect, forward
    connect(client, world)
    guard = FakeGuard()
    forward(guard)
    assert [(p["state"], p["attributes"]["door"]) for _, _, p in guard.got] == [("started", "Front door")]


def test_the_end_of_another_controllers_test_or_of_none(client, world, ids, ctl, link, db):
    start(client, world, ids)
    (cmd,) = ctl.take()
    from app.link import pgstore
    row = db.execute(select(LinkCommand)).scalar_one()
    e = Event(seq=9, occurred_at=NOW(), topic=locktests.ENDED, source={}, data={"Test": cmd.id, "Why": "opened"})
    locktests.note_end(db, uuid.uuid4(), e, NOW())
    ctl.says(locktests.ENDED, Test="cmd_unknown", Why="opened")
    ctl.says(locktests.ENDED)
    assert look(client, world, ids)["test"]["state"] == "running"
    # Its command is kept: the state comes from it.
    assert row.kind == "lockdown_test" and pgstore.forget_commands(db, NOW() + timedelta(days=60)) == 0


def test_row_level_security(client, world, ids, ctl):
    start(client, world, ids)
    with as_person(world.pid("a-op")) as s, pytest.raises(ProgrammingError, match="permission denied"):
        s.execute(text("UPDATE lockdown_test SET ended_at = now()"))                                   # that it is over is the controller's word
    with as_person(world.pid("a-viewer")) as s:
        assert len(s.execute(select(LockdownTest)).scalars().all()) == 1
        assert s.execute(text("UPDATE lockdown_test SET got_out = true RETURNING id")).all() == []
    with as_person(world.pid("b-owner")) as s:
        assert s.execute(select(LockdownTest)).scalars().all() == []
    copy = ("INSERT INTO lockdown_test (id, tenant_id, site_id, door_id, controller_id, controller_door, exit_path, seconds, command, started_by, started_by_label) "
            "SELECT gen_random_uuid(), tenant_id, site_id, {door}, {controller}, controller_door, exit_path, seconds, command, en_pid(), 'x' FROM lockdown_test LIMIT 1")
    with as_person(world.pid("a-op")) as s, pytest.raises(ProgrammingError, match="row-level security"):
        s.execute(text(copy.format(door="door_id", controller="controller_id")))
    # An admin, and a door or a controller that is not this site's, or a controller that is not the door's.
    for door, controller in (("gen_random_uuid()", "controller_id"), ("door_id", "gen_random_uuid()")):
        with as_person(world.pid("a-admin")) as s, pytest.raises(ProgrammingError, match="row-level security"):
            s.execute(text(copy.format(door=door, controller=controller)))
    with as_person(world.pid("a-admin")) as s:
        s.execute(text(copy.format(door="door_id", controller="controller_id")))
