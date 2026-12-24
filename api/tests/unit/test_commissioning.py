"""The commissioning rules (app/commissioning.py): what a record needs before it may be signed, by state, and when a door is in service."""
from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from app import commissioning as c

TODAY = date(2026, 11, 14)
GOOD = c.Record(jurisdiction="PA", lock_type="strike_fail_secure", failure_state="fail_secure", special_locking="none", fire_release="none_present",
                fire_tested_on=None, fire_tested_by="", rex_checked=True, contact_checked=True, reader_ul_verified=False,
                ahj_reference="Permit 2026-0412", installer="Ann Lee", egress="Lever, free egress",
                exit_power_off=True, exit_controller_off=True, exit_lockdown=True, exit_path="mechanical")
PA, OH, WV = "1 Mill Road, Pittsburgh PA 15212", "200 Main St, Columbus, OH 43215", "5 Capitol St, Charleston, WV"
SP_LV = c.LicenseFacts("WV", "wv_sp_lv", date(2027, 6, 30), False)


@pytest.mark.parametrize("address,state", [
    ("1 Mill Road, Pittsburgh PA 15212", "PA"), ("200 Main St, Columbus, OH 43215-1234", "OH"), ("5 Capitol St, Charleston, WV", "WV"),
    ("9 River Rd, Wheeling, West Virginia 26003, USA", "WV"), ("12 Lake Ave, Toledo, Ohio", "OH"), ("1 Broad St, Philadelphia, Pennsylvania 19107", "PA"),
    ("10 Elm St, Paris, France", None), ("", None), ("44 Park Ave, New York NY 10016", None),
])
def test_the_state_from_a_sites_address(address, state):
    assert c.state_of(address) == state


def test_what_an_address_says_about_the_state():
    assert [c.place_of(a) for a in (PA, OH, WV)] == ["PA", "OH", "WV"]
    assert c.place_of("44 Park Ave, New York NY 10016") == "ZZ" and c.place_of("1 Peachtree St, Atlanta, GA 30303-1234, USA") == "ZZ"
    assert c.place_of("1 Mill Road") is None and c.place_of("") is None and c.place_of("10 Elm St, Paris, France") is None


def test_a_complete_record_in_pennsylvania_needs_no_license():
    assert c.problems(GOOD, None, TODAY, PA) == []


@pytest.mark.parametrize("change,words", [
    ({"lock_type": "rope"}, "lock type"), ({"failure_state": "maybe"}, "fail-secure or fail-safe"),
    ({"lock_type": "maglock", "failure_state": "fail_secure", "special_locking": "sensor_release", "reader_ul_verified": True}, "magnetic lock is fail-safe"),
    ({"lock_type": "maglock", "failure_state": "fail_safe"}, "needs sensor release"),
    ({"special_locking": "lockout"}, "special locking applies"),
    ({"special_locking": "delayed_egress"}, "UL-verified reader"),
    ({"fire_release": "tested"}, "when the fire release was tested"),
    ({"fire_release": "tested", "fire_tested_on": date(2026, 12, 1), "fire_tested_by": "Bo"}, "in the future"),
    ({"fire_release": "skipped"}, "none at this door"),
    ({"rex_checked": False}, "request-to-exit"), ({"contact_checked": False}, "door contact"),
    ({"egress": " "}, "egress hardware"), ({"ahj_reference": ""}, "AHJ reference"), ({"installer": ""}, "the installer"),
    ({"jurisdiction": "NY"}, "PA, OH, WV"),
    # The audit of 2026-12-22 (ENT-8): each of these could be signed before.
    ({"lock_type": "maglock", "failure_state": "fail_safe", "special_locking": "sensor_release", "reader_ul_verified": True}, "needs a fire release"),
    ({"special_locking": "delayed_egress", "reader_ul_verified": True}, "needs a fire release"),
    ({"special_locking": "controlled_egress", "reader_ul_verified": True}, "needs a fire release"),
    ({"lock_type": "strike_fail_safe"}, "contradict"), ({"failure_state": "fail_safe"}, "contradict"),
    ({"lock_type": "lever_fail_safe"}, "contradict"), ({"lock_type": "lever_fail_secure", "failure_state": "fail_safe"}, "contradict"),
    ({"fire_release": "tested", "fire_tested_on": date(2016, 11, 14), "fire_tested_by": "Bo"}, "more than 90 days ago"),
    ({"fire_release": "tested", "fire_tested_on": date(2026, 8, 15), "fire_tested_by": "Bo"}, "more than 90 days ago"),
    ({"jurisdiction": "ZZ"}, "in Pennsylvania: say why this door is recorded in another state"),
    ({"jurisdiction": "OH", "state_reason": "  "}, "in Pennsylvania: say why this door is recorded in Ohio"),
    ({"exit_power_off": False}, "leaving through the door with the power off"),
    ({"exit_controller_off": False}, "leaving through the door with the controller off"),
    ({"exit_lockdown": False}, "leaving through the door during a lockdown"),
])
def test_each_missing_part_is_named(change, words):
    found = c.problems(replace(GOOD, **change), None, TODAY, PA)
    assert len([p for p in found if words in p]) == 1, found


