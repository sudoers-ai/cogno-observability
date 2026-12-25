"""A process that watches itself: what a reading is, the rows an incident leaves, and who is told when."""

from __future__ import annotations

import asyncio
import math
from datetime import date, datetime, timedelta, timezone

import pytest

from cogno_observability.alerts import (AvailabilityMonitor, CountedNotice, Ledger, NoticeFrame,
                                        NoticeTexts, Reading, Target, declare, run_forever)
from cogno_observability.alerts.availability import UNMEASURED, UNRECORDED, answered, interval_from
from cogno_observability.alerts.ledger import instant, parse_instant, slot_of, subject_name, utc
from cogno_observability.alerts.targets import (FAILING, INSUFFICIENT, OK, alive_reading, health_reading,
                                                loop_readings, probe_reading, queue_reading)
from alerts_fixtures import TOKEN, Boom, Door, Hangs, OneDelivery, timed

UTC = timezone.utc
START = datetime(2031, 5, 14, 23, 50, tzinfo=UTC)


def target(name, open_after=1, close_after=1):
    return Target(name, {"en": f"{name} fell.", "fr": f"{name} est en panne."}, {"en": "Look at it."},
                  {"en": f"The {name}"}, open_after, close_after, words=("n",), subjects=("a", "b", "c"))


TARGETS = declare(target("oven", 2, 2), target("loops"), target("door"))
FRAMES = {"en": NoticeFrame(), "fr": NoticeFrame(platform="la plateforme", down_head="PANNE · {platform}")}
TEXTS = NoticeTexts(TARGETS, FRAMES)


# ── targets and readings ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name, runs", [("Oven", (1, 1)), ("oven.b", (1, 1)), ("", (1, 1)),
                                        ("o" * 41, (1, 1)), ("snapshot", (1, 1)), ("oven", (0, 1)),
                                        ("oven", (1, 0)), ("oven", (True, 1)), ("oven", (1, 2.0))], ids=str)
def test_a_target_that_could_not_be_told_apart_or_never_fires_is_refused(name, runs):
    with pytest.raises(ValueError):
        target(name, *runs)


def test_a_table_has_each_name_once():
    with pytest.raises(ValueError):
        declare(target("oven"), target("oven"))
    assert target("o" * 40).short_in("fr") == "The " + "o" * 40


def test_a_reading_keeps_only_what_may_be_stored():
    reading = Reading("oven", OK, " Kiln A! ", f"é/{TOKEN}")
    assert (reading.subject, reading.value) == ("kiln_a_", "_token_")


@pytest.mark.parametrize("status, state, value", [
    (None, INSUFFICIENT, ""), ({"queued": "x"}, INSUFFICIENT, ""),
    ({"beat_age_s": "x"}, INSUFFICIENT, ""), ({"queued": math.inf}, INSUFFICIENT, ""),
    ({}, OK, "queued=0 beat_age_s=none"),
    ({"queued": 3, "beat_age_s": 200.4, "stalled": True}, FAILING, "queued=3 beat_age_s=200")], ids=str)
def test_a_queue(status, state, value):
    assert queue_reading("oven", status) == Reading("oven", state, value=value)


@pytest.mark.parametrize("failures, state, value", [
    (None, INSUFFICIENT, ""), (True, INSUFFICIENT, ""), ("3", INSUFFICIENT, ""), (0, OK, "reachable"),
    (1, INSUFFICIENT, "unconfirmed consecutive=1"), (2, FAILING, "health_unreachable consecutive=2")],
    ids=str)
def test_a_probe_confirms_before_it_fails(failures, state, value):
    assert probe_reading("door", failures, advertised=True, confirm=2) == Reading("door", state, value=value)
    assert probe_reading("door", failures, advertised=False, confirm=2).state == INSUFFICIENT


def test_loops():
    snapshot = {"b loop": {"state": "dead", "failures": 4, "error": "ValueError"}, "a": {"state": "fine"},
                "c": {"state": "new"}, "d": "x", "": {"state": "dead", "failures": "9"}}
    assert loop_readings("loops", snapshot, bad=("dead",), ok="fine") == [
        Reading("loops", FAILING, "unnamed", "dead failed_ticks=0"), Reading("loops", OK, "a", "ok"),
        Reading("loops", FAILING, "b_loop", "dead failed_ticks=4 error=ValueError"),
        Reading("loops", INSUFFICIENT, "c")]
    assert loop_readings("loops", None, bad=(), ok="fine") == []


def test_what_the_readers_write_is_told_as_they_wrote_it():
    known = Target("loops", {}, {}, {}, 1, 1, words=("dead", "ValueError", "disk", "queue"), subjects=("a",))
    for number in (0, 7, 4821, 739184, 739184026, 999999999):
        for reading in (queue_reading("loops", {"queued": number, "beat_age_s": number, "stalled": True}),
                        probe_reading("loops", number + 1 if number < 999999999 else 9, advertised=True, confirm=2),
                        *loop_readings("loops", {"a": {"state": "dead", "failures": number, "error": "ValueError"}},
                                       bad=("dead",), ok="fine"),
                        health_reading("loops", {"status": "bad", "degraded": ["queue", "disk"]})):
            assert reading.value and known.told(reading) == reading


@pytest.mark.parametrize("text", ["739184", "00 73918 4026", "it broke queued=739184", " Refused", 739184, ["x"]],
                         ids=repr)
def test_a_name_that_is_not_one_word_is_not_a_count_of_that_field(text):
    [loop] = loop_readings("loops", {"a": {"state": "dead", "failures": 4, "error": text}}, bad=("dead",), ok="fine")
    assert loop.value == "dead failed_ticks=4 error=undeclared"
    assert health_reading("loops", {"status": "bad", "degraded": [text]}).value == "degraded axes=undeclared"


