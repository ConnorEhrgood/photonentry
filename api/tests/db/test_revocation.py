"""Taking access away reaches the doors without a publish (audit 2026-11-17, ENT-A-2, ENT-A-6, ENT-A-8): only the removal goes out, never an
admin's other drafts, and the app says whether the doors have it yet."""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app import publishing, revocation
from app.db import SystemSession
from app.models import Cardholder, Controller, PendingRepublish, SitePublication
from tests.db.conftest import auth
from tests.db.test_routes import INVENTORY, add_holder, setup_site

NOW = datetime.now(timezone.utc)


@pytest.fixture()
def site(client, world, link):
    """Site a1 published with Alice (a card and a PIN, Staff) and Bob (a card, Staff)."""
    ids = setup_site(client, world, link)
    alice, card = add_holder(client, world, ids)
    pin = client.post(f"/tenants/{world.a}/cardholders/{alice}/credentials", headers=auth("a-admin"), json={"kind": "pin", "pin": "482190"}).json()
    bob, bob_card = add_holder(client, world, ids, name="Bob Jones", number=20001)
    assert client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=auth("a-admin")).status_code == 200
    return {**ids, "alice": alice, "card": card, "pin": pin["id"], "bob": bob, "bob_card": bob_card}


def creds(link, ids):
    return {c["token"][5:]: c for c in link.store.latest(ids["controller"])[1]["credentials"]}


def version(link, ids):
    return link.store.latest(ids["controller"])[0]


def applied(ids, v):
    with SystemSession() as s:
        s.execute(text("UPDATE controller SET applied_version = :v WHERE id = :c"), {"v": v, "c": ids["controller"]})
        s.commit()


def test_a_suspension_reaches_the_doors_at_once_and_the_app_says_when(client, world, link, site):
    base, h = f"/tenants/{world.a}/cardholders", auth("a-admin")
    v = version(link, site)
    applied(site, v)
    assert client.get(f"{base}/{site['alice']}", headers=h).json()["doors"] == "current"
    r = client.patch(f"{base}/{site['alice']}", headers=h, json={"suspended": True})
    assert r.status_code == 200 and r.json()["doors"] == "updating"                     # stored, not applied yet
    assert version(link, site) == v + 1
    assert not creds(link, site)[site["card"]]["Enabled"] and not creds(link, site)[site["pin"]]["Enabled"]
    assert creds(link, site)[site["bob_card"]]["Enabled"]
    assert {c["name"]: c["doors"] for c in client.get(base, headers=h).json()}["Alice Smith"] == "updating"
    applied(site, v + 1)
    assert client.get(f"{base}/{site['alice']}", headers=h).json()["doors"] == "current"
    # Lifting the suspension is a change like any other: it waits for a publish.
    client.patch(f"{base}/{site['alice']}", headers=h, json={"suspended": False})
    assert version(link, site) == v + 1 and not creds(link, site)[site["card"]]["Enabled"]
    assert client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=h).status_code == 200
    assert creds(link, site)[site["card"]]["Enabled"]


def test_revoked_and_turned_off_cards_and_pins_go_and_drafts_stay_behind(client, world, link, site):
    base, h = f"/tenants/{world.a}/cardholders", auth("a-admin")
    # Drafts: a new PIN for Bob and a new group rule; neither may go out with a removal.
    draft = client.post(f"{base}/{site['bob']}/credentials", headers=h, json={"kind": "pin", "pin": "771234"}).json()["id"]
    assert client.delete(f"{base}/{site['alice']}/credentials/{site['pin']}", headers=h).status_code == 204
    got = creds(link, site)
    assert site["pin"] not in got and site["card"] in got and draft not in got
    assert client.patch(f"{base}/{site['alice']}/credentials/{site['card']}", headers=h, json={"enabled": False}).status_code == 200
    assert not creds(link, site)[site["card"]]["Enabled"]
    client.patch(f"{base}/{site['alice']}/credentials/{site['card']}", headers=h, json={"enabled": True})
    assert not creds(link, site)[site["card"]]["Enabled"]                               # turning it back on waits for a publish
    assert draft not in creds(link, site)


