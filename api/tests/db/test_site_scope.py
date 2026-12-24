"""Site scope (audit 2026-11-17, ENT-A-1 and ENT-A-7): a person limited to some sites acts only there, whether or not a route names the site.

The walk at the end calls every organization route as someone who is an admin of site a1 and a viewer of the whole organization (a mixed
grant), on site a2's objects, and fails for any route it does not know: a new route has to say what such a person may do with it.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from tests.db.conftest import as_person, auth, commission_site, pull
from tests.db.test_passes import mailer  # noqa: F401   (a fixture)
from tests.db.test_routes import setup_site


@pytest.fixture()
def two_sites(client, world, link, fake):
    """Site a1 and site a2 each set up; cardholders at a1 only, at a2 only, at both, and with no group; a mixed-grant person `a-mixed` (admin of
    a1, viewer of the organization) and `a-mixed-op` (admin of a1, operator of the organization)."""
    one = setup_site(client, world, link, site=world.a1, code="AAAA-1111")
    two = setup_site(client, world, link, site=world.a2, code="BBBB-2222")
    commission_site(world.a2)
    h, base = auth("a-admin"), f"/tenants/{world.a}/cardholders"
    holders = {}
    for name, groups in (("at-a1", [one["staff"]]), ("at-a2", [two["staff"]]), ("at-both", [one["staff"], two["staff"]]), ("no-group", [])):
        holders[name] = client.post(base, headers=h, json={"name": name, "ref": name}).json()["id"]
        assert client.put(f"{base}/{holders[name]}/groups", headers=h, json={"group_ids": groups}).status_code == 200
    creds = {}
    for i, name in enumerate(holders):
        r = client.post(f"{base}/{holders[name]}/credentials", headers=h, json={"kind": "pin", "pin": f"80000{i}"})
        assert r.status_code == 201, r.text
        creds[name] = r.json()["id"]
    for sub, role in (("a-mixed", "viewer"), ("a-mixed-op", "operator")):
        pid = fake.add_person(sub, name=sub.title())
        world.people[sub] = pid
        fake.grant(pid, world.a, "admin", [world.a1], others=[{"role": role, "scope": {"type": "all"}, "source": "direct"}])
    assert pull(fake).ok
    return {"one": one, "two": two, "holders": holders, "creds": creds}


def test_a_site_limited_admin_changes_only_cardholders_of_their_own_sites(client, world, two_sites):
    hs, cs, base = two_sites["holders"], two_sites["creds"], f"/tenants/{world.a}/cardholders"
    me = auth("a-admin-s1")
    pid = str(world.pid("a-admin-s1"))
    # Not seen at all: another site's cardholder (so it cannot be linked to oneself, given a PIN, suspended or removed).
    assert {c["name"] for c in client.get(base, headers=me).json()} == {"at-a1", "at-both", "no-group"}
    for method, path, body in (("GET", "", None), ("PATCH", "", {"person_id": pid}), ("PATCH", "", {"email": "a-admin-s1@example.com"}),
                               ("PATCH", "", {"suspended": True}), ("DELETE", "", None), ("PUT", "/groups", {"group_ids": []}),
                               ("GET", "/credentials", None), ("POST", "/credentials", {"kind": "pin", "pin": "424248"}),
                               ("PATCH", f"/credentials/{cs['at-a2']}", {"enabled": False}), ("DELETE", f"/credentials/{cs['at-a2']}", None)):
        r = client.request(method, f"{base}/{hs['at-a2']}{path}", headers=me, json=body)
        assert r.status_code == 404, (method, path, r.status_code, r.text)
    # Seen (they share a1) but not theirs to change: the cardholder also opens a2's doors.
    for method, path, body in (("PATCH", "", {"person_id": pid}), ("PATCH", "", {"valid_to": "2030-01-01T00:00:00Z"}), ("DELETE", "", None),
                               ("POST", "/credentials", {"kind": "pin", "pin": "424248"}),
                               ("PATCH", f"/credentials/{cs['at-both']}", {"enabled": True}), ("DELETE", f"/credentials/{cs['at-both']}", None)):
        r = client.request(method, f"{base}/{hs['at-both']}{path}", headers=me, json=body)
        assert r.status_code == 403, (method, path, r.status_code, r.text)
    # Their own site's cardholders, and those with no group yet, are theirs.
    for name in ("at-a1", "no-group"):
        assert client.patch(f"{base}/{hs[name]}", headers=me, json={"suspended": True}).status_code == 200
        assert client.post(f"{base}/{hs[name]}/credentials", headers=me, json={"kind": "pin", "pin": f"5{len(name)}1234"}).status_code == 201
    # An import cannot update another site's cardholder through its reference either.
    r = client.post(f"{base}/import", headers=me, json={"site_id": world.a1, "csv": "name,ref\nRenamed,at-both\n"})
    assert r.status_code == 422 and "at-both" in r.json()["detail"]["problems"][0]
    assert client.post(f"{base}/import", headers=me, json={"site_id": world.a1, "csv": "name,ref\nRenamed,at-a1\n"}).json()["updated"] == 1


def test_seeing_cardholders_follows_the_sites_too(client, world, two_sites):
    base = f"/tenants/{world.a}/cardholders"
    # Operator of the whole organization, admin of a1: sees every cardholder, changes only a1's.
    assert len(client.get(base, headers=auth("a-mixed-op")).json()) == 4
    assert client.patch(f"{base}/{two_sites['holders']['at-a2']}", headers=auth("a-mixed-op"), json={"name": "X"}).status_code == 403
    assert client.get(f"{base}/{two_sites['holders']['at-a2']}/credentials", headers=auth("a-mixed-op")).status_code == 404
    assert client.get(f"{base}/{two_sites['holders']['at-a1']}/credentials", headers=auth("a-mixed-op")).status_code == 200


def test_row_level_security_says_the_same(world, two_sites, db):
    both, a1 = two_sites["holders"]["at-both"], two_sites["holders"]["at-a1"]
    with as_person(world.pid("a-admin-s1")) as s:
        assert s.execute(text("UPDATE cardholder SET name = 'x' WHERE id = :h"), {"h": both}).rowcount == 0
        assert s.execute(text("UPDATE credential SET enabled = false WHERE cardholder_id = :h"), {"h": both}).rowcount == 0
        assert s.execute(text("DELETE FROM credential WHERE cardholder_id = :h"), {"h": both}).rowcount == 0
        assert s.execute(text("SELECT count(*) FROM cardholder WHERE id = :h"), {"h": two_sites["holders"]["at-a2"]}).scalar() == 0
        assert s.execute(text("UPDATE cardholder SET name = 'y' WHERE id = :h"), {"h": a1}).rowcount == 1
        s.rollback()
    with as_person(world.pid("a-admin-s1")) as s:
        with pytest.raises(ProgrammingError):
            s.execute(text("INSERT INTO credential (id, tenant_id, cardholder_id, kind, value_sealed, fingerprint) "
                           "VALUES (:i, :t, :h, 'pin', 'x', 'fp-test')"), {"i": uuid.uuid4(), "t": world.a, "h": both})
    # Organization-wide rows: a site-limited admin is not an organization admin.
    for who in ("a-admin-s1", "a-mixed"):
        with as_person(world.pid(who)) as s:
            with pytest.raises(ProgrammingError):
                s.execute(text("INSERT INTO console_feed_token (id, tenant_id, name, token_hash, created_by) VALUES (:i, :t, 'x', :h, :p)"),
                          {"i": uuid.uuid4(), "t": world.a, "h": uuid.uuid4().hex, "p": world.pid(who)})
    with as_person(world.pid("a-admin")) as s:
        s.execute(text("INSERT INTO console_feed_token (id, tenant_id, name, token_hash, created_by) VALUES (:i, :t, 'x', :h, :p)"),
                  {"i": uuid.uuid4(), "t": world.a, "h": uuid.uuid4().hex, "p": world.pid("a-admin")})
        s.rollback()


def test_the_app_opens_only_doors_at_sites_the_persons_access_reaches(client, world, two_sites, fake, db, monkeypatch):
    from app.routes import unlock as route
    monkeypatch.setattr(route, "_now", lambda: datetime(2026, 11, 16, 15, 0, tzinfo=timezone.utc))      # a Monday, office hours
    pid = fake.add_person("a-door-s1", name="Door One")
    fake.grant(pid, world.a, "door_user", [world.a1])
    assert pull(fake).ok
    assert client.patch(f"/tenants/{world.a}/cardholders/{two_sites['holders']['at-both']}", headers=auth("a-admin"),
                        json={"person_id": pid}).status_code == 200
    mine = client.get(f"/tenants/{world.a}/my/doors", headers=auth("a-door-s1")).json()["doors"]
    assert {d["site_id"] for d in mine} == {world.a1}
    r = client.post(f"/tenants/{world.a}/my/doors/{two_sites['two']['front']}/open", headers=auth("a-door-s1"))
    assert r.status_code == 404


def test_feed_tokens_show_who_made_them(client, world, two_sites):
    base = f"/tenants/{world.a}/integrations/console/tokens"
    assert client.post(base, headers=auth("a-admin"), json={"name": "Console"}).status_code == 201
    assert [(t["created_by"], t["creator_active"]) for t in client.get(base, headers=auth("a-owner")).json()] == [("A Admin", True)]


# ---- the walk ----

OK, NO = "allowed", "refused"
LICENSE = {"owner": "organization", "state": "WV", "kind": "wv_sp_lv", "holder": "Ann Lee", "number": "SPLV-1"}
RECORD = {"jurisdiction": "WV", "lock_type": "strike_fail_secure", "failure_state": "fail_secure", "egress": "Lever", "special_locking": "none",
          "fire_release": "none_present", "rex_checked": True, "contact_checked": True, "ahj_reference": "P-1", "installer": "Ann Lee",
          "exit_path": "mechanical", "exit_power_off": True, "exit_controller_off": True, "exit_lockdown": True, "state_reason": "On site"}
WINDOW = {"name": "X", "windows": [{"days": ["mo"], "start": "08:00", "end": "09:00"}]}
T = "/tenants/{tenant_id}"
S = T + "/sites/{site_id}"
# (method, path) -> (body, expected) for a person who is admin of a1 and viewer of the whole organization, on site a2's objects.
WALK = {
    ("GET", T): (None, OK),
    ("GET", T + "/sites"): (None, OK),
    ("GET", T + "/alerts"): (None, OK),                     # filtered: the sites they see
    ("GET", T + "/changes"): (None, OK),                    # filtered: only the sites they may publish (test_revocation.py)
    ("GET", T + "/members"): (None, OK),                    # filtered: the people of a1 (checked below)
    ("GET", T + "/controllers"): (None, OK),
    ("POST", T + "/controllers/claim"): ({"code": "CCCC-3333", "site_id": "{site_id}"}, NO),
    ("GET", T + "/controllers/{controller_id}"): (None, OK),
    ("PATCH", T + "/controllers/{controller_id}"): ({"name": "X"}, NO),
    ("POST", T + "/controllers/{controller_id}/replace"): ({"by": str(uuid.uuid4()), "doors": {}}, NO),
    ("GET", S + "/doors"): (None, OK),
    ("POST", S + "/doors"): ({"controller_id": "{controller_id}", "controller_door": "door1", "name": "X"}, NO),
    ("PATCH", S + "/doors/{door_id}"): ({"name": "X"}, NO),
    ("DELETE", S + "/doors/{door_id}"): (None, NO),
    ("GET", S + "/schedules"): (None, OK),
    ("POST", S + "/schedules"): (WINDOW, NO),
    ("PUT", S + "/schedules/{schedule_id}"): (WINDOW, NO),
    ("DELETE", S + "/schedules/{schedule_id}"): (None, NO),
    ("GET", S + "/holidays"): (None, OK),
    ("PUT", S + "/holidays"): ({"days": []}, NO),
    ("GET", S + "/groups"): (None, OK),
    ("POST", S + "/groups"): ({"name": "X", "rules": [{"doors": ["{door_id}"]}]}, NO),
    ("PUT", S + "/groups/{group_id}"): ({"name": "X", "rules": [{"doors": ["{door_id}"]}]}, NO),
    ("DELETE", S + "/groups/{group_id}"): (None, NO),
    ("POST", S + "/publish"): (None, NO),
    ("POST", S + "/templates/{key}/apply"): ({"doors": {"main_entrance": {"controller_id": "{controller_id}", "controller_door": "door1"}}}, NO),
    ("GET", T + "/cardholders"): (None, OK),                # filtered: not a2's cardholders (checked below)
    ("POST", T + "/cardholders"): ({"name": "New"}, OK),    # a new cardholder has no group: it opens nothing until a site's admin adds one
    ("GET", T + "/cardholders/{holder_id}"): (None, NO),
    ("PATCH", T + "/cardholders/{holder_id}"): ({"name": "X"}, NO),
    ("DELETE", T + "/cardholders/{holder_id}"): (None, NO),
    ("POST", T + "/cardholders/{holder_id}/keep"): (None, NO),
    ("PUT", T + "/cardholders/{holder_id}/groups"): ({"group_ids": []}, NO),
    ("GET", T + "/cardholders/{holder_id}/credentials"): (None, NO),
    ("POST", T + "/cardholders/{holder_id}/credentials"): ({"kind": "pin", "pin": "975310"}, NO),
    ("PATCH", T + "/cardholders/{holder_id}/credentials/{credential_id}"): ({"enabled": False}, NO),
    ("DELETE", T + "/cardholders/{holder_id}/credentials/{credential_id}"): (None, NO),
    ("POST", T + "/cardholders/import"): ({"site_id": "{site_id}", "csv": "name\nX\n"}, NO),
    ("POST", T + "/doors/{door_id}/action"): ({}, NO),
    ("GET", T + "/commands/{command_id}"): (None, OK),
    ("GET", S + "/events"): (None, OK),
    ("GET", S + "/events.csv"): (None, OK),
    ("GET", S + "/doors/{door_id}/who"): (None, NO),       # names: operators and up
    ("GET", T + "/audit"): (None, NO),
    ("POST", S + "/lockdown"): ({"on": True, "reason": "Drill"}, NO),
    ("POST", S + "/lockdown/release"): ({"door_ids": ["{door_id}"], "reason": "Stuck"}, NO),
    ("GET", S + "/doors/{door_id}/lockdown-test"): (None, OK),
    ("POST", S + "/doors/{door_id}/lockdown-test"): ({"exit_path": "mechanical", "at_door": True, "way_out": True}, NO),
    ("POST", S + "/doors/{door_id}/lockdown-test/allow"): (None, NO),
    ("POST", S + "/doors/{door_id}/lockdown-test/end"): (None, NO),
    ("POST", S + "/doors/{door_id}/lockdown-test/result"): ({"test_id": str(uuid.uuid4()), "got_out": True}, NO),
    ("GET", S + "/lockdowns"): (None, OK),
    ("GET", T + "/lockdowns/active"): (None, OK),
    ("GET", T + "/licenses"): (None, OK),
    ("POST", T + "/licenses"): (LICENSE, NO),
    ("PATCH", T + "/licenses/{license_id}"): ({"holder": "X"}, NO),
    ("DELETE", T + "/licenses/{license_id}"): (None, NO),
    ("GET", S + "/commissioning"): (None, OK),
    ("GET", S + "/doors/{door_id}/commissioning"): (None, OK),
    ("POST", S + "/doors/{door_id}/commissioning"): (RECORD, NO),
    ("POST", S + "/doors/{door_id}/commissioning/void"): ({"reason": "X"}, NO),
    ("GET", S + "/visitor-groups"): (None, NO),
    ("GET", S + "/passes"): (None, NO),
    ("POST", S + "/passes"): ({"visitor_name": "V", "group_id": "{group_id}", "valid_from": "{now}", "valid_to": "{later}"}, NO),
    ("POST", S + "/passes/{pass_id}/revoke"): (None, NO),
    ("GET", T + "/integrations/guard"): (None, NO),
    ("PUT", T + "/integrations/guard"): ({"token": "g" * 30}, NO),
    ("PATCH", T + "/integrations/guard"): ({"enabled": False}, NO),
    ("DELETE", T + "/integrations/guard"): (None, NO),
    ("POST", T + "/integrations/guard/test"): (None, NO),
    ("GET", T + "/integrations/vox"): (None, NO),
    ("PUT", T + "/integrations/vox"): ({"token": "v" * 30}, NO),
    ("DELETE", T + "/integrations/vox"): (None, NO),
    ("GET", T + "/integrations/vox/stations"): (None, NO),
    ("GET", T + "/integrations/console/tokens"): (None, NO),
    ("POST", T + "/integrations/console/tokens"): ({"name": "X"}, NO),
    ("DELETE", T + "/integrations/console/tokens/{token_id}"): (None, NO),
    ("GET", S + "/intercoms"): (None, NO),
    ("POST", S + "/intercoms"): ({"name": "X", "door_id": "{door_id}", "model": "S532", "mac": "0c:11:05:aa:bb:01"}, NO),
    ("PATCH", S + "/intercoms/{intercom_id}"): ({"name": "X"}, NO),
    ("DELETE", S + "/intercoms/{intercom_id}"): (None, NO),
    ("GET", S + "/intercoms/{intercom_id}/setup"): (None, NO),
    ("POST", S + "/intercoms/{intercom_id}/rotate"): (None, NO),
    ("GET", T + "/my/doors"): (None, OK),                   # their own cardholder's doors: they have none
    ("POST", T + "/my/doors/{door_id}/open"): (None, NO),
    ("GET", T + "/my/commands/{command_id}"): (None, NO),
}


def test_the_walk_knows_every_organization_route(client):
    routes = {(m.upper(), p) for p, ms in client.app.openapi()["paths"].items() for m in ms if p.startswith(T)}
    assert routes - set(WALK) == set(), "a new organization route: add it to WALK with what a site-limited person may do there"
    assert set(WALK) - routes == set()


def test_every_organization_route_with_a_mixed_grant(client, world, link, two_sites, mailer):
    two = two_sites["two"]
    h = auth("a-admin")
    a2 = f"/tenants/{world.a}/sites/{world.a2}"
    visitors = client.post(f"{a2}/groups", headers=h, json={"name": "Visitors", "rules": [{"doors": [two["front"]]}], "for_visitors": True}).json()
    assert client.post(f"{a2}/publish", headers=h).status_code == 200
    now = datetime.now(timezone.utc)
    p = client.post(f"{a2}/passes", headers=auth("a-op"), json={"visitor_name": "V", "group_id": visitors["id"], "valid_from": now.isoformat(),
                                                                 "valid_to": (now + timedelta(hours=2)).isoformat()})
    assert p.status_code == 201, p.text
    intercom = client.post(f"{a2}/intercoms", headers=h, json={"name": "Gate", "door_id": two["front"], "model": "S532", "mac": "0c:11:05:aa:bb:cc"})
    assert intercom.status_code == 201, intercom.text
    cmd = client.post(f"/tenants/{world.a}/doors/{two['front']}/action", headers=h, json={}).json()["id"]
    lic = client.post(f"/tenants/{world.a}/licenses", headers=auth("a-owner"), json=LICENSE)
    assert lic.status_code == 201, lic.text
    token = client.post(f"/tenants/{world.a}/integrations/console/tokens", headers=h, json={"name": "Console"}).json()["id"]
    values = {"tenant_id": world.a, "site_id": world.a2, "controller_id": two["controller"], "door_id": two["front"], "schedule_id": two["office"],
              "group_id": visitors["id"], "key": "office", "holder_id": two_sites["holders"]["at-a2"], "credential_id": two_sites["creds"]["at-a2"],
              "command_id": cmd, "license_id": lic.json()["id"], "pass_id": p.json()["id"], "token_id": token, "intercom_id": intercom.json()["id"],
              "now": now.isoformat(), "later": (now + timedelta(hours=1)).isoformat()}

    def fill(x):
        if isinstance(x, str):
            for k, v in values.items():
                x = x.replace("{" + k + "}", str(v))
            return x
        if isinstance(x, list):
            return [fill(i) for i in x]
        if isinstance(x, dict):
            return {k: fill(v) for k, v in x.items()}
        return x

    wrong = []
    for (method, path), (body, expected) in WALK.items():
        r = client.request(method, fill(path), headers=auth("a-mixed"), json=fill(body),
                           params={"from": "2026-12-01", "to": "2026-12-02"} if path.endswith(".csv") else None)
        ok = r.status_code < 300 if expected == OK else r.status_code in (403, 404)
        if not ok:
            wrong.append(f"{method} {path}: {r.status_code} {r.text[:200]}")
    assert wrong == []
    # The lists that are allowed show a1's and the organization's own, never what is a2's to an admin.
    names = {c["name"] for c in client.get(f"/tenants/{world.a}/cardholders", headers=auth("a-mixed")).json()}
    assert "at-a2" not in names and {"at-a1", "at-both", "no-group"} <= names
    members = {m["person_id"] for m in client.get(f"/tenants/{world.a}/members", headers=auth("a-mixed")).json()}
    assert str(world.pid("a-viewer-s2")) not in members and str(world.pid("a-admin-s1")) in members
