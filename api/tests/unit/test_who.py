"""Who can open a door right now (app/who.py; audit 2026-12-22, ENT-16)."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app import who
from app.document import SiteDocument

NY = ZoneInfo("America/New_York")
MONDAY = datetime(2026, 12, 21, 10, 0, tzinfo=NY)
CHRISTMAS = datetime(2026, 12, 25, 10, 0, tzinfo=NY)


def card(cid, n, **over):
    return {"id": cid, "kind": "card", "card": {"format": "w34", "number": n}, **over}


def person(pid, name, groups, *creds, **over):
    return {"id": pid, "name": name, "groups": groups, "credentials": list(creds), **over}


def site(**over):
    return SiteDocument.model_validate({
        "site_id": "s1", "timezone": "America/New_York", "holiday_calendar_id": "site",
        "holiday_calendars": [{"id": "site", "name": "Holidays", "days": [{"day": "2026-12-25", "name": "Christmas"}]}],
        "schedules": [{"id": "office", "name": "Office", "windows": [{"days": ["mo", "fr"], "start": "08:00", "end": "18:00"}], "on_holidays": "off"},
                      {"id": "any", "name": "Holidays too", "windows": [{"days": ["mo", "fr"], "start": "08:00", "end": "18:00"}], "on_holidays": "normal"}],
        "doors": [{"id": "front", "name": "Front", "controller_id": "c", "controller_door": "1", "unlock_schedule_id": "office"},
                  {"id": "side", "name": "Side", "controller_id": "c", "controller_door": "2"}],
        "access_groups": [{"id": "staff", "name": "Staff", "rules": [{"doors": ["front", "side"], "schedule_id": "office"}]},
                          {"id": "guards", "name": "Guards", "rules": [{"doors": ["side"]}]},
                          {"id": "test", "name": "Installer", "rules": [{"doors": ["side"], "schedule_id": "any"}], "installer_test": True}],
        "cardholders": [
            person("p1", "Zoe", ["staff"], card("k1", 1), {"id": "k2", "kind": "pin", "pin": "482190"}),
            person("p2", "ann", ["guards", "staff"], card("k3", 2), card("k4", 3, enabled=False)),
            person("p3", "Sam Suspended", ["guards"], card("k5", 4), suspended=True),
            person("p4", "Lee Late", ["guards"], card("k6", 5), valid_to=(MONDAY - timedelta(days=1)).isoformat()),
            person("p5", "Eve Early", ["guards"], card("k7", 6, valid_from=(MONDAY + timedelta(days=1)).isoformat())),
            person("p6", "Ina Installer", ["test"], card("k8", 7)), person("p7", "No Card", ["guards"])],
        "commissioned_doors": ["front", "side"], **over})


def names(doc, door, at):
    return [p["name"] for p in who.can_open(doc, door, at)]


def test_everybody_whose_card_or_pin_works_now_and_nobody_else():
    assert who.can_open(site(), "side", MONDAY) == [
        {"id": "p2", "name": "ann", "groups": ["Guards", "Staff"], "cards": 1, "pins": 0},
        {"id": "p6", "name": "Ina Installer", "groups": ["Installer"], "cards": 1, "pins": 0},
        {"id": "p1", "name": "Zoe", "groups": ["Staff"], "cards": 1, "pins": 1}]
    assert names(site(), "front", MONDAY) == ["ann", "Zoe"]
    assert names(site(), "side", MONDAY + timedelta(days=1)) == ["ann", "Eve Early"]                       # Tuesday: only "at all times"
    assert names(site(), "side", MONDAY.replace(hour=18)) == ["ann"] and names(site(), "side", MONDAY.replace(hour=8)) == ["ann", "Ina Installer", "Zoe"]


def test_a_holiday_and_a_site_without_a_calendar():
    assert names(site(), "side", CHRISTMAS) == ["ann", "Eve Early", "Ina Installer"]
    assert names(site(holiday_calendar_id=None, holiday_calendars=[]), "front", CHRISTMAS) == ["ann", "Zoe"]


def test_a_door_that_is_not_signed_off_opens_to_the_installer_only():
    assert names(site(commissioned_doors=["front"]), "side", MONDAY) == ["Ina Installer"]
    assert names(site(commissioned_doors=None), "side", MONDAY) == ["ann", "Ina Installer", "Zoe"]


def test_a_door_that_stands_unlocked():
    assert who.unlocked(site(), "front", MONDAY) and not who.unlocked(site(), "side", MONDAY) and not who.unlocked(site(), "gone", MONDAY)
    assert not who.unlocked(site(), "front", CHRISTMAS) and not who.unlocked(site(commissioned_doors=[]), "front", MONDAY)
    assert who.unlocked(site(commissioned_doors=None), "front", MONDAY)