def test_health_and_a_live_read():
    payload = {"status": "bad", "degraded": ["queue", "db", "disk"]}
    assert health_reading("oven", payload, owned_elsewhere=("db",)) == Reading(
        "oven", FAILING, value="degraded axes=disk,queue")
    assert health_reading("oven", payload, owned_elsewhere=("db", "disk", "queue")).state == OK
    assert health_reading("oven", {"status": "ok", "degraded": None}).state == OK
    assert health_reading("oven", {}).state == health_reading("oven", None).state == INSUFFICIENT
    assert [alive_reading("oven", a).state for a in (True, False, None, 1, 0)] == [
        OK, FAILING, INSUFFICIENT, INSUFFICIENT, INSUFFICIENT]


# ── the ledger ──────────────────────────────────────────────────────────────────────────────
LEDGER = Ledger(TARGETS)


def row(target_, subject, k, phase, day="2031-05-14", outcome="delivered", **facts):
    return {"counter": LEDGER.counter_of(target_, subject, k, phase), "day": day, "outcome": outcome,
            "facts": facts}


def test_the_key_of_an_incident_is_read_back():
    assert LEDGER.counter_of("oven", "", 2, "down") == "availability.oven#2.down"
    assert LEDGER.counter_of("loops", "B loop", 0, "recovered") == "availability.loops.b_loop#0.recovered"
    assert LEDGER.counter_of("loops", "!", 0, "down") == "availability.loops._#0.down"
    assert LEDGER.parse_counter("availability.loops.b_loop#10.recovered") == (
        "loops", "b_loop", 10, "recovered")
    for other in ("availability.oven#1.down\n", "xavailability.oven#1.down", "availability.kiln#1.down",
                  "availability.oven#.down", "availability.oven#1.up", "availability.snapshot#4", None,
                  "availability.oven#" + "9" * 10 + ".down", "availabilityXoven#1.down"):
        assert LEDGER.parse_counter(other) is None


def test_what_this_path_wrote():
    assert LEDGER.owns({"counter": "condition.x#1"}) and LEDGER.owns({"counter": "availability.x"})
    assert not any(LEDGER.owns(r) for r in ({"counter": "stall"}, {}, None, "availability."))
    assert not Ledger(TARGETS, shared_prefixes=()).owns({"counter": "condition.x#1"})
    for settings in ({"prefix": ""}, {"shared_prefixes": ("",)}, {"shared_prefixes": "condition."}):
        with pytest.raises(ValueError):
            Ledger(TARGETS, **settings)
    assert Ledger.rows_under([{"counter": "condition.x#1", "day": "d", "facts": {"a": 1}}, {}],
                             "condition.") == [{"day": "d", "counter": "condition.x#1", "outcome": "",
                                                "attempts": 0, "facts": {"a": 1}}]


def test_incidents_are_pairs_of_rows():
    rows = [row("oven", "", 1, "down", since="S1"), row("oven", "", 0, "down"),
            row("oven", "", 0, "recovered", since="S0"), row("oven", "", 0, "down", "2031-05-13"),
            row("loops", "a", 4, "recovered"), {"counter": "stall"}]
    assert [(i["day"], i["target"], i["k"], i["since"]) for i in LEDGER.incidents(rows)] == [
        ("2031-05-13", "oven", 0, ""), ("2031-05-14", "loops", 4, ""), ("2031-05-14", "oven", 0, "S0"),
        ("2031-05-14", "oven", 1, "S1")]
    assert LEDGER.open_incident(rows, "oven", "")["k"] == 1
    assert LEDGER.open_incident(rows[1:], "oven", "")["day"] == "2031-05-13"
    assert LEDGER.open_incident(rows, "loops", "a") is None
    assert LEDGER.open_incident(rows, "oven", "a") is None
    day = "2031-05-14"
    assert [LEDGER.next_k(rows, *key, day) for key in (("oven", ""), ("loops", "a"), ("loops", ""))] == [
        2, 5, 0]
    assert LEDGER.next_k(rows, "oven", "", "2031-05-13") == 1


def test_two_subjects_with_one_number_are_two_incidents_and_come_by_name():
    rows = [row("loops", "b", 0, "down"), row("loops", "a", 1, "down"), row("loops", "a", 1, "recovered")]
    assert [(i["subject"], i["k"], i["down"], i["recovered"]) for i in LEDGER.incidents(rows)] == [
        ("a", 1, "delivered", "delivered"), ("b", 0, "delivered", None)]


def test_one_number_of_two_subjects_is_not_one_incident():
    rows = [row("loops", "a", 0, "down"), row("loops", "b", 0, "recovered")]
    assert [(i["subject"], i["down"], i["recovered"]) for i in LEDGER.incidents(rows)] == [
        ("a", "delivered", None), ("b", None, "delivered")]
    assert LEDGER.open_incident(rows, "loops", "a")["k"] == 0


def test_a_row_with_holes_is_read_and_the_first_instant_is_kept():
    hole = {"counter": "availability.oven#0.down", "day": None, "outcome": None, "facts": "text"}
    assert LEDGER.incidents([hole, {}, {"counter": None}]) == [
        {"target": "oven", "subject": "", "day": "", "k": 0, "since": "", "down": "", "recovered": None}]
    both = [row("oven", "", 0, "down", since="S0"), row("oven", "", 0, "recovered", since="S1")]
    assert LEDGER.incidents(both)[0]["since"] == "S0"
    assert LEDGER.counter_of("oven", "  ", 0, "down") == "availability.oven.unnamed#0.down"
    assert Ledger.rows_under([{**hole, "counter": "condition.x", "facts": None, "attempts": None}],
                             "condition.") == [{"day": "", "counter": "condition.x", "outcome": "",
                                                "attempts": 0, "facts": {}}]


