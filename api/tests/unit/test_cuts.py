"""What a change to a site's setup takes away, and what still waits for a publish (audit 2026-12-22, ENT-6)."""
from __future__ import annotations

import copy
import random

import pytest

from app import cuts
from app.document import SiteDocument

WEEK = ["mo", "tu", "we", "th", "fr"]


def sched(sid, start="08:00", end="18:00", days=WEEK, holidays="off", name=None):
    return {"id": sid, "name": name or sid, "windows": [{"days": list(days), "start": start, "end": end}], "on_holidays": holidays}


def door(did, unlock=None):
    return {"id": did, "name": did, "controller_id": "c1", "controller_door": f"cd-{did}", "access_time_s": 7, "open_too_long_s": 30, "pre_alarm_s": 5,
            "unlock_schedule_id": unlock}


def group(gid, *rules, test=False):
    return {"id": gid, "name": gid, "rules": [{"doors": list(ds), "schedule_id": s} for ds, s in rules], "installer_test": test}


def site(**over):
    """Published and drafts start out the same: two doors, office hours, Staff and Cleaners, an intercom, one holiday, two people."""
    d = {"site_id": "s1", "timezone": "America/New_York", "holiday_calendar_id": "site",
         "holiday_calendars": [{"id": "site", "name": "Holidays", "days": [{"day": "2026-12-25", "name": "Christmas"}]}],
         "schedules": [sched("office"), sched("evening", "17:00", "21:00")],
         "doors": [door("front", "office"), door("side")],
         "access_groups": [group("staff", (["front", "side"], "office")), group("cleaners", (["side"], "evening"))],
         "intercoms": [{"id": "i1", "name": "i1", "door_id": "front", "secret_sha256": "a" * 64}],
         "cardholders": [{"id": "alice", "name": "Alice", "groups": ["staff"], "credentials": []},
                         {"id": "carl", "name": "Carl", "groups": ["cleaners", "staff"], "credentials": []},
                         {"id": "dora", "name": "Dora", "groups": ["cleaners"], "credentials": []}],
         "commissioned_doors": ["front", "side"]}
    d.update(over)
    return copy.deepcopy(d)


def result(published, drafts):
    """The cut, checked: still a valid document, and cutting again changes nothing."""
    out = cuts.cut(published, drafts)
    assert SiteDocument.model_validate(out).problems() == []
    assert cuts.cut(out, drafts) == out
    return out


def rules(doc, gid):
    return next(g["rules"] for g in doc["access_groups"] if g["id"] == gid)


def test_nothing_taken_away_changes_nothing():
    assert result(site(), site()) == site()
    more = site(schedules=[sched("office", "06:00", "22:00"), sched("evening", "17:00", "21:00"), sched("night", "21:00", "24:00")],
                access_groups=[group("staff", (["front", "side"], "office"), (["side"], None)), group("cleaners", (["side", "front"], "evening")),
                               group("new", (["front"], None))],
                holiday_calendar_id=None, holiday_calendars=[], doors=[door("front", "office"), door("side", "office")])
    assert result(site(), more) == site()                                   # longer hours, more doors, a new group, no holidays: all wait
    old = {k: v for k, v in site().items() if k not in ("intercoms", "holiday_calendars", "holiday_calendar_id")}    # an older snapshot
    assert "intercoms" not in result(old, site(holiday_calendar_id=None, holiday_calendars=[]))


def test_a_removed_group_and_a_removed_door():
    out = result(site(), site(access_groups=[group("staff", (["front", "side"], "office"))]))
    assert [g["id"] for g in out["access_groups"]] == ["staff"]
    assert {c["id"]: c["groups"] for c in out["cardholders"]} == {"alice": ["staff"], "carl": ["staff"]}
    # The door stays in the settings, so its controller is told that nobody opens it any more; a group left with no door goes.
    out = result(site(), site(doors=[door("front", "office")], access_groups=[group("staff", (["front"], "office"))]))
    assert rules(out, "staff") == [{"doors": ["front"], "schedule_id": "office"}] and [d["id"] for d in out["doors"]] == ["front", "side"]
    assert [g["id"] for g in out["access_groups"]] == ["staff"]
    out = result(site(), site(doors=[door("side")], access_groups=[group("staff", (["side"], "office"))], intercoms=[]))
    assert out["doors"][0]["unlock_schedule_id"] is None and out["intercoms"] == []


