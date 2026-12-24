"""Lockdown as a record (ARCHITECTURE §9.6): scope and reason, one at a time, each door's state, who ended it and why, who sees it."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from app.config import settings
from app.models import AuditLog, Commissioning, LinkCommand, Lockdown
from tests.db.conftest import as_person, auth, commission_site
from tests.db.test_routes import setup_site


def lock(client, world, who="a-op", **body):
    return client.post(f"/tenants/{world.a}/sites/{world.a1}/lockdown", headers=auth(who), json={"on": True, "reason": "Threat reported", **body})


def end(client, world, who="a-op", reason="All clear from police"):
    return client.post(f"/tenants/{world.a}/sites/{world.a1}/lockdown", headers=auth(who), json={"on": False, "reason": reason})


def test_a_lockdown_with_a_reason_its_doors_and_its_end(client, world, link, db):
    ids = setup_site(client, world, link)
    assert client.post(f"/tenants/{world.a}/sites/{world.a1}/lockdown", headers=auth("a-op"), json={"on": True}).status_code == 422
    assert lock(client, world, reason="   ").status_code == 422
    r = lock(client, world)
    assert r.status_code == 202, r.text
    lk = r.json()["lockdown"]
    assert (lk["active"], lk["whole_site"], lk["reason"], lk["started_by"], lk["source"]) == (True, True, "Threat reported", "A Op", "app")
    assert sorted(d["door"] for d in lk["doors"]) == ["Front door", "Side door"] and {d["state"] for d in lk["doors"]} == {"sent"}
    due = link.store.due_commands(ids["controller"], datetime.now(timezone.utc))
    assert sorted((c.kind, c.door) for c in due) == [("lockdown", "door1"), ("lockdown", "door2")]
    # The controller confirms one door and refuses the other: each door says so.
    link.store.finish_command(ids["controller"], due[0].id, True, "")
    link.store.finish_command(ids["controller"], due[1].id, False, "Failure")
    shown = client.get(f"/tenants/{world.a}/sites/{world.a1}/lockdowns", headers=auth("a-viewer")).json()[0]
    assert sorted(d["state"] for d in shown["doors"]) == ["done", "failed"]
    # One at a time; everyone at the site sees it; the banner lists it.
    assert lock(client, world, who="a-admin").json()["detail"]["code"] == "already_locked_down"
    banner = client.get(f"/tenants/{world.a}/lockdowns/active", headers=auth("a-viewer")).json()
    assert [b["site"] for b in banner] == ["Main office"]
    assert client.get(f"/tenants/{world.a}/lockdowns/active", headers=auth("a-viewer-s2")).json() == []      # not their site
    # Ending it: the same doors released, with a reason, by name.
    assert end(client, world, who="a-viewer").status_code == 403
    assert end(client, world, reason="").status_code == 422
    r = end(client, world, who="tech")
    assert r.status_code == 202, r.text
    over = r.json()["lockdown"]
    assert (over["active"], over["ended_by"], over["end_reason"]) == (False, "Partner support", "All clear from police")
    assert sorted(c["kind"] for c in r.json()["commands"]) == ["lockdown_release", "lockdown_release"]
    assert end(client, world).json()["detail"]["code"] == "not_locked_down"
    # Ended, but on the banner until every door confirms its release (audit ENT-A-5).
    releasing = client.get(f"/tenants/{world.a}/lockdowns/active", headers=auth("a-viewer")).json()
    assert [(b["active"], b["releasing"]) for b in releasing] == [(False, True)]
    for c in link.store.due_commands(ids["controller"], datetime.now(timezone.utc)):
        link.store.finish_command(ids["controller"], c.id, True, "")
    assert client.get(f"/tenants/{world.a}/lockdowns/active", headers=auth("a-viewer")).json() == []
    trail = [(a.action, a.detail.get("reason")) for a in db.execute(select(AuditLog).order_by(AuditLog.id)).scalars() if "lockdown" in a.action]
    assert trail == [("site.lockdown", "Threat reported"), ("site.lockdown_refused", "Threat reported"), ("site.lockdown_end_refused", "All clear from police"),
                     ("site.lockdown_end", "All clear from police"), ("site.lockdown_end_refused", "All clear from police")]


def test_some_doors_only_and_a_controller_out_of_service(client, world, link, db):
    ids = setup_site(client, world, link)
    assert lock(client, world, door_ids=[str(uuid.uuid4())]).json()["detail"]["code"] == "no_such_door"
    assert lock(client, world, door_ids=[]).status_code == 422
    db.execute(text("UPDATE controller SET state = 'disabled' WHERE id = :c"), {"c": ids["controller"]})
    db.commit()
    r = lock(client, world, door_ids=[ids["side"]])
    assert r.status_code == 202, r.text
    lk = r.json()["lockdown"]
    # Never refused as a whole: the door is listed, and why it could not be reached.
    assert (lk["whole_site"], [d["door"] for d in lk["doors"]]) == (False, ["Side door"])
    assert lk["doors"][0]["state"] == "not_sent" and "not in service" in lk["doors"][0]["error"]
    assert end(client, world).json()["lockdown"]["doors"][0]["state"] == "not_sent"


def test_a_site_with_no_doors_and_who_may_start_one(client, world, link):
    assert lock(client, world).json()["detail"]["code"] == "no_doors"
    setup_site(client, world, link)
    assert lock(client, world, who="a-viewer").status_code == 403
    assert client.post(f"/tenants/{world.b}/sites/{world.a1}/lockdown", headers=auth("b-owner"),
                       json={"on": True, "reason": "x"}).status_code == 404


def test_row_level_security_writes_only_in_ones_own_name(client, world, link):
    setup_site(client, world, link)
    lock(client, world)
    with as_person(world.pid("a-viewer")) as s:
        assert len(s.execute(select(Lockdown)).scalars().all()) == 1
        assert s.execute(text("UPDATE lockdown SET end_reason = 'x' RETURNING id")).all() == []      # viewers cannot end it
    with as_person(world.pid("a-op")) as s, pytest.raises(ProgrammingError, match="permission denied"):
        s.execute(text("UPDATE lockdown SET reason = 'changed'"))                                    # what started it is never rewritten
    with as_person(world.pid("b-owner")) as s:
        assert s.execute(select(Lockdown)).scalars().all() == []


def test_two_lockdowns_at_once_and_doors_not_confirmed_in_time(client, world, link, db, monkeypatch):
    setup_site(client, world, link)
    first = lock(client, world).json()["lockdown"]
    # Started a moment after another, past the check: the database's one-active-per-site index refuses it.
    from app.routes import lockdown as route
    monkeypatch.setattr(route, "_active", lambda db, site_id: None)
    r = lock(client, world, who="a-admin")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "already_locked_down"
    monkeypatch.undo()
    # A command never confirmed before it expired; one whose record is gone (still waiting, as far as anyone can tell).
    lk = db.get(Lockdown, uuid.UUID(first["id"]))
    db.execute(text("UPDATE link_command SET expires_at = now() - interval '1 minute' WHERE id = :c"), {"c": lk.start_commands[0]})
    db.execute(text("UPDATE lockdown SET start_commands = jsonb_set(start_commands, '{1}', '\"cmd_gone\"') WHERE id = :l"), {"l": lk.id})
    db.commit()
    shown = client.get(f"/tenants/{world.a}/lockdowns/active", headers=auth("a-viewer")).json()[0]
    assert [d["state"] for d in shown["doors"]] == ["expired", "sent"]


def test_a_lockdown_is_sent_again_until_each_door_confirms_it_and_so_is_its_release(client, world, link, db):
    """ENT-A-5: a controller offline for longer than a command lives, or out of service when the lockdown started, still gets it."""
    from app.routes import lockdown as route
    ids = setup_site(client, world, link)
    db.execute(text("UPDATE controller SET state = 'disabled' WHERE id = :c"), {"c": ids["controller"]})
    db.commit()
    lk = lock(client, world).json()["lockdown"]
    assert {d["state"] for d in lk["doors"]} == {"not_sent"}
    now = datetime.now(timezone.utc)
    assert route.resend(db, now) == 0                                     # still out of service
    db.execute(text("UPDATE controller SET state = 'claimed' WHERE id = :c"), {"c": ids["controller"]})
    db.commit()
    assert route.resend(db, now) == 2
    due = link.store.due_commands(ids["controller"], now)
    assert sorted((c.kind, c.door, c.actor) for c in due) == [("lockdown", "door1", route.RESENT_BY), ("lockdown", "door2", route.RESENT_BY)]
    assert route.resend(db, now) == 0                                     # on their way: not sent twice
    link.store.finish_command(ids["controller"], due[0].id, True, "")
    db.execute(text("UPDATE link_command SET expires_at = now() - interval '1 minute' WHERE id = :c"), {"c": due[1].id})
    db.commit()
    assert route.resend(db, now) == 1                                     # the one that expired unconfirmed
    # Ended while a controller is away: the release is sent again until it is confirmed, and not while a newer lockdown holds the site.
    r = end(client, world).json()
    for c in r["commands"]:
        db.execute(text("UPDATE link_command SET expires_at = now() - interval '1 minute' WHERE id = :c"), {"c": c["id"]})
    db.commit()
    assert route.resend(db, datetime.now(timezone.utc) + route.RELEASE_FOR) == 0     # 90 days on, it is no longer sent
    assert route.resend(db, datetime.now(timezone.utc)) == 2
    lock(client, world)
    assert route.resend(db, datetime.now(timezone.utc)) == 0


def test_remote_unlock_respects_lockdown_and_commissioning(client, world, link, db):
    """ENT-A-5, ENT-A-12: an operator's remote unlock makes the same door checks as the app's own unlock."""
    ids = setup_site(client, world, link, commissioned=False)
    url = f"/tenants/{world.a}/doors/{ids['front']}/action"
    assert client.post(url, headers=auth("a-op"), json={"action": "unlock"}).json()["detail"]["code"] == "not_commissioned"
    assert client.post(url, headers=auth("a-admin"), json={"action": "unlock"}).status_code == 202          # the installer's test
    assert client.post(url, headers=auth("a-op"), json={"action": "lock"}).status_code == 202               # locking is always allowed
    commission_site(world.a1)
    lock(client, world)
    assert client.post(url, headers=auth("a-admin"), json={"action": "access"}).json()["detail"]["code"] == "locked_down"
    assert client.post(url, headers=auth("a-admin"), json={"action": "access", "override_lockdown": True}).status_code == 409   # not an owner
    r = client.post(url, headers=auth("a-owner"), json={"action": "access", "override_lockdown": True})
    assert r.status_code == 202
    logged = db.execute(select(AuditLog).where(AuditLog.action == "door.access")).scalars().all()
    assert [a.detail.get("override_lockdown") for a in logged] == [True]
    # ENT-7: a command of its own (the door ignores a plain opening), and never an unlock that stays.
    assert (r.json()["kind"], db.get(LinkCommand, r.json()["id"]).kind) == ("override_access", "override_access")
    assert client.post(url, headers=auth("a-owner"), json={"action": "unlock", "override_lockdown": True}).json()["detail"]["code"] == "locked_down"
    end(client, world)
    assert client.post(url, headers=auth("a-owner"), json={"action": "access", "override_lockdown": True}).json()["kind"] == "access"    # not needed
    lock(client, world)
    # A locked-down door cannot be removed (its release would have nowhere to go).
    r = client.delete(f"/tenants/{world.a}/sites/{world.a1}/doors/{ids['front']}", headers=auth("a-admin"))
    assert r.status_code == 409


def exits(db, door_id, **values):
    """Change the door's newest record, as if it had been signed that way."""
    c = db.execute(select(Commissioning).where(Commissioning.door_id == uuid.UUID(door_id))).scalars().one()
    for k, v in values.items():
        setattr(c, k, v)
    db.commit()