def test_a_slot_is_of_the_utc_day():
    west = timezone(timedelta(hours=-3))
    assert slot_of(datetime(2031, 5, 14, 22, 30, tzinfo=west), 1800) == 3
    assert slot_of(datetime(2031, 5, 14, 1, 30), 1800) == slot_of(datetime(2031, 5, 14, 1, 59, 59), 1800) == 3
    assert slot_of(datetime(2031, 5, 14, 0, 0, 9), 0.1) == 9
    with pytest.raises(ValueError):
        slot_of(START, 0)
    assert instant(datetime(2031, 5, 14, 22, tzinfo=west)) == "2031-05-15T01:00:00Z"
    assert parse_instant("2031-05-14T23:50:00Z") == START and parse_instant(None) is None
    assert utc(datetime(2031, 5, 14)) == datetime(2031, 5, 14, tzinfo=UTC)
    assert subject_name(None) == "" and subject_name("x" * 60) == "x" * 40


# ── the notice ──────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("signal, language, text", [
    ({"target": "oven", "phase": "down"}, "en", "DOWN · the platform\noven fell.\n→ Look at it."),
    ({"target": "oven", "phase": "down"}, "fr-CA",
     "PANNE · la plateforme\noven est en panne.\n→ Look at it."),
    ({"target": "kiln", "phase": "down"}, "de", "DOWN · the platform\n(unrecognised check)"),
    ({"target": "oven", "phase": "recovered", "told": True}, "",
     "RECOVERED · the platform\nThe oven is working again."),
    ({"target": "kiln", "phase": "recovered"}, "",
     "RECOVERED · the platform\nA check is working again.\n"
     "(the alert that this had gone wrong was not delivered)")],
    ids=["down", "language", "unknown", "recovered", "untold"])
def test_what_a_person_reads(signal, language, text):
    assert TEXTS.render(signal, language) == text


def test_a_snapshot_gives_counts_and_no_names():
    text = TEXTS.render({"phase": "snapshot", "target": "snapshot", "loops_ok": 4, "open": 1,
                         "loops_degraded": ["secret_loop"], "loops_nodata": True,
                         "targets_failing": ["oven", "door"]})
    assert text.splitlines()[2:] == ["routines: 4 ok, 1 with a problem, - with no data yet",
                                     "other checks failing now: 2", "open problems: 1"]
    assert "secret_loop" not in text
    assert len(NoticeTexts(TARGETS, max_chars=1).render({"phase": "snapshot"})) == 1
    for bad in (0, True, 1.5):
        with pytest.raises(ValueError):
            NoticeTexts(TARGETS, max_chars=bad)


# ── the monitor ─────────────────────────────────────────────────────────────────────────────
class Rig:
    """One monitor over one delivery, a source that says what it is told, and two clocks."""

    def __init__(self, delivery, **more):
        self.delivery, self.said, self.at, self.mono = delivery, [], START, 0.0

        async def source():
            return list(self.said)
        values = dict(delivery=delivery, store=delivery, sources=[source], tenant=lambda: "home",
                      retry_s=600, snapshot_slot_s=1800, lookback_days=3, loop_target="loops",
                      clock=lambda: self.at, mono=lambda: self.mono)
        values.update(more)
        self.monitor = AvailabilityMonitor(TARGETS, TEXTS, LEDGER, **values)

    async def see(self, *readings, after=60, call="tick"):
        self.at, self.mono = self.at + timedelta(seconds=after), self.mono + after
        self.said = [Reading(*r) for r in readings]
        return [(e["target"], e["phase"], e["outcome"]) for e in await getattr(self.monitor, call)()]


def no_clock():
    raise Boom()


def rig(*outcomes, on=False, **more):
    return Rig(OneDelivery(*outcomes, on=on), **more)


@pytest.fixture(autouse=True)
def no_pass_failed_in_silence(caplog):
    """A pass swallows what it raises, so a test that expects none looks for the line."""
    yield
    assert not [r for r in caplog.get_records("call") if "tick_failed" in r.getMessage()
                or "snapshot_failed" in r.getMessage()]


def lines(caplog):
    return [r.getMessage().split(" — ")[0] for r in caplog.records]


async def test_an_incident_opens_and_closes_after_its_readings_in_a_row():
    one = rig()
    assert await one.see(("oven", FAILING)) == []
    assert await one.see(("oven", OK)) == []
    assert await one.see(("oven", FAILING)) == []
    assert await one.see(("oven", INSUFFICIENT)) == []                   # no data moves nothing
    assert await one.see(("oven", FAILING, "", "n=1")) == [("oven", "down", "delivered")]
    assert await one.see(("oven", FAILING)) == []
    assert await one.see(("oven", OK)) == []
    assert await one.see(("oven", FAILING)) == []
    assert await one.see(("oven", OK)) == []
    assert await one.see(("oven", INSUFFICIENT)) == []
    assert await one.see(("oven", OK)) == [("oven", "recovered", "delivered")]
    assert await one.see(("oven", OK)) == []
    down, up = one.delivery.calls
    assert down.signal == {"counter": "availability.oven#0.down", "level": "alert",
                           "rule": "availability", "target": "oven", "subject": "", "phase": "down",
                           "since": "2031-05-14T23:55:00Z", "value": "n=1"}
    assert (up.day, up.signal["counter"]) == ("2031-05-14", "availability.oven#0.recovered")
    assert (up.signal["since"], up.signal["at"], up.signal["duration_s"], up.signal["told"]) == (
        "2031-05-14T23:55:00Z", "2031-05-15T00:01:00Z", 360, True)
    assert up.facts == {"target": "oven", "subject": "", "phase": "recovered", "value": None,
                        "since": "2031-05-14T23:55:00Z", "at": "2031-05-15T00:01:00Z", "duration_s": 360}
    assert (down.tenant, down.text.splitlines()[1]) == ("home", "oven fell.")