def test_shorter_validity_goes_out_and_longer_does_not(client, world, link, site):
    base, h = f"/tenants/{world.a}/cardholders", auth("a-admin")
    soon = (NOW + timedelta(days=1)).replace(microsecond=0)
    client.patch(f"{base}/{site['alice']}", headers=h, json={"valid_to": soon.isoformat(), "valid_from": (NOW - timedelta(days=1)).isoformat()})
    assert creds(link, site)[site["card"]]["ValidTo"].startswith(soon.strftime("%Y-%m-%dT%H:%M:%S"))
    client.patch(f"{base}/{site['alice']}", headers=h, json={"valid_to": (NOW + timedelta(days=30)).isoformat()})
    assert creds(link, site)[site["card"]]["ValidTo"].startswith(soon.strftime("%Y-%m-%dT%H:%M:%S"))
    later = (NOW + timedelta(hours=2)).replace(microsecond=0)
    client.patch(f"{base}/{site['alice']}/credentials/{site['pin']}", headers=h, json={"valid_from": later.isoformat(), "valid_to": soon.isoformat()})
    assert creds(link, site)[site["pin"]]["ValidFrom"].startswith(later.strftime("%Y-%m-%dT%H:%M:%S"))


def test_leaving_a_group_and_removal_take_the_person_off_the_controller(client, world, link, site):
    base, h = f"/tenants/{world.a}/cardholders", auth("a-admin")
    assert client.put(f"{base}/{site['alice']}/groups", headers=h, json={"group_ids": []}).json()["doors"] == "updating"
    users = {u["token"] for u in link.store.latest(site["controller"])[1]["users"]}
    assert f"pe-u-{site['alice']}" not in users and f"pe-u-{site['bob']}" in users
    assert client.delete(f"{base}/{site['bob']}", headers=h).status_code == 204
    assert link.store.latest(site["controller"])[1]["users"] == []


def test_a_site_that_cannot_take_settings_waits_and_the_worker_sends_them(client, world, link, site, db):
    base, h = f"/tenants/{world.a}/cardholders", auth("a-admin")
    from app.link.protocol import Inventory, InventoryDoor
    link.store.set_inventory(site["controller"], Inventory(doors=[InventoryDoor(token="door1", access_points=["ap1in"])]))
    v = version(link, site)
    assert client.patch(f"{base}/{site['alice']}", headers=h, json={"suspended": True}).json()["doors"] == "waiting"
    assert version(link, site) == v
    assert db.get(PendingRepublish, uuid.UUID(world.a1)).error
    with SystemSession() as s:
        assert revocation.retry_pending(s, NOW) == 0
    link.store.set_inventory(site["controller"], INVENTORY)
    with SystemSession() as s:
        assert revocation.retry_pending(s, NOW) == 1
    assert not creds(link, site)[site["card"]]["Enabled"]
    assert client.get(f"{base}/{site['alice']}", headers=h).json()["doors"] == "updating"


def test_an_admins_publish_clears_what_was_waiting(client, world, link, site, db):
    with SystemSession() as s:
        s.add(PendingRepublish(site_id=uuid.UUID(world.a1), tenant_id=uuid.UUID(world.a), error="x"))
        s.commit()
    assert client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=auth("a-admin")).status_code == 200
    with SystemSession() as s:
        assert s.get(PendingRepublish, uuid.UUID(world.a1)) is None


def test_the_worker_retries_forget_sites_that_are_gone(world, db):
    with SystemSession() as s:
        s.add(PendingRepublish(site_id=uuid.uuid4(), tenant_id=uuid.UUID(world.a), error="x"))
        s.add(PendingRepublish(site_id=uuid.UUID(world.a2), tenant_id=uuid.UUID(world.a), error="x"))     # never published
        s.commit()
        assert revocation.retry_pending(s, NOW) == 0
        assert s.execute(select(PendingRepublish)).first() is None