def test_a_lockdown_leaves_doors_alone_that_people_might_not_get_out_of(client, world, link, db, monkeypatch):
    """ENT-1: a locked-down controller ignores exit buttons and sensors, so those doors are not locked down, and the operator is told."""
    ids = setup_site(client, world, link)
    exits(db, ids["side"], exit_path="controller")
    r = lock(client, world)
    assert r.status_code == 202, r.text
    lk = r.json()["lockdown"]
    assert [d["door"] for d in lk["doors"]] == ["Front door"]
    assert [(s["door"], s["why"]) for s in lk["skipped"]] == [("Side door", "exit_controller")] and "exit button" in lk["skipped"][0]["detail"]
    due = link.store.due_commands(ids["controller"], datetime.now(timezone.utc))
    assert [(c.kind, c.door) for c in due] == [("lockdown", "door1")]                              # nothing for the side door
    seen = client.get(f"/tenants/{world.a}/lockdowns/active", headers=auth("a-viewer")).json()[0]
    assert [s["door"] for s in seen["skipped"]] == ["Side door"]
    trail = db.execute(select(AuditLog).where(AuditLog.action == "site.lockdown")).scalars().one()
    assert trail.detail["skipped"] == [{"door_id": ids["side"], "why": "exit_controller"}]
    # Its door still opens from the app: it is not in the lockdown.
    assert client.post(f"/tenants/{world.a}/doors/{ids['side']}/action", headers=auth("a-op"), json={"action": "access"}).status_code == 202
    end(client, world)
    # Nothing at all when no door is left: not signed off, or a sign-off from before the question was asked, or a magnetic lock.
    exits(db, ids["front"], exit_path="")
    r = lock(client, world)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "cannot_lock_down"
    assert [s["why"] for s in r.json()["detail"]["skipped"]] == ["exit_unknown", "exit_controller"] and "Front door" in r.json()["detail"]["detail"]
    exits(db, ids["front"], exit_path="power_cut", lock_type="maglock", failure_state="fail_safe")
    assert lock(client, world, door_ids=[ids["front"]]).json()["detail"]["skipped"][0]["why"] == "maglock"
    monkeypatch.setattr(settings, "lockdown_maglocks", True)
    assert lock(client, world, door_ids=[ids["front"]]).status_code == 202