async def test_each_subject_is_its_own_incident():
    one = rig()
    events = await one.see(("loops", FAILING, "a"), ("loops", OK, "b"), ("loops", FAILING, "c"))
    assert events == [("loops", "down", "delivered")] * 2
    assert [c.signal["counter"] for c in one.delivery.calls] == [
        "availability.loops.a#0.down", "availability.loops.c#0.down"]


async def test_the_next_incident_of_the_day_has_the_next_number():
    one = rig()
    for state in (FAILING, OK, FAILING):
        await one.see(("door", state), after=1)
    assert [c.signal["counter"][-11:] for c in one.delivery.calls] == [
        "door#0.down", "0.recovered", "door#1.down"]


async def test_a_restart_adopts_what_is_open_and_says_it_once():
    first = rig()
    await first.see(("door", FAILING))
    again = Rig(first.delivery)
    assert await again.see(("door", FAILING)) == []
    assert await again.see(("door", OK)) == [("door", "recovered", "delivered")]
    assert again.delivery.calls[-1].signal["since"] == "2031-05-14T23:51:00Z"
    fresh = Rig(first.delivery)
    assert await fresh.see(("oven", OK), ("door", OK)) == []             # its end is not said again
    assert [r["open"] for r in fresh.monitor.summary()] == [False, False]   # a closed one is not adopted


async def test_a_restart_during_the_outage_still_says_it_ended():
    first = rig()
    await first.see(("door", FAILING))
    again = Rig(first.delivery)
    assert await again.see(("door", OK), after=120) == [("door", "recovered", "delivered")]
    assert again.delivery.calls[-1].signal["duration_s"] == 60


async def test_an_incident_found_in_the_ledger_keeps_its_own_beginning():
    for facts, since in (({"since": "2031-05-14T20:00:00Z"}, "2031-05-14T20:00:00Z"),
                         ({}, "2031-05-14T23:52:00Z")):
        delivery = OneDelivery()
        one = Rig(delivery)
        await one.see(("oven", OK))
        delivery.rows.append({**row("door", "", 3, "down", **facts), "tenant": "home"})
        assert await one.see(("door", FAILING)) == []
        assert await one.see(("door", OK)) == [("door", "recovered", "delivered")]
        signal = delivery.calls[-1].signal
        assert (signal["since"], signal["counter"]) == (since, "availability.door#3.recovered")


async def test_two_processes_share_one_incident():
    for outcome, again in (("delivered", []), ("shadow", []), ("undelivered", [("door", "down",
                                                                                "delivered")])):
        delivery = OneDelivery(outcome)
        here, there = Rig(delivery), Rig(delivery)
        await there.see(("oven", OK))                                    # both read the ledger before it
        assert await here.see(("door", FAILING)) == [("door", "down", outcome)]
        assert await there.see(("door", FAILING)) == again
        assert {c.signal["counter"] for c in delivery.calls} == {"availability.door#0.down"}


@pytest.mark.parametrize("outcome, asked_again", [
    ("undelivered", True), ("failed", True), ("no_door", True), ("no_operator", True),
    ("rehearsal_held", True), ("delivered", False), ("shadow", False), ("odd", False)])
async def test_a_notice_the_door_did_not_take_is_offered_again_while_it_matters(outcome, asked_again):
    one = rig(outcome)
    await one.see(("door", FAILING))
    assert await one.see(("door", FAILING), after=599) == []
    again = await one.see(("door", FAILING), after=1)
    assert again == ([("door", "down", "delivered")] if asked_again else [])
    one = rig("delivered", outcome)
    await one.see(("door", FAILING))
    assert await one.see(("door", OK)) == [("door", "recovered", outcome)]
    assert await one.see(after=599) == []
    assert await one.see(after=1) == ([("door", "recovered", "delivered")] if asked_again else [])
    assert await one.see(after=9999) == []


async def test_a_recovery_is_offered_until_it_is_taken_or_it_falls_again():
    one = rig("delivered", "failed", "failed", "delivered")
    await one.see(("door", FAILING))
    await one.see(("door", OK))
    assert await one.see(after=600) == [("door", "recovered", "failed")]
    assert await one.see(after=599) == []
    assert await one.see(after=1) == [("door", "recovered", "delivered")]
    one = rig("delivered", "failed")
    await one.see(("door", FAILING))
    await one.see(("door", OK))
    assert await one.see(("door", FAILING), after=600) == [("door", "down", "delivered")]
    assert await one.see(after=9999) == [] and one.delivery.calls[-1].signal["phase"] == "down"


async def test_a_fall_and_a_recovery_in_one_pass_leave_no_old_notice_behind():
    one = rig("delivered", "failed", "delivered", "delivered")
    await one.see(("door", FAILING))
    await one.see(("door", OK))
    assert await one.see(("door", FAILING), ("door", OK)) == [("door", "down", "delivered"),
                                                              ("door", "recovered", "delivered")]
    assert one.delivery.calls[-1].signal["duration_s"] == 0
    assert await one.see(after=9999) == []


async def test_a_recovery_says_when_the_fall_was_never_told():
    one = rig("undelivered")
    await one.see(("door", FAILING))
    await one.see(("door", OK))
    assert one.delivery.calls[-1].signal["told"] is False
    assert "was not delivered" in one.delivery.calls[-1].text


