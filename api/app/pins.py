"""Which PINs may be given out (audit 2026-12-22, ENT-10; ENT-A-3 of November). CRITICAL.

A PIN alone opens a door and says who opened it, so it must not be guessable: with 100 people on 4-digit PINs, one try in 100 opens the door.
New PINs have `PIN_MIN_DIGITS` to `PIN_MAX_DIGITS` digits (6 to 8), and are not the ones people try first. PINs given out before keep working
(the document takes 4 to 8). **Connor's decision, open:** the minimum, and card plus PIN on outside doors.

`PIN_MAX_DIGITS` is also what the readers take. **What decides it** is on the controller, for each reader (Axis's IdPoint: MinPINSize, MaxPINSize,
EndOfPIN): at the maximum the digits count at once, a shorter PIN counts when the end key is pressed. Axis's own setup writes 4 and 4. `entry-link`
widens the readers to `reader_digits` where the controller allows it (acap/entry-link/app/reader.c) and reports what they take now;
`reader_problem` says at the door what does not fit. If the bench shows that a reader takes fewer, lower the maximum here: no longer PIN is then
given out, visitors' passes get shorter ones, and publishing names whoever still has a longer one.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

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


def reader_digits(in_use: Iterable[int]) -> Dict[str, int]:
    """What every reader must take: the PINs that may be given out, and the ones that have been."""
    lengths = [settings.pin_min_digits, settings.pin_max_digits, *in_use]
    return {"min": min(lengths), "max": max(lengths)}


def reader_problem(takes: Optional[Dict[str, Any]]) -> Optional[str]:
    """What does not fit between the PINs people get and what the readers at a door take, as its controller reports it ({min, max, end}); None: it
    fits, no reader there takes PINs at all, or the controller has not said."""
    if not takes or not takes["max"]:
        return None
    low, high, wrong = takes["min"], takes["max"], ""
    if high < settings.pin_max_digits:
        wrong = f"Its reader takes PINs of at most {high} digits, so a longer one does not open this door. People get {length_words()}"
    elif low > settings.pin_min_digits:
        wrong = f"Its reader takes PINs of at least {low} digits, so a shorter one does not open this door. People get {length_words()}"
    elif low != high and not takes["end"]:
        wrong = "Its reader has no key that ends a PIN, so one that is shorter than the longest may never count"
    return f"{wrong}. PhotonEntry could not change that: set it at the controller's own page (or, for a wireless lock, in the lock maker's program)" if wrong else None