def test_a_door_not_signed_off_is_not_locked_down(client, world, link, db):
    ids = setup_site(client, world, link, commissioned=False)
    r = lock(client, world)
    assert r.status_code == 409 and {s["why"] for s in r.json()["detail"]["skipped"]} == {"not_in_service"}
    commission_site(world.a1)
    exits(db, ids["side"], voided_at=datetime.now(timezone.utc), void_reason="New lock")
    assert [s["why"] for s in lock(client, world).json()["lockdown"]["skipped"]] == ["not_in_service"]


def test_doors_are_added_to_a_lockdown_that_is_on(client, world, link, db):
    """ENT-7: something changes while some doors are locked down; ending the lockdown to start a wider one would open them."""
    ids = setup_site(client, world, link)
    exits(db, ids["side"], exit_path="controller")
    first = lock(client, world, door_ids=[ids["front"]]).json()["lockdown"]
    r = lock(client, world, who="a-admin", reason="It spreads")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "cannot_lock_down"
    exits(db, ids["side"], exit_path="mechanical")
    r = lock(client, world, who="a-admin", reason="It spreads")
    assert r.status_code == 202, r.text
    lk = r.json()["lockdown"]
    assert (lk["id"], lk["whole_site"], [d["door"] for d in lk["doors"]], lk["skipped"]) == (first["id"], True, ["Front door", "Side door"], [])
    assert lk["reason"] == "Threat reported"                                                # what started it is never rewritten
    assert [c["kind"] for c in r.json()["commands"]] == ["lockdown"]
    added = db.execute(select(AuditLog).where(AuditLog.action == "site.lockdown_add")).scalars().one()
    assert (added.detail["reason"], added.detail["doors"]) == ("It spreads", [ids["side"]])
    assert lock(client, world).json()["detail"]["code"] == "already_locked_down"
    assert len(end(client, world).json()["commands"]) == 2


