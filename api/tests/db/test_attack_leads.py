"""The leads of the attack test of 2026-12-23 that turned out to be real: passes of a host who left, null in a partial change, refused remote actions in
the audit trail, a command for somebody else's controller. And what the installer test switch does, which waits for a decision."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import insert, select
from sqlalchemy.exc import DBAPIError, ProgrammingError

from app import standing, worker
from app.db import SystemSession
from app.models import AuditLog, LinkCommand, SettingsVersion, VisitorPass
from app.routes import common
from tests.db.conftest import as_person, auth, pull
from tests.db.test_passes import issue, latest, mailer, publish, visitors_group  # noqa: F401 - mailer is a fixture
from tests.db.test_rls_entry import data  # noqa: F401 - a fixture
from tests.db.test_routes import add_holder, setup_site

NOW = datetime.now(timezone.utc)


def audited(db, action):
    db.rollback()
    return db.execute(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).scalars().all()


# ---- a visitor's pass goes with its host ----


@pytest.fixture()
def host(client, world, link, mailer):  # noqa: F811
    """The operator made one pass for today and one for next month; the owner made one too."""
    ids = setup_site(client, world, link)
    group = visitors_group(client, world, ids)
    publish(client, world)
    made = [issue(client, world, group, visitor_name=n, hours=h).json() for n, h in (("Today", (0, 8)), ("Next month", (720, 760)))]
    others = issue(client, world, group, who="a-owner", visitor_name="Other").json()
    return {**ids, "group": group, "made": made, "others": others, "person": world.people["a-op"]}


def pins(link, ids):
    """The PINs that are on at the controller."""
    return {d["Value"] for c in latest(link, ids)["credentials"] if c["Enabled"] for d in c["IdData"] if d["Name"] == "PIN"}


def ask(fake, now=NOW):
    with SystemSession() as s:
        return standing.hosts(s, fake.factory(), now)


def lose(fake, host, world):
    fake.revoke(host["person"], world.a)
    fake.remove_person(host["person"])
    assert pull(fake).ok


def test_a_host_who_left_takes_their_passes_with_them(client, world, fake, link, db, host):
    """An operator could make themself a pass for next month and walk in with it after they were let go, though their own card had stopped."""
    mine, other = {p["pin"] for p in host["made"]}, host["others"]["pin"]
    assert pins(link, host) == mine | {other} and ask(fake) == 0 and fake.standing_asked == []         # everybody has access: nobody is asked about
    lose(fake, host, world)
    fake.belongs[host["person"]] = {"organizations": []}
    assert ask(fake) == 2 and pins(link, host) == {other}
    rows = db.execute(select(VisitorPass).where(VisitorPass.revoked_at.is_not(None))).scalars().all()
    assert {p.visitor_name for p in rows} == {"Today", "Next month"} and {p.revoked_by_label for p in rows} == {"PhotonID directory"}
    entries = audited(db, "pass.revoke")
    assert [e.detail["reason"] for e in entries] == [standing.HOST_LEFT] * 2 and entries[0].actor_person_id is None and entries[0].detail["doors"] == "sent"
    page = client.get("/passes/v1/" + host["made"][0]["link"].rsplit("/", 1)[1]).json()
    assert page["state"] == "revoked" and page["pin"] is None
    assert ask(fake) == 0 and len(fake.standing_asked) == 1                                            # nothing left to ask about


def test_a_host_who_only_lost_the_app_leaves_their_passes(client, world, fake, link, db, host):
    before = pins(link, host)
    lose(fake, host, world)
    for answer in ({"organizations": [world.a]}, None):                                                # still in the team; no answer at all
        if answer is None:
            fake.fail_with = 503
        else:
            fake.belongs[host["person"]] = answer
        assert ask(fake) == 0 and pins(link, host) == before
    fake.fail_with = None
    fake.belongs[host["person"]] = {"status": "disabled", "organizations": [world.a]}
    assert ask(fake, NOW + timedelta(days=400)) == 0                                                   # over long ago: not asked about
    assert ask(fake) == 2                                                                              # disabled: as if they had left


def test_the_worker_looks_after_the_hosts(world, fake, host, monkeypatch, db, caplog):
    monkeypatch.setattr(worker, "get_directory", lambda: fake.factory())
    lose(fake, host, world)
    fake.belongs[host["person"]] = {"organizations": []}
    state = {}
    worker.tick(state, lambda: 1000.0)
    assert state["hosts"] == 1000.0 and "ended 2 visitors' pass(es)" in caplog.text and len(audited(db, "pass.revoke")) == 2
    asked = len(fake.standing_asked)
    worker.tick(state, lambda: 1001.0)
    assert len(fake.standing_asked) == asked


# ---- the person behind a pass, changed by hand on the People page ----


def by_hand(client, world, name="Today"):
    """The cardholder that a visitor's pass is, as an admin finds it among the people, with its cards' address."""
    h = next(x for x in client.get(f"/tenants/{world.a}/cardholders", headers=auth("a-admin")).json() if x["name"] == name)
    return f"/tenants/{world.a}/cardholders/{h['id']}"


@pytest.mark.parametrize("again", [False, True], ids=["pass newer than the publish", "published again since"])
@pytest.mark.parametrize("how", ["remove", "suspend", "cards", "group"])
def test_a_visitor_taken_off_by_hand_is_off_the_doors(client, world, link, db, host, how, again):
    """It was taken off the list, the page said that the doors were up to date, and the PIN went on opening the door."""
    if again:
        publish(client, world)
    url, admin, gone = by_hand(client, world), auth("a-admin"), host["made"][0]["pin"]
    link.store.set_applied(host["controller"], link.store.latest(host["controller"])[0], "")
    assert gone in pins(link, host) and client.get(url, headers=admin).json()["doors"] == "current"
    if how == "remove":
        assert client.delete(url, headers=admin).status_code == 204
    elif how == "suspend":
        assert client.patch(url, headers=admin, json={"suspended": True}).json()["doors"] == "updating"
    elif how == "cards":
        for c in client.get(f"{url}/credentials", headers=admin).json():
            assert client.delete(f"{url}/credentials/{c['id']}", headers=admin).status_code == 204
    else:
        assert client.put(f"{url}/groups", headers=admin, json={"group_ids": []}).status_code == 200
    assert pins(link, host) == {host["made"][1]["pin"], host["others"]["pin"]}
    state = {p["visitor_name"]: (p["state"], p["revoked_by"]) for p in client.get(f"/tenants/{world.a}/sites/{world.a1}/passes", headers=admin).json()}
    assert state["Today"] == (("revoked", "A Admin") if how in ("remove", "group") else ("active", None)) and state["Other"][0] == "active"
    assert len(audited(db, "pass.revoke")) == (how in ("remove", "group"))


def test_a_removed_visitor_does_not_stop_the_other_removals(client, world, fake, link, db, host):
    """The worst of it: from then on nothing that was taken away at the site reached its doors, until the pass was over."""
    holder, _ = add_holder(client, world, host, name="Bob")
    publish(client, world)
    assert client.delete(by_hand(client, world), headers=auth("a-admin")).status_code == 204
    assert any(c["Enabled"] and c["IdData"][0]["Name"] != "PIN" for c in latest(link, host)["credentials"])
    assert client.patch(f"/tenants/{world.a}/cardholders/{holder}", headers=auth("a-admin"), json={"suspended": True}).status_code == 200
    assert not [u for u in latest(link, host)["credentials"] if u["Enabled"] and holder in str(u)]
    lose(fake, host, world)
    fake.belongs[host["person"]] = {"organizations": []}
    assert ask(fake) == 1 and pins(link, host) == {host["others"]["pin"]}
    assert issue(client, world, host["group"], who="a-owner", visitor_name="New").status_code == 201


def test_a_pass_whose_person_is_gone_already(client, world, fake, link, db, host):
    """Removed by the version before: the site's doors take settings again, and the pass can be ended."""
    from sqlalchemy import delete
    from app.models import Cardholder, CardholderGroup, Credential
    p = db.execute(select(VisitorPass).where(VisitorPass.visitor_name == "Today")).scalar_one()
    for m, col in ((Credential, Credential.cardholder_id), (CardholderGroup, CardholderGroup.cardholder_id), (Cardholder, Cardholder.id)):
        db.execute(delete(m).where(col == p.cardholder_id))
    db.commit()
    r = client.post(f"/tenants/{world.a}/sites/{world.a1}/passes/{p.id}/revoke", headers=auth("a-op"))
    assert r.status_code == 200 and r.json()["doors"] == "sent" and host["made"][0]["pin"] not in pins(link, host)


