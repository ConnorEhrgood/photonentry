"""What the bulk import tells about people at sites the admin cannot see, and what it counts (attack test of 2026-12-23, ENT-ATK-1).

A site-limited admin (a-admin-s1, admin of a1 only) imports cardholders. The
import's planning phase reads the set of existing credential fingerprints
(`known_prints`) as the app role, so row-level security hides credentials the
admin cannot see at their own site. A PIN/card that exists only at another
site therefore passes the planning phase as "free", and the real insert then
hits the organization-wide unique constraint uq_credential_fingerprint.

Secure behaviour: that collision is reported like any other clash ("already
belongs to someone"), audited and counted against the ENT-A-3 clash throttle,
and never a 500. A 500 (and no clash row) turns the import into an uncounted,
cross-site credential oracle.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select, text

from app.db import SessionLocal
from app.models import AuditLog
from app.routes import cardholders as route
from tests.db.conftest import auth
from tests.db.test_routes import setup_site


@pytest.fixture(autouse=True)
def fresh():
    route.clash_throttle.hits.clear()
    yield
    route.clash_throttle.hits.clear()


def _plant_pin_at_a2(client, world, link):
    """A cardholder with PIN 482190 that a site-limited a1 admin cannot see."""
    h = auth("a-owner")
    ids = setup_site(client, world, link, who="a-owner", site=world.a2, code="WXYZ-5678")
    holder = client.post(f"/tenants/{world.a}/cardholders", headers=h, json={"name": "Annex Only"}).json()
    client.put(f"/tenants/{world.a}/cardholders/{holder['id']}/groups", headers=h,
               json={"group_ids": [ids["staff"]]})
    r = client.post(f"/tenants/{world.a}/cardholders/{holder['id']}/credentials", headers=h,
                    json={"kind": "pin", "pin": "482190"})
    assert r.status_code == 201, r.text


def test_site_limited_admin_import_does_not_500_or_oracle_cross_site_pins(client, world, link, db):
    _plant_pin_at_a2(client, world, link)
    # a-admin-s1 is admin of a1 only; import a row whose PIN 482190 exists only at a2.
    url, h = f"/tenants/{world.a}/cardholders/import", auth("a-admin-s1")
    body = {"site_id": world.a1, "csv": "name,pin\nMallory,482190\n", "dry_run": False}
    r = client.post(url, headers=h, json=body)

    # Must not be an unhandled server error (the oracle).
    assert r.status_code != 500, "import of a cross-site PIN raised an unhandled 500 (credential oracle)"
    # Must be reported as a clash and counted, exactly like the whole-org admin case.
    assert r.status_code in (409, 422), r.text
    clashes = db.execute(select(AuditLog).where(AuditLog.action == "credential.clash")).scalars().all()
    assert len(clashes) == 1, "a cross-site PIN clash was not audited/counted"


def test_site_limited_admin_import_does_not_500_on_a_cross_site_ref(client, world, link, db):
    """A cardholder reference held only at another site must not 500 the import (uq_cardholder_ref is organization-wide)."""
    h = auth("a-owner")
    ids = setup_site(client, world, link, who="a-owner", site=world.a2, code="WXYZ-5678")
    holder = client.post(f"/tenants/{world.a}/cardholders", headers=h, json={"name": "Annex", "ref": "EMP-42"}).json()
    client.put(f"/tenants/{world.a}/cardholders/{holder['id']}/groups", headers=h, json={"group_ids": [ids["staff"]]})

    url = f"/tenants/{world.a}/cardholders/import"
    body = {"site_id": world.a1, "csv": "name,ref\nMallory,EMP-42\n", "dry_run": False}
    r = client.post(url, headers=auth("a-admin-s1"), json=body)
    assert r.status_code != 500, "import of a cross-site ref raised an unhandled 500"
    assert r.status_code in (409, 422), r.text


def clashes(db):
    return db.execute(select(AuditLog).where(AuditLog.action == "credential.clash")).scalars().all()


def hits(world, who="a-admin-s1"):
    return len(route.clash_throttle.hits.get(str(world.pid(who)), ()))


def send(client, world, csv, who="a-admin-s1", dry_run=False):
    return client.post(f"/tenants/{world.a}/cardholders/import", headers=auth(who), json={"site_id": world.a1, "csv": csv, "dry_run": dry_run})


def people(client, world):
    return [h["name"] for h in client.get(f"/tenants/{world.a}/cardholders", headers=auth("a-owner")).json()]


def _plant_ref_at_a2(client, world, link):
    ids = setup_site(client, world, link, who="a-owner", site=world.a2, code="WXYZ-5678")
    holder = client.post(f"/tenants/{world.a}/cardholders", headers=auth("a-owner"), json={"name": "Annex", "ref": "EMP-42"}).json()
    client.put(f"/tenants/{world.a}/cardholders/{holder['id']}/groups", headers=auth("a-owner"), json={"group_ids": [ids["staff"]]})


PIN_TAKEN = ("A PIN in this file already belongs to someone at a site you cannot see, and we do not say which. Leave the pin column empty, and give each person a "
             "PIN on their own page (Suggest one)")


def test_a_card_or_pin_of_another_site_is_one_counted_answer(client, world, link, db):
    """The check alone and the real import say the same, and it counts. A card: its line, nothing after it, no name and no site. A PIN: not even the line,
    or a file of guesses would hand out ten a day that open the other building."""
    _plant_pin_at_a2(client, world, link)
    holder = client.post(f"/tenants/{world.a}/cardholders", headers=auth("a-owner"), json={"name": "Second"}).json()
    r = client.post(f"/tenants/{world.a}/cardholders/{holder['id']}/credentials", headers=auth("a-owner"),
                    json={"kind": "card", "card": {"format": "h10301", "facility": 7, "number": 10213}})
    assert r.status_code == 201
    rows = {"pin": "name,pin\nAda,559123\n,1\nMallory,482190\nEve,482190\n",               # a line with problems before it would tell where it is, too
            "card": "name,card_facility,card_number\nAda,7,1\nMallory,7,10213\nEve,7,10213\n"}
    for n, (kind, csv) in enumerate(rows.items()):
        for dry_run in (True, False):
            r = send(client, world, csv, dry_run=dry_run)
            assert r.status_code == 422 and r.json()["detail"]["problems"] == [
                PIN_TAKEN if kind == "pin" else "line 3: that card already belongs to someone; nothing after this line was checked"]
        assert len(clashes(db)) == hits(world) == 2 * (n + 1) and clashes(db)[-1].detail["kind"] == kind
    assert people(client, world) == ["Annex Only", "Second"]                     # all or nothing
    # Whoever sees that person is told the line, as ever.
    r = send(client, world, "name,pin\nAda,559123\nMallory,482190\n", who="a-owner", dry_run=True)
    assert r.json()["detail"]["problems"] == ["line 3: that PIN already belongs to someone; nothing after this line was checked"]


def test_a_reference_of_another_site_names_its_line_and_costs_no_tries(client, world, link, db):
    """A reference is an employee number, no secret: the admin has to learn which line it is, and must not lose their tries at cards for it."""
    _plant_ref_at_a2(client, world, link)
    csv = "name,ref,pin\nAda,EMP-1,559123\nMallory,EMP-42,559124\nEve,EMP-42,559125\n"
    for dry_run in (True, False):
        r = send(client, world, csv, dry_run=dry_run)
        assert r.status_code == 422 and r.json()["detail"]["problems"] == [
            "line 3: ref EMP-42 already belongs to someone at a site you cannot see; nothing after this line was checked"]
    assert clashes(db) == [] and hits(world) == 0 and people(client, world) == ["Annex"]


@pytest.mark.parametrize("csv, code, counted", [("name,pin\nMallory,482190\n", "credential_exists", 1), ("name,ref\nMallory,EMP-42\n", "ref_exists", 0)])
def test_somebody_given_it_by_hand_while_the_import_runs(client, world, link, db, monkeypatch, csv, code, counted):
    """Taken between the check and the write: nothing is imported, a card or PIN counts, a reference does not."""
    _plant_pin_at_a2(client, world, link)
    owner = auth("a-owner")
    holder = next(h for h in client.get(f"/tenants/{world.a}/cardholders", headers=owner).json() if h["name"] == "Annex Only")
    client.patch(f"/tenants/{world.a}/cardholders/{holder['id']}", headers=owner, json={"ref": "EMP-42"})
    monkeypatch.setattr(route, "_taken", lambda db, ctx, issue: (set(), set(), set()))
    r = send(client, world, csv)
    assert r.status_code == 409 and r.json()["detail"]["code"] == code
    assert len(clashes(db)) == hits(world) == counted and people(client, world) == ["Annex Only"]


def test_any_other_conflict_is_still_an_error(monkeypatch):
    from sqlalchemy.exc import IntegrityError
    e = IntegrityError("insert", {}, Exception("something else"))
    assert route._lost_the_race(None, None, e) is e


def test_two_imports_at_once(client, world, link, db):
    """A double click, or two admins: the second is told, and neither waits (it would hold a connection) nor blocks the other for good."""
    with SessionLocal() as other:
        other.execute(text("SELECT pg_advisory_xact_lock(hashtext('import:' || :t))"), {"t": world.a})
        r = send(client, world, "name,ref\nAda,EMP-1\n")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "import_running" and hits(world) == 0
        assert send(client, world, "name,ref\nAda,EMP-1\n", dry_run=True).status_code == 200              # a check writes nothing
    assert send(client, world, "name,ref\nAda,EMP-1\n").status_code == 200
    assert send(client, world, "name,ref\nAda B,EMP-1\n").json()["updated"] == 1 and people(client, world) == ["Ada B"]


def test_requests_sent_at_once_cannot_share_the_last_try(client, world, link, db):
    """Each request takes its try before it looks, and gives it back when nothing clashed."""
    from types import SimpleNamespace
    from fastapi import HTTPException
    ctx = SimpleNamespace(who=SimpleNamespace(id=world.pid("a-admin-s1")))
    for _ in range(route.clash_throttle.limit - 1):
        route.clash_throttle.allow(str(ctx.who.id))
    with route._checking_credentials(ctx):                                       # one is under way with the last try
        assert send(client, world, "name,pin\nAda,559123\n").status_code == 429
    assert send(client, world, "name,pin\nAda,559123\n").status_code == 200      # it found nothing: the try is back
    with pytest.raises(HTTPException), route._checking_credentials(ctx):
        raise HTTPException(400)                                                 # refused for something else: back as well
    assert hits(world) == route.clash_throttle.limit - 1
    route.clash_throttle.hits.clear()
    route.clash_throttle.give_back("nobody")


def test_files_as_spreadsheets_make_them(client, world, link):
    """Empty cells past the last column, a group named twice: fine. A cell with no column, a broken file: said, not a server error."""
    setup_site(client, world, link)
    r = send(client, world, "name,groups\nAda,Staff; staff ,,\nBo,,,\n", who="a-admin")
    assert r.status_code == 200 and r.json()["new"] == 2, r.text
    holder = next(h for h in client.get(f"/tenants/{world.a}/cardholders", headers=auth("a-admin")).json() if h["name"] == "Ada")
    assert len(holder["groups"]) == 1
    r = send(client, world, "name,groups\nCy,Staff,482190\n", who="a-admin")
    assert r.status_code == 422 and r.json()["detail"]["problems"] == ["line 2: more cells than columns"]
    for broken in ("name\n" + "x" * 140_000, '"' + "x" * 140_000 + '"\nAda\n'):
        assert send(client, world, broken, who="a-admin").json()["detail"]["code"] == "bad_file"


def test_a_person_is_linked_once_also_across_sites(client, world, link):
    """The same blind spot by hand: an admin of one site could link a person who has their cards at another, and the rule is one cardholder each."""
    ids = setup_site(client, world, link, who="a-owner", site=world.a2, code="WXYZ-5678")
    owner, mine = auth("a-owner"), auth("a-admin-s1")
    there = client.post(f"/tenants/{world.a}/cardholders", headers=owner, json={"name": "Olga Annex", "person_id": str(world.pid("a-op"))}).json()
    client.put(f"/tenants/{world.a}/cardholders/{there['id']}/groups", headers=owner, json={"group_ids": [ids["staff"]]})
    r = client.post(f"/tenants/{world.a}/cardholders", headers=mine, json={"name": "Olga Main", "person_id": str(world.pid("a-op"))})
    assert r.status_code == 409 and r.json()["detail"]["detail"] == "That person is already linked to someone at a site you cannot see"
    here = client.post(f"/tenants/{world.a}/cardholders", headers=mine, json={"name": "Olga Main"}).json()
    r = client.patch(f"/tenants/{world.a}/cardholders/{here['id']}", headers=owner, json={"person_id": str(world.pid("a-op"))})
    assert r.status_code == 409 and r.json()["detail"]["detail"] == "That person is already linked to Olga Annex"
