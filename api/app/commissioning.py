"""Commissioning (ARCHITECTURE §7.2, decision 16; licensing §7.7). CRITICAL: it decides whether a door counts as in service, and what an
installer must have recorded, and with which license, before it does.

A door is **in service** when its newest commissioning record is not voided and was signed for the controller door it is on now. A record needs
everything §7.2 lists; in West Virginia, a current Specialty Low-Voltage (SP-LV) license, the only state of the three that licenses this work
statewide. Any license named must be for the state the site is in, current on the day it is signed, and not removed. Not legal advice: §7.7.

**Refused since the audit of 2026-12-22 (ENT-8):** a magnetic lock or special locking with no tested fire release; a lock type and a wired state
that contradict each other; a fire release test older than `FIRE_TEST_DAYS`; a state other than the one in the site's address with no written
reason; in Ohio, a fire release without the installer's State Fire Marshal certification; and a door that people cannot leave with the power
off, with the controller off, or during a lockdown. **DRAFT: a licensed installer or the local authority still reviews these rules once.**
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional

STATES = ("PA", "OH", "WV")
# The licenses §7.7 found, per state (plus "other", e.g. a city's).
LICENSE_KINDS: Dict[str, Dict[str, str]] = {
    "WV": {"wv_sp_lv": "Specialty Low-Voltage Electrician (SP-LV), State Fire Marshal", "wv_contractor": "WV Contractor Licensing Board",
           "other": "Other"},
    "OH": {"oh_ocilb_electrical": "OCILB electrical contractor", "oh_fire_protection": "State Fire Marshal fire protection certification",
           "other": "Other (e.g. a city registration)"},
    "PA": {"pa_philadelphia_electrical": "Philadelphia electrical contractor", "pa_pittsburgh_electrical": "Pittsburgh electrical trade license",
           "pa_hicpa": "Home Improvement Contractor (HICPA)", "other": "Other"},
}
REQUIRED = {"WV": "wv_sp_lv"}       # the license a record must name, by state
LOCK_TYPES = {
    "strike_fail_secure": "Electric strike, fail-secure", "strike_fail_safe": "Electric strike, fail-safe", "maglock": "Magnetic lock",
    "lever_fail_secure": "Electrified lever or mortise, fail-secure", "lever_fail_safe": "Electrified lever or mortise, fail-safe",
    "exit_device": "Electrified exit device (panic bar)", "gate_operator": "Gate operator", "other": "Other",
}
# What each lock type is on power loss, where its name says so.
WIRED = {"strike_fail_secure": "fail_secure", "strike_fail_safe": "fail_safe", "maglock": "fail_safe", "lever_fail_secure": "fail_secure",
         "lever_fail_safe": "fail_safe"}
FIRE_TEST_DAYS = 90                 # how old the fire release test may be on the day of signing (DRAFT, see above)
FIRE_LICENSE = {"OH": "oh_fire_protection"}     # the license a record with a fire release must name, by state (§7.7)
SPECIAL = {"none": "None", "delayed_egress": "Delayed egress", "controlled_egress": "Controlled egress", "sensor_release": "Sensor release (maglock)"}
# How people leave (audit 2026-12-22, ENT-1). A controller that is locked down ignores every request to open the door, so an exit button or
# sensor that works through it may not open the door (sim/reference/AXIS-LOCKDOWN.md §1; not yet tried on a controller).
EXIT_PATHS = {
    "mechanical": "The door's own hardware (lever, knob or panic bar) opens it, whatever the lock does",
    "power_cut": "A button or sensor cuts the lock's power directly, not through the controller",
    "controller": "A button or sensor works through the controller",
}
LOCKDOWN_BLOCKS = {
    "not_in_service": "It is not signed off",
    "exit_unknown": "Its sign-off does not say how people leave",
    "exit_controller": "Its exit button or sensor works through the controller, which may ignore it during a lockdown",
    "special_locking": "It has delayed or controlled egress",
    "maglock": "It has a magnetic lock",
    "test_failed": "Somebody did not get out during its last lockdown test",
}
_STATE_IN_ADDRESS = re.compile(r"(?:^|[\s,])(PA|OH|WV|Pennsylvania|Ohio|West Virginia)(?:[\s,]+\d{5}(?:-\d{4})?)?\s*(?:,\s*(?:USA|US|United States))?\s*$",
                               re.IGNORECASE)
_NAMES = {"pennsylvania": "PA", "ohio": "OH", "west virginia": "WV"}
_OTHER_STATE = re.compile(r"(?:^|[\s,])(?:AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OK|OR|"
                          r"RI|SC|SD|TN|TX|UT|VT|VA|WA|WI|WY)[\s,]+\d{5}(?:-\d{4})?\s*(?:,\s*(?:USA|US|United States))?\s*$")


def state_of(address: str) -> Optional[str]:
    """PA, OH or WV from the end of a site's address ("1 Mill Road, Pittsburgh PA 15212"), or None."""
    m = _STATE_IN_ADDRESS.search(address.strip())
    if not m:
        return None
    word = m.group(1)
    return _NAMES.get(word.lower(), word.upper())