# ---- null in a partial change ----


def test_null_for_what_cannot_be_empty_is_refused_and_not_a_server_error(client, world, link, db):
    ids = setup_site(client, world, link)
    holder, card = add_holder(client, world, ids)
    urls = {f"/tenants/{world.a}/cardholders/{holder}": ("name", "email", "suspended"),
            f"/tenants/{world.a}/cardholders/{holder}/credentials/{card}": ("enabled",),
            f"/tenants/{world.a}/sites/{world.a1}/doors/{ids['front']}": ("name", "access_time_s", "open_too_long_s", "pre_alarm_s")}
    for url, fields in urls.items():
        for f in fields:
            r = client.patch(url, headers=auth("a-admin"), json={f: None})
            assert r.status_code == 422 and r.json()["detail"] == {"code": "invalid", "detail": f"{f} cannot be empty"}, (url, f, r.text)
    # What may be empty still may.
    assert client.patch(f"/tenants/{world.a}/cardholders/{holder}", headers=auth("a-admin"),
                        json={"ref": None, "person_id": None, "valid_from": None, "valid_to": None}).status_code == 200
    assert client.patch(f"/tenants/{world.a}/sites/{world.a1}/doors/{ids['front']}", headers=auth("a-admin"), json={"unlock_schedule_id": None}).status_code == 200


