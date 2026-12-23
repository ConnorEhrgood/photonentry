"""ATTACK (Dec audit, local security test): CSV import by a site-limited admin.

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
from sqlalchemy import select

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
