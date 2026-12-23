"""The event log as evidence (audit 2026-12-22, ENT-16): names as they were, the export, and who can open a door now."""
from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from app.db import SystemSession, owner_engine
from app.link.protocol import Event
from app.models import AuditLog, DoorEvent, DoorEventPerson, PendingRepublish
from app.routes import actions
from tests.db.conftest import as_person, auth
from tests.db.test_routes import add_holder, setup_site

GRANTED = "AccessControl/AccessGranted/Credential"


@pytest.fixture()
def site(client, world, link):
    """Alice opened the front door twice on the evening of December 21, 2026, at the site; the side door was forced in between."""
    ids = setup_site(client, world, link)
    ids["alice"], _ = add_holder(client, world, ids)
    ids["bob"], _ = add_holder(client, world, ids, name="=Bob()", number=20001)
    client.post(f"/tenants/{world.a}/sites/{world.a1}/publish", headers=auth("a-admin"))
    at = datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc)                                   # 10 PM on the 21st in New York
    who = lambda h: {"CredentialHolderName": f"pe-u-{h}"}                                    # noqa: E731
    link.store.add_events(ids["controller"], [
        Event(seq=1, occurred_at=at, topic=GRANTED, source={"AccessPointToken": "ap1in"}, data=who(ids["alice"])),
        Event(seq=2, occurred_at=at + timedelta(minutes=1), topic="Door/State/DoorAlarm", source={"DoorToken": "door2"}, data={"State": "DoorForcedOpen"}),
        Event(seq=3, occurred_at=at + timedelta(hours=4), topic=GRANTED, source={"AccessPointToken": "ap1in"}, data=who(ids["bob"])),
        Event(seq=4, occurred_at=at + timedelta(hours=4), topic=GRANTED, source={"AccessPointToken": "nowhere"}, data=who(uuid.uuid4())),
    ], at)
    return ids


def export(client, world, who="a-admin", first="2026-12-21", last="2026-12-21", **params):
    r = client.get(f"/tenants/{world.a}/sites/{world.a1}/events.csv", headers=auth(who), params={"from": first, "to": last, **params})
    return r, list(csv.DictReader(io.StringIO(r.text.lstrip("﻿")))) if r.status_code == 200 else None


def test_the_log_keeps_the_names_there_were(client, world, link, db, site):
    base, h = f"/tenants/{world.a}", auth("a-admin")
    seen = lambda who="a-admin": [(e["seq"], e["door"], e["cardholder"]) for e in client.get(f"{base}/sites/{world.a1}/events", headers=auth(who)).json()]   # noqa: E731
    before = seen()
    assert sorted(before) == [(1, "Front door", "Alice Smith"), (2, "Side door", None), (3, "Front door", "=Bob()"), (4, None, None)]
    client.patch(f"{base}/cardholders/{site['alice']}", headers=h, json={"name": "Alice Jones"})
    client.delete(f"{base}/cardholders/{site['bob']}", headers=h)
    client.patch(f"{base}/sites/{world.a1}/doors/{site['front']}", headers=h, json={"name": "Lobby"})
    assert seen() == before                                                                # what happened stays what it was
    assert {c for _, _, c in seen("a-viewer")} == {None}                                   # viewers see no names, here or in the database
    with as_person(world.pid("a-viewer")) as s:
        assert s.execute(select(DoorEvent.seq)).all() and s.execute(select(DoorEventPerson)).all() == []
    with as_person(world.pid("b-owner")) as s:
        assert s.execute(select(DoorEventPerson)).all() == []


def test_nobody_changes_an_event_not_even_the_system(db, site):
    for sql in ("UPDATE door_event SET topic = 'x'", "UPDATE door_event_person SET name = 'x'"):
        with SystemSession() as s, pytest.raises(ProgrammingError, match="permission denied"):
            s.execute(text(sql))


def test_the_export_is_whole_days_at_the_site_in_order_and_recorded(client, world, link, db, site):
    r, rows = export(client, world)
    assert r.status_code == 200 and r.headers["content-disposition"] == 'attachment; filename="cw-main-events-2026-12-21-to-2026-12-21.csv"'
    assert [(x["Event number"], x["Time at the site"], x["Time (UTC)"], x["Door"], x["What happened"], x["Person"]) for x in rows] == [
        ("1", "2026-12-21 22:00:00 EST", "2026-12-22 03:00:00", "Front door", "Access granted", "Alice Smith"),
        ("2", "2026-12-21 22:01:00 EST", "2026-12-22 03:01:00", "Side door", "Door forced open", "")]
    _, rows = export(client, world, last="2026-12-22")
    assert [x["Event number"] for x in rows] == ["1", "2", "3", "4"]
    assert rows[2]["Person"] == "'=Bob()" and rows[2]["Controller"] == "Front desk"          # a name is never a formula in a spreadsheet
    _, rows = export(client, world, last="2026-12-22", door_id=site["side"])
    assert [x["Event number"] for x in rows] == ["2"]
    _, rows = export(client, world, last="2026-12-22", door_id=site["front"])
    assert [x["Event number"] for x in rows] == ["1", "3"]
    _, rows = export(client, world, last="2026-12-22", cardholder_id=site["bob"])
    assert [x["Event number"] for x in rows] == ["3"]
    trail = db.execute(select(AuditLog).where(AuditLog.action == "events.export").order_by(AuditLog.id)).scalars().all()
    assert len(trail) == 5 and trail[0].detail == {"first": "2026-12-21", "last": "2026-12-21", "rows": 2} and trail[-1].detail["cardholder"] == site["bob"]


