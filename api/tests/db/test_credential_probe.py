"""Finding out which cards and PINs are in use (audit 2026-11-17, ENT-A-3): every "already taken" answer is audited and counted, an import stops
at the first one, and a person gets only a few a day."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models import AuditLog
from app.routes import cardholders as route
from tests.db.conftest import auth
from tests.db.test_routes import add_holder, setup_site


@pytest.fixture(autouse=True)
def fresh():
    route.clash_throttle.hits.clear()
    yield
    route.clash_throttle.hits.clear()


def test_taken_pins_are_audited_and_limited_per_person(client, world, link, db):
    ids = setup_site(client, world, link)
    holder, _ = add_holder(client, world, ids)
    base, h = f"/tenants/{world.a}/cardholders/{holder}/credentials", auth("a-admin")
    assert client.post(base, headers=h, json={"kind": "pin", "pin": "482190"}).status_code == 201
    for _ in range(route.clash_throttle.limit):
        assert client.post(base, headers=h, json={"kind": "pin", "pin": "482190"}).status_code == 409
    clashes = db.execute(select(AuditLog).where(AuditLog.action == "credential.clash")).scalars().all()
    assert len(clashes) == route.clash_throttle.limit and clashes[0].actor_label == "A Admin" and clashes[0].detail["kind"] == "pin"
    r = client.post(base, headers=h, json={"kind": "pin", "pin": "112358"})          # a free PIN is not even checked now
    assert r.status_code == 429
    assert client.post(base, headers=auth("a-owner"), json={"kind": "pin", "pin": "112358"}).status_code == 201   # someone else may


def test_an_import_stops_at_the_first_taken_value_and_checks_are_audited(client, world, link, db):
    ids = setup_site(client, world, link)
    holder, _ = add_holder(client, world, ids)
    client.post(f"/tenants/{world.a}/cardholders/{holder}/credentials", headers=auth("a-admin"), json={"kind": "pin", "pin": "482190"})
    url, h = f"/tenants/{world.a}/cardholders/import", auth("a-admin")
    csv = "name,pin\n,111111\nBo,482190\nCy,482190\nDi,999999\n"
    r = client.post(url, headers=h, json={"site_id": world.a1, "csv": csv})
    problems = r.json()["detail"]["problems"]
    assert r.status_code == 422 and len(problems) == 2
    assert problems[0].startswith("line 2: a name is required") and problems[1].startswith("line 3: that PIN already belongs to someone")
    assert "nothing after this line was checked" in problems[1]
    assert db.execute(select(AuditLog).where(AuditLog.action == "credential.clash")).scalar_one().detail["where"] == "import line 3"
    r = client.post(url, headers=h, json={"site_id": world.a1, "csv": "name,pin\nBo,555555\nCy,555555\n"})
    assert r.json()["detail"]["problems"] == ["line 3: that PIN is on another line of this file"]
    assert client.post(url, headers=h, json={"site_id": world.a1, "csv": "name,pin\nBo,555555\n"}).json()["credentials"] == 1
    check = db.execute(select(AuditLog).where(AuditLog.action == "cardholder.import_check")).scalar_one()
    assert check.detail["credentials"] == 1
    assert client.post(url, headers=h, json={"site_id": world.a1, "csv": "name\nNo creds\n"}).status_code == 200
    assert len(db.execute(select(AuditLog).where(AuditLog.action == "cardholder.import_check")).scalars().all()) == 1
    for _ in range(route.clash_throttle.limit):
        route.clash_throttle.allow(str(world.pid("a-admin")))
    assert client.post(url, headers=h, json={"site_id": world.a1, "csv": "name,pin\nBo,777777\n"}).status_code == 429
    assert client.post(url, headers=h, json={"site_id": world.a1, "csv": "name\nNo creds\n"}).status_code == 200


def test_the_throttle_window_peek():
    from app.throttle import Throttle
    now = [0.0]
    t = Throttle(2, 10, clock=lambda: now[0])
    assert not t.full("k")
    t.allow("k")
    t.allow("k")
    assert t.full("k")
    now[0] = 11
    assert not t.full("k")