def test_a_refused_lockdown_is_sent_again_with_a_growing_wait(client, world, link, db):
    """ENT-7: before, a door the controller refused to lock down stayed open for the whole lockdown while the page said it was sent again."""
    from app.routes import lockdown as route
    ids = setup_site(client, world, link)
    lock(client, world, door_ids=[ids["side"]])

    def refuse():
        for c in link.store.due_commands(ids["controller"], datetime.now(timezone.utc)):
            link.store.finish_command(ids["controller"], c.id, False, "Failure")

    def waits(kind="lockdown", limit=600):
        """Seconds after the last command until the next one goes out."""
        last = db.execute(select(LinkCommand).where(LinkCommand.kind == kind).order_by(LinkCommand.created_at.desc()).limit(1)).scalars().one().created_at
        for s in range(0, limit, 5):
            if route.resend(db, last + timedelta(seconds=s)):
                return s
    refuse()
    seen = []
    for _ in range(6):
        seen.append(waits())
        db.execute(text("UPDATE link_command SET done = true, ok = false WHERE NOT done"))
        db.commit()
    assert seen == [15, 30, 60, 120, 300, 300]
    # The controller takes it at last: nothing more is sent. The same for the release.
    waits()
    db.execute(text("UPDATE link_command SET done = true, ok = true WHERE NOT done"))
    db.commit()
    assert waits() is None
    end(client, world)
    db.execute(text("UPDATE link_command SET done = true, ok = false WHERE NOT done"))
    db.commit()
    assert waits("lockdown_release") == 15


def expire(db, *ids):
    for i in ids:
        db.execute(text("UPDATE link_command SET expires_at = now() - interval '1 minute' WHERE id = :c"), {"c": i})
    db.commit()


def test_a_sign_off_that_changes_during_a_lockdown_counts_at_once(client, world, link, db):
    """ENT-1: the lockdown is sent again until the door confirms it, also after somebody recorded that people leave through the controller."""
    from app.routes import lockdown as route
    ids = setup_site(client, world, link)
    first = lock(client, world).json()
    now = datetime.now(timezone.utc)
    done, late = link.store.due_commands(ids["controller"], now)
    link.store.finish_command(ids["controller"], done.id, True, "")
    expire(db, late.id)
    exits(db, ids["front"], exit_path="controller")
    exits(db, ids["side"], exit_path="controller")
    assert route.resend(db, now) == 0
    shown = client.get(f"/tenants/{world.a}/lockdowns/active", headers=auth("a-viewer")).json()[0]
    # The one that confirmed is locked down, and says so; the other is left alone, and is not said to be on its way.
    assert [(d["door"], d["state"]) for d in shown["doors"]] == [("Front door", "done")]
    assert [(s["door"], s["why"]) for s in shown["skipped"]] == [("Side door", "exit_controller")]
    assert lock(client, world, door_ids=[ids["side"]]).json()["detail"]["code"] == "cannot_lock_down"
    # Corrected again: sent, by itself or when somebody asks. And both are released at the end, whatever became of them.
    exits(db, ids["side"], exit_path="mechanical")
    assert [c["kind"] for c in lock(client, world, door_ids=[ids["side"]]).json()["commands"]] == ["lockdown"]
    expire(db, *(c.id for c in link.store.due_commands(ids["controller"], now)))
    assert route.resend(db, now) == 1
    shown = client.get(f"/tenants/{world.a}/lockdowns/active", headers=auth("a-viewer")).json()[0]
    assert shown["skipped"] == [] and [d["state"] for d in shown["doors"]] == ["done", "sent"] and first["lockdown"]["id"] == shown["id"]
    assert len(end(client, world).json()["commands"]) == 2


