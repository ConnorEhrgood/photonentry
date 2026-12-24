"""Intercoms on Postgres (BUILD-GUIDE §5): who may set them up, what is kept secret, and what reaches the controller at publish."""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from app import crypto
from app.models import AuditLog, Intercom
from tests.db.conftest import as_person, auth
from tests.db.test_routes import setup_site

NOW = datetime(2026, 11, 16, 15, 0, tzinfo=timezone.utc)


def add(client, world, ids, who="a-admin", **over):
    body = {"name": "Front door intercom", "door_id": ids["front"], "model": "S532", "mac": "0c:11:05:aa:bb:cc", **over}
    return client.post(f"/tenants/{world.a}/sites/{world.a1}/intercoms", headers=auth(who), json=body)


def test_an_admin_sets_up_an_intercom_and_its_secrets_stay_sealed(client, world, link, db):
    ids = setup_site(client, world, link)
    r = add(client, world, ids, sip_server="vox.example", sip_user="door-101", sip_password="sip-secret")
    assert r.status_code == 201, r.text
    ic = r.json()
    assert ic["mac"] == "0C:11:05:AA:BB:CC" and ic["door"] == "Front door" and ic["sip_password_set"] and ic["relay_target"] == ""
    assert "sip-secret" not in str(ic) and "admin_password" not in ic

    row = db.get(Intercom, uuid.UUID(ic["id"]))
    for sealed in (row.relay_secret_sealed, row.admin_password_sealed, row.provision_token_sealed, row.sip_password_sealed):
        assert crypto.unseal(sealed) and crypto.unseal(sealed) not in sealed
    assert row.provision_token_hash == hashlib.sha256(crypto.unseal(row.provision_token_sealed).encode()).hexdigest()
    assert len(crypto.unseal(row.relay_secret_sealed)) == 24

    # The setup values: what the installer types in once. Seeing them is audited.
    s = client.get(f"/tenants/{world.a}/sites/{world.a1}/intercoms/{ic['id']}/setup", headers=auth("a-admin")).json()
    assert s["provision_url"].endswith(f"/provision/v1/{crypto.unseal(row.provision_token_sealed)}/")
    assert s["unlock_code"] == "#" and s["admin_user"] == "admin" and s["admin_password"] == crypto.unseal(row.admin_password_sealed)
    actions = [a.action for a in db.execute(select(AuditLog).order_by(AuditLog.id)).scalars()]
    assert actions[-2:] == ["intercom.add", "intercom.setup_view"]

    # The same MAC twice is refused; so is a door of another site, a model we do not set up, and a MAC that is not one.
    assert add(client, world, ids, mac="0C-11-05-AA-BB-CC").status_code == 409
    assert add(client, world, ids, door_id=str(uuid.uuid4())).status_code == 422
    assert add(client, world, ids, model="T49", mac="0C1105000001").status_code == 422
    assert add(client, world, ids, mac="0C1105").status_code == 422


def test_only_admins_at_the_site_see_or_touch_intercoms(client, world, link):
    ids = setup_site(client, world, link)
    ic = add(client, world, ids).json()
    base = f"/tenants/{world.a}/sites/{world.a1}/intercoms"
    for who in ("a-op", "a-viewer"):
        assert client.get(base, headers=auth(who)).status_code == 403
        assert client.get(f"{base}/{ic['id']}/setup", headers=auth(who)).status_code == 403
        assert add(client, world, ids, who=who, mac="0C1105000002").status_code == 403
    assert client.get(base, headers=auth("a-viewer-s2")).status_code == 404               # not their site
    assert client.get(f"/tenants/{world.b}/sites/{world.a1}/intercoms", headers=auth("b-owner")).status_code == 404
    assert [i["id"] for i in client.get(base, headers=auth("tech")).json()] == [ic["id"]]   # the partner's technician is an admin

    # Row-level security says the same, whatever the route asks for.
    with as_person(world.pid("a-op")) as s:
        assert s.execute(select(Intercom)).scalars().all() == []
    with as_person(world.pid("b-owner")) as s:
        assert s.execute(text("UPDATE intercom SET name = 'x' RETURNING id")).all() == []
    with as_person(world.pid("a-admin")) as s:
        assert len(s.execute(select(Intercom)).scalars().all()) == 1
    with as_person(world.pid("a-admin")) as s:
        # The fetch bookkeeping is the provisioning server's (the system's), never an admin's.
        with pytest.raises(ProgrammingError, match="permission denied"):
            s.execute(text("UPDATE intercom SET last_fetch_ip = '1.2.3.4'"))