async def test_an_unreadable_ledger_is_remembered_and_written_later(caplog):
    one = rig()
    one.delivery.fails = True
    assert await one.see(("door", FAILING)) == [("door", "down", UNRECORDED)]
    assert await one.see(("door", FAILING), after=600) == []             # still unreadable
    assert await one.see(("door", OK)) == []                             # and it stays open
    assert one.monitor.summary()[0]["open"] is True
    one.delivery.fails = False
    assert await one.see(("door", FAILING), after=600) == [("door", "down", "delivered")]
    assert one.delivery.calls[0].signal["since"] == "2031-05-14T23:51:00Z"
    assert lines(caplog) == [
        "event=availability_ledger_unreadable error=Boom",
        "event=availability_unrecorded target=door subject=- phase=down error=Boom",
        "event=availability_ledger_unreadable error=Boom",
        "event=availability_unrecorded target=door subject=- phase=down error=Boom",
        "event=availability_ledger_unreadable error=Boom",
        "event=availability_unrecorded target=door subject=- phase=recovered error=Boom"]


async def test_a_recovery_the_ledger_refused_keeps_the_incident_open(caplog):
    one = rig("delivered", Boom(), "delivered")
    await one.see(("door", FAILING, "", ""))
    assert await one.see(("door", OK)) == []
    assert await one.see(("door", OK)) == [("door", "recovered", "delivered")]
    assert lines(caplog) == ["event=availability_unrecorded target=door subject=- phase=recovered "
                             "error=Boom"]


async def test_nothing_is_read_or_filed_for_nobody(caplog):
    for nobody in ("", "  ", None):
        asked = []

        class Asked(OneDelivery):
            async def list_alerts(self, *a, **k):
                asked.append(a)
                return []
        delivery = Asked(on=True)
        one = Rig(delivery, tenant=lambda nobody=nobody: nobody)
        assert await one.see(("door", FAILING), call="run_once") == [
            ("door", "down", UNRECORDED), ("snapshot", "snapshot", UNRECORDED)]
        assert asked == [] and delivery.calls == []


async def test_the_ledger_is_read_for_its_tenant_and_its_days():
    asked = []

    class Asked(OneDelivery):
        async def list_alerts(self, tenant_id, *, since, until):
            asked.append((tenant_id, since, until))
            return [{"counter": "stall"}, None]
    one = Rig(Asked(), tenant=lambda: " home ")
    await one.see(("oven", OK))
    await one.see(("oven", OK))
    assert asked == [("home", date(2031, 5, 11), date(2031, 5, 15))]
    for days in (0, True, 1.5, 3661):
        with pytest.raises(ValueError):
            rig(lookback_days=days)
    for settings in ({"retry_s": 0}, {"snapshot_slot_s": math.nan}):
        with pytest.raises(ValueError):
            rig(**settings)
    assert rig(lookback_days=1) and rig(lookback_days=3660)


async def test_a_source_that_fails_says_nothing_and_an_unknown_reading_is_named(caplog):
    async def broken():
        raise Boom()
    one = rig(sources=[broken, Door([Reading("door", FAILING), Reading("kiln", OK),
                                     Reading("door", "Odd!"), "text"])])
    assert await one.see() == [("door", "down", "delivered")]
    assert lines(caplog) == [
        "event=availability_source_failed source=broken error=Boom",
        "event=availability_undeclared target=undeclared_cdfe9ad5 state=ok",
        "event=availability_undeclared target=door state=undeclared",
        "event=availability_undeclared target=undeclared state=undeclared"]


async def test_a_reading_leaves_with_the_words_and_the_names_its_target_declares():
    known = declare(Target("loops", {}, {}, {}, 1, 1, words=("dead", "ValueError"), subjects=("b loop",)))
    one = OneDelivery()

    async def source():
        return loop_readings("loops", {"b loop": {"state": "dead", "failures": 4, "error": "ValueError"},
                                       "other": {"state": "dead", "failures": 1, "error": "Ana said hi"}},
                             bad=("dead",), ok="fine")
    monitor = AvailabilityMonitor(known, NoticeTexts(known), Ledger(known), delivery=one, store=one,
                                  sources=[source], tenant=lambda: "home", retry_s=600, snapshot_slot_s=60,
                                  lookback_days=1, clock=lambda: START)
    await monitor.tick()
    assert [(c.signal["counter"], c.signal["value"]) for c in one.calls] == [
        ("availability.loops.b_loop#0.down", "dead failed_ticks=4 error=ValueError"),
        ("availability.loops.undeclared_d9298a10#0.down", "dead failed_ticks=1 error=undeclared")]
    for wrong in ({"words": "dead"}, {"words": ("two words",)}, {"subjects": "loop"}):
        with pytest.raises(ValueError):
            Target("loops", {}, {}, {}, 1, 1, **wrong)


async def test_a_pass_never_raises(caplog):
    one = rig(clock=no_clock)
    one.said = [Reading("door", FAILING)]
    assert await one.monitor.tick() == []
    assert "event=availability_tick_failed error=Boom" in lines(caplog)
    caplog.clear()


async def test_the_reader_reads_in_their_language():
    async def french(tenant):
        assert tenant == "home"
        return "fr"

    async def nobody(_tenant):
        return None
    for reader, head in ((french, "PANNE"), (Door(Boom()), "DOWN"), (nobody, "DOWN"), (None, "DOWN")):
        one = rig(language_of=reader)
        await one.see(("door", FAILING))
        assert one.delivery.calls[0].text.startswith(head)


async def test_without_clocks_the_machines_are_used():
    one = rig(clock=None, mono=None)
    before = datetime.now(UTC) - timedelta(seconds=2)
    assert await one.see(("door", FAILING)) == [("door", "down", "delivered")]
    assert before <= parse_instant(one.delivery.calls[0].signal["since"]) <= datetime.now(UTC)
    assert one.monitor.reading_state("door", max_age_s=60) == FAILING


# ── what does not answer ────────────────────────────────────────────────────────────────────
class Source:
    """A source whose answer is chosen from outside: readings, an error to raise, or one that hangs."""

    __name__ = "queue"

    def __init__(self, *readings):
        self.now = [Reading(*r) for r in readings]

    async def __call__(self):
        if self.now is Hangs:
            await Hangs()()
        if isinstance(self.now, BaseException):
            raise self.now
        return self.now