def test_a_shorter_schedule_and_one_that_moved():
    out = result(site(), site(schedules=[sched("office", "09:00", "20:00"), sched("evening", "17:00", "21:00")]))
    assert out["schedules"][0]["windows"] == [{"days": WEEK, "start": "09:00", "end": "18:00"}]      # the later start at once, the longer day waits
    out = result(site(), site(schedules=[sched("office", days=["sa"]), sched("evening", "17:00", "21:00")]))
    assert [g["id"] for g in out["access_groups"]] == ["cleaners"] and out["doors"][0]["unlock_schedule_id"] is None
    assert [s["id"] for s in out["schedules"]] == ["evening"]
    out = result(site(schedules=[sched("office", holidays="normal"), sched("evening", "17:00", "21:00")]), site())
    assert out["schedules"][0]["on_holidays"] == "off"
    assert result(site(), site(schedules=[sched("office", holidays="normal"), sched("evening", "17:00", "21:00")])) == site()


def test_a_rule_given_another_schedule_keeps_the_hours_both_allow():
    # From office hours to the evening's: 17 to 18 is all that both allow. No schedule has those hours, so one is made for them.
    out = result(site(), site(access_groups=[group("staff", (["front", "side"], "evening")), group("cleaners", (["side"], "evening"))]))
    sid = rules(out, "staff")[0]["schedule_id"]
    made = next(s for s in out["schedules"] if s["id"] == sid)
    assert made["windows"] == [{"days": WEEK, "start": "17:00", "end": "18:00"}] and sid not in ("office", "evening")
    assert rules(out, "cleaners") == rules(site(), "cleaners")
    # The next cut, by hours that already have a schedule of their own: that schedule is used, not made twice.
    after = result(out, site(access_groups=[group("staff", (["front"], "evening")), group("cleaners", (["side"], "evening"))]))
    assert rules(after, "staff") == [{"doors": ["front"], "schedule_id": sid}] and [s["id"] for s in after["schedules"]].count(sid) == 1


def test_from_at_all_times_to_a_schedule():
    published = site(access_groups=[group("staff", (["front", "side"], None)), group("cleaners", (["side"], None))])
    out = result(published, site(access_groups=[group("staff", (["front", "side"], "office")), group("cleaners", (["side"], None))]))
    assert rules(out, "staff") == [{"doors": ["front", "side"], "schedule_id": "office"}] and rules(out, "cleaners")[0]["schedule_id"] is None
    # A schedule made since the last publish comes along with its own id: nothing is left for a publish to change.
    night = site(schedules=[*site()["schedules"], sched("night", "21:00", "24:00")],
                 access_groups=[group("staff", (["front", "side"], None)), group("cleaners", (["side"], "night"))])
    out = result(published, night)
    assert rules(out, "cleaners") == [{"doors": ["side"], "schedule_id": "night"}] and [s["id"] for s in out["schedules"]][-1] == "night"
    assert cuts.differences(out, night) == []


def test_a_door_split_between_two_schedules():
    published = site(access_groups=[group("staff", (["front", "side"], None))], cardholders=[])
    drafts = site(access_groups=[group("staff", (["front", "side"], "office"), (["side"], "evening"))], cardholders=[])
    out = result(published, drafts)
    assert rules(out, "staff") == [{"doors": ["front", "side"], "schedule_id": "office"}, {"doors": ["side"], "schedule_id": "evening"}]
    assert cuts.differences(out, drafts) == []


def test_two_rules_on_the_same_shortened_schedule():
    """Staff still have the published office hours through a longer schedule; the door's own unlocking follows the shortened one."""
    drafts = site(schedules=[sched("office", "08:00", "12:00"), sched("evening", "17:00", "21:00"), sched("long", "06:00", "22:00")],
                  access_groups=[group("staff", (["front", "side"], "long")), group("cleaners", (["side"], "evening"))])
    out = result(site(), drafts)
    hours = {s["id"]: s["windows"][0]["end"] for s in out["schedules"]}
    assert hours[rules(out, "staff")[0]["schedule_id"]] == "18:00" and hours[out["doors"][0]["unlock_schedule_id"]] == "12:00"


def test_new_holidays_count_at_once():
    new = [{"id": "site", "name": "Holidays", "days": [{"day": "2026-11-26", "name": "Thanksgiving"}]}]
    out = result(site(), site(holiday_calendars=new))
    assert [d["day"] for d in out["holiday_calendars"][0]["days"]] == ["2026-11-26", "2026-12-25"]
    out = result(site(holiday_calendar_id=None, holiday_calendars=[]), site(holiday_calendars=new))
    assert out["holiday_calendar_id"] == "site" and len(out["holiday_calendars"][0]["days"]) == 1


def test_an_intercom_moved_or_given_a_new_key():
    moved = [{"id": "i1", "name": "i1", "door_id": "side", "secret_sha256": "a" * 64}]
    assert result(site(), site(intercoms=moved))["intercoms"] == []
    renewed = [{"id": "i1", "name": "i1", "door_id": "front", "secret_sha256": "b" * 64}]
    assert result(site(), site(intercoms=renewed))["intercoms"] == renewed