def test_every_door_of_every_lockdown_is_released(client, world, link, db):
    """Only the site's newest lockdown was released again, and nothing at all while another was on: a door of the one before stayed locked down."""
    from app.routes import lockdown as route
    ids = setup_site(client, world, link)
    now = datetime.now(timezone.utc)

    def confirm(ok=True):
        for c in link.store.due_commands(ids["controller"], now):
            link.store.finish_command(ids["controller"], c.id, ok, "" if ok else "Failure")

    def banner():
        return [(b["active"], b["releasing"]) for b in client.get(f"/tenants/{world.a}/lockdowns/active", headers=auth("a-viewer")).json()]
    lock(client, world)
    confirm()
    old = end(client, world).json()["commands"]
    expire(db, *(c["id"] for c in old))                                                      # neither release arrived
    lock(client, world, door_ids=[ids["side"]])
    confirm()
    assert route.resend(db, now) == 1                                                       # the front door's: it is not in the new lockdown
    due = link.store.due_commands(ids["controller"], now)
    assert [(c.kind, c.door) for c in due] == [("lockdown_release", "door1")]
    link.store.finish_command(ids["controller"], due[0].id, True, "")
    end(client, world)
    confirm()
    assert banner() == [(False, True)]                                                      # the first still waits for the side door
    assert route.resend(db, now) == 0
    assert banner() == []                                                                   # which the second lockdown released


def test_a_door_is_released_when_its_controller_is_back_after_a_week(client, world, link, db):
    """Before, a release was given up after seven days and the banner went away: the door stayed locked down, and nobody was told."""
    from app.routes import lockdown as route
    ids = setup_site(client, world, link)
    lock(client, world, door_ids=[ids["side"]])
    c = end(client, world).json()["commands"][0]
    expire(db, c["id"])
    later = datetime.now(timezone.utc) + timedelta(days=9)
    n = db.execute(select(LinkCommand)).scalars().all()
    assert route.resend(db, later) == 0 and len(db.execute(select(LinkCommand)).scalars().all()) == len(n)      # nobody there to send it to
    link.store.seen(ids["controller"], later, {})
    db.expire_all()
    assert route.resend(db, later) == 1
    assert [c.kind for c in link.store.due_commands(ids["controller"], later)] == ["lockdown_release"]


def test_a_door_that_is_not_released_yet_cannot_be_removed_or_replaced(client, world, link, db):
    ids = setup_site(client, world, link)
    h, base = auth("a-admin"), f"/tenants/{world.a}/sites/{world.a1}"
    client.put(f"{base}/groups/{ids['staff']}", headers=h, json={"name": "Staff", "rules": [{"doors": [ids["front"]], "schedule_id": ids["office"]}]})
    lock(client, world, door_ids=[ids["side"]])
    remove = f"{base}/doors/{ids['side']}"
    assert client.delete(remove, headers=h).json()["detail"]["code"] == "door_locked_down"
    # A controller that is said to be wiped: the app would go on showing its door as locked down.
    ctl = f"/tenants/{world.a}/controllers/{ids['controller']}"
    assert client.patch(ctl, headers=h, json={"in_service": False, "wiped": True}).json()["detail"]["code"] == "locked_down"
    end(client, world)
    assert client.delete(remove, headers=h).json()["detail"]["code"] == "door_locked_down"          # the release is on its way
    # Wiped now: there is nothing left to release, so the banner goes and the door can be removed.
    assert client.patch(ctl, headers=h, json={"in_service": False, "wiped": True}).json()["state"] == "disabled"
    assert client.get(f"/tenants/{world.a}/lockdowns/active", headers=h).json() == []
    assert client.delete(remove, headers=h).status_code == 204