# ---- refused remote actions ----


def test_a_refused_door_action_is_in_the_audit_trail(client, world, link, db):
    ids = setup_site(client, world, link)
    door = f"/tenants/{world.a}/doors/{ids['front']}/action"
    assert client.post(door, headers=auth("a-viewer"), json={"action": "unlock"}).status_code == 403
    entry, = audited(db, "door.unlock_refused")
    assert (entry.actor_label, str(entry.site_id), entry.target_id, entry.detail) == ("A Viewer", world.a1, ids["front"], {"why": "not_allowed"})
    assert client.post(f"/tenants/{world.a}/sites/{world.a1}/lockdown", headers=auth("a-op"), json={"on": True, "reason": "drill"}).status_code == 202
    assert client.post(door, headers=auth("a-op"), json={"action": "access", "override_lockdown": True}).status_code == 409
    assert audited(db, "door.access_refused")[0].detail == {"why": "locked_down", "override_lockdown": True}
    # Not for somebody who cannot reach the door at all (they get "not found"), and not for one that worked.
    for who in ("b-owner", "a-viewer-s2", "stranger"):
        assert client.post(door, headers=auth(who), json={"action": "access"}).status_code in (403, 404)
    assert client.post(door, headers=auth("a-owner"), json={"action": "access", "override_lockdown": True}).status_code == 202
    assert len(audited(db, "door.access_refused")) == 1