@pytest.mark.parametrize("silence, error", [(Hangs, "TimeoutError"), (Boom(), "Boom"),
                                            (asyncio.CancelledError(), "RuntimeError"), (None, "TypeError")],
                         ids=["hangs", "raises", "cancelled", "nothing"])
def test_a_source_that_does_not_answer_is_unmeasured_and_a_line_and_the_others_are_read(silence, error, caplog):
    first, second = Source(("oven", OK), ("loops", OK, "a"), ("loops", FAILING, "b")), Source(("door", OK))

    async def go():
        one = rig(sources=[first, second], timeout_s=2)
        await one.monitor.tick()
        assert one.monitor.reading_state("oven", max_age_s=60) == OK
        first.now, second.now = silence, [Reading("door", FAILING)]
        began = asyncio.get_running_loop().time()
        events = await one.monitor.tick()
        return one, events, asyncio.get_running_loop().time() - began
    (one, events, took), _ = timed(go())
    assert [(e["target"], e["phase"]) for e in events] == [("door", "down")]         # the pass went on
    assert took == (2 if silence is Hangs else 0)
    assert lines(caplog) == [f"event=availability_source_failed source=queue error={error}"]
    assert [one.monitor.reading_state(*key, max_age_s=60) for key in (
        ("oven", ""), ("loops", "a"), ("loops", "b"), ("door", ""))] == [UNMEASURED] * 3 + [FAILING]
    rows = {(r["target"], r["subject"]): r for r in one.monitor.summary()}
    assert (rows["oven", ""]["value"], rows["oven", ""]["ok_readings"]) == ("", 1)
    assert rows["loops", "b"]["open"] is True                                         # and it closed nothing
    assert one.monitor.snapshot_facts() == {
        "loops_ok": 0, "loops_degraded": [], "loops_nodata": 2, "targets_failing": ["door"],
        "unmeasured": ["loops", "oven"], "open": 2}


async def test_what_was_unmeasured_is_read_again_and_its_runs_go_on():
    source = Source(("oven", FAILING))
    one = rig(sources=[source])
    await one.monitor.tick()
    source.now = Boom()
    assert await one.monitor.tick() == [] and one.monitor.reading_state("oven") == UNMEASURED
    source.now = [Reading("oven", FAILING)]                                 # the second of the two it needs
    assert [e["phase"] for e in await one.monitor.tick()] == ["down"]
    assert one.monitor.reading_state("oven") == FAILING
    source.now = []                                                          # it answered, and says nothing
    await one.monitor.tick()
    source.now = Boom()
    await one.monitor.tick()
    assert one.monitor.reading_state("oven") == FAILING


async def test_a_target_two_sources_speak_for_is_measured_by_the_one_that_answers():
    first, second = Source(("oven", OK)), Source(("oven", FAILING))
    one = rig(sources=[first, second])
    await one.monitor.tick()
    first.now = Boom()
    await one.monitor.tick()
    assert one.monitor.reading_state("oven") == FAILING
    assert rig(sources=[Source()]).monitor.reading_state("oven") == INSUFFICIENT       # never read is no data


async def test_a_pass_that_broke_leaves_no_old_ok_behind(caplog):
    one = rig()
    await one.see(("door", OK), ("oven", OK))

    async def odd(_reading):
        raise Boom()
    one.monitor._step = odd
    assert await one.see(("door", OK), ("oven", OK)) == []
    assert one.monitor.reading_state("oven") == UNMEASURED
    assert lines(caplog) == ["event=availability_tick_failed error=Boom"]
    caplog.clear()


@pytest.mark.parametrize("place, took, line", [
    ("store", 4, "event=availability_unrecorded target=door subject=- phase=down error=TimeoutError"),
    ("delivery", 2, "event=availability_unrecorded target=door subject=- phase=down error=TimeoutError"),
    ("language", 2, None)])
def test_a_store_a_delivery_and_a_language_that_hang_cost_a_bounded_wait(place, took, line, caplog):
    async def stuck(*_a, **_k):
        await Hangs()()
    door = OneDelivery(on=False)
    if place != "language":
        setattr(door, {"store": "list_alerts", "delivery": "deliver_one"}[place], stuck)
    one = Rig(door, timeout_s=2, language_of=stuck if place == "language" else None)
    events, seconds = timed(one.see(("door", FAILING)))
    assert events == [("door", "down", "delivered" if place == "language" else UNRECORDED)]
    assert seconds == pytest.approx(took)
    unreadable = ["event=availability_ledger_unreadable error=TimeoutError"] if place == "store" else []
    assert lines(caplog) == unreadable + ([line] if line else [])


def test_the_watch_goes_on_with_everything_stuck_and_comes_back(caplog):
    """Every place hangs for the first three passes; the loop is never told, and the fourth pass works."""
    source, passes = Source(), []

    class Stuck(OneDelivery):
        async def deliver_one(self, *given, **more):
            if len(passes) < 3:
                await Hangs()()
            return await super().deliver_one(*given, **more)

        async def list_alerts(self, *given, **more):
            if len(passes) < 3:
                await Hangs()()
            return await super().list_alerts(*given, **more)
    one = Rig(Stuck(on=True), sources=[source, Source(("door", FAILING))], retry_s=1)

    def ticked(_error):
        passes.append(asyncio.get_running_loop().time())
        one.mono += 60
        source.now = Hangs if len(passes) < 3 else [Reading("oven", OK)]
    source.now = Hangs

    async def watch():
        work = asyncio.ensure_future(run_forever(one.monitor, every_s=60, on_tick=ticked))
        await asyncio.sleep(400)
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await work
    timed(watch())
    assert len(passes) >= 4 and passes[0] > 60 and all(b - a < 80 for a, b in zip(passes, passes[1:]))
    assert [(c.signal["phase"], c.outcome) for c in one.delivery.calls] == [("down", "delivered"),
                                                                          ("snapshot", "delivered")]
    assert lines(caplog).count("event=availability_source_failed source=queue error=TimeoutError") == 3
    assert one.monitor.reading_state("oven") == OK