def test_change_and_remove(client, world, link, db):
    ids = setup_site(client, world, link)
    ic = add(client, world, ids, sip_password="one").json()
    base = f"/tenants/{world.a}/sites/{world.a1}/intercoms/{ic['id']}"
    r = client.patch(base, headers=auth("a-admin"), json={"door_id": ids["side"], "relay_address": "10.152.0.20:8742", "sip_password": ""})
    assert r.status_code == 200, r.text
    assert r.json()["door"] == "Side door" and r.json()["relay_target"] == "10.152.0.20:8742" and not r.json()["sip_password_set"]
    assert client.patch(base, headers=auth("a-admin"), json={"name": None}).status_code == 422
    assert client.patch(base, headers=auth("a-admin"), json={"relay_address": "not an address"}).status_code == 422
    # A door with an intercom cannot be removed until the intercom moves or goes.
    client.put(f"/tenants/{world.a}/sites/{world.a1}/groups/{ids['staff']}", headers=auth("a-admin"),
               json={"name": "Staff", "rules": [{"doors": [ids["front"]]}]})
    r = client.delete(f"/tenants/{world.a}/sites/{world.a1}/doors/{ids['side']}", headers=auth("a-admin"))
    assert r.status_code == 409 and "Intercom" in r.json()["detail"]["detail"]
    assert client.delete(base, headers=auth("a-admin")).status_code == 204
    assert client.delete(base, headers=auth("a-admin")).status_code == 404
    assert client.delete(f"/tenants/{world.a}/sites/{world.a1}/doors/{ids['side']}", headers=auth("a-admin")).status_code == 204


def test_the_controller_reports_where_intercoms_reach_it(client, world, link):
    ids = setup_site(client, world, link)
    ic = add(client, world, ids).json()
    link.store.seen(ids["controller"], NOW, {"uptime_s": 5, "local_endpoint": "10.152.0.20:8742"})
    got = client.get(f"/tenants/{world.a}/sites/{world.a1}/intercoms", headers=auth("a-admin")).json()
    assert got[0]["id"] == ic["id"] and got[0]["relay_target"] == "10.152.0.20:8742" and got[0]["relay_address"] == ""


def test_publish_sends_the_controller_only_the_hash_of_each_relay_password(client, world, link, db):
    ids = setup_site(client, world, link)
    ic = add(client, world, ids).json()
    r = client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=auth("a-admin"))
    assert r.status_code == 200, r.text
    settings = link.store.latest(ids["controller"])[1]
    secret = crypto.unseal(db.get(Intercom, uuid.UUID(ic["id"])).relay_secret_sealed)
    assert settings["intercoms"] == [{"id": ic["id"], "name": "Front door intercom", "door": "door1",
                                      "secret_sha256": hashlib.sha256(secret.encode()).hexdigest()}]
    assert secret not in str(settings)