def test_a_refused_lockdown_is_in_the_audit_trail_with_why(client, world, link, db):
    setup_site(client, world, link, commissioned=False)
    url = f"/tenants/{world.a}/sites/{world.a1}/lockdown"
    assert client.post(url, headers=auth("a-viewer"), json={"on": True, "reason": "a joke"}).status_code == 403
    assert client.post(url, headers=auth("a-op"), json={"on": True, "reason": "someone with a knife"}).status_code == 409         # nobody could leave
    assert client.post(url, headers=auth("a-op"), json={"on": False, "reason": "over"}).status_code == 409
    started, ended = audited(db, "site.lockdown_refused"), audited(db, "site.lockdown_end_refused")
    assert [(e.actor_label, e.detail) for e in started] == [
        ("A Viewer", {"why": "not_allowed", "reason": "a joke"}), ("A Op", {"why": "cannot_lock_down", "reason": "someone with a knife"})]
    assert ended[0].detail == {"why": "not_locked_down", "reason": "over"}
    assert client.post(url, headers=auth("b-owner"), json={"on": True, "reason": "x"}).status_code == 404
    assert len(audited(db, "site.lockdown_refused")) == 2


def test_nobody_buries_the_audit_trail_in_refusals(client, world, link, db, monkeypatch):
    ids = setup_site(client, world, link)
    monkeypatch.setattr(common.refusal_throttle, "limit", 3)
    for _ in range(5):
        assert client.post(f"/tenants/{world.a}/doors/{ids['front']}/action", headers=auth("a-viewer"), json={}).status_code == 403
    assert len(audited(db, "door.access_refused")) == 3


# ---- a command for somebody else's controller ----


def test_a_command_or_settings_only_for_a_controller_of_that_site(world, data, db):  # noqa: F811
    """No route lets anybody choose the controller. Were one to forget, the link would hand the command, or the settings, to another customer's door."""
    from app.models import Controller
    foreign = Controller(id=uuid.uuid4(), key_id=uuid.uuid4().hex[:16], public_key=b"k" * 32, state="claimed", tenant_id=uuid.UUID(world.b), site_id=uuid.UUID(world.b1))
    db.add(foreign)
    db.commit()
    a, a1, a2 = uuid.UUID(world.a), uuid.UUID(world.a1), uuid.UUID(world.a2)
    me = world.pid("a-owner")

    def command(controller, tenant=a, site=a1):
        return insert(LinkCommand).values(id=uuid.uuid4().hex[:20], tenant_id=tenant, site_id=site, controller_id=controller, kind="access", door="door1",
                                          actor_person_id=me, expires_at=NOW + timedelta(seconds=15))

    def settings(controller, tenant=a, site=a1):
        return insert(SettingsVersion).values(controller_id=controller, version=1, tenant_id=tenant, site_id=site, document={}, created_by=me)

    for row in (command, settings):
        with as_person(me) as s:
            s.execute(row(data["main"][0]))
            s.commit()
        for wrong in (row(foreign.id), row(data["annex"][0]), row(data["annex"][0], site=a2, tenant=uuid.UUID(world.b))):
            with as_person(me) as s, pytest.raises((ProgrammingError, DBAPIError)):
                s.execute(wrong)


# ---- the installer test switch: how it is today (a question for Connor) ----


def test_the_installer_test_switch_is_named_in_the_audit_trail(client, world, link, db):
    """Any admin can make any group, everybody in it included, an installer test group: its cards then open doors that nobody signed off. Who did it is on
    record; whether the switch needs a limit is open (ARCHITECTURE decision 27 says who gets in, not who may say so)."""
    ids = setup_site(client, world, link, commissioned=False)
    add_holder(client, world, ids)
    publish(client, world)
    assert latest(link, ids)["credentials"] == []
    url = f"/tenants/{world.a}/sites/{world.a1}/groups/{ids['staff']}"
    rules = [{"doors": [ids["front"]], "schedule_id": None}]
    assert client.put(url, headers=auth("a-admin"), json={"name": "Staff", "rules": rules, "installer_test": True}).status_code == 200
    publish(client, world)
    assert len(latest(link, ids)["credentials"]) == 1                                                  # Alice, an ordinary member of the staff
    entry = audited(db, "group.change")[-1]
    assert entry.actor_label == "A Admin" and entry.detail == {"name": "Staff", "for_visitors": False, "installer_test": True}