def place_of(address: str) -> Optional[str]:
    """What the address says about the record's state: PA, OH, WV, ZZ (another US state), or None when it does not say."""
    return state_of(address) or ("ZZ" if _OTHER_STATE.search(address.strip()) else None)


@dataclass(frozen=True)
class LicenseFacts:
    state: str
    kind: str
    expires_on: Optional[date]
    removed: bool


@dataclass(frozen=True)
class Record:
    jurisdiction: str            # PA | OH | WV | ZZ
    lock_type: str
    failure_state: str
    special_locking: str
    fire_release: str            # tested | none_present
    fire_tested_on: Optional[date]
    fire_tested_by: str
    rex_checked: bool
    contact_checked: bool
    reader_ul_verified: bool
    ahj_reference: str
    installer: str
    egress: str
    exit_power_off: bool = False        # people can leave: with the power off,
    exit_controller_off: bool = False   # with the controller off,
    exit_lockdown: bool = False         # and during a lockdown
    state_reason: str = ""              # why the state is not the one in the site's address
    exit_path: str = ""
    lockdown_test_failed: bool = False  # the door's newest lockdown test: somebody did not get out (app/locktests.py)


def problems(r: Record, lic: Optional[LicenseFacts], today: date, address: str) -> List[str]:
    """What keeps the record from being signed, in sentences. Empty: it may be signed."""
    out: List[str] = []
    if r.jurisdiction not in STATES + ("ZZ",):
        out.append("The state is PA, OH, WV, or elsewhere")
    elif r.jurisdiction != place_of(address) and not r.state_reason.strip():
        out.append(f"The site's address is in {_where(place_of(address))}: say why this door is recorded in {_where(r.jurisdiction)}" if place_of(address)
                   else "The site's address does not name its state: add it in Manage organization, or say how you know the state")
    if r.lock_type not in LOCK_TYPES:
        out.append("Choose the lock type")
    if r.failure_state not in ("fail_secure", "fail_safe"):
        out.append("Say whether the lock is fail-secure or fail-safe")
    if r.lock_type == "maglock" and r.failure_state != "fail_safe":
        out.append("A magnetic lock is fail-safe")
    elif r.failure_state != WIRED.get(r.lock_type, r.failure_state):
        out.append("The lock type and what it does on power loss contradict each other: check the wiring and choose again")
    if r.special_locking not in SPECIAL:
        out.append("Say which special locking applies, or none")
    if r.lock_type == "maglock" and r.special_locking == "none":
        out.append("A magnetic lock on an egress door needs sensor release (or delayed or controlled egress): say which")
    if r.exit_path not in EXIT_PATHS and (r.exit_path or r.lock_type != "gate_operator"):      # nobody leaves through a vehicle gate
        out.append("Say how people leave: by the door's own hardware, or by a button or sensor, and whether it cuts the lock's power directly")
    if r.exit_path == "controller":
        out.append("A button or sensor that works through the controller lets nobody out when the controller is off or locked down")
    if r.exit_path == "mechanical" and (r.lock_type == "maglock" or r.special_locking != "none"):
        out.append("A magnetic lock or special locking holds the door against its own hardware: say which button or sensor releases it")
    if r.exit_path == "power_cut" and r.failure_state != "fail_safe":
        out.append("Cutting the power does not open a fail-secure lock")
    if r.special_locking != "none" and not r.reader_ul_verified:
        out.append("Special locking needs a UL-verified reader on the controller")
    if r.fire_release == "tested":
        if r.fire_tested_on is None or not r.fire_tested_by.strip():
            out.append("Say when the fire release was tested, and by whom")
        elif r.fire_tested_on > today:
            out.append("The fire release test date is in the future")
        elif (today - r.fire_tested_on).days > FIRE_TEST_DAYS:
            out.append(f"The fire release was tested more than {FIRE_TEST_DAYS} days ago: test it again")
    elif r.fire_release != "none_present":
        out.append("Say whether the fire release was tested, or that there is none at this door")
    elif r.lock_type == "maglock" or r.special_locking != "none":
        out.append("A magnetic lock or special locking needs a fire release at this door, tested")
    if not r.rex_checked:
        out.append("Check the request-to-exit")
    if not r.contact_checked:
        out.append("Check the door contact")
    for can, when in ((r.exit_power_off, "with the power off"), (r.exit_controller_off, "with the controller off"),
                      (r.exit_lockdown, "during a lockdown")):
        if not can and not no_way_out(r.lock_type, r.exit_path):
            out.append(f"Try leaving through the door {when}: a door people cannot leave through may not go into service")
    if r.lockdown_test_failed and not no_way_out(r.lock_type, r.exit_path):
        out.append("Somebody did not get out during this door's last lockdown test: put the door right and try it again")
    for value, what in ((r.egress, "the egress hardware"), (r.ahj_reference, "the AHJ reference or permit number"), (r.installer, "the installer")):
        if not value.strip():
            out.append(f"Record {what}")
    needed = REQUIRED.get(r.jurisdiction)
    if needed is None and r.fire_release == "tested":
        needed = FIRE_LICENSE.get(r.jurisdiction)
    if lic is None:
        if needed:
            what = LICENSE_KINDS[r.jurisdiction][needed]
            out.append(f"In {r.jurisdiction}, name the installer's {what} license" if needed == REQUIRED.get(r.jurisdiction)
                       else f"In {r.jurisdiction}, a door with a fire release names the installer's {what}")
        return out
    if lic.removed:
        out.append("That license was removed")
    if lic.state != r.jurisdiction:
        out.append(f"That license is for {lic.state}; the site is in {r.jurisdiction}")
    elif needed and lic.kind != needed:
        out.append(f"In {r.jurisdiction}, the license named is the installer's {LICENSE_KINDS[r.jurisdiction][needed]}")
    if lic.expires_on is not None and lic.expires_on < today:
        out.append(f"That license expired on {lic.expires_on.isoformat()}")
    return out