def test_the_intercom_fetches_its_own_settings_and_nothing_else(client, world, link, db):
    from app.routes.provision import provision_throttle
    provision_throttle.hits.clear()
    ids = setup_site(client, world, link)
    ic = add(client, world, ids, sip_server="vox.example", sip_user="door-101", sip_password="sip-secret").json()
    link.store.seen(ids["controller"], NOW, {"local_endpoint": "10.152.0.20:8742"})
    url = client.get(f"/tenants/{world.a}/sites/{world.a1}/intercoms/{ic['id']}/setup", headers=auth("a-admin")).json()["provision_url"]
    path = "/" + url.split("/", 3)[3]                                  # /provision/v1/<token>/

    general = client.get(path + "r000000000532.cfg")
    assert general.status_code == 200 and general.text.startswith("#") and general.headers["cache-control"] == "no-store"
    r = client.get(path + "0c1105aabbcc.cfg")                          # either case
    assert r.status_code == 200, r.text
    row = db.get(Intercom, uuid.UUID(ic["id"]))
    db.refresh(row)
    secret = crypto.unseal(row.relay_secret_sealed)
    assert f"Config.DoorSetting.WEBRELAY.WebRelay_Action_1 = http://10.152.0.20:8742/v1/relay?intercom={ic['id']}&key={secret}" in r.text
    assert "Config.Account1.GENERAL.Pwd = sip-secret" in r.text and f"Config.Autoprovision.GENERAL.Url = {url}" in r.text
    assert row.last_fetch_at is not None and row.last_fetch_ip == "testclient"

    # Another MAC with this token, an unknown token, another file: the same 404.
    for p in (path + "0C1105000001.cfg", "/provision/v1/not-a-token/0C1105AABBCC.cfg", path + "../x", path + "boot.rom",
              "/provision/v1/" + "x" * 65 + "/0C1105AABBCC.cfg"):
        assert client.get(p).status_code == 404, p
    listed = client.get(f"/tenants/{world.a}/sites/{world.a1}/intercoms", headers=auth("a-admin")).json()
    assert listed[0]["last_fetch_at"] is not None


def test_provisioning_is_limited_per_address(client, world, link):
    from app.routes.provision import provision_throttle
    provision_throttle.hits.clear()
    codes = [client.get("/provision/v1/guess/0C1105AABBCC.cfg").status_code for _ in range(31)]
    assert codes[:30] == [404] * 30 and codes[30] == 429
    provision_throttle.hits.clear()


def test_new_secrets_for_an_intercom(client, world, link, db):
    """ENT-B-2: the relay key, admin password and provisioning address can be made new; the controller gets the new key's hash at once, the
    intercom its new file from its old address (which then stops working), and the old key opens nothing."""
    from app.routes.provision import provision_throttle
    provision_throttle.hits.clear()
    ids = setup_site(client, world, link)
    ic = add(client, world, ids).json()
    link.store.seen(ids["controller"], NOW, {"local_endpoint": "10.152.0.20:8742"})
    base = f"/tenants/{world.a}/sites/{world.a1}/intercoms/{ic['id']}"
    old_url = client.get(f"{base}/setup", headers=auth("a-admin")).json()["provision_url"]
    old_path = "/" + old_url.split("/", 3)[3]
    row = db.get(Intercom, uuid.UUID(ic["id"]))
    old_secret, old_admin = crypto.unseal(row.relay_secret_sealed), crypto.unseal(row.admin_password_sealed)
    assert client.post(f"{base}/rotate", headers=auth("a-admin")).json()["doors"] == "not_published"
    assert client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=auth("a-admin")).status_code == 200
    assert client.post(f"{base}/rotate", headers=auth("a-op")).status_code == 403
    assert client.get(old_path + "0C1105AABBCC.cfg").status_code == 200          # a week to move: the address before is still served
    old_url = client.get(f"{base}/setup", headers=auth("a-admin")).json()["provision_url"]
    old_path = "/" + old_url.split("/", 3)[3]
    r = client.post(f"{base}/rotate", headers=auth("a-admin")).json()
    assert r["doors"] == "sent" and r["awaiting_new_settings"] is True and r["rotated_at"]
    db.expire_all()
    row = db.get(Intercom, uuid.UUID(ic["id"]))
    secret = crypto.unseal(row.relay_secret_sealed)
    assert secret != old_secret and crypto.unseal(row.admin_password_sealed) != old_admin
    assert link.store.latest(ids["controller"])[1]["intercoms"][0]["secret_sha256"] == hashlib.sha256(secret.encode()).hexdigest()
    # The intercom fetches from its old address and is told the new one; once it fetched from the new one, the old one is gone.
    new_url = client.get(f"{base}/setup", headers=auth("a-admin")).json()["provision_url"]
    assert new_url != old_url
    got = client.get(old_path + "0C1105AABBCC.cfg")
    assert got.status_code == 200 and f"Config.Autoprovision.GENERAL.Url = {new_url}" in got.text and secret in got.text
    assert client.get("/" + new_url.split("/", 3)[3] + "0C1105AABBCC.cfg").status_code == 200
    assert client.get(old_path + "0C1105AABBCC.cfg").status_code == 404
    assert client.get(base.rsplit("/", 1)[0], headers=auth("a-admin")).json()[0]["awaiting_new_settings"] is False
    trail = [a.action for a in db.execute(select(AuditLog).where(AuditLog.action == "intercom.rotate")).scalars()]
    assert len(trail) == 2
    # One added since the last publish: its controller has no key of it to replace yet.
    later = add(client, world, ids, name="Side intercom", door_id=ids["side"], mac="0c:11:05:aa:bb:dd").json()
    assert client.post(f"/tenants/{world.a}/sites/{world.a1}/intercoms/{later['id']}/rotate", headers=auth("a-admin")).json()["doors"] == "not_published"


