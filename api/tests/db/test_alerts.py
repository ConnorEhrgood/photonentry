"""Alerts to a site's admins (audit 2026-12-22, ENT-9): what raises one, when it is over, who is mailed, and what our own outage does not raise."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select, text

from app import alerts, mail
from app.db import SystemSession
from app.link import pgstore
from app.link.protocol import Event
from app.models import AlertCursor, DoorState, LinkHeartbeat, SiteAlert
from tests.db.conftest import auth
from tests.db.test_notify_lockdown import Outbox, emails
from tests.db.test_routes import setup_site

NOW = datetime(2026, 12, 22, 19, 5, tzinfo=timezone.utc)              # 2:05 PM at the site (America/New_York)
MIN = timedelta(minutes=1)


@pytest.fixture()
def site(client, world, link, db):
    """Site a1, published and applied, its controller heard from just now."""
    ids = setup_site(client, world, link)
    emails(db, world)
    assert client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=auth("a-admin")).status_code == 200
    put(ids, applied_version=1, last_seen=NOW)
    ids["seq"] = 0
    check()                                                           # the first pass notes where the events are
    return ids


def put(ids, **values):
    with SystemSession() as s:
        sets = ", ".join(f"{k} = :{k}" for k in values)
        s.execute(text(f"UPDATE controller SET {sets} WHERE id = :c"), {**values, "c": ids["controller"]})
        s.commit()


def check(now=NOW):
    with SystemSession() as s:
        return alerts.check(s, now)


def mailed(box, now=NOW):
    with SystemSession() as s:
        return alerts.send_mail(s, box, now)


def open_now():
    with SystemSession() as s:
        return {a.kind: a for a in s.execute(select(SiteAlert).where(SiteAlert.closed_at.is_(None))).scalars()}


def report(link, ids, topic, at=NOW, source=None, received=None, **data):
    ids["seq"] += 1
    link.store.add_events(ids["controller"], [Event(seq=ids["seq"], occurred_at=at, topic=topic, source=source or {"DoorToken": "door1"}, data=data)], received or at)


ADMINS = ["a-admin@example.com", "a-owner@example.com", "tech@example.com"]


def test_a_controller_that_goes_silent_is_told_to_the_admins_once_and_again_when_it_is_back(client, world, link, site):
    assert open_now() == {}
    put(site, last_seen=NOW - 10 * MIN)
    assert check() == 0                                                              # ten minutes, not more
    put(site, last_seen=NOW - 11 * MIN)
    assert check() == 1 and check() == 0
    a = open_now()["offline"]
    assert a.title == "Front desk is offline" and "Not heard from since Dec 22, 1:54 PM EST" in a.detail and "Front door, Side door" in a.detail
    box = Outbox()
    assert mailed(box) == 3 and mailed(box) == 0
    assert sorted(t for t, _, _ in box.sent) == ADMINS                                # not operators, not viewers, not another customer
    assert box.sent[0][1] == "Main office: Front desk is offline" and f"/overview?site={world.a1}" in box.sent[0][2]
    put(site, last_seen=NOW + 5 * MIN)
    assert check(NOW + 6 * MIN) == 0 and open_now() == {}
    assert mailed(box, NOW + 6 * MIN) == 3 and mailed(box, NOW + 7 * MIN) == 0
    assert box.sent[3][1] == "Main office: over now: Front desk is offline" and "since Dec 22, 1:54 PM EST" in box.sent[3][2]


def test_our_own_outage_is_not_the_controllers(client, world, link, site, db):
    def beat(at, since):
        db.merge(LinkHeartbeat(id=1, at=at, since=since))
        db.commit()
    put(site, last_seen=NOW - 30 * MIN)
    beat(NOW - 5 * MIN, NOW - timedelta(days=9))                                      # the link service itself has stopped
    assert check() == 0
    beat(NOW, NOW - 3 * MIN)                                                          # back for three minutes: controllers are still finding their way
    assert check() == 0
    beat(NOW, NOW - 11 * MIN)
    assert check() == 1
    beat(NOW - 5 * MIN, NOW - timedelta(days=9))                                      # one already reported is not "over" because we went down
    check()
    assert "offline" in open_now()
    put(site, state="disabled")
    check()
    assert open_now() == {}


def test_a_removal_that_does_not_arrive_names_the_doors(client, world, link, site, db):
    base = f"/tenants/{world.a}/sites/{world.a1}"
    client.delete(f"{base}/groups/{site['staff']}", headers=auth("a-admin"))          # version 2, which the controller never takes
    db.execute(text("UPDATE settings_version SET created_at = :t WHERE version = 2"), {"t": NOW - 5 * MIN})
    db.commit()
    assert check() == 0
    put(site, last_seen=NOW - 7 * MIN)
    assert check(NOW + MIN) == 1
    a = open_now()["not_applied"]
    assert a.title == "A change has not reached Front door, Side door" and "Front desk is offline since Dec 22, 1:58 PM EST" in a.detail
    assert "may still get in" in a.detail
    put(site, last_seen=NOW)
    check(NOW + MIN)
    assert "offline since" not in open_now()["not_applied"].detail                    # the words follow what is known now
    put(site, apply_error="Schedule pe-s-x: InvalidArgs")                             # refused: said as that, and at once
    check(NOW + MIN)
    assert set(open_now()) == {"refused"} and "Schedule pe-s-x" in open_now()["refused"].detail
    put(site, apply_error="", applied_version=2)
    check(NOW + 2 * MIN)
    assert open_now() == {}


def test_a_removal_that_cannot_even_be_sent(client, world, link, site, db):
    db.execute(text("INSERT INTO pending_republish (site_id, tenant_id, since, error) VALUES (:s, :t, :a, 'door Side door: no such door'), "
                    "(:gone, :t, :a, '')"), {"s": world.a1, "t": world.a, "a": NOW - 6 * MIN, "gone": str(uuid.uuid4())})
    db.commit()
    assert check() == 1 and "no such door" in open_now()["not_sent"].detail


def test_a_wrong_clock(client, world, link, site):
    put(site, health='{"clock": "2026-12-22T19:05:29Z"}')
    assert check() == 0
    put(site, health='{"clock": "2026-12-22T19:05:31Z"}')
    assert check() == 1 and "31 seconds ahead" in open_now()["clock"].detail
    put(site, health='{"clock": "2026-12-22T19:00:00Z"}')
    check()
    assert "300 seconds behind" in open_now()["clock"].detail
    for unknown in ('{"clock": "soon"}', '{"clock": "2026-12-22T19:00:00"}', "{}"):
        put(site, health=unknown)
        check()
        assert open_now() == {}
    put(site, last_seen=None, health='{"clock": "2026-12-22T19:00:00Z"}')
    assert check() == 0


def test_a_controller_refused_because_of_its_clock_is_not_called_offline(client, world, link, site):
    """What the link notes for ENT-2: it is there, and "offline" would send someone to look for the wrong thing."""
    put(site, last_seen=NOW - 30 * MIN, health='{"clock_ahead_s": -900, "clock_refused_at": "2026-12-22T19:04:00+00:00"}')
    assert check() == 1 and set(open_now()) == {"clock"} and "900 seconds behind" in open_now()["clock"].detail
    put(site, health='{"clock_ahead_s": -900, "clock_refused_at": "2026-12-22T18:30:00+00:00"}')       # and then nothing any more
    check()
    assert set(open_now()) == {"clock", "offline"}
    put(site, health='{"clock_ahead_s": 2, "clock_refused_at": "soon"}')
    check()
    assert set(open_now()) == {"offline"}


def test_a_lockdown_and_a_release_that_doors_do_not_confirm(client, world, link, site, db, monkeypatch):
    from app.routes import lockdown as lockdown_route
    view = lockdown_route.view

    def confirm_all():
        db.execute(text("UPDATE link_command SET done = true, ok = true"))
        db.commit()
    lock = lambda on: client.post(f"/tenants/{world.a}/sites/{world.a1}/lockdown", headers=auth("a-op"), json={"on": on, "reason": "Drill"})  # noqa: E731
    began = datetime.now(timezone.utc)
    assert lock(True).status_code == 202
    put(site, last_seen=began)
    assert check(began + timedelta(seconds=50)) == 0
    assert check(began + 2 * MIN) == 1
    a = open_now()["lockdown"]
    assert a.title == "Not locked down yet: Front door, Side door" and "send someone" in a.detail
    box = Outbox()
    mailed(box, began + 2 * MIN)
    assert sorted(t for t, _, _ in box.sent) == sorted([*ADMINS, "a-op@example.com"])  # whoever may lock down, operators too
    confirm_all()
    assert check(began + 2 * MIN) == 0 and open_now() == {}
    lock(False)
    check(began + 3 * MIN)
    assert open_now()["lockdown"].title == "Still locked down: Front door, Side door"
    monkeypatch.setattr(lockdown_route, "view", lambda *a: {**view(*a), "releasing": False})       # nothing left to release (its controller was wiped)
    check(began + 3 * MIN)
    assert open_now() == {}
    monkeypatch.undo()
    check(began + 3 * MIN)
    assert set(open_now()) == {"lockdown"}
    confirm_all()
    check(began + 3 * MIN)
    assert open_now() == {}


def test_a_forced_door_is_told_even_when_it_closes_at_once(client, world, link, site):
    report(link, site, "Door/State/DoorAlarm", State="DoorForcedOpen")
    report(link, site, "Door/State/DoorAlarm", at=NOW + timedelta(seconds=4), State="Normal")
    assert check() == 1
    a = open_now()["forced"]
    assert a.title == "Front door was forced open" and "2:05 PM EST" in a.detail
    report(link, site, "Door/State/DoorAlarm", at=NOW + MIN, State="DoorForcedOpen")   # a loose contact does not mail every minute
    report(link, site, "Door/State/DoorAlarm", at=NOW + MIN + timedelta(seconds=4), State="Normal")
    assert check(NOW + MIN) == 0
    box = Outbox()
    assert mailed(box, NOW + MIN) == 3
    put(site, last_seen=NOW + 18 * MIN)
    check(NOW + 16 * MIN)
    assert open_now() == {} and mailed(box, NOW + 16 * MIN) == 0                       # a moment: nothing to say when it is over
    report(link, site, "Door/State/DoorAlarm", at=NOW + 17 * MIN, State="DoorForcedOpen")
    assert check(NOW + 17 * MIN) == 1
    # A controller that was cut off for days brings old news: kept as events, no alert.
    report(link, site, "Door/State/DoorAlarm", at=NOW - timedelta(days=3), source={"DoorToken": "door2"}, State="DoorForcedOpen")
    report(link, site, "Door/State/DoorAlarm", at=NOW - timedelta(days=3) + MIN, source={"DoorToken": "door2"}, State="Normal")
    report(link, site, "Door/State/DoorAlarm", at=NOW + 18 * MIN, source={"DoorToken": "door9"}, State="DoorForcedOpen")     # no door of ours
    assert check(NOW + 18 * MIN) == 0


def test_a_door_held_open(client, world, link, site, db):
    report(link, site, "Door/State/DoorAlarm", State="DoorOpenTooLong")
    report(link, site, "Door/State/DoorAlarm", source={"DoorToken": "door9"}, State="DoorOpenTooLong")
    assert check(NOW + 5 * MIN) == 0
    put(site, last_seen=NOW + 6 * MIN)
    assert check(NOW + 6 * MIN) == 1 and open_now()["held_open"].title == "Front door is held open"
    report(link, site, "Door/State/DoorAlarm", at=NOW + 7 * MIN, State="Normal")
    check(NOW + 13 * MIN)
    assert open_now() == {}


def test_a_forced_door_that_stays_open_is_not_forgotten(client, world, link, site):
    """The alert that it was forced goes after 15 minutes; the door standing open does not."""
    report(link, site, "Door/State/DoorAlarm", State="DoorForcedOpen")
    assert check() == 1 and set(open_now()) == {"forced"}
    put(site, last_seen=NOW + 20 * MIN)
    assert check(NOW + 6 * MIN) == 1 and open_now()["held_open"].title == "Front door was forced open and has not closed"
    check(NOW + 20 * MIN)
    assert set(open_now()) == {"held_open"}
    report(link, site, "Door/State/DoorAlarm", at=NOW + 21 * MIN, State="Normal")
    check(NOW + 21 * MIN)
    assert open_now() == {}


PIN = "AccessControl/Denied/CredentialNotFound/PIN"


def test_guessed_pins_at_one_reader(client, world, link, site):
    for n in range(4):
        report(link, site, PIN, at=NOW + n * MIN, source={"AccessPointToken": "ap1in"})
    for n in range(4):                                                                 # another reader: counted apart
        report(link, site, PIN, at=NOW + n * MIN, source={"AccessPointToken": "ap2in"})
    report(link, site, "AccessControl/Denied/CredentialNotFound/Card", at=NOW + 3 * MIN, source={"AccessPointToken": "ap1in"}, Card="1")
    assert check(NOW + 4 * MIN) == 0
    report(link, site, "AccessControl/Denied/Authentication/InvalidPIN", at=NOW + 5 * MIN, source={"AccessPointToken": "ap1in"})
    put(site, last_seen=NOW + 5 * MIN)
    assert check(NOW + 5 * MIN) == 1
    a = open_now()["wrong_pins"]
    assert a.title == "Wrong PINs at Front door" and "2:10 PM EST" in a.detail
    # Slower than five in five minutes is somebody who forgot theirs.
    for n in range(8):
        report(link, site, "AccessControl/Denied/Credential", at=NOW + (30 + 2 * n) * MIN, source={"AccessPointToken": "ap2in"}, Reason="InvalidPIN")
    put(site, last_seen=NOW + 45 * MIN)
    assert check(NOW + 45 * MIN) == 0 and open_now() == {}
    for n in range(5):                                                                 # a reader we cannot place: the controller is named
        report(link, site, PIN, at=NOW + 45 * MIN, source={"AccessPointToken": "ap9"})
    check(NOW + 46 * MIN)
    assert open_now()["wrong_pins"].title == "Wrong PINs at Front desk"
    assert alerts.is_wrong_pin("Door/State/DoorAlarm", {"Reason": "InvalidPIN"}) is False


def test_several_at_once_go_into_one_email_and_a_failing_service_repeats_nothing(client, world, link, site):
    put(site, last_seen=NOW - 20 * MIN, health='{"clock": "2026-12-22T18:00:00Z"}')
    assert check() == 2

    class Flaky(Outbox):
        def __call__(self, to, subject, body):
            if self.fail and len(self.sent) == 1:
                raise httpx.HTTPStatusError("busy", request=None, response=httpx.Response(503, text="later"))
            return super().__call__(to, subject, body) if not self.fail else (self.sent.append((to, subject, body)) or "msg")
    box = Flaky()
    box.fail = True
    assert mailed(box) == 1
    box.fail = False
    assert mailed(box) == 2 and mailed(box) == 0
    assert sorted(t for t, _, _ in box.sent) == ADMINS and box.sent[0][1] == "Main office: 2 things need someone"
    put(site, last_seen=NOW + MIN, health="{}")
    check(NOW + MIN)
    mailed(box, NOW + MIN)
    assert box.sent[-1][1] == "Main office: 2 things are over now"


def test_no_mail_service_a_moment_nobody_could_be_told_and_one_over_before_it_was_told(client, world, link, site, db):
    put(site, last_seen=NOW - 20 * MIN)
    assert check() == 1
    off = Outbox(result=None)
    assert mailed(off) == 0 and len(off.sent) == 1                                     # asked once, not once per person
    assert mailed(Outbox(result=None)) == 0 and mailed(Outbox()) == 0                  # off: marked, never sent later
    put(site, last_seen=NOW)
    check()
    assert mailed(Outbox()) == 0                                                       # nobody was told it began, so nobody is told it is over
    report(link, site, "Door/State/DoorAlarm", State="DoorForcedOpen")
    assert check() == 1
    assert mailed(Outbox(), NOW + timedelta(hours=2)) == 0
    put(site, last_seen=NOW - 20 * MIN)
    assert check() == 1
    db.execute(text("UPDATE site SET status = 'removed'"))
    db.commit()
    assert mailed(Outbox()) == 0
    check()
    assert open_now().keys() <= {"forced"}


def test_a_mail_service_that_does_not_answer_is_not_waited_for_once_per_person(client, world, link, site):
    put(site, last_seen=NOW - 20 * MIN)
    check()
    tried = []

    def silent(to, _subject, _body):
        tried.append(to)
        raise httpx.ReadTimeout("nothing")
    assert mailed(silent) == 0 and len(tried) == 1
    assert mailed(Outbox()) == 3


def test_one_dead_address_does_not_keep_it_from_the_others(client, world, link, site):
    put(site, last_seen=NOW - 20 * MIN)
    check()

    class Bounces(Outbox):
        def __call__(self, to, subject, body):
            if to == "a-admin@example.com":
                r = httpx.Response(422, json={"ErrorCode": 406, "Message": "inactive"}, request=httpx.Request("POST", "https://mail.test"))
                r.raise_for_status()
            return super().__call__(to, subject, body)
    box = Bounces()
    assert mailed(box) == 2 and mailed(box) == 0 and sorted(t for t, _, _ in box.sent) == ADMINS[1:]


@pytest.mark.parametrize("status,body,outcome", [(422, {"ErrorCode": 300}, "refused"), (422, {"ErrorCode": 412}, "failed"), (401, {}, "failed"),
                                                 (500, None, "failed")])
def test_which_mail_errors_are_about_one_address(status, body, outcome):
    def send(*_a):
        r = httpx.Response(status, **({"json": body} if body is not None else {"text": "oops"}), request=httpx.Request("POST", "https://mail.test"))
        r.raise_for_status()
    assert mail.attempt(send, "a@example.com", "S", "B") == outcome


def test_times_as_the_site_reads_them():
    t = datetime(2026, 7, 4, 4, 5, tzinfo=timezone.utc)
    assert mail.site_time("America/New_York", t) == "Jul 4, 12:05 AM EDT"
    assert mail.site_time("Mars/Olympus", t) == mail.site_time(None, t) == mail.site_time("", t) == "Jul 4, 4:05 AM UTC"


def test_the_app_and_the_feed_show_them_and_old_ones_go(client, world, link, site, db):
    put(site, last_seen=NOW - 20 * MIN)
    check()
    got = client.get(f"/tenants/{world.a}/alerts", headers=auth("a-viewer")).json()
    assert [(a["kind"], a["severity"], a["title"]) for a in got] == [("offline", "critical", "Front desk is offline")]
    assert client.get(f"/tenants/{world.a}/alerts", headers=auth("a-viewer-s2")).json() == []       # not their site
    assert client.get(f"/tenants/{world.b}/alerts", headers=auth("b-owner")).json() == []
    put(site, last_seen=NOW)
    check()
    with SystemSession() as s:
        assert alerts.prune(s, NOW + timedelta(days=89)) == 0 and alerts.prune(s, NOW + timedelta(days=91)) == 1


def test_the_newest_state_of_each_door_is_kept_as_events_arrive(client, world, link, site, db):
    """ENT-16: the feed reads one row per door and kind, not every event there ever was."""
    report(link, site, "Door/State/DoorMode", State="Unlocked")
    report(link, site, "Door/State/DoorMode", at=NOW + MIN, State="Locked")
    report(link, site, "Door/State/DoorMode", at=NOW, source={"Other": "x"}, State="Locked")
    rows = db.execute(select(DoorState)).scalars().all()
    assert [(r.door, r.topic, r.data, r.seq) for r in rows] == [("door1", "Door/State/DoorMode", {"State": "Locked"}, 2)]


def test_the_link_says_that_it_runs(db, listener, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(pgstore, "BEAT_S", 0.0)
    own = pgstore.Listener(pgstore.conninfo(settings.system_database_url)).start()
    try:
        import time
        first = None
        for _ in range(100):
            db.expire_all()
            row = db.get(LinkHeartbeat, 1)
            if row is not None and first is not None and row.at > first:
                break
            first = first or (row.at if row else None)
            time.sleep(0.1)
        assert row.at > first and row.since <= first
    finally:
        own.stop()


def test_a_new_controllers_history_raises_nothing(client, world, link, db):
    ids = setup_site(client, world, link)
    ids["seq"] = 0
    report(link, ids, "Door/State/DoorAlarm", State="DoorForcedOpen")
    put(ids, last_seen=NOW)
    check()
    assert "forced" not in open_now() and db.execute(select(AlertCursor.seq)).scalars().all() == [1]


def test_the_console_feed_carries_what_the_worker_found(client, world, link, site, db):
    secret = client.post(f"/tenants/{world.a}/integrations/console/tokens", headers=auth("a-admin"), json={"name": "C"}).json()["token"]
    feed = lambda: client.get("/integrations/console/v1/doors", headers={"Authorization": f"Bearer {secret}"}).json()        # noqa: E731
    client.delete(f"/tenants/{world.a}/sites/{world.a1}/groups/{site['staff']}", headers=auth("a-admin"))
    db.execute(text("UPDATE settings_version SET created_at = :t WHERE version = 2"), {"t": NOW - 6 * MIN})
    db.execute(text("INSERT INTO pending_republish (site_id, tenant_id, since, error) VALUES (:s, :t, :a, 'x')"), {"s": world.a1, "t": world.a, "a": NOW - 6 * MIN})
    db.commit()
    other_site = setup_site(client, world, link, site=world.a2, code="WXYZ-2345")
    put(other_site, last_seen=NOW - 20 * MIN)                                            # offline: the feed says that by itself, once
    put(site, health='{"clock": "2026-12-22T19:06:00Z"}')
    report(link, site, "Door/State/DoorAlarm", State="DoorForcedOpen")
    report(link, site, "Door/State/DoorAlarm", at=NOW + timedelta(seconds=3), State="Normal")
    for _ in range(5):
        report(link, site, PIN, source={"AccessPointToken": "ap2in"})
        report(link, site, PIN, source={"AccessPointToken": "ap9"})                      # a reader of no door we know: only on our own page
    check()
    got = feed()
    c = next(x for x in got["controllers"] if x["id"] == site["controller"])
    assert [a["code"] for a in next(x for x in got["controllers"] if x["id"] != site["controller"])["alerts"]] == ["offline"]
    assert sorted(a["code"] for a in c["alerts"] if a["code"] != "offline") == ["removal_not_applied", "removal_not_applied"]
    doors = {d["name"]: [(a["code"], a["text"]) for a in d["alerts"]] for d in got["doors"] if d["siteId"] == world.a1}
    assert doors == {"Front door": [("forced", "Front door was forced open")], "Side door": [("wrong_pins", "Wrong PINs at Side door")]}
    report(link, site, "Door/State/DoorAlarm", at=NOW + timedelta(seconds=9), State="DoorForcedOpen")    # still forced: said once
    assert [a["code"] for d in feed()["doors"] for a in d["alerts"]] == ["forced", "wrong_pins"]
    # Another organization's feed sees none of it, whatever it asks for.
    other = client.post(f"/tenants/{world.b}/integrations/console/tokens", headers=auth("b-owner"), json={"name": "C"}).json()["token"]
    assert client.get("/integrations/console/v1/doors", headers={"Authorization": f"Bearer {other}"}).json()["controllers"] == []
    from app import rls
    from app.db import SessionLocal
    with SessionLocal() as s:
        rls.as_feed(s, uuid.UUID(world.b))
        assert s.execute(select(SiteAlert)).all() == [] and s.execute(select(DoorState)).all() == []
    # The controller was replaced meanwhile: an alert about one that is gone goes nowhere.
    db.execute(text("UPDATE site_alert SET subject = :s WHERE subject = :was"),
               {"s": f"{uuid.uuid4()}:ap2in", "was": f"{site['controller']}:ap2in"})
    db.commit()
    assert not [a for d in feed()["doors"] if d["name"] == "Side door" for a in d["alerts"]]