def test_a_confirmed_release_lets_the_door_go(client, world, link, db):
    ids = setup_site(client, world, link)
    h, base = auth("a-admin"), f"/tenants/{world.a}/sites/{world.a1}"
    client.put(f"{base}/groups/{ids['staff']}", headers=h, json={"name": "Staff", "rules": [{"doors": [ids["front"]], "schedule_id": ids["office"]}]})
    lock(client, world)
    end(client, world)
    for c in link.store.due_commands(ids["controller"], datetime.now(timezone.utc)):
        link.store.finish_command(ids["controller"], c.id, True, "")
    lock(client, world, door_ids=[ids["front"]])                                            # another door's lockdown is no reason to keep this one
    assert client.delete(f"{base}/doors/{ids['side']}", headers=h).status_code == 204


# ---- one door out of a lockdown, and in again (review of ENT-1 and ENT-7) ----


def release(client, world, *doors, who="a-op", reason="Somebody is stuck"):
    return client.post(f"/tenants/{world.a}/sites/{world.a1}/lockdown/release", headers=auth(who), json={"door_ids": list(doors), "reason": reason})


def answer(link, controller, ok=True, now=None):
    """The controller carries out what waits for it. Returns what that was."""
    due = link.store.due_commands(controller, now or datetime.now(timezone.utc))
    for c in due:
        link.store.finish_command(controller, c.id, ok, "" if ok else "Failure")
    return [(c.kind, c.door) for c in due]


def shown(client, world):
    return client.get(f"/tenants/{world.a}/lockdowns/active", headers=auth("a-viewer")).json()[0]


def test_one_door_is_released_and_put_back_while_the_lockdown_goes_on(client, world, link, db):
    ids = setup_site(client, world, link)
    assert release(client, world, ids["side"]).json()["detail"]["code"] == "not_locked_down"
    lock(client, world)
    answer(link, ids["controller"])
    assert release(client, world, ids["side"], who="a-viewer").status_code == 403
    assert release(client, world, ids["side"], reason="  ").status_code == 422
    assert release(client, world, ids["side"], str(uuid.uuid4())).json()["detail"]["code"] == "not_in_lockdown"
    r = release(client, world, ids["side"], ids["side"], who="tech")
    assert r.status_code == 202, r.text
    assert [c["kind"] for c in r.json()["commands"]] == ["lockdown_release"]
    lk = r.json()["lockdown"]
    assert lk["active"] and [d["door"] for d in lk["doors"]] == ["Front door"]
    out = lk["released"][0]
    # Everyone at the site sees who and why; and until the door confirms it, that it is locked down still.
    assert (out["door"], out["state"], out["was_locked_down"], out["by"], out["reason"]) == ("Side door", "sent", True, "Partner support", "Somebody is stuck")
    who = f"/tenants/{world.a}/sites/{world.a1}/doors/{ids['side']}/who"
    client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=auth("a-admin"))
    assert client.get(who, headers=auth("a-op")).json()["locked_down"] is True
    assert answer(link, ids["controller"]) == [("lockdown_release", "door2")]
    assert shown(client, world)["released"][0]["state"] == "done"
    assert client.get(who, headers=auth("a-op")).json()["locked_down"] is False
    assert release(client, world, ids["side"]).json()["detail"]["code"] == "already_released"
    # It opens like any other door now; the one that is still in the lockdown does not.
    act = lambda door: client.post(f"/tenants/{world.a}/doors/{ids[door]}/action", headers=auth("a-op"), json={"action": "access"})  # noqa: E731
    assert act("side").json()["kind"] == "access" and act("front").json()["detail"]["code"] == "locked_down"
    answer(link, ids["controller"])
    # "Every door" does not put it back: somebody had a reason. By name it goes back.
    assert lock(client, world).json()["detail"]["code"] == "already_locked_down"
    r = lock(client, world, who="a-admin", reason="They are out", door_ids=[ids["side"]])
    assert r.status_code == 202, r.text
    lk = r.json()["lockdown"]
    assert ([d["door"] for d in lk["doors"]], lk["released"]) == (["Front door", "Side door"], [])
    assert answer(link, ids["controller"]) == [("lockdown", "door2")]
    trail = [(a.action, a.target_id, a.actor_label, a.detail) for a in db.execute(select(AuditLog).order_by(AuditLog.id)).scalars()
             if "lockdown" in a.action and not a.action.endswith("_refused")]
    assert [t[0] for t in trail] == ["site.lockdown", "door.lockdown_release", "site.lockdown_add"]
    assert (trail[1][1:3], trail[1][3]["reason"], trail[1][3]["door"]) == ((ids["side"], "Tech"), "Somebody is stuck", "Side door")
    assert (trail[2][3]["reason"], trail[2][3]["back"]) == ("They are out", [ids["side"]])
    assert len(end(client, world).json()["commands"]) == 2


