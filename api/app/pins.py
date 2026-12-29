"""Which PINs may be given out (audit 2026-12-22, ENT-10; ENT-A-3 of November). CRITICAL.

A PIN alone opens a door and says who opened it, so it must not be guessable: with 100 people on 4-digit PINs, one try in 100 opens the door.
New PINs have `PIN_MIN_DIGITS` to `PIN_MAX_DIGITS` digits (6 to 8), and are not the ones people try first. PINs given out before keep working
(the document takes 4 to 8). **The owner's decision, open:** the minimum, and card plus PIN on outside doors.

`PIN_MAX_DIGITS` is also what the readers take. Axis's own setup writes readers with a limit of 4 digits (sim/reference/AXIS-PACS.md); the
controller's side must raise it to at least this number, or longer PINs never open the door. If the bench shows that a reader takes fewer,
lower it here: no longer PIN is then given out, visitors' passes get shorter ones, and publishing names whoever still has a longer one.
"""
from __future__ import annotations

import re
from typing import Iterable, List, Optional

from app.config import settings

VISITOR_DIGITS = 6


def length_words() -> str:
    low, high = settings.pin_min_digits, settings.pin_max_digits
    return f"{low} digits" if low == high else f"{low} to {high} digits"


def problem(pin: str) -> Optional[str]:
    """Why this PIN may not be given out, or None."""
    if not re.fullmatch(r"[0-9]+", pin) or not settings.pin_min_digits <= len(pin) <= settings.pin_max_digits:
        return f"a PIN is {length_words()}"
    steps = {int(b) - int(a) for a, b in zip(pin, pin[1:])}
    if steps in ({1}, {-1}) or any(pin == (pin[:n] * 8)[:len(pin)] for n in (1, 2, 3)):         # 234567, 111111, 121212, 123123
        return "that PIN is one of the first anyone would try: choose another"
    return None


def visitor_digits() -> int:
    """The length of a visitor's PIN: 6, within what is allowed."""
    return min(max(VISITOR_DIGITS, settings.pin_min_digits), settings.pin_max_digits)


def too_long(cardholders: Iterable[dict]) -> List[str]:
    """Who in a site document has a PIN the readers do not take. Said when an admin publishes; never a reason to hold back a removal."""
    return [f"{c['name']}: a PIN of {len(k['pin'])} digits, and the readers take at most {settings.pin_max_digits}. Give them a shorter one"
            for c in cardholders for k in c["credentials"] if k.get("pin") and len(k["pin"]) > settings.pin_max_digits]