async def test_a_snapshot_names_what_nobody_could_read_only_when_there_is_something():
    source = Source(("oven", OK), ("loops", OK, "a"))
    one = rig(sources=[source])
    await one.monitor.run_once()
    source.now, one.delivery.on = Boom(), True
    await one.monitor.run_once()
    [call] = one.delivery.calls
    assert call.signal["value"] == ("loops_ok=0 loops_degraded=- loops_nodata=1 targets_failing=- open=0 "
                                    "unmeasured=loops,oven")
    assert NoticeTexts(TARGETS, {"en": NoticeFrame(snapshot=("{unmeasured} unread",))}).render(
        call.signal) == "2 unread"
    assert "routines: 0 ok, 0 with a problem, 1 with no data yet" in call.text


@pytest.mark.parametrize("seconds", [0, -1, math.inf, math.nan, None, True], ids=str)
def test_a_wait_that_is_not_one_is_refused(seconds):
    with pytest.raises(ValueError):
        rig(timeout_s=seconds)
    with pytest.raises(ValueError):
        counted(OneDelivery(), timeout_s=seconds)


def test_nobody_chose_a_wait_and_there_is_one(caplog):
    class Stuck:
        async def deliver_one(self, *_a, **_k):
            await Hangs()()
    assert timed(counted(Stuck())("t1", {"Timeout": 1})) == (UNRECORDED, pytest.approx(3))
    assert timed(counted(Stuck(), timeout_s=1)("t1", {"Timeout": 1})) == (UNRECORDED, pytest.approx(1))
    assert lines(caplog) == ["event=counted_notice_failed kind=jobs_dropped error=TimeoutError"] * 2
    source = Source()
    source.now = Hangs
    assert timed(rig(sources=[source]).monitor.tick()) == ([], pytest.approx(3))


def test_a_live_read_that_does_not_stop_is_not_waited_for(caplog):
    async def gave_up():
        raise asyncio.CancelledError()
    assert timed(answered(Hangs("goes on"), timeout_s=5)) == (False, pytest.approx(5))
    assert timed(answered(gave_up, timeout_s=5)) == (False, 0)
    assert lines(caplog) == ["event=availability_read_failed error=TimeoutError",
                             "event=availability_read_failed error=CancelledError"]


# ── the snapshot ────────────────────────────────────────────────────────────────────────────
async def test_one_snapshot_per_activation():
    one = rig()
    seen = [("loops", OK, "a"), ("loops", FAILING, "b"), ("loops", INSUFFICIENT, "c"), ("oven", FAILING),
            ("door", OK)]
    assert ("snapshot", "snapshot", "delivered") not in await one.see(*seen, call="run_once")
    one.delivery.on = True
    assert await one.see(*seen, call="run_once") == [("oven", "down", "delivered"),
                                                     ("snapshot", "snapshot", "delivered")]
    call = one.delivery.calls[-1]
    assert call.signal["counter"] == "availability.snapshot#47" and call.day == "2031-05-14"
    assert call.signal["value"] == ("loops_ok=1 loops_degraded=b loops_nodata=1 targets_failing=oven "
                                    "open=2")
    assert (call.signal["at"], call.signal["since"]) == ("2031-05-14T23:52:00Z", "")
    assert "open problems: 2" in call.text
    assert await one.see(after=9999, call="announce") == []
    one.delivery.on = False
    assert await one.see(call="announce") == []
    one.delivery.on = True
    assert await one.see(call="announce") == [("snapshot", "snapshot", "delivered")]


async def test_a_snapshot_not_taken_is_offered_again_under_its_key():
    one = rig("no_door", "delivered", on=True)
    assert await one.see(call="announce") == [("snapshot", "snapshot", "no_door")]
    assert await one.see(after=599, call="announce") == []
    assert await one.see(after=1, call="announce") == [("snapshot", "snapshot", "delivered")]
    assert await one.see(after=9999, call="announce") == []
    first, second = one.delivery.calls
    assert first.signal == second.signal and first.signal["value"].endswith(
        "loops_degraded=- loops_nodata=0 targets_failing=- open=0")


@pytest.mark.parametrize("switch", [False, None, 1, "on", Boom()], ids=["off", "none", "one", "text", "raises"])
async def test_only_true_itself_turns_the_delivery_on(switch):
    one = rig(on=switch)
    assert one.monitor.delivering() is False and await one.see(call="announce") == []


async def test_a_snapshot_that_cannot_be_made_is_a_line(caplog):
    one = rig(on=True, clock=no_clock)
    assert await one.monitor.announce() == []
    assert lines(caplog) == ["event=availability_snapshot_failed error=Boom"]
    caplog.clear()


# ── what a health route reads ───────────────────────────────────────────────────────────────
async def test_a_stale_ok_is_not_an_ok():
    one = rig()
    assert one.monitor.reading_state("oven") == INSUFFICIENT
    await one.see(("oven", OK), ("loops", FAILING, "a", "n=2"))
    one.mono += 100
    assert one.monitor.reading_state("oven", max_age_s=100) == OK
    assert one.monitor.reading_state("oven", max_age_s=99) == INSUFFICIENT
    assert one.monitor.reading_state("oven", max_age_s=math.nan) == INSUFFICIENT
    assert one.monitor.reading_state("loops", "a") == FAILING
    assert one.monitor.reading_state("loops") == INSUFFICIENT
    assert one.monitor.summary() == [
        {"target": "loops", "subject": "a", "state": FAILING, "value": "n=2", "failing_readings": 1,
         "ok_readings": 0, "open": True, "since": "2031-05-14T23:51:00Z", "down_outcome": "delivered"},
        {"target": "oven", "subject": "", "state": OK, "value": "", "failing_readings": 0,
         "ok_readings": 1, "open": False, "since": "", "down_outcome": ""}]