def test_a_sign_off_taken_back_during_a_lockdown_says_that_the_door_is_locked_down(client, world, link):
    """Nobody says any more that people can leave there: the page tells whoever took it back, who can release the door."""
    ids = setup_site(client, world, link)
    void = lambda door: client.post(f"/tenants/{world.a}/sites/{world.a1}/doors/{ids[door]}/commissioning/void", headers=auth("a-admin"),  # noqa: E731
                                    json={"reason": "The lever sticks"}).json()["locked_down"]
    lock(client, world, door_ids=[ids["side"]])
    assert (void("front"), void("side")) == (False, True)


def test_a_refused_release_is_in_the_audit_trail(client, world, link, db):
    ids = setup_site(client, world, link)
    release(client, world, ids["side"])
    lock(client, world)
    release(client, world, ids["side"], who="a-viewer")
    refused = db.execute(select(AuditLog).where(AuditLog.action == "door.lockdown_release_refused").order_by(AuditLog.id)).scalars().all()
    assert [(a.actor_label, a.detail["why"], a.detail["doors"]) for a in refused] == [("A Op", "not_locked_down", [ids["side"]]), ("A Viewer", "not_allowed", [ids["side"]])]
    assert answer(link, ids["controller"]) == [("lockdown", "door1"), ("lockdown", "door2")]


def test_the_last_door_of_a_lockdown_can_be_released(client, world, link):
    """A release is never refused because of what is left."""
    ids = setup_site(client, world, link)
    lock(client, world, door_ids=[ids["side"]])
    lk = release(client, world, ids["side"]).json()["lockdown"]
    assert (lk["active"], lk["doors"], [x["door"] for x in lk["released"]]) == (True, [], ["Side door"])
    # Its lockdown never went out, and does not any more: only the release does.
    assert answer(link, ids["controller"]) == [("lockdown_release", "door2")]
    assert end(client, world).json()["commands"] == []


def test_a_release_waits_for_a_controller_that_is_away_and_the_app_says_so(client, world, link, db):
    """The controller holds the lockdown by itself: until it is back, the door stays locked down, whatever somebody asked for here."""
    from app.routes import lockdown as route
    ids = setup_site(client, world, link)
    lock(client, world)
    answer(link, ids["controller"])
    now = datetime.now(timezone.utc)
    gone = now - timedelta(minutes=10)
    link.store.seen(ids["controller"], gone, {})
    release(client, world, ids["side"])
    lk = shown(client, world)
    # Confirmed, but from before it went away: the door's page must not say more than that.
    assert [(d["door"], d["state"], d["offline_since"]) for d in lk["doors"]] == [("Front door", "done", gone.isoformat())]
    out = lk["released"][0]
    assert (out["state"], out["was_locked_down"], out["offline_since"]) == ("sent", True, gone.isoformat())
    # It expires on its way; nothing is sent while nobody is there, however long that is; and it goes out when the controller is back.
    db.execute(text("UPDATE link_command SET expires_at = now() - interval '1 minute' WHERE NOT done"))
    db.commit()
    assert shown(client, world)["released"][0]["state"] == "expired"
    assert route.resend(db, now) == 0 and route.resend(db, now + timedelta(days=2)) == 0
    db.expire_all()
    link.store.seen(ids["controller"], now, {})
    assert route.resend(db, now) == 1 and route.resend(db, now) == 0
    assert shown(client, world)["released"][0]["offline_since"] is None
    # It cannot be removed, or its controller taken away, before it has confirmed.
    h, base = auth("a-admin"), f"/tenants/{world.a}/sites/{world.a1}"
    client.put(f"{base}/groups/{ids['staff']}", headers=h, json={"name": "Staff", "rules": [{"doors": [ids["front"]], "schedule_id": ids["office"]}]})
    assert client.delete(f"{base}/doors/{ids['side']}", headers=h).json()["detail"]["code"] == "door_locked_down"
    assert answer(link, ids["controller"], ok=False) == [("lockdown_release", "door2")]                      # refused: sent again, with a growing wait
    assert shown(client, world)["released"][0]["state"] == "failed"
    assert route.resend(db, now) == 0 and route.resend(db, now + timedelta(seconds=40)) == 1
    # The lockdown ends meanwhile: the door that was released before still counts, until it confirms.
    end(client, world)
    db.execute(text("UPDATE link_command SET done = true, ok = true WHERE door = 'door1'"))
    db.execute(text("UPDATE link_command SET expires_at = now() - interval '1 minute' WHERE NOT done"))
    db.commit()
    assert (shown(client, world)["releasing"], [d["state"] for d in shown(client, world)["doors"]]) == (True, ["done"])
    db.expire_all()
    assert route.resend(db, datetime.now(timezone.utc)) == 1
    answer(link, ids["controller"])
    assert client.get(f"/tenants/{world.a}/lockdowns/active", headers=auth("a-viewer")).json() == []
    assert client.delete(f"{base}/doors/{ids['side']}", headers=h).status_code == 204


