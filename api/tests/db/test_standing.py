"""Door cards when somebody's PhotonID access changes (audit 2026-12-22, PID-12; ENT-A-9 of November): who left is suspended, who only lost the app is
asked about."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app import standing
from app.config import settings
from app.db import SystemSession
from app.models import AuditLog, Cardholder
from tests.db.conftest import auth, pull
from tests.db.test_routes import add_holder, setup_site

NOW = datetime.now(timezone.utc)


@pytest.fixture()
def op(client, world, link):
    """The operator of Cedar Works has a card at a1, published."""
    ids = setup_site(client, world, link)
    holder, card = add_holder(client, world, ids, name="Olga Op")
    r = client.patch(f"/tenants/{world.a}/cardholders/{holder}", headers=auth("a-admin"), json={"person_id": str(world.pid("a-op"))})
    assert r.status_code == 200, r.text
    client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=auth("a-admin"))
    return {**ids, "holder": holder, "card": card, "person": world.people["a-op"], "url": f"/tenants/{world.a}/cardholders/{holder}"}


def settle(fake, now=NOW, what=standing.settle):
    with SystemSession() as s:
        return what(s, fake.factory(), now)


def seen(client, op):
    v = client.get(op["url"], headers=auth("a-admin")).json()
    return v["suspended"], v["suspended_why"], v["access_lost_why"]


def works(link, op):
    return any(c["Enabled"] for c in link.store.latest(op["controller"])[1]["credentials"])


def lose(fake, op, world, everywhere=True):
    fake.revoke(op["person"], world.a)
    if everywhere:
        fake.remove_person(op["person"])
    assert pull(fake).ok


def test_losing_only_the_app_locks_nobody_out_and_the_admin_is_asked(client, world, fake, link, db, op):
    """Before, "person removed" in the feed suspended the card: an employee who lost a role in the app stood outside."""
    lose(fake, op, world)
    assert seen(client, op) == (False, None, "unknown") and works(link, op)
    fake.belongs[op["person"]] = {"organizations": [world.a]}                              # still in the team
    assert settle(fake) == 0
    assert seen(client, op) == (False, None, "app_only") and works(link, op)
    assert settle(fake, NOW + timedelta(hours=1)) == 0 and len(fake.standing_asked) == 1    # known: not asked again
    # Saving the person keeps the question open (and the link, though they have no access any more); keeping the cards answers it.
    r = client.patch(op["url"], headers=auth("a-admin"), json={"name": "Olga O.", "suspended": False, "person_id": op["person"]})
    assert r.status_code == 200 and r.json()["access_lost_why"] == "app_only" and r.json()["access_lost_at"]
    assert client.post(f"{op['url']}/keep", headers=auth("a-op")).status_code in (403, 404)
    assert client.post(f"{op['url']}/keep", headers=auth("a-admin")).json()["access_lost_why"] is None
    assert client.post(f"{op['url']}/keep", headers=auth("a-admin")).status_code == 200      # nothing to answer: nothing recorded
    actions = [a.action for a in db.execute(select(AuditLog).order_by(AuditLog.id)).scalars()]
    assert actions.count("cardholder.keep") == 1 and actions.count("cardholder.access_lost") == 1 and "cardholder.suspend" not in actions


def test_someone_who_left_is_taken_off_the_doors_at_once(client, world, fake, link, db, op):
    lose(fake, op, world)
    fake.belongs[op["person"]] = {"organizations": []}
    assert settle(fake) == 1
    assert seen(client, op) == (True, "left", None) and not works(link, op)
    entry = db.execute(select(AuditLog).where(AuditLog.action == "cardholder.suspend")).scalar_one()
    assert entry.actor_label == "PhotonID directory" and entry.detail["reason"] == "left the organization in PhotonID"
    # They come back: an admin lifts it, nothing lifts itself.
    fake.add_person("a-op", id=op["person"])
    fake.grant(op["person"], world.a, "operator")
    assert pull(fake).ok and seen(client, op)[0] is True
    assert client.patch(op["url"], headers=auth("a-admin"), json={"suspended": False}).json()["suspended_why"] is None


def test_an_admin_who_lifts_it_for_someone_who_left_is_not_overruled_the_next_day(client, world, fake, link, op):
    """The daily look suspended them again: a card an admin had put back stopped at some moment the day after, every day."""
    lose(fake, op, world)
    fake.belongs[op["person"]] = {"organizations": []}
    assert settle(fake) == 1
    # Suspended by an admin's hand meanwhile, or not changed at all: nothing is decided.
    assert client.patch(op["url"], headers=auth("a-admin"), json={"name": "Olga O."}).json()["suspended_why"] == "left"
    r = client.patch(op["url"], headers=auth("a-admin"), json={"suspended": False}).json()
    assert (r["suspended"], r["suspended_why"], r["access_lost_at"]) == (False, None, None)
    assert settle(fake, what=standing.daily) == 0 and settle(fake) == 0 and seen(client, op)[0] is False
    fake.add_person("a-op", id=op["person"], status="disabled")                              # their document comes again: no news
    assert pull(fake).ok and settle(fake) == 0 and seen(client, op)[0] is False
    # Back in the organization, and later gone again: that counts as for anybody.
    fake.belongs[op["person"]] = {"status": "active", "organizations": [world.a]}
    assert settle(fake, what=standing.daily) == 0 and seen(client, op) == (False, None, None)
    fake.belongs[op["person"]] = {"organizations": []}
    assert settle(fake, what=standing.daily) == 1 and seen(client, op) == (True, "left", None)


def test_lifting_it_for_someone_who_is_back_does_not_blind_us(client, world, fake, link, op):
    lose(fake, op, world)
    fake.belongs[op["person"]] = {"organizations": []}
    assert settle(fake) == 1
    fake.add_person("a-op", id=op["person"])
    fake.grant(op["person"], world.a, "operator")
    assert pull(fake).ok and client.patch(op["url"], headers=auth("a-admin"), json={"suspended": False}).status_code == 200
    lose(fake, op, world)
    assert seen(client, op) == (False, None, "unknown") and settle(fake) == 1 and seen(client, op) == (True, "left", None)


def test_leaving_one_organization_while_having_access_in_another(client, world, fake, link, op):
    """Before, no "person removed" came for this one, and the card went on opening the doors of the organization they had left."""
    fake.grant(op["person"], world.b, "viewer")
    assert pull(fake).ok
    lose(fake, op, world, everywhere=False)
    fake.belongs[op["person"]] = {"organizations": [world.b]}
    assert settle(fake) == 1 and seen(client, op) == (True, "left", None) and not works(link, op)


def test_a_disabled_person_and_one_the_directory_forgot(client, world, fake, link, op):
    fake.add_person("a-op", id=op["person"], status="disabled")
    assert pull(fake).ok and seen(client, op)[2] == "unknown"
    fake.belongs[op["person"]] = {"status": "disabled", "organizations": [world.a]}
    assert settle(fake) == 1 and seen(client, op) == (True, "left", None)


def test_access_that_comes_back_before_anyone_answered(client, world, fake, op):
    lose(fake, op, world)
    fake.add_person("a-op", id=op["person"])
    fake.grant(op["person"], world.a, "operator")
    assert pull(fake).ok
    assert seen(client, op) == (False, None, None) and settle(fake) == 0 and fake.standing_asked == []


def test_no_answer_changes_nothing_and_is_asked_again(client, world, fake, link, op):
    lose(fake, op, world)
    for broken in ("old", "down", 503):
        fake.belongs, fake.down, fake.fail_with = (None if broken == "old" else {}), broken == "down", broken if broken == 503 else None
        with SystemSession() as s:
            s.execute(text("UPDATE cardholder SET access_asked_at = NULL"))
            s.commit()
        assert settle(fake) == 0 and seen(client, op) == (False, None, "unknown") and works(link, op)
    fake.fail_with, fake.belongs = None, {op["person"]: {"organizations": []}}
    assert settle(fake, NOW + timedelta(minutes=4)) == 0                                     # not every 15 seconds
    assert settle(fake, NOW + timedelta(minutes=6)) == 1


def test_the_other_setting_suspends_whoever_lost_the_app_too(client, world, fake, link, op, monkeypatch):
    monkeypatch.setattr(settings, "lost_access", "suspend")
    lose(fake, op, world)
    fake.belongs[op["person"]] = {"organizations": [world.a]}
    assert settle(fake) == 1 and seen(client, op) == (True, "app_access", None) and not works(link, op)


def test_an_organization_that_switched_entry_off_is_not_asked_about(client, world, fake, link, db, op):
    """Everybody's access ends then, and the directory's answer does not list the organization: that is not everybody leaving."""
    fake.unentitle(world.a)
    assert pull(fake).ok
    assert settle(fake) == 0 and settle(fake, what=standing.daily) == 0 and fake.standing_asked == []
    db.expire_all()
    assert db.get(Cardholder, uuid.UUID(op["holder"])).suspended is False


def test_once_a_day_everybody_is_asked_about_and_an_unlikely_answer_is_not_believed(client, world, fake, link, op, caplog):
    lose(fake, op, world)
    fake.belongs[op["person"]] = {"organizations": [world.a]}
    settle(fake)
    assert settle(fake, what=standing.daily) == 0 and seen(client, op)[2] == "app_only"       # still there: the question stays as it is
    fake.belongs[op["person"]] = {"organizations": []}                                       # left later: the feed has nothing to say about them
    assert settle(fake, what=standing.daily) == 1 and seen(client, op) == (True, "left", None)
    people = [fake.add_person(f"p{n}", name=f"P {n}") for n in range(120)]
    for p in people:
        fake.grant(p, world.a, "door_user")
    assert pull(fake).ok
    with SystemSession() as s:
        for n, p in enumerate(people):
            s.add(Cardholder(id=uuid.uuid4(), tenant_id=uuid.UUID(world.a), name=f"P {n}", person_id=uuid.UUID(p)))
        s.commit()
    fake.standing_asked.clear()
    assert settle(fake, what=standing.daily) == 0 and [len(a) for a in fake.standing_asked] == [100, 20]
    fake.belongs = {p: {"organizations": []} for p in people}                                # a directory put back from an old backup, perhaps
    assert settle(fake, what=standing.daily) == 0 and "not believed" in caplog.text
    fake.belongs = {p: {"organizations": []} for p in people[:4]}                            # a few in one day do happen
    assert settle(fake, what=standing.daily) == 4


def test_the_settings_are_checked():
    from app.config import Settings
    assert Settings().lost_access == "ask" and Settings().production_safe() is None
    assert "LOST_ACCESS" in Settings(lost_access="maybe").production_safe()


def test_linking_someone_else_asks_nothing_about_the_one_before(client, world, fake, op):
    lose(fake, op, world)
    r = client.patch(op["url"], headers=auth("a-admin"), json={"person_id": str(world.pid("a-viewer"))})
    assert r.status_code == 200 and r.json()["access_lost_at"] is None