def no_way_out(lock_type: str, exit_path: str) -> bool:
    """A vehicle gate that nobody leaves through (there is another way out beside it): there is no leaving to try, and a lockdown leaves it alone."""
    return lock_type == "gate_operator" and exit_path == ""


def _where(state: Optional[str]) -> str:
    return {"PA": "Pennsylvania", "OH": "Ohio", "WV": "West Virginia"}.get(state or "", "another state")


@dataclass(frozen=True)
class Status:
    in_service: bool
    why: str                     # "" when in service; else: never | voided | moved


def status(latest_controller_door: Optional[str], voided: bool, door_controller_door: str) -> Status:
    """A door's state from its newest record (None: never commissioned)."""
    if latest_controller_door is None:
        return Status(False, "never")
    if voided:
        return Status(False, "voided")
    if latest_controller_door != door_controller_door:
        return Status(False, "moved")
    return Status(True, "")


def lockdown_block(in_service: bool, exit_path: str, lock_type: str, special_locking: str, maglocks: bool, test_failed: bool = False) -> str:
    """Why a lockdown must leave a door alone (LOCKDOWN_BLOCKS), or "" when its sign-off shows that people can always leave: the door's own
    hardware opens it, or a button or sensor cuts the lock's power without the controller. `maglocks`: the setting LOCKDOWN_MAGLOCKS."""
    if not in_service:
        return "not_in_service"
    if exit_path not in EXIT_PATHS:
        return "exit_unknown"
    if exit_path == "controller":
        return "exit_controller"
    if test_failed:
        return "test_failed"
    if special_locking in ("delayed_egress", "controlled_egress"):
        return "special_locking"
    if (lock_type == "maglock" or special_locking == "sensor_release") and not maglocks:       # a sensor release belongs to a magnetic lock
        return "maglock"
    return ""


def expiring(expires_on: Optional[date], today: date, within_days: int = 30) -> bool:
    return expires_on is not None and (expires_on - today).days <= within_days