def test_what_an_export_refuses(client, world, link, site, monkeypatch):
    assert {x["Person"] for x in export(client, world, who="a-viewer", last="2026-12-22")[1]} == {""}      # a viewer's file has no names either
    assert export(client, world, who="a-viewer", cardholder_id=site["bob"])[0].status_code == 403
    assert export(client, world, who="a-viewer-s2")[0].status_code == 404
    assert export(client, world, first="2026-12-22", last="2026-12-21")[0].status_code == 422
    assert export(client, world, first="2025-12-01", last="2026-12-21")[0].status_code == 422
    assert export(client, world, door_id=str(uuid.uuid4()))[0].status_code == 404
    monkeypatch.setattr(actions, "EXPORT_PAGE", 1)
    assert len(export(client, world, last="2026-12-22")[1]) == 4                             # however many pages it takes
    monkeypatch.setattr(actions, "EXPORT_ROWS", 3)
    r, _ = export(client, world, last="2026-12-22")
    assert r.status_code == 422 and "4 events: choose a shorter period" in r.json()["detail"]["detail"]


def test_who_can_open_a_door_right_now(client, world, link, db, monkeypatch, site):
    url = f"/tenants/{world.a}/sites/{world.a1}/doors/{site['side']}/who"
    monkeypatch.setattr(actions, "utcnow", lambda: datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc))      # Monday, 10 AM
    got = client.get(url, headers=auth("a-op")).json()
    assert [(p["name"], p["groups"], p["cards"]) for p in got["people"]] == [("=Bob()", ["Staff"], 1), ("Alice Smith", ["Staff"], 1)]
    assert got["door"] == "Side door" and got["behind"] is True and got["unlocked"] is False and got["locked_down"] is False
    # From what the doors were sent, not from drafts: a card added since is not at the doors.
    add_holder(client, world, site, name="Carl Draft", number=30001)
    assert [p["name"] for p in client.get(url, headers=auth("a-op")).json()["people"]] == ["=Bob()", "Alice Smith"]
    db.execute(text("UPDATE controller SET applied_version = 99"))
    db.commit()
    front = client.get(url.replace(site["side"], site["front"]), headers=auth("a-op")).json()
    assert front["unlocked"] is True and front["behind"] is False
    monkeypatch.setattr(actions, "utcnow", lambda: datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc))      # Sunday
    assert client.get(url, headers=auth("a-op")).json()["people"] == []
    client.post(f"/tenants/{world.a}/sites/{world.a1}/lockdown", headers=auth("a-op"), json={"on": True, "reason": "Drill"})
    assert client.get(url, headers=auth("a-op")).json()["locked_down"] is False                # asked for, not confirmed: cards may still work there
    db.execute(text("UPDATE link_command SET done = true, ok = true"))
    db.commit()
    assert client.get(url, headers=auth("a-op")).json()["locked_down"] is True
    # A removal that could not be sent to a controller yet: whoever it took off the list may still get in.
    assert client.get(url, headers=auth("a-op")).json()["behind"] is False
    db.add(PendingRepublish(site_id=uuid.UUID(world.a1), tenant_id=uuid.UUID(world.a), since=datetime.now(timezone.utc), error="no doors reported"))
    db.commit()
    assert client.get(url, headers=auth("a-op")).json()["behind"] is True
    assert client.get(url, headers=auth("a-viewer")).status_code == 403
    assert client.get(url.replace(site["side"], str(uuid.uuid4())), headers=auth("a-op")).status_code == 404
    annex = setup_site(client, world, link, site=world.a2, code="WXYZ-2345")
    r = client.get(f"/tenants/{world.a}/sites/{world.a2}/doors/{annex['side']}/who", headers=auth("a-admin"))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_published"


def test_the_migration_gives_older_events_the_names_there_are(client, world, link, db, site):
    import importlib.util
    import pathlib
    path = pathlib.Path(__file__).resolve().parents[2] / "alembic" / "versions" / "0024_event_names.py"
    spec = importlib.util.spec_from_file_location("m0024", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    sql = []
    m.op = type("Op", (), {"execute": staticmethod(sql.append)})
    m.upgrade()
    fill = next(s for s in sql if s.startswith("INSERT INTO door_event_person"))
    with owner_engine.begin() as c:
        c.execute(text("DELETE FROM door_event_person"))
        c.execute(text(fill))
    db.expire_all()
    assert sorted(db.execute(select(DoorEventPerson.seq, DoorEventPerson.name)).all()) == [(1, "Alice Smith"), (3, "=Bob()")]