def test_an_installer_test_group_loses_its_mark():
    published = site(access_groups=[group("staff", (["front", "side"], "office"), test=True), group("cleaners", (["side"], "evening"))])
    assert result(published, site())["access_groups"][0]["installer_test"] is False
    assert result(site(), published) == site()                              # marking one waits


def test_hours_and_windows():
    w = cuts.when({"windows": [{"days": ["mo", "tu"], "start": "08:00", "end": "12:00"}, {"days": ["mo"], "start": "11:00", "end": "13:00"},
                               {"days": ["su"], "start": "20:00", "end": "24:00"}]})
    assert w.hours == (("mo", ((480, 780),)), ("tu", ((480, 720),)), ("su", ((1200, 1440),)))
    assert cuts.windows(w)[-1] == {"days": ["su"], "start": "20:00", "end": "24:00"}
    assert cuts.both(w, cuts.ALWAYS) is w and cuts.both(cuts.ALWAYS, w) is w and cuts.both(w, cuts.NEVER).hours == ()


@pytest.mark.parametrize("part, over", [
    ("access", {"access_groups": [group("staff", (["front"], "office")), group("cleaners", (["side"], "evening"))]}),
    ("holidays", {"holiday_calendars": [{"id": "site", "name": "Holidays", "days": []}]}),
    ("doors", {"doors": [door("front", "office"), door("side", "office")]}),
    ("people", {"cardholders": site()["cardholders"][:2]}),
    ("intercoms", {"intercoms": []}),
    ("time_zone", {"timezone": "America/Chicago"}),
])
def test_what_a_publish_would_change(part, over):
    assert cuts.differences(site(), site()) == []
    assert cuts.differences(site(), site(**over)) == [part]


def test_differences_in_words_only_and_visitors_do_not_count():
    renamed = site(schedules=[sched("office", name="Hours"), sched("evening", "17:00", "21:00"), sched("unused", "01:00", "02:00")],
                   access_groups=[group("cleaners", (["side"], "evening")), group("staff", (["side"], "office"), (["front"], "office"))])
    assert cuts.differences(site(), renamed) == []
    soon = site()
    soon["cardholders"][0]["valid_to"] = "2026-12-24T17:00:00-05:00"
    later = site()
    later["cardholders"][0]["valid_to"] = "2026-12-24T22:00:00Z"
    assert cuts.differences(soon, later) == [] and cuts.differences(site(), later) == ["people"]
    assert cuts.differences(site(), site(cardholders=site()["cardholders"][:2]), {"dora"}) == []


def opens(doc, holiday):
    """Every (group, door, day, minute) at which the document opens a door; and the doors that unlock on their own, as group None."""
    hours = {s["id"]: set() for s in doc["schedules"]}
    for s in doc["schedules"]:
        w = cuts.when(s)
        if not (holiday and w.off_on_holidays):
            hours[s["id"]] = {(d, m) for d, spans in w.hours for a, b in spans for m in range(a, b, 60)}
    always = {(d, m) for d in WEEK + ["sa", "su"] for m in range(0, 1440, 60)}
    out = {(g["id"], d, *t) for g in doc["access_groups"] for r in g["rules"] for d in r["doors"] for t in (hours[r["schedule_id"]] if r["schedule_id"] else always)}
    return out | {(None, d["id"], *t) for d in doc["doors"] if d["unlock_schedule_id"] for t in hours[d["unlock_schedule_id"]]}


def test_a_cut_is_exactly_what_both_allow():
    """Hundreds of random sites: at every hour the doors open to a group when both the published settings and the drafts say so, never otherwise."""
    rnd = random.Random(20261222)

    def some_site():
        def windows():
            return [{"days": rnd.sample(WEEK, rnd.randint(1, 3)), "start": f"{a:02d}:00", "end": f"{b:02d}:00"}
                    for a, b in (sorted(rnd.sample(range(25), 2)) for _ in range(rnd.randint(1, 3)))]
        names = rnd.sample(["s1", "s2", "s3", "s4"], rnd.randint(1, 4))
        schedules = [{"id": n, "name": n, "windows": windows(), "on_holidays": rnd.choice(["off", "normal"])} for n in names]
        doors = rnd.sample(["d1", "d2", "d3"], rnd.randint(1, 3))
        return {**site(cardholders=[], intercoms=[]), "schedules": schedules, "doors": [door(d, rnd.choice([None, *names])) for d in doors],
                "access_groups": [group(g, *((rnd.sample(doors, rnd.randint(1, len(doors))), rnd.choice([None, *names])) for _ in range(rnd.randint(1, 3))))
                                  for g in rnd.sample(["g1", "g2"], rnd.randint(1, 2))]}
    for _ in range(300):
        published, drafts = some_site(), some_site()
        out = result(published, drafts)
        for holiday in (False, True):
            assert opens(out, holiday) == opens(published, holiday) & opens(drafts, holiday)
