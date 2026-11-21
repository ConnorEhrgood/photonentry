"""Stored settings hold no card number or PIN in clear, and old versions do not pile up (audit 2026-11-17, ENT-A-4)."""
from __future__ import annotations

from sqlalchemy import text

from app import publishing
from app.db import SystemSession
from tests.db.conftest import auth
from tests.db.test_routes import add_holder, setup_site


def test_published_documents_and_settings_are_sealed(client, world, link):
    ids = setup_site(client, world, link)
    holder, _ = add_holder(client, world, ids, number=31337)
    client.post(f"/tenants/{world.a}/cardholders/{holder}/credentials", headers=auth("a-admin"), json={"kind": "pin", "pin": "482190"})
    assert client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=auth("a-admin")).status_code == 200
    with SystemSession() as s:
        for table in ("settings_version", "site_publication"):
            rows = s.execute(text(f"SELECT document::text FROM {table}")).scalars().all()
            assert rows and all("482190" not in r and "31337" not in r and r.startswith('{"sealed"') for r in rows), table
    pins = [c for c in link.store.latest(ids["controller"])[1]["credentials"] if c["IdData"][0] == {"Name": "PIN", "Value": "482190"}]
    assert len(pins) == 1                                   # the controller still gets it


def test_old_versions_are_pruned_down_to_the_ones_that_matter(client, world, link):
    ids = setup_site(client, world, link)
    holder, _ = add_holder(client, world, ids)
    for i in range(5):
        client.patch(f"/tenants/{world.a}/cardholders/{holder}", headers=auth("a-admin"), json={"name": f"Alice {i}"})
        assert client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=auth("a-admin")).status_code == 200
    versions = lambda: [v for v, in s.execute(text("SELECT version FROM settings_version ORDER BY version")).all()]   # noqa: E731
    with SystemSession() as s:
        assert versions() == [1, 2, 3, 4, 5]
        s.execute(text("UPDATE controller SET applied_version = 2"))
        s.commit()
        assert publishing.prune(s) == 1 and versions() == [2, 3, 4, 5]          # the applied one, and everything after it
        s.execute(text("UPDATE controller SET applied_version = 5"))
        s.commit()
        assert publishing.prune(s) == 2 and versions() == [4, 5]                # the newest and the one before
        assert publishing.prune(s) == 0