def test_nothing_about_leaving_is_assumed():
    r = c.Record(**{k: getattr(GOOD, k) for k in GOOD.__dataclass_fields__ if not k.startswith("exit_")})
    assert len([p for p in c.problems(r, None, TODAY, PA) if "leaving" in p]) == 3


def test_either_wired_state_where_the_lock_type_does_not_say():
    for lock in ("exit_device", "gate_operator", "other"):
        for state in ("fail_secure", "fail_safe"):
            assert c.problems(replace(GOOD, lock_type=lock, failure_state=state), None, TODAY, PA) == []


def test_the_state_against_the_address():
    elsewhere = replace(GOOD, jurisdiction="ZZ")
    assert c.problems(elsewhere, None, TODAY, "44 Park Ave, New York NY 10016") == []
    assert "does not name its state" in c.problems(elsewhere, None, TODAY, "")[0]                  # a missing address skips no license
    assert "does not name its state" in c.problems(GOOD, None, TODAY, "1 Mill Road")[0]
    assert c.problems(replace(GOOD, state_reason="On site in Pittsburgh"), None, TODAY, "") == []
    assert c.problems(replace(elsewhere, state_reason="The gate is across the line in Maryland"), None, TODAY, PA) == []
    assert "West Virginia: say why" in c.problems(elsewhere, None, TODAY, WV)[0]


def test_ohio_names_the_fire_certificate_where_there_is_a_fire_release():
    tied = replace(GOOD, jurisdiction="OH", fire_release="tested", fire_tested_on=TODAY, fire_tested_by="Bo Fire")
    fire = c.LicenseFacts("OH", "oh_fire_protection", date(2027, 6, 30), False)
    assert c.problems(replace(GOOD, jurisdiction="OH"), None, TODAY, OH) == []
    assert "a door with a fire release names the installer's State Fire Marshal fire protection certification" in c.problems(tied, None, TODAY, OH)[0]
    assert "fire protection certification" in c.problems(tied, replace(fire, kind="oh_ocilb_electrical"), TODAY, OH)[0]
    assert c.problems(tied, fire, TODAY, OH) == []
    assert c.problems(replace(tied, jurisdiction="PA"), None, TODAY, PA) == []


def test_a_tested_fire_release_and_special_locking_done_right():
    r = replace(GOOD, lock_type="maglock", failure_state="fail_safe", special_locking="sensor_release", reader_ul_verified=True, exit_path="power_cut",
                fire_release="tested", fire_tested_on=TODAY, fire_tested_by="Bo Fire")
    assert c.problems(r, None, TODAY, PA) == []
    assert c.problems(replace(r, fire_tested_on=date(2026, 8, 16)), None, TODAY, PA) == []            # 90 days ago


def test_west_virginia_needs_a_current_sp_lv_license_for_the_state():
    wv = replace(GOOD, jurisdiction="WV")
    assert "SP-LV" in c.problems(wv, None, TODAY, WV)[0]
    assert c.problems(wv, SP_LV, TODAY, WV) == []
    assert "the installer's Specialty" in c.problems(wv, replace(SP_LV, kind="wv_contractor"), TODAY, WV)[0]
    assert "expired on 2026-11-13" in c.problems(wv, replace(SP_LV, expires_on=date(2026, 11, 13)), TODAY, WV)[0]
    assert c.problems(wv, replace(SP_LV, expires_on=TODAY), TODAY, WV) == []                      # good through its last day
    assert "removed" in c.problems(wv, replace(SP_LV, removed=True), TODAY, WV)[0]
    assert "is for WV; the site is in OH" in c.problems(replace(GOOD, jurisdiction="OH"), SP_LV, TODAY, OH)[0]