# ── a condition that is a count ─────────────────────────────────────────────────────────────
def counted(one, **more):
    values = dict(delivery=one, slot_s=1800, clock=lambda: START, render=lambda t, d, s: f"{t} {s['count']}",
                  error_name=lambda e: "Timeout" if e == "Timeout" else str(e), words=("Timeout", "Refused"))
    values.update(more)
    return CountedNotice("jobs_dropped", **values)


async def test_a_count_by_error_class():
    one = OneDelivery("shadow")
    assert await counted(one)(" t1 ", {"Timeout": 2, "Ana said hi": 1, "x": 3, "Refused": 0, "y": True,
                                       "z": "4", "w": -1}) == "shadow"
    [call] = one.calls
    assert call.signal == {"counter": "condition.jobs_dropped#47", "level": "alert", "rule": "condition",
                           "kind": "jobs_dropped", "detail": "count=6 errors=Timeout:2,undeclared:4", "count": 6,
                           "errors": {"Timeout": 2, "undeclared": 4}, "at": "2031-05-14T23:50:00Z"}
    assert (call.tenant, call.day, call.text) == ("t1", "2031-05-14", "t1 6")
    assert call.facts == {k: call.signal[k] for k in ("kind", "detail", "count", "errors", "at")}


async def test_nothing_to_say_is_not_said(caplog):
    one = OneDelivery(Boom())
    for tenant, errors in (("", {}), ("t1", {}), ("t1", None), ("t1", {"Timeout": 0})):
        assert await counted(one)(tenant, errors) == ""
    assert caplog.records == []
    for nobody in ("", None, " "):
        assert await counted(one)(nobody, {"Timeout": 1}) == ""
    assert lines(caplog) == ["event=counted_notice_refused kind=jobs_dropped reason=no_company"] * 3
    caplog.clear()
    assert await counted(one)("t1", {"Timeout": 1}) == UNRECORDED
    assert lines(caplog) == ["event=counted_notice_failed kind=jobs_dropped error=Boom"]
    with pytest.raises(ValueError):
        CountedNotice("Jobs!", delivery=one, render=str, error_name=str, slot_s=5)
    with pytest.raises(ValueError):
        counted(one, slot_s=0)
    with pytest.raises(ValueError):
        counted(one, words="Timeout")
    assert counted(one, error_name=lambda e: ["Timeout"]).counted({"x": 2}) == {"undeclared": 2}
    assert await counted(OneDelivery("shadow"), clock=None)("t1", {"Timeout": 1}) == "shadow"


async def test_a_line_names_the_subject_it_could_not_write(caplog):
    one = rig(Boom())
    await one.see(("loops", FAILING, "a"))
    assert lines(caplog) == ["event=availability_unrecorded target=loops subject=a phase=down error=Boom"]


# ── the loop ────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("raw, seconds, said", [
    (None, 60.0, 0), ("", 60.0, 0), (" 5 ", 5.0, 0), (0.5, 0.5, 0), ("0", 60.0, 1), (0, 60.0, 1),
    ("-3", 60.0, 1), ("nan", 60.0, 1), ("inf", 60.0, 1), ("a secret", 60.0, 1)], ids=repr)
def test_a_typo_never_stops_the_watch(raw, seconds, said, caplog):
    assert interval_from(raw, 60.0) == seconds
    assert lines(caplog) == ["event=availability_bad_interval"] * said and "secret" not in caplog.text


async def test_a_live_read(caplog):
    async def slow():
        await asyncio.sleep(30)
    assert await answered(Door(), timeout_s=1) is True
    assert await answered(Door(Boom()), timeout_s=1) is False
    assert await answered(slow, timeout_s=0.01) is False
    assert lines(caplog) == ["event=availability_read_failed error=Boom",
                             "event=availability_read_failed error=TimeoutError"]


async def test_the_loop_without_a_clock_of_its_own():
    one, passes = rig(), []
    one.monitor.run_once = Door(default=[])
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(run_forever(one.monitor, every_s=0.001, on_tick=passes.append), 0.2)
    assert passes and set(passes) == {None}


async def test_the_loop_sleeps_first_and_survives_its_host(caplog):
    caplog.set_level("INFO")
    order = []

    class Watched:
        def delivering(self):
            return len(order) > 0

        async def run_once(self):
            order.append("pass")

    async def sleep(seconds):
        order.append(seconds)
        if len(order) > 5:
            raise asyncio.CancelledError()

    def hook(*args):
        order.append(args)
        raise Boom()
    with pytest.raises(asyncio.CancelledError):
        await run_forever(Watched(), every_s=5, on_start=hook, on_tick=hook, sleep=sleep)
    assert order == [(), 5.0, "pass", (None,), 5.0, "pass", (None,), 5.0][:len(order)] and len(order) >= 6
    assert lines(caplog)[:3] == [
        "event=availability_started interval_s=5.0 mode=shadow",
        "event=availability_hook_failed hook=on_start error=Boom",
        "event=availability_hook_failed hook=on_tick error=Boom"]
    for bad in (0, math.inf, math.nan):
        with pytest.raises(ValueError):
            await run_forever(Watched(), every_s=bad)
    caplog.clear()
    with pytest.raises(asyncio.CancelledError):
        await run_forever(Watched(), every_s=1, sleep=sleep)
    assert lines(caplog) == ["event=availability_started interval_s=1.0 mode=deliver"]
