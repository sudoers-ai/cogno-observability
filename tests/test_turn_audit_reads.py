"""The pair check, the buckets, and the reads over a store and a connection the caller owns."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Row

import pytest

from cogno_observability.turn_audit import PairCheck, collect, report, stamps_reader
from cogno_observability.turn_audit.buckets import (BROKEN, BUCKETS, KEPT, OUT_OF_SCOPE, UNCERTAIN,
                                                    bucket_for, bucket_rows, summarise)
from cogno_observability.turn_audit.outcomes_read import contact_day
from cogno_observability.turn_audit.pairing import (STAMP_SQL, mark_rewritten, pair_is_trustworthy,
                                                    rewritten_flags)
from cogno_observability.turn_audit.reader import (DEFAULT_PAGE, NotReadOnly, count_rows, trace_stamps,
                                                   traces_by_session)
from turn_audit_fixtures import DAY, NOON, OUT, back

UTC = timezone.utc


# ── the pair ────────────────────────────────────────────────────────────────────────────────
def test_a_row_written_after_a_later_one_was_rewritten():
    assert rewritten_flags([4, 9, 5, 7]) == [False, True, False, False]
    assert rewritten_flags([4, 4]) == [False, False] and rewritten_flags([]) == []


def test_a_row_is_compared_with_every_later_one_and_not_with_the_next():
    assert rewritten_flags([6, 9, 5]) == [True, True, False]             # the next is higher, a later is not
    assert rewritten_flags([6, 5, 9]) == [True, False, False]


def test_marking_orders_by_creation_and_leaves_a_row_without_the_witness_alone():
    rows = [{"created_at": 2, "x": 5}, {"created_at": 1, "x": 8}, {"created_at": 3, "rewritten": True}]
    assert [r.get("rewritten") for r in mark_rewritten(rows)] == [False, True, True]


def heard(text):
    return {"noumeno": {"original": text}}


@pytest.mark.parametrize("said, trace, trusted", [
    ("hello", heard("hello"), True), ("hello", heard("hello "), False), ("hello", heard(None), False),
    ("hello", None, False), ("", heard(" [START] "), True), (None, heard("[START]"), True),
    ("hi", heard("[START]"), False), ("", heard("[OTHER]"), False), ("", heard(""), True)], ids=str)
def test_the_trace_must_have_heard_what_was_said(said, trace, trusted):
    found = pair_is_trustworthy(said, trace, rewritten=False, opening_markers={"[START]"})
    assert (found.trusted, found.reason) == (trusted, None if trusted else "text_disagrees")
    assert pair_is_trustworthy(said, trace, rewritten=True).reason == "rewritten"


STAMPS = [{"scope": "t/1", "session_id": "s", "turn_n": n, "created_at": n, "x": x}
          for n, x in ((1, 30), (2, 20), (3, 25))]


def admits(check, n=2, said="hello"):
    return check.admits(scope="t/1", session_id="s", turn_n=n, user_input=said, trace=heard("hello"))


def test_with_the_witness_a_pair_is_admitted_or_counted():
    check = PairCheck.from_stamps(STAMPS)
    assert (admits(check), admits(check, 1), admits(check, said="bye")) == (True, False, False)
    assert check.coverage() == {"rewrite_witness": "xmin", "pairs_untrusted": {
        "rewritten": 1, "text_disagrees": 1, "no_witness": 0}}
    assert [r["reason"] for r in check.refused] == ["rewritten", "text_disagrees"]


async def boom():
    raise RuntimeError("password=hunter2")


@pytest.mark.parametrize("read, witness", [(None, "absent"), (boom, "unavailable")],
                         ids=["absent", "failed"])
async def test_without_the_witness_nothing_is_trusted_unless_the_text_alone_may_be(read, witness, caplog):
    with caplog.at_level(logging.DEBUG):
        check = await PairCheck.load(read)
    assert admits(check) is False
    assert check.coverage()["pairs_untrusted"]["no_witness"] == 1 and check.witness == witness
    assert "hunter2" not in caplog.text
    lines = ["event=pair_witness_unavailable error=RuntimeError"] if read else []
    assert [r.getMessage() for r in caplog.records] == lines
    alone = await PairCheck.load(read, trust_text_alone=True)
    assert admits(alone) is True and admits(alone, said="bye") is False
    assert alone.coverage() == {"rewrite_witness": witness,
                                "pairs_untrusted": {"rewritten": 0, "text_disagrees": 1}}


@pytest.mark.parametrize("value", [1, "true", None], ids=["one", "text", "none"])
def test_only_true_itself_trusts_the_text_alone(value):
    assert admits(PairCheck(trust_text_alone=value)) is False
    assert admits(PairCheck.from_stamps(None, trust_text_alone=value)) is False


def test_an_opening_is_admitted_through_the_check_and_only_with_its_marker():
    opening = {"scope": "t/1", "session_id": "s", "turn_n": 2, "user_input": "", "trace": heard("[START]")}
    assert PairCheck.from_stamps(STAMPS, opening_markers={"[START]"}).admits(**opening) is True
    assert PairCheck.from_stamps(STAMPS).admits(**opening) is False


def test_the_markers_are_a_collection():
    with pytest.raises(ValueError):
        PairCheck(opening_markers="[START]")


# ── the buckets ─────────────────────────────────────────────────────────────────────────────
TABLE = {"done": KEPT, "said_not_done": BROKEN, "small_talk": OUT_OF_SCOPE, "typo": "ketp"}


def test_doubt_is_the_default():
    assert [bucket_for(c, TABLE) for c in ("done", " done ", "said_not_done", "tomorrow", None, "typo")
            ] == [KEPT, KEPT, BROKEN, UNCERTAIN, UNCERTAIN, UNCERTAIN]
    assert summarise({"done": 3, "tomorrow": 2, "typo": 1, "small_talk": None}, TABLE) == {
        BROKEN: 0, UNCERTAIN: 3, KEPT: 3, OUT_OF_SCOPE: 0}
    assert tuple(summarise({}, TABLE)) == BUCKETS and summarise(None, TABLE)[KEPT] == 0


def test_a_row_carries_who_it_is_about_and_whether_it_was_measured():
    row = Row(classification="said_not_done", scope="t/1", session_id="s", turn_n="7", created_at=DAY,
              approx=1, wrote_tools=("pay",), user_input="hi", response="ok")
    [found] = bucket_rows([row], TABLE)
    assert (found["scope"], found["session_id"], found["turn_n"], found["created_at"]) == (
        "t/1", "s", 7, "2031-05-14")
    assert (found["bucket"], found["approx"], found["wrote_tools"]) == (BROKEN, True, ["pay"])
    assert (found["user_input"], found["response"], found["persona"]) == ("hi", "ok", "")
    [blank] = bucket_rows([object()], TABLE)
    assert blank["bucket"] == UNCERTAIN and bucket_rows(None, TABLE) == []
    assert not any(v for k, v in blank.items() if k != "bucket") and "None" not in blank.values()
    assert blank["turn_n"] == 0 and blank["committed"] is blank["approx"] is False


# ── the connection ──────────────────────────────────────────────────────────────────────────
class Cursor:
    def __init__(self, rows, names=()):
        self.rows, self.description = rows, [Row(name=n) for n in names] or None

    async def fetchone(self):
        return self.rows[0] if self.rows else None

    async def fetchall(self):
        return self.rows


class Connection:
    def __init__(self, read_only="on", count=((5,),)):
        self.read_only, self.count, self.asked = read_only, list(count), []

    async def execute(self, statement, params=None):
        self.asked.append((statement, params))
        if statement == "show transaction_read_only":
            if self.read_only is None:
                raise RuntimeError("syntax")
            return Cursor([(self.read_only,)] if self.read_only else [])
        if statement == STAMP_SQL:
            return Cursor([("t/1", "s", 1, 1, 9)], ("scope", "session_id", "turn_n", "created_at", "x"))
        return Cursor(self.count)


@pytest.mark.parametrize("answer", ["off", "", None], ids=["off", "no-row", "no-answer"])
async def test_a_connection_that_does_not_say_it_is_read_only_is_not_read(answer):
    conn = Connection(answer)
    for read in (lambda: trace_stamps(conn), lambda: count_rows(conn, "select 1", ())):
        with pytest.raises(NotReadOnly):
            await read()
    assert {s for s, _ in conn.asked} == {"show transaction_read_only"}


async def test_the_stamps_and_a_count():
    conn = Connection()
    assert await trace_stamps(conn) == [{"scope": "t/1", "session_id": "s", "turn_n": 1,
                                         "created_at": 1, "x": 9}]
    assert await count_rows(conn, "select count(*) from t where a = %s", ("b",)) == 5
    assert conn.asked[-1][1] == ("b",)
    assert await count_rows(Connection(count=()), "select 1", ()) == 0


async def test_the_question_can_be_skipped_by_name_only():
    conn = Connection("off")
    assert len(await trace_stamps(conn, verify_read_only=False)) == 1
    assert await count_rows(conn, "select 1", (), verify_read_only=False) == 5
    for soft in (0, None):
        with pytest.raises(NotReadOnly):
            await trace_stamps(conn, verify_read_only=soft)


async def test_the_reader_opens_nothing_until_asked():
    opened = []

    @asynccontextmanager
    async def connect():
        opened.append(1)
        yield Connection("off")
    assert stamps_reader(None) is None
    read = stamps_reader(connect, verify_read_only=False)
    assert opened == []
    assert len(await read()) == 1 and opened == [1]
    strict = await PairCheck.load(stamps_reader(connect))
    assert strict.witness == "unavailable"


# ── the store ───────────────────────────────────────────────────────────────────────────────
class Store:
    def __init__(self, turns, traces, scopes=("t/1",)):
        self.turns, self.traces, self.scopes, self.calls = turns, traces, scopes, []

    async def admin_scopes(self, tenant):
        self.calls.append(("scopes", tenant))
        return list(self.scopes)

    async def admin_turns(self, scope, *, limit, offset):
        self.calls.append(("turns", offset))
        rows = [t for t in self.turns if t.scope == scope]
        return rows[offset:offset + limit], len(rows)

    async def admin_traces(self, scope, *, since, limit, offset):
        self.calls.append(("traces", since, offset))
        rows = [t for t in self.traces if t.scope == scope]
        return rows[offset:offset + limit], len(rows)

    async def traces_for_session(self, session_id, *, scope):
        self.calls.append(("session", session_id))
        return [t for t in self.late if t.session_id == session_id]

    late: list = []


def turns_of(*ages, scope="t/1"):
    return [Row(scope=scope, session_id="s", turn_n=100 - age, user_input="hello", feedback=0,
                created_at=None if age is None else NOON - timedelta(days=age)) for age in ages]


def traces_of(turns):
    return [Row(scope=t.scope, session_id=t.session_id, turn_n=t.turn_n,
                trace={**heard("hello"), "ego": {"ran": True}}) for t in turns]


async def read(store, **more):
    settings = dict(outcomes=OUT, tz=UTC, skip_scope=lambda s: s.endswith("/platform"),
                    pair_check=TextAlone)
    settings.update(more)
    return await collect(store, "t", **settings)


class TextAlone(PairCheck):
    def __init__(self, *args, **more):
        super().__init__(*args, **{"trust_text_alone": True, **more})


async def test_the_window_stops_the_pages_and_bounds_the_traces():
    turns = turns_of(0, 1, 2, 3, 4, 5)
    store = Store(turns, traces_of(turns))
    found, cov = await read(store, since=back(2), until=back(1), page=2)
    assert [t.day for t in found] == [back(1), back(2)]
    assert [c for c in store.calls if c[0] == "turns"] == [("turns", 0), ("turns", 2)]
    assert store.calls[3] == ("traces", NOON - timedelta(days=2), 0)
    assert (cov["turns_read"], cov["classified"], cov["scopes"]) == (4, 2, 1)
    everything, _ = await read(store, page=2)
    assert len(everything) == len((await read(store, page=1))[0]) == 6 and ("traces", None, 0) in store.calls


async def test_each_page_is_read_once_and_a_window_may_hold_nothing():
    turns = turns_of(0, 1, 2, 3)
    store = Store(turns, traces_of(turns))
    await read(store, page=2)
    assert [c[-1] for c in store.calls if c[0] == "turns"] == [0, 2]
    found, cov = await read(store, until=back(9))
    assert found == [] and (cov["scopes"], cov["turns_read"]) == (1, 4)


async def test_a_page_that_ends_inside_the_first_day_does_not_end_the_read():
    turns = [Row(scope="t/1", session_id="s", turn_n=n, user_input="hello", feedback=f,
                 created_at=NOON - timedelta(days=1)) for n, f in ((3, -1), (2, 1), (1, 7))]
    turns.append(Row(scope="t/1", session_id="s", turn_n=0, user_input="hello",
                     created_at=NOON - timedelta(days=1)))
    found, _ = await read(Store(turns, traces_of(turns)), since=back(1), page=1)
    assert [t.feedback for t in found] == [-1, 1, 0, 0]


async def test_a_page_that_ends_on_a_turn_without_a_date_does_not_end_the_read():
    turns = turns_of(0, 1)
    turns.insert(1, Row(scope="t/1", session_id="s", turn_n=1, created_at=None))
    found, cov = await read(Store(turns, traces_of(turns_of(0, 1))), since=back(3), page=2)
    assert (len(found), cov["turns_undated"]) == (2, 1)


async def test_a_missing_trace_is_asked_of_its_session_and_then_counted():
    turns = turns_of(0, 1)
    store = Store(turns, traces_of(turns[:1]))
    found, cov = await read(store)
    assert ("session", "s") in store.calls and cov["traces_missing"] == 2 and found == []
    assert not any(cov["pairs_untrusted"].values())                      # counted once, under one reason
    store.late = traces_of(turns)
    assert (await read(store))[1]["classified"] == 2


async def test_every_turn_not_classified_is_counted_under_its_reason():
    turns = turns_of(0, 1)
    turns[1].user_input = "something else"
    turns.append(Row(scope="t/1", session_id="s", turn_n=1, created_at=None))
    seen = []
    found, cov = await read(Store(turns, traces_of(turns)), channel_of={"t/1": "chat"},
                            observe=lambda t, stored, trace: seen.append((t, stored.turn_n, trace)))
    assert cov["pairs_untrusted"]["text_disagrees"] == 1 and cov["turns_undated"] == 1
    assert found[0].channel == "chat" and seen == [(found[0], 100, traces_of(turns)[0].trace)]


async def test_the_witness_is_required_by_default():
    turns = turns_of(0)
    _, cov = await read(Store(turns, traces_of(turns)), pair_check=PairCheck)
    assert cov["classified"] == 0 and cov["pairs_untrusted"]["no_witness"] == 1

    async def stamps():
        return [{"scope": "t/1", "session_id": "s", "turn_n": 100, "created_at": NOON, "x": 3}]
    _, cov = await read(Store(turns, traces_of(turns)), pair_check=PairCheck, stamps=stamps)
    assert cov["classified"] == 1 and cov["rewrite_witness"] == "xmin"


async def test_a_scope_is_read_only_when_it_is_known_to_be_the_tenants():
    turns = turns_of(0) + turns_of(0, scope="t/platform")
    store = Store(turns, traces_of(turns), ("t/1", "t/platform"))
    assert [t.contact for t in (await read(store))[0]] == ["t/1"]
    for unsure in (None, 0, ""):
        assert (await read(store, skip_scope=lambda _s: unsure))[1]["scopes"] == 0


async def test_an_empty_tenant_and_a_page_of_nothing_are_refused():
    store = Store([], [])
    for tenant in ("", "  ", None):
        with pytest.raises(ValueError):
            await collect(store, tenant, outcomes=OUT, tz=UTC, skip_scope=lambda _s: False)
    for page in (0, -1, True, 2.0):
        with pytest.raises(ValueError):
            await read(store, page=page)
        with pytest.raises(ValueError):
            await traces_by_session(store, ["t/1"], page=page)
    assert store.calls == []


async def test_a_store_that_promises_more_than_it_serves_is_not_asked_for_ever():
    turns = turns_of(0, 1)

    class Promises(Store):
        async def admin_turns(self, scope, *, limit, offset):
            return (await super().admin_turns(scope, limit=limit, offset=offset))[0], 10 ** 6

        async def admin_traces(self, scope, *, since, limit, offset):
            if len(self.calls) > 20:
                raise AssertionError("asked for ever")
            return (await super().admin_traces(scope, since=since, limit=limit, offset=offset))[0], 10 ** 6
    store = Promises(turns, traces_of(turns))
    assert (await read(store, page=2))[1]["classified"] == 2
    assert [c[-1] for c in store.calls if c[0] == "traces"] == [0, 2]


async def test_a_store_that_cannot_be_asked_reads_nothing_and_says_so():
    for store in (None, object()):
        found, cov = await read(store)
        assert found == [] and cov["scopes"] == 0 and cov["rewrite_witness"] == "absent"
    assert await traces_by_session(object(), ["t/1"]) == {} and DEFAULT_PAGE == 500


async def test_the_reads_are_counted_by_the_reads():
    turns = turns_of(0, 1, 2, 3)
    stats: dict = {}
    found = await traces_by_session(Store(turns, traces_of(turns)), ["t/1"], page=2, stats=stats)
    assert stats == {"reads": 2, "rows": 4} and set(found[("t/1", "s")]) == {97, 98, 99, 100}


def test_the_day_is_the_contacts():
    late = datetime(2031, 5, 14, 1, tzinfo=UTC)
    west = timezone(timedelta(hours=-3))
    assert contact_day(late, west) == back(1) and contact_day(late.replace(tzinfo=None), west) == back(1)
    assert contact_day("2031-05-14", UTC) is None


def test_an_instant_with_a_zone_keeps_it():
    late_in_the_west = datetime(2031, 5, 13, 23, 30, tzinfo=timezone(timedelta(hours=-3)))
    assert contact_day(late_in_the_west, UTC) == DAY


async def test_the_report():
    turns = turns_of(0, 1)
    found, cov = await read(Store(turns, traces_of(turns)))
    doc = report(found, cov, outcomes=OUT, ceilings={"resolution": "nothing stopped the turn"},
                 since=back(1), until=None, tz_name="UTC")
    assert (doc["since"], doc["until"], doc["unit"]) == (back(1).isoformat(), None, "contact_day")
    assert list(doc["by_day"]) == [back(1).isoformat(), DAY.isoformat()]
    assert doc["totals"]["turns"] == 2 and doc["by_day"][DAY.isoformat()]["turns"] == 1
    assert doc["ceilings"] == {"resolution": "nothing stopped the turn"} and doc["coverage"] == cov
    assert doc["satisfaction_sources"] == ["thumb", "survey", "reading", "none"]
    assert doc["outcomes"] == list(OUT.names.outcomes) and set(doc["by_persona"]) == {""}
    assert doc["by_skill"] == {"tool_failures": {}, "nets_fired": {}} and set(doc["by_channel"]) == {""}
    assert report([], {}, outcomes=OUT, ceilings={}, since=None, until=DAY, tz_name="UTC")["until"] == (
        DAY.isoformat())
    elsewhere = [{"scope": "t/9", "day": DAY.isoformat(), "value": 1}]
    told = report(found, cov, outcomes=OUT, ceilings={}, since=None, until=None, tz_name="UTC",
                  answers=elsewhere)
    assert told["totals"]["satisfaction"]["answers_outside"] == 1