def test_a_controller_reports_only_a_lan_address_for_the_unlock_url(client, world, link):
    """ENT-B-5: what a controller reports becomes the host of the intercom's unlock address only if it is a private address and a port."""
    from app.routes.intercoms import lan_endpoint
    assert lan_endpoint("10.152.0.20:8742") and lan_endpoint("192.168.1.9:8742") and lan_endpoint("127.0.0.1:18701")
    for bad in ("evil.example:80", "8.8.8.8:8742", "10.0.0.1:0", "10.0.0.1:99999", "10.0.0.1/x?:80", "", "[::1]:80", "fe80::1:80"):
        assert not lan_endpoint(bad), bad
    ids = setup_site(client, world, link)
    add(client, world, ids)
    link.store.seen(ids["controller"], NOW, {"local_endpoint": "evil.example:80"})
    assert client.get(f"/tenants/{world.a}/sites/{world.a1}/intercoms", headers=auth("a-admin")).json()[0]["relay_target"] == ""


def path_of(url):
    return "/" + url.split("/", 3)[3] + "0C1105AABBCC.cfg"


@pytest.fixture()
def ic(client, world, link):
    """An intercom that is set up and published: it has fetched its settings."""
    from app.routes.provision import provision_throttle
    provision_throttle.hits.clear()
    ids = setup_site(client, world, link)
    made = add(client, world, ids, sip_server="vox.example", sip_user="door-101", sip_password="sip-one").json()
    link.store.seen(ids["controller"], NOW, {"local_endpoint": "10.152.0.20:8742"})
    base, h = f"/tenants/{world.a}/sites/{world.a1}/intercoms/{made['id']}", auth("a-admin")
    client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=h)
    setup = client.get(f"{base}/setup", headers=h).json()
    assert client.get(path_of(setup["provision_url"])).status_code == 200
    return {"base": base, "h": h, "setup": setup, "ids": ids, "id": made["id"]}