def test_when_a_door_is_in_service():
    assert c.status(None, False, "door1") == c.Status(False, "never")
    assert c.status("door1", True, "door1") == c.Status(False, "voided")
    assert c.status("door1", False, "door2") == c.Status(False, "moved")
    assert c.status("door1", False, "door1") == c.Status(True, "")


def test_expiring_within_thirty_days():
    assert c.expiring(date(2026, 12, 14), TODAY) and not c.expiring(date(2026, 12, 15), TODAY) and not c.expiring(None, TODAY)


def test_the_routes_today_is_the_utc_date():
    from datetime import datetime, timezone
    from app.routes import commissioning as route
    assert route._today() == datetime.now(timezone.utc).date()


@pytest.mark.parametrize("over,said", [
    ({"exit_path": "somehow"}, "Say how people leave"), ({"exit_path": ""}, "Say how people leave"),
    ({"exit_path": "controller"}, "lets nobody out when the controller is off"),
    ({"exit_path": "mechanical", "lock_type": "maglock", "failure_state": "fail_safe", "special_locking": "sensor_release", "reader_ul_verified": True},
     "holds the door against its own hardware"),
    ({"exit_path": "mechanical", "special_locking": "delayed_egress", "reader_ul_verified": True}, "holds the door against its own hardware"),
    ({"exit_path": "power_cut"}, "does not open a fail-secure lock"),
])
def test_how_people_leave_must_make_sense(over, said):
    assert any(said in p for p in c.problems(replace(GOOD, **over), None, TODAY, PA))


@pytest.mark.parametrize("over", [{"exit_path": "mechanical"}, {"exit_path": "", "lock_type": "gate_operator"},
                                  {"exit_path": "power_cut", "failure_state": "fail_safe", "lock_type": "strike_fail_safe"}])
def test_how_people_leave_is_recorded(over):
    assert c.problems(replace(GOOD, **over), None, TODAY, PA) == []


def test_nobody_signs_that_they_left_through_a_vehicle_gate():
    untried = dict(exit_power_off=False, exit_controller_off=False, exit_lockdown=False)
    assert c.problems(replace(GOOD, lock_type="gate_operator", exit_path="", **untried), None, TODAY, PA) == []
    assert len(c.problems(replace(GOOD, lock_type="gate_operator", exit_path="mechanical", **untried), None, TODAY, PA)) == 3
    assert len(c.problems(replace(GOOD, exit_path="", **untried), None, TODAY, PA)) == 4             # any other door: people leave through it


@pytest.mark.parametrize("in_service,exit_path,lock_type,special,maglocks,why", [
    (True, "mechanical", "strike_fail_secure", "none", False, ""),
    (True, "power_cut", "strike_fail_safe", "none", False, ""),
    (False, "mechanical", "strike_fail_secure", "none", False, "not_in_service"),
    (True, "", "strike_fail_secure", "none", True, "exit_unknown"),                      # every record signed before this was asked
    (True, "controller", "strike_fail_secure", "none", True, "exit_controller"),
    (True, "controller", "maglock", "sensor_release", True, "exit_controller"),
    (True, "power_cut", "exit_device", "delayed_egress", True, "special_locking"),
    (True, "power_cut", "maglock", "controlled_egress", True, "special_locking"),
    (True, "power_cut", "maglock", "sensor_release", False, "maglock"),
    (True, "power_cut", "other", "sensor_release", False, "maglock"),                     # a magnetic lock by another name
    (True, "power_cut", "maglock", "sensor_release", True, ""),
])
def test_a_lockdown_leaves_every_door_alone_that_people_might_not_get_out_of(in_service, exit_path, lock_type, special, maglocks, why):
    """ENT-1: a locked-down controller ignores requests to exit."""
    assert c.lockdown_block(in_service, exit_path, lock_type, special, maglocks) == why
    assert why == "" or c.LOCKDOWN_BLOCKS[why]


def test_a_door_somebody_did_not_get_out_of():
    """The installer's lockdown test: neither signed off as if it worked, nor locked down."""
    r = c.Record(**{**{k: getattr(GOOD, k) for k in GOOD.__dataclass_fields__}, "lockdown_test_failed": True})
    assert c.problems(r, None, TODAY, "1 Mill Road, Pittsburgh PA 15212") == [
        "Somebody did not get out during this door's last lockdown test: put the door right and try it again"]
    assert c.lockdown_block(True, "mechanical", "strike_fail_secure", "none", False, True) == "test_failed"
    assert c.lockdown_block(False, "mechanical", "strike_fail_secure", "none", False, True) == "not_in_service"