def test_the_sweep_finds_a_removal_that_never_went_out(client, world, link, site):
    v = version(link, site)
    with SystemSession() as s:                               # as if the API had stopped between its commit and the republish
        s.get(Cardholder, uuid.UUID(site["alice"])).suspended = True
        s.commit()
        assert revocation.sweep(s, NOW) == 1
        assert revocation.sweep(s, NOW) == 0                 # and once only
    assert version(link, site) == v + 1 and not creds(link, site)[site["card"]]["Enabled"]


def test_passes_are_left_to_their_own_rules_and_a_site_that_does_not_carry_the_person_is_untouched(client, world, link, site):
    with SystemSession() as s:
        snap = s.get(SitePublication, uuid.UUID(world.a1))
        doc = dict(snap.document)
        assert revocation.reduce_document(s, uuid.UUID(world.a1), doc, {uuid.uuid4()}) == doc
        assert revocation.take_away(s, uuid.UUID(world.a), [uuid.uuid4()], None, NOW) == {}
        assert revocation.apply_site(s, uuid.uuid4(), None, None, NOW) is None
        from app.models import VisitorPass
        s.add(VisitorPass(id=uuid.uuid4(), tenant_id=uuid.UUID(world.a), site_id=uuid.UUID(world.a1), cardholder_id=uuid.UUID(site["alice"]),
                          group_id=uuid.UUID(site["staff"]), visitor_name="V", host_person_id=uuid.uuid4(), host_label="H", valid_from=NOW,
                          valid_to=NOW + timedelta(hours=1), token_hash=uuid.uuid4().hex, token_sealed="x"))
        s.get(Cardholder, uuid.UUID(site["alice"])).suspended = True
        s.flush()
        assert revocation.reduce_document(s, uuid.UUID(world.a1), doc, None) == doc
        s.rollback()


def test_the_time_rules_and_the_worst_state():
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t1 = t0 + timedelta(days=1)
    assert revocation._later(None, None) is None and revocation._later("x", None) == "x"
    assert revocation._later(None, t0) == t0.isoformat() and revocation._later(t0.isoformat(), t1) == t1.isoformat()
    assert revocation._later(t1.isoformat(), t0) == t1.isoformat()
    assert revocation._earlier(None, t0) == t0.isoformat() and revocation._earlier(t1.isoformat(), t0) == t0.isoformat()
    assert revocation._earlier(t0.isoformat(), t1) == t0.isoformat() and revocation._earlier(t0, None) == t0
    assert revocation.worst([]) == "current" and revocation.worst(["current", "waiting", "updating"]) == "waiting"
    assert revocation.site_state(None, []) == {}


def test_one_writer_of_a_sites_settings_at_a_time(world):
    """ENT-A-6: a pass, a sign-off or a removal waits for an admin's publish of the same site (and the reverse), never stores older settings."""
    site = uuid.UUID(world.a1)
    held, other = threading.Event(), {}
    with SystemSession() as a:
        publishing.lock_site(a, site)
        publishing.lock_site(a, site)                        # the same transaction may take it again

        def second():
            with SystemSession() as b:
                other["free"] = b.execute(text("SELECT pg_try_advisory_xact_lock(hashtext('publish:' || :s))"), {"s": str(site)}).scalar()
                held.set()
        t = threading.Thread(target=second)
        t.start()
        held.wait(5)
        t.join(5)
        assert other["free"] is False
        a.rollback()
    with SystemSession() as b:
        assert b.execute(text("SELECT pg_try_advisory_xact_lock(hashtext('publish:' || :s))"), {"s": str(site)}).scalar() is True


def test_the_controllers_that_count(world, client, link, site, db):
    with SystemSession() as s:
        s.execute(text("UPDATE controller SET state = 'disabled' WHERE id = :c"), {"c": site["controller"]})
        s.commit()
        assert revocation.site_state(s, [uuid.UUID(world.a1)]) == {uuid.UUID(world.a1): "current"}   # a disabled controller is not waited for
        assert s.get(Controller, uuid.UUID(site["controller"])).applied_version == 0
