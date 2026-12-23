"""What a build downloads is named so exactly that a swapped package or image is refused (December 2026 audit, DEP-10)."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PINS = ROOT.parent / "photon-suite/watch/pins.py"


def listed(text: str) -> dict:
    found = re.findall(r"^([A-Za-z0-9][\w.-]*)(?:\[[^\]]*\])?==([^\s;\\]+)", text, re.M)
    return {name.lower().replace("_", "-").replace(".", "-"): version for name, version in found}


def test_the_lock_is_made_from_the_list_people_edit():
    wanted = listed((ROOT / "api/requirements.txt").read_text())
    locked = listed((ROOT / "api/requirements.lock").read_text())
    assert wanted and {n: locked.get(n) for n in wanted} == wanted, "api/requirements.txt changed: run scripts/relock.sh"


def test_every_download_of_a_build_is_checked():
    if not PINS.exists() or not (ROOT / ".git").exists():
        pytest.skip("needs the repository and photon-suite beside it")
    r = subprocess.run([sys.executable, str(PINS), "--dir", str(ROOT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