def test_a_door_put_back_before_it_heard_of_its_release_stays_locked_down(client, world, link):
    """Both orders wait for a controller that is away: only the newest goes out, or the door would open for a moment in the middle of an incident."""
    ids = setup_site(client, world, link)
    lock(client, world)
    answer(link, ids["controller"])
    release(client, world, ids["side"])
    lock(client, world, door_ids=[ids["side"]])
    assert answer(link, ids["controller"]) == [("lockdown", "door2")]
    assert [(d["door"], d["state"]) for d in shown(client, world)["doors"]] == [("Front door", "done"), ("Side door", "done")]


def test_a_door_that_left_the_lockdown_by_itself_is_told_and_not_locked_down_again(client, world, link, db):
    """At the controller's own page, or after a restart that forgot it: before, the app went on saying "Confirmed"."""
    from app import alerts
    from app.link.protocol import Event
    from app.routes import lockdown as route
    ids = setup_site(client, world, link)
    now = datetime.now(timezone.utc)
    link.store.seen(ids["controller"], now, {"clock_ahead_s": 20})

    def mode(seq, state, ago):
        """The door's mode, by the controller's clock, which is 20 seconds fast."""
        link.store.add_events(ids["controller"], [Event(seq=seq, occurred_at=now - ago + timedelta(seconds=20), topic="Door/State/DoorMode",
                                                        source={"DoorToken": "door2"}, data={"State": state})], now)

    def states():
        return {d["door"]: d["state"] for d in shown(client, world)["doors"]}
    lock(client, world)
    answer(link, ids["controller"])
    db.execute(text("UPDATE link_command SET created_at = now() - interval '20 minutes'"))
    db.commit()
    mode(1, "Locked", timedelta(minutes=30))                                     # from before the lockdown: its own event has not arrived yet
    assert states() == {"Front door": "done", "Side door": "done"}
    mode(2, "LockedDown", timedelta(minutes=19))
    mode(3, "Accessed", timedelta(seconds=20))                                   # an emergency opening: it locks down again
    assert states()["Side door"] == "done"
    mode(4, "Locked", timedelta(minutes=2))
    assert states() == {"Front door": "done", "Side door": "left"}
    assert route.resend(db, now) == 0                                             # somebody there may have needed to get out
    alerts.check(db, now)
    told = client.get(f"/tenants/{world.a}/alerts", headers=auth("a-op")).json()
    assert [a["title"] for a in told] == ["Not locked down any more: Side door"]
    assert [c["door_id"] for c in lock(client, world).json()["commands"]] == [ids["side"]]                   # and somebody can
    assert states()["Side door"] == "sent"


def test_an_unconfirmed_release_is_told(client, world, link, db):
    from app import alerts
    ids = setup_site(client, world, link)
    now = datetime.now(timezone.utc)
    link.store.seen(ids["controller"], now, {})
    lock(client, world)
    answer(link, ids["controller"])
    release(client, world, ids["side"])
    alerts.check(db, now + timedelta(seconds=30))
    told = lambda: client.get(f"/tenants/{world.a}/alerts", headers=auth("a-op")).json()  # noqa: E731
    assert told() == []
    link.store.seen(ids["controller"], now + timedelta(minutes=2), {})
    db.expire_all()
    alerts.check(db, now + timedelta(minutes=2))
    assert [a["title"] for a in told()] == ["Not released yet: Side door"] and "A Op took it out" in told()[0]["detail"] and "with a key" in told()[0]["detail"]
    answer(link, ids["controller"])
    alerts.check(db, now + timedelta(minutes=2))
    assert told() == []


def test_a_newer_lockdown_with_the_door_ends_the_wait_for_its_release(client, world, link, db):
    from app.routes import lockdown as route
    ids = setup_site(client, world, link)
    now = datetime.now(timezone.utc)
    link.store.seen(ids["controller"], now, {})
    lock(client, world)
    answer(link, ids["controller"])
    release(client, world, ids["side"])
    end(client, world)
    expire(db, *(c.id for c in link.store.due_commands(ids["controller"], now)))             # neither release arrived
    lock(client, world, door_ids=[ids["side"]])
    answer(link, ids["controller"])
    assert route.resend(db, now) == 1                                                         # only the front door's
    assert answer(link, ids["controller"]) == [("lockdown_release", "door1")]
    end(client, world)
    answer(link, ids["controller"])
    route.resend(db, now)
    assert client.get(f"/tenants/{world.a}/lockdowns/active", headers=auth("a-viewer")).json() == []