def test_a_leaked_address_stops_at_once_and_hands_out_nothing_new(client, world, link, db, ic):
    """Audit 2026-12-22, ENT-12: the old address used to serve the new secrets for a week, to whoever had it."""
    base, h, old = ic["base"], ic["h"], ic["setup"]
    assert old["admin_password_before"] is None
    r = client.post(f"{base}/rotate", headers=h, json={"leaked": True})
    assert r.status_code == 200 and r.json()["doors"] == "sent"
    assert client.get(path_of(old["provision_url"])).status_code == 404                      # nothing for whoever saw it
    v = r.json()
    assert v["awaiting_new_settings"] and v["address_to_type"] and v["sip_seen_at"]           # its phone password was in the same settings
    new = client.get(f"{base}/setup", headers=h).json()
    # The installer types the new address in: the intercom's web page still takes the password it had.
    assert new["provision_url"] != old["provision_url"] and new["admin_password_before"] == old["admin_password"] != new["admin_password"]
    # Made new again before anyone typed it in: still the first password on its web page.
    assert client.post(f"{base}/rotate", headers=h, json={"leaked": True, "sip_password": "sip-two"}).json()["sip_seen_at"] is None
    new = client.get(f"{base}/setup", headers=h).json()
    assert new["admin_password_before"] == old["admin_password"]
    got = client.get(path_of(new["provision_url"]))
    assert got.status_code == 200 and "Pwd = sip-two" in got.text
    v = client.get(base.rsplit("/", 1)[0], headers=h).json()[0]
    assert not v["awaiting_new_settings"] and not v["address_to_type"]
    assert client.get(f"{base}/setup", headers=h).json()["admin_password_before"] is None
    trail = [a.detail for a in db.execute(select(AuditLog).where(AuditLog.action == "intercom.rotate")).scalars()]
    assert [d["leaked"] for d in trail] == [True, True] and "sip-two" not in str(trail)
    # The phone password typed later, by hand: the same one again changes nothing, another one settles it.
    client.post(f"{base}/rotate", headers=h, json={"leaked": True})
    assert client.patch(base, headers=h, json={"sip_password": "sip-two"}).json()["sip_seen_at"]
    assert client.patch(base, headers=h, json={"sip_password": "sip-three"}).json()["sip_seen_at"] is None


def test_a_routine_change_is_not_made_twice_before_the_intercom_has_the_first(client, world, link, db, ic):
    base, h, old = ic["base"], ic["h"], ic["setup"]
    assert client.post(f"{base}/rotate", headers=h).json()["address_to_type"] is False
    r = client.post(f"{base}/rotate", headers=h)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_fetched_yet"           # it would forget the only address the intercom knows
    first = client.get(f"{base}/setup", headers=h).json()
    assert client.get(path_of(old["provision_url"])).status_code == 200                      # its hourly fetch, from the address it knows
    assert client.post(f"{base}/rotate", headers=h).status_code == 200                        # now it knows the new one
    assert client.get(f"{base}/setup", headers=h).json()["admin_password_before"] == first["admin_password"]
    assert client.get(path_of(first["provision_url"])).status_code == 200
    # A week without a fetch: the old address is over, and the page says that the new one has to be typed in.
    client.post(f"{base}/rotate", headers=h)
    db.execute(text("UPDATE intercom SET provision_prev_until = now() - interval '1 minute', last_fetch_at = now() - interval '8 days'"))
    db.commit()
    v = client.get(base.rsplit("/", 1)[0], headers=h).json()[0]
    assert v["awaiting_new_settings"] and v["address_to_type"]
    assert client.post(f"{base}/rotate", headers=h).status_code == 200


def test_the_installer_says_that_an_intercom_has_a_network_of_its_own(client, world, link):
    """ENT-B-2: its opening key crosses the local network unencrypted."""
    ids = setup_site(client, world, link)
    made = add(client, world, ids).json()
    assert made["own_network"] is False
    r = client.patch(f"/tenants/{world.a}/sites/{world.a1}/intercoms/{made['id']}", headers=auth("a-admin"), json={"own_network": True})
    assert r.json()["own_network"] is True
    assert add(client, world, ids, mac="0C1105000009", own_network=True).json()["own_network"] is True


# ---- HTTPS to entry-link, per intercom (ENT-B-2) ----


