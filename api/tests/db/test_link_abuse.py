"""What strangers can do to the link and to claiming (audit 2026-11-17, ENT-B-1, ENT-B-4, DEMO-4)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlalchemy import select, text

from app.link import service, signing
from app.link.pgstore import forget_pending
from app.link.store import CLAIM_TTL_S
from app.models import Controller
from tests.db.conftest import auth
from tests.db.test_routes import DEVICE, hello


def _hello(client, code="ABCD-EFGH"):
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    body = ('{"public_key": "%s", "claim_code": "%s", "device": {"model": "AXIS A1610", "serial": "S", "firmware": "1", "app_version": "1"}}'
            % (signing.b64u(pub), code)).encode()
    header = signing.sign(key, int(datetime.now(timezone.utc).timestamp()), "POST", "/link/v1/hello", body)
    return client.post("/link/v1/hello", content=body, headers={signing.HEADER: header, "content-type": "application/json"})


def test_hellos_are_limited_per_address_and_cost_no_nonce(client, link):
    assert _hello(client).status_code == 200
    assert len(link.nonces._seen) == 0                                     # a hello records nothing
    for _ in range(service.hello_throttle.limit - 1):
        _hello(client)
    assert _hello(client).status_code == 429


def test_a_full_table_refuses_new_controllers(client, link, monkeypatch):
    import app.link.pgstore as pg
    monkeypatch.setattr(pg, "MAX_PENDING", 1)
    assert _hello(client).status_code == 200
    assert _hello(client).status_code == 503


def test_a_code_shown_twice_is_not_claimed_and_claims_are_limited(client, world, link):
    hello(link, "ABCD-EFGH")
    hello(link, "ABCD-EFGH")
    url = f"/tenants/{world.a}/controllers/claim"
    r = client.post(url, headers=auth("a-admin"), json={"code": "ABCD-EFGH", "site_id": world.a1})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "code_shown_twice"
    for _ in range(9):
        client.post(url, headers=auth("a-admin"), json={"code": "ZZZZ-ZZZZ", "site_id": world.a1})
    assert client.post(url, headers=auth("a-admin"), json={"code": "ZZZZ-ZZZZ", "site_id": world.a1}).status_code == 429


def test_the_demo_organization_claims_no_real_controller(client, world, link, db):
    db.execute(text("UPDATE tenant SET demo = true WHERE id = :t"), {"t": world.a})
    db.commit()
    hello(link, "ABCD-EFGH")
    r = client.post(f"/tenants/{world.a}/controllers/claim", headers=auth("a-owner"), json={"code": "ABCD-EFGH", "site_id": world.a1})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "demo_organization"


def test_controllers_never_claimed_are_forgotten_after_a_day(link, db):
    hello(link, "ABCD-EFGH")
    now = datetime.now(timezone.utc)
    assert forget_pending(db, now) == 0
    assert forget_pending(db, now + timedelta(seconds=CLAIM_TTL_S + 60)) == 1
    assert db.execute(select(Controller)).first() is None
    assert DEVICE["model"] == "AXIS A1610"


def test_old_commands_are_forgotten_but_a_lockdowns_are_kept(client, world, link, db):
    """ENT-A-10: the command table does not grow without bound."""
    from app.link.pgstore import forget_commands
    from tests.db.test_routes import setup_site
    ids = setup_site(client, world, link)
    client.post(f"/tenants/{world.a}/doors/{ids['front']}/action", headers=auth("a-op"), json={"action": "lock"})
    client.post(f"/tenants/{world.a}/sites/{world.a1}/lockdown", headers=auth("a-op"), json={"on": True, "reason": "Drill"})
    now = datetime.now(timezone.utc)
    assert forget_commands(db, now) == 0
    assert forget_commands(db, now + timedelta(days=31)) == 1
    assert {k for k, in db.execute(text("SELECT kind FROM link_command")).all()} == {"lockdown"}


def test_passes_per_person_and_pass_mail_per_organization_have_ceilings(client, world, link, db):
    """ENT-A-10."""
    from app.routes import passes as route
    from tests.db.test_passes import Mailer, issue, publish, visitors_group
    from tests.db.test_routes import setup_site
    m = Mailer()
    client.app.dependency_overrides[route.get_mailer] = lambda: m
    route.issue_throttle.hits.clear()
    route.mail_throttle.hits.clear()
    try:
        ids = setup_site(client, world, link)
        group = visitors_group(client, world, ids)
        publish(client, world)
        for _ in range(route.mail_throttle.limit):
            route.mail_throttle.allow(world.a)
        r = issue(client, world, group, visitor_email="v@example.com")
        assert r.status_code == 201 and r.json()["emailed"] is False and m.sent == []        # the pass stands, unmailed
        for _ in range(route.issue_throttle.limit - 1):
            route.issue_throttle.allow(str(world.pid("a-op")))
        assert issue(client, world, group).status_code == 429
    finally:
        client.app.dependency_overrides.pop(route.get_mailer, None)
        route.issue_throttle.hits.clear()
        route.mail_throttle.hits.clear()
