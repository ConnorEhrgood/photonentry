"""Which PINs may be given out (audit 2026-12-22, ENT-10; ENT-A-3)."""
from __future__ import annotations

import pytest

from app import demo, pins
from app.config import Settings, settings


def test_six_digits_unless_connor_decides_otherwise():
    assert (Settings().pin_min_digits, Settings().pin_max_digits) == (6, 8)
    assert pins.problem("482190") is None and pins.problem("48219077") is None
    for bad in ("4821", "48219", "482190771", "", "48219a", "٤٨٢١٩٠"):
        assert pins.problem(bad) == "a PIN is 6 to 8 digits"


@pytest.mark.parametrize("pin", ["111111", "00000000", "123456", "234567", "87654321", "121212", "12121212", "123123", "58258258"])
def test_the_first_ones_anyone_would_try(pin):
    assert "anyone would try" in pins.problem(pin)


def test_other_limits(monkeypatch):
    monkeypatch.setattr(settings, "pin_min_digits", 4)
    assert pins.problem("4821") is None and "anyone would try" in pins.problem("1234")
    monkeypatch.setattr(settings, "pin_max_digits", 4)                       # a reader that takes 4, as Axis's own setup writes it
    assert pins.problem("482190") == "a PIN is 4 digits" and pins.visitor_digits() == 4
    monkeypatch.setattr(settings, "pin_min_digits", 7)
    monkeypatch.setattr(settings, "pin_max_digits", 8)
    assert pins.visitor_digits() == 7


def test_who_has_one_the_readers_do_not_take(monkeypatch):
    people = [{"name": "Ann", "credentials": [{"pin": "48219077"}, {"card": {}}]}, {"name": "Bob", "credentials": [{"pin": "482190"}, {"pin": None}]}]
    assert pins.too_long(people) == []
    monkeypatch.setattr(settings, "pin_max_digits", 6)
    assert pins.too_long(people) == ["Ann: a PIN of 8 digits, and the readers take at most 6. Give them a shorter one"]


@pytest.mark.parametrize("low,high,ok", [(4, 8, True), (6, 6, True), (3, 8, False), (6, 9, False), (7, 6, False)])
def test_the_limits_themselves_are_checked_at_start(low, high, ok):
    assert (Settings(pin_min_digits=low, pin_max_digits=high).production_safe() is None) is ok


def test_the_demos_pins_are_allowed():
    assert [p.pin for p in demo.people() if p.pin and pins.problem(p.pin)] == []


@pytest.mark.parametrize("takes, words", [
    (None, None), ({"min": 0, "max": 0, "end": ""}, None),                                       # not said; no reader there takes PINs
    ({"min": 4, "max": 8, "end": "#"}, None), ({"min": 6, "max": 24, "end": "#"}, None),
    ({"min": 4, "max": 4, "end": ""}, "at most 4 digits"), ({"min": 7, "max": 8, "end": "#"}, "at least 7 digits"), ({"min": 4, "max": 8, "end": ""}, "no key that ends a PIN"),
])
def test_what_a_doors_readers_do_not_take_is_said(takes, words):
    """ENT-10: what decides it is on the controller, for each reader."""
    said = pins.reader_problem(takes)
    assert (said is None) if words is None else (words in said and "at the controller's own page" in said)


def test_readers_of_one_length_need_no_end_key(monkeypatch):
    monkeypatch.setattr(settings, "pin_min_digits", 6)
    monkeypatch.setattr(settings, "pin_max_digits", 6)
    assert pins.reader_digits([]) == {"min": 6, "max": 6} and pins.reader_problem({"min": 6, "max": 6, "end": ""}) is None
    assert pins.reader_digits([4, 8]) == {"min": 4, "max": 8}