def report(link, ids, **inventory):
    link.store.set_inventory(ids["controller"], link.store.get(ids["controller"]).inventory.model_copy(update=inventory))


def came_over_https(link, ids, seq, intercom_id):
    from app.link.protocol import Event
    link.store.add_events(ids["controller"], [Event(seq=seq, occurred_at=NOW, topic="PhotonEntry/Intercom/Encrypted", source={"IntercomId": intercom_id})], NOW)


def test_https_is_switched_on_for_one_intercom_step_by_step(client, world, link, db):
    from app import akuvox
    from app.models import SitePublication
    from app.routes.provision import provision_throttle
    provision_throttle.hits.clear()
    pem = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
    ids = setup_site(client, world, link)
    ic, other = add(client, world, ids).json(), add(client, world, ids, name="Side door intercom", door_id=ids["side"], mac="0C1105AABB02").json()
    assert (ic["relay_tls"], ic["relay_tls_state"], ic["relay_key_was_readable"]) == ("off", "off", False)
    base = f"/tenants/{world.a}/sites/{world.a1}/intercoms"
    url = f"{base}/{ic['id']}"
    link.store.seen(ids["controller"], NOW, {"local_endpoint": "10.152.0.20:8742"})
    client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=auth("a-admin"))
    sent = lambda: {i["id"]: i.get("tls") for i in link.store.latest(ids["controller"])[1]["intercoms"]}  # noqa: E731
    stored = lambda: crypto.open_json(db.execute(select(SitePublication.document)).scalar_one())["intercoms"]  # noqa: E731
    assert sent() == {ic["id"]: None, other["id"]: None} and not any("tls" in i for i in stored())      # an older release must be able to read it
    path = "/" + client.get(f"{url}/setup", headers=auth("a-admin")).json()["provision_url"].split("/", 3)[3]
    fetched = lambda: client.get(path + "0c1105aabbcc.cfg").text  # noqa: E731
    state = lambda: next(i for i in client.get(base, headers=auth("a-admin")).json() if i["id"] == ic["id"])  # noqa: E731

    assert client.patch(url, headers=auth("a-admin"), json={"relay_tls": "maybe"}).status_code == 422
    r = client.patch(url, headers=auth("a-admin"), json={"relay_tls": "pinned"})
    assert r.status_code == 200, r.text
    # Its controller hears of it at once, without a publish. Until that has a certificate, the intercom goes on as before.
    assert r.json()["relay_tls_state"] == "controller" and sent() == {ic["id"]: True, other["id"]: None}
    assert "http://10.152.0.20:8742/v1/relay" in fetched() and client.get(path + akuvox.certificate_name(pem)).status_code == 404
    report(link, ids, certificate=pem)
    assert state()["relay_tls_state"] == "intercom"
    text_ = fetched()
    assert "https://10.152.0.20:8742/v1/relay" in text_ and "OnlyAcceptTrusted = 1" in text_ and akuvox.certificate_name(pem) in text_
    assert client.get(path + akuvox.certificate_name(pem)).text == pem and client.get(path + "ca-1.pem").text.startswith("-----BEGIN")
    assert client.get(path + "ca-3.pem").status_code == client.get(path + "entry-link-0000000000000000.pem").status_code == 404
    assert client.get("/provision/v1/wrong/ca-1.pem").status_code == 404
    # Its controller saw it come over HTTPS. The key was readable until then.
    came_over_https(link, ids, 1, str(uuid.uuid4()))
    came_over_https(link, ids, 2, "rubbish")
    came_over_https(link, ids, 3, other["id"])                                                          # one that is not to use it
    assert state()["relay_tls_state"] == "intercom"
    came_over_https(link, ids, 4, ic["id"])
    assert (state()["relay_tls_state"], state()["relay_key_was_readable"]) == ("used", True)
    client.post(f"{url}/rotate", headers=auth("a-admin"))
    assert (state()["relay_tls_state"], state()["relay_key_was_readable"]) == ("used", False) and sent()[ic["id"]] is True
    # Between the two steps nothing changes at the controller; off again, plain HTTP counts there at once.
    n = link.store.latest(ids["controller"])[0]
    assert client.patch(url, headers=auth("a-admin"), json={"relay_tls": "on"}).json()["relay_tls_state"] == "used"
    assert link.store.latest(ids["controller"])[0] == n
    path = "/" + client.get(f"{url}/setup", headers=auth("a-admin")).json()["provision_url"].split("/", 3)[3]
    assert "https://" in fetched() and "OnlyAcceptTrusted = 0" in fetched()
    assert client.patch(url, headers=auth("a-admin"), json={"relay_tls": "off"}).json()["relay_tls_state"] == "off"
    assert sent() == {ic["id"]: None, other["id"]: None} and not any("tls" in i for i in stored())
    assert "http://10.152.0.20:8742/v1/relay" in fetched() and "OnlyAcceptTrusted = 0" in fetched()


