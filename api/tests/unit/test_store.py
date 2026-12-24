"""The store's rules, written against the interface so the Postgres store (Step 2) runs the same tests."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import os

import pytest

from app.link.protocol import Event, Inventory, InventoryDoor
from app.link import store as store_module
from app.link.store import CLAIM_TTL_S, REDELIVER_S, Ambiguous, Full, MemoryStore, NotFound

T0 = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)
DEVICE = {"model": "A1610", "serial": "B8A44F000001", "firmware": "12.6.1", "app_version": "0.1.0"}


STORES = ["memory"] + (["postgres"] if os.environ.get("PHOTONENTRY_DB_TESTS") else [])


@pytest.fixture(params=STORES)
def store(request):
    if request.param == "memory":
        return MemoryStore()
    # The same rules on Postgres (the database suite's schema fixture has migrated it; each test starts empty).
    request.getfixturevalue("clean")
    from app.db import SystemSession
    from app.link.pgstore import PgStore
    return PgStore(SystemSession, request.getfixturevalue("listener"))


TENANT_A, SITE_1 = "0a000000-0000-4000-8000-00000000000a", "05000000-0000-4000-8000-000000000001"
TENANT_B, SITE_2 = "0b000000-0000-4000-8000-00000000000b", "05000000-0000-4000-8000-000000000002"


def _claimed(store, kid="k1"):
    store.hello(kid, b"p" * 32, "ABCD-EFGH", DEVICE, T0)
    return store.claim("ABCD-EFGH", TENANT_A, SITE_1, T0)


def ev(seq):
    return Event(seq=seq, occurred_at=T0, topic="tns1:Door/State/DoorPhysicalState", source={"DoorToken": "d1"}, data={"State": "Open"})


def test_orders_that_undo_each_other_live_equally_long():
    """entry-link tells the newer of two by when they expire (acap/entry-link/app/link.c `superseded`)."""
    ttl = store_module.COMMAND_TTL_S
    assert ttl["lock"] == ttl["unlock"] and ttl["lockdown"] == ttl["lockdown_release"]
    # entry-link has the numbers too: a test is compared with them (link.c).
    source = open(os.path.join(os.path.dirname(__file__), "..", "..", "..", "acap", "entry-link", "app", "link.c")).read()
    assert f"#define LOCKDOWN_TTL_S {ttl['lockdown']} " in source and f"#define TEST_TTL_S {ttl['lockdown_test']} " in source


def test_hello_records_a_pending_controller_and_refreshes_it(store):
    c = store.hello("k1", b"p" * 32, "ABCD-EFGH", DEVICE, T0)
    assert c.state == "pending" and c.claim_code == "ABCD-EFGH"
    again = store.hello("k1", b"p" * 32, "WXYZ-2345", {**DEVICE, "firmware": "12.7"}, T0 + timedelta(minutes=1))
    assert again.id == c.id and again.claim_code == "WXYZ-2345" and again.device["firmware"] == "12.7"


def test_claim_by_code_once(store):
    c = _claimed(store)
    assert c.state == "claimed" and c.tenant_id == TENANT_A and c.site_id == SITE_1 and c.claim_code == ""
    with pytest.raises(NotFound):
        store.claim("ABCD-EFGH", TENANT_B, SITE_2, T0)
    # A claimed controller keeps its state on a later hello.
    assert store.hello("k1", b"p" * 32, "QQQQ-QQQQ", DEVICE, T0).state == "claimed"


def test_claim_codes_expire_and_are_case_insensitive(store):
    store.hello("k1", b"p" * 32, "ABCD-EFGH", DEVICE, T0)
    with pytest.raises(NotFound):
        store.claim("ABCD-EFGH", TENANT_A, SITE_1, T0 + timedelta(seconds=CLAIM_TTL_S + 1))
    assert store.claim("abcd-efgh", TENANT_A, SITE_1, T0).state == "claimed"


def test_unknown_controllers(store):
    assert store.by_key("nope") is None
    missing = "0f000000-0000-4000-8000-0000000000ff"
    for call in (lambda: store.get("x"), lambda: store.disable("x"), lambda: store.publish("x", {}), lambda: store.command_state("x"),
                 lambda: store.get(missing)):
        with pytest.raises(NotFound):
            call()


def test_events_are_stored_once_in_order(store):
    c = _claimed(store)
    assert store.add_events(c.id, [ev(2), ev(1)], T0) == 2
    assert store.add_events(c.id, [ev(1), ev(2), ev(3)], T0) == 3          # 1 and 2 are resends
    assert store.add_events(c.id, [ev(5), ev(6)], T0) == 3                 # a gap: nothing taken, the controller resends from 4
    assert store.add_events(c.id, [ev(4), ev(5), ev(7)], T0) == 5          # taken up to the next gap
    assert [e.seq for e in store.events(c.id)] == [1, 2, 3, 4, 5]


def test_settings_versions(store):
    c = _claimed(store)
    assert store.latest(c.id) is None
    assert store.publish(c.id, {"a": 1}) == 1
    assert store.publish(c.id, {"a": 2}) == 2
    assert store.latest(c.id) == (2, {"a": 2})


def test_state_inventory_and_health(store):
    c = _claimed(store)
    store.set_inventory(c.id, Inventory(doors=[InventoryDoor(token="d1", access_points=["ap1"])]))
    store.set_applied(c.id, 3, "capacity", 4)
    store.seen(c.id, T0, {"uptime_s": 5})
    got = store.get(c.id)
    assert got.inventory.doors[0].token == "d1" and got.applied_version == 3 and got.health == {"uptime_s": 5}
    assert (got.failed_version, got.apply_error) == (4, "capacity")
    store.disable(c.id)
    assert store.get(c.id).state == "disabled"


def test_commands_expire_redeliver_and_finish_once(store):
    c = _claimed(store)
    cmd = store.command(c.id, "access", "d1", "Jane", T0)
    assert [x.id for x in store.due_commands(c.id, T0)] == [cmd.id]
    assert store.due_commands(c.id, T0 + timedelta(seconds=1)) == []                      # handed out a moment ago
    assert [x.id for x in store.due_commands(c.id, T0 + timedelta(seconds=REDELIVER_S + 1))] == [cmd.id]
    assert store.due_commands(c.id, cmd.expires_at) == []                                  # expired: never again
    store.finish_command(c.id, cmd.id, True, "")
    store.finish_command(c.id, cmd.id, False, "late duplicate")                            # the first answer stands
    store.finish_command(c.id, "cmd_unknown", True, "")
    st = store.command_state(cmd.id)
    assert st.done and st.ok and st.error == ""


def test_of_several_orders_that_undo_each_other_only_the_newest_goes_out(store):
    """A controller that was away gets what is wanted now, not everything that was wanted meanwhile."""
    c = _claimed(store)
    ask = lambda kind, door, s: store.command(c.id, kind, door, "Jane", T0 + timedelta(seconds=s))  # noqa: E731
    release, down = ask("lockdown_release", "d1", 0), ask("lockdown", "d1", 1)
    other, unlock, access, lock = ask("lockdown", "d2", 2), ask("unlock", "d1", 3), ask("access", "d1", 4), ask("lock", "d1", 5)
    assert [x.id for x in store.due_commands(c.id, T0 + timedelta(seconds=6))] == [down.id, other.id, access.id, lock.id]
    # A lockdown test takes nobody's place, whenever it was asked for; everything else takes a test's.
    real, test = ask("lockdown", "d3", 6), store.command(c.id, "lockdown_test", "d3", "Ann", T0 + timedelta(seconds=7), 60)
    early = store.command(c.id, "lockdown_test", "d4", "Ann", T0 + timedelta(seconds=7), 60)
    after = ask("lockdown_release", "d4", 8)
    assert [(x.id, x.seconds) for x in store.due_commands(c.id, T0 + timedelta(seconds=9))] == [(real.id, None), (test.id, 60), (after.id, None)]
    assert store.command_state(early.id).error == "a newer command took its place" and store.command_state(test.id).command.seconds == 60
    for old in (release, unlock):
        st = store.command_state(old.id)
        assert (st.done, st.ok, st.error) == (True, False, "a newer command took its place")


def test_commands_are_per_controller_and_only_in_service(store):
    c = _claimed(store)
    store.hello("k2", b"q" * 32, "ZZZZ-ZZZZ", DEVICE, T0)
    other = store.claim("ZZZZ-ZZZZ", TENANT_B, SITE_2, T0)
    cmd = store.command(c.id, "lockdown", "d1", "Jane", T0)
    assert store.due_commands(other.id, T0) == []
    store.finish_command(other.id, cmd.id, True, "")                                       # not its command: ignored
    assert not store.command_state(cmd.id).done
    store.disable(c.id)
    with pytest.raises(NotFound):
        store.command(c.id, "access", "d1", "Jane", T0)


def _changes(store, cid, m):
    for _ in range(100):                     # the Postgres store learns through LISTEN/NOTIFY, a moment after the commit
        if store.mark(cid) != m:
            return True
        time.sleep(0.02)
    return False


def test_marks_change_when_there_is_something_new(store):
    c = _claimed(store)
    m = store.mark(c.id)
    store.publish(c.id, {})
    assert _changes(store, c.id, m)
    m = store.mark(c.id)
    store.command(c.id, "access", "d1", "", T0)
    assert _changes(store, c.id, m)
    m = store.mark(c.id)
    store.disable(c.id)
    assert _changes(store, c.id, m)


def test_a_code_two_controllers_show_is_refused(store):
    """ENT-B-4: anyone can say hello with a code they saw; the claim never guesses which one is real."""
    store.hello("k1", b"p" * 32, "ABCD-EFGH", DEVICE, T0)
    store.hello("k2", b"q" * 32, "ABCD-EFGH", DEVICE, T0)
    with pytest.raises(Ambiguous):
        store.claim("ABCD-EFGH", TENANT_A, SITE_1, T0)
    assert store.by_key("k1").state == "pending" and store.by_key("k2").state == "pending"


def test_new_keys_are_refused_while_too_many_wait(store, monkeypatch):
    """ENT-B-1: strangers cannot fill the table; controllers already known still say hello."""
    monkeypatch.setattr(store_module, "MAX_PENDING", 2)
    import app.link.pgstore as pg
    monkeypatch.setattr(pg, "MAX_PENDING", 2)
    store.hello("k1", b"p" * 32, "AAAA-AAAA", DEVICE, T0)
    store.hello("k2", b"q" * 32, "BBBB-BBBB", DEVICE, T0)
    with pytest.raises(Full):
        store.hello("k3", b"r" * 32, "CCCC-CCCC", DEVICE, T0)
    assert store.hello("k1", b"p" * 32, "AAAA-AAAA", DEVICE, T0).state == "pending"


def test_an_events_source_and_data_are_kept_within_bounds():
    """ENT-B-9: a controller cannot make one event arbitrarily large; nothing is refused, only cut."""
    from app.link import protocol
    big = {f"k{i}" * 40: "v" * 5000 for i in range(100)}
    e = Event(seq=1, occurred_at=T0, topic="t", source=big, data={"Reason": "x"})
    assert len(e.source) == protocol.EVENT_KEYS and all(len(k) <= protocol.EVENT_KEY_LEN and len(v) == protocol.EVENT_VALUE_LEN
                                                           for k, v in e.source.items())
    assert e.data == {"Reason": "x"}


def test_a_controller_leaves_service_once_it_has_its_last_settings(store):
    """ENT-5: cut off at once, it would go on opening doors for the cards it has."""
    cid = _claimed(store).id
    assert store.publish(cid, {"credentials": ["x"]}) == 1
    store.set_applied(cid, 1, "")
    m = store.mark(cid)
    store.retire(cid)
    _changes(store, cid, m)
    assert store.publish(cid, {"credentials": []}) == 2
    store.set_applied(cid, 1, "")                                    # it still has its cards
    assert store.get(cid).state == "retiring"
    with pytest.raises(NotFound):
        store.command(cid, "access", "d1", "x", T0)                  # and takes no commands
    store.set_applied(cid, 1, "capacity", 2)                         # it could not apply them
    assert store.get(cid).state == "retiring"
    store.set_applied(cid, 2, "")
    assert store.get(cid).state == "disabled"


def test_a_wrong_clock_is_noted_on_a_known_controller_until_its_next_sync(store):
    """ENT-2: before, the app said only "offline"."""
    cid = _claimed(store).id
    store.seen(cid, T0, {"uptime_s": 5})
    store.wrong_clock("k1", 7200, T0 + timedelta(minutes=1))
    got = store.get(cid)
    assert got.health == {"uptime_s": 5, "clock_ahead_s": 7200, "clock_refused_at": "2026-11-13T12:01:00+00:00"} and got.last_seen == T0
    store.seen(cid, T0 + timedelta(minutes=2), {"uptime_s": 9})
    assert store.get(cid).health == {"uptime_s": 9}
    store.wrong_clock("never-seen", 7200, T0)                         # nothing to note it on, and nothing is made up