def test_another_controller_has_not_seen_an_intercom_come_over_https(client, world, link, db):
    """Found in review: the app went on saying "HTTPS" where the key counted without it again."""
    from tests.db.test_routes import hello
    ids = setup_site(client, world, link)
    hello(link, "WXYZ-2345")
    ic = add(client, world, ids).json()
    base = f"/tenants/{world.a}/sites/{world.a1}"
    url, h = f"{base}/intercoms/{ic['id']}", auth("a-admin")
    client.patch(url, headers=h, json={"relay_tls": "on"})
    report(link, ids, certificate="-----BEGIN CERTIFICATE-----")
    came_over_https(link, ids, 1, ic["id"])
    state = lambda: next(i for i in client.get(f"{base}/intercoms", headers=h).json())["relay_tls_state"]  # noqa: E731
    assert state() == "used"
    assert client.patch(url, headers=h, json={"door_id": ids["side"]}).json()["relay_tls_state"] == "used"          # the same controller: it knows
    other = client.post(f"/tenants/{world.a}/controllers/claim", json={"code": "WXYZ-2345", "site_id": world.a1, "name": "Back"}, headers=h).json()["id"]
    link.store.set_inventory(other, link.store.get(ids["controller"]).inventory.model_copy(update={"certificate": ""}))
    dock = client.post(f"{base}/doors", headers=h, json={"controller_id": other, "controller_door": "door1", "name": "Dock"}).json()["id"]
    assert client.patch(url, headers=h, json={"door_id": dock}).json()["relay_tls_state"] == "controller"
    # The same when the controller of its door is replaced.
    client.patch(url, headers=h, json={"door_id": ids["side"]})
    came_over_https(link, ids, 2, ic["id"])
    assert state() == "used"
    client.delete(f"{base}/doors/{dock}", headers=h)
    r = client.post(f"/tenants/{world.a}/controllers/{ids['controller']}/replace", headers=h, json={"by": other, "doors": {ids["front"]: "door1", ids["side"]: "door2"}})
    assert r.status_code == 200, r.text
    assert state() == "controller"


def test_https_at_a_site_that_was_never_published(client, world, link):
    ids = setup_site(client, world, link)
    ic = add(client, world, ids).json()
    url = f"/tenants/{world.a}/sites/{world.a1}/intercoms/{ic['id']}"
    assert client.patch(url, headers=auth("a-admin"), json={"relay_tls": "on"}).json()["relay_tls_state"] == "controller"
    client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=auth("a-admin"))
    assert link.store.latest(ids["controller"])[1]["intercoms"][0]["tls"] is True


def test_only_the_system_says_that_an_intercom_used_https(client, world, link):
    ids = setup_site(client, world, link)
    add(client, world, ids)
    with as_person(world.pid("a-admin")) as s, pytest.raises(ProgrammingError, match="permission denied"):
        s.execute(text("UPDATE intercom SET relay_tls_seen_at = now()"))
