"""A destination that hangs or breaks costs the caller a bounded wait, and costs the others nothing."""

from __future__ import annotations

import asyncio
import math

import pytest

from cogno_observability.alerts import Alert, Alerts, TenantOperatorDelivery, raise_if_wired
from cogno_observability.alerts.bounded import attempt
from alerts_fixtures import (BOX, CONDITIONS, TEXTS, Boom, Clock, Door, Hangs, Tenants, directory, tenant,
                             timed)

PLACES = ("sink", "pager", "operator")


def alerter(**places) -> Alerts:
    """An alerter of two sinks and two deliveries, with ``places`` in the place of what answers."""
    values = dict(deployment_id=BOX, cooldown_s=60, now=Clock(), within_s=8, armed=lambda: True,
                  sinks=[places.pop("sink", Door()), places.pop("second", Door())],
                  delivery=places.pop("pager", Door()), operator_delivery=places.pop("operator", Door()))
    values.update(places)
    return Alerts(CONDITIONS, **values)


def said(caplog) -> list:
    return [r.getMessage().split(" — ")[0] for r in caplog.records]


LINES = {"sink": "ops_alert_sink_failed", "pager": "ops_alert_delivery_failed",
         "operator": "ops_alert_operator_delivery_failed"}


@pytest.mark.parametrize("ends", [None, "goes on", Boom()], ids=["stops", "ignores-it", "raises"])
@pytest.mark.parametrize("where", PLACES)
def test_one_that_hangs_holds_the_caller_for_its_share_and_no_other(where, ends, caplog):
    slow, others = Hangs(ends), {p: Door() for p in (*PLACES, "second") if p != where}
    answer, took = timed(alerter(**others, **{where: slow}).raise_alert("kiln_cold", tenant_id="t1"))
    assert answer is True and took == pytest.approx(4)
    assert len(slow.given) == 1 and slow.stopped >= 1
    assert [len(door.given) for door in others.values()] == [1, 1, 1]
    assert said(caplog) == [f"event={LINES[where]} kind=kiln_cold error=TimeoutError"]


def test_when_everything_hangs_the_caller_waits_what_it_was_told_it_would(caplog):
    places = {p: Hangs() for p in (*PLACES, "second")}
    answer, took = timed(alerter(**places).raise_alert("kiln_cold", tenant_id="t1"))
    assert answer is True and took == pytest.approx(8)
    assert [p.stopped for p in places.values()] == [1] * 4
    assert sorted(said(caplog)) == sorted(
        f"event={LINES[p]} kind=kiln_cold error=TimeoutError" for p in ("sink", *PLACES))


def test_the_wait_is_bounded_when_nobody_chose_a_bound():
    one = Alerts(CONDITIONS, deployment_id=BOX, cooldown_s=60, sinks=[Hangs()], operator_delivery=Hangs())
    answer, took = timed(one.raise_alert("kiln_cold", tenant_id="t1"))
    assert answer is True and 0 < took <= 10


def test_the_operator_does_not_wait_for_the_pager():
    told_at = []

    async def tell(_alert):
        told_at.append(asyncio.get_running_loop().time())
        return True
    operator = Door()
    operator.deliver = tell
    timed(alerter(pager=Hangs(), operator=operator).raise_alert("kiln_cold", tenant_id="t1"))
    assert told_at == [0.0]


@pytest.mark.parametrize("error", [Boom(), asyncio.CancelledError(), GeneratorExit()],
                         ids=["error", "cancelled", "not-an-error"])
@pytest.mark.parametrize("where", PLACES)
def test_one_that_breaks_costs_nobody_else(where, error, caplog):
    class Breaks:
        async def record(self, _alert):
            raise error
        deliver = record
    others = {p: Door() for p in (*PLACES, "second") if p != where}
    answer, took = timed(alerter(**others, **{where: Breaks()}).raise_alert("kiln_cold", tenant_id="t1"))
    assert (answer, took) == (True, 0)
    assert [len(door.given) for door in others.values()] == [1, 1, 1]
    assert said(caplog) == [f"event={LINES[where]} kind=kiln_cold error={type(error).__name__}"]


@pytest.mark.parametrize("where", PLACES)
def test_a_destination_that_is_not_one_costs_nobody_else(where, caplog):
    others = {p: Door() for p in (*PLACES, "second") if p != where}
    answer, _ = timed(alerter(**others, **{where: object()}).raise_alert("kiln_cold", tenant_id="t1"))
    assert answer is True and [len(door.given) for door in others.values()] == [1, 1, 1]
    assert said(caplog) == [f"event={LINES[where]} kind=kiln_cold error=AttributeError"]


def broken(*_given):
    raise Boom()


async def test_a_switch_that_raises_is_off_and_the_operator_is_told(caplog):
    pager, operator, lost = Door(), Door(), []
    one = alerter(pager=pager, operator=operator, armed=broken, on_undelivered=lambda *told: lost.append(told))
    assert await one.raise_alert("kiln_cold", tenant_id="t1") is True
    assert pager.given == [] and lost == [] and len(operator.given) == 1
    assert said(caplog) == ["event=ops_alert_switch_unreadable kind=kiln_cold error=Boom"]


async def test_a_hook_that_raises_is_a_line_and_the_operator_is_told(caplog):
    operator = Door()
    one = alerter(pager=Door(False), operator=operator, on_undelivered=broken)
    assert await one.raise_alert("kiln_cold", tenant_id="t1") is True
    assert len(operator.given) == 1
    assert said(caplog) == ["event=ops_alert_hook_failed kind=kiln_cold error=Boom"]


def test_a_page_that_did_not_answer_was_not_delivered():
    lost = []
    timed(alerter(pager=Hangs(), on_undelivered=lambda *told: lost.append(told)).raise_alert(
        "kiln_cold", tenant_id="t1"))
    assert [(a.kind, how_many) for a, how_many in lost] == [("kiln_cold", 1)]


class Takes(Door):
    """A destination that answers after ``seconds``."""

    def __init__(self, seconds, answer=True):
        super().__init__(default=answer)
        self.seconds = seconds

    async def __call__(self, *given):
        self.given.append(given)
        await asyncio.sleep(self.seconds)
        return self.default

    deliver = __call__
    record = __call__


@pytest.mark.parametrize("answer, how_many", [(True, 0), (False, 1)], ids=["taken", "refused"])
@pytest.mark.parametrize("at", [0.5, 1.5], ids=["while-it-is-written", "while-it-is-sent"])
def test_a_caller_that_leaves_loses_its_wait_and_not_the_alert(at, answer, how_many, caplog):
    sink, pager, operator, lost = Takes(1), Takes(1, answer), Takes(1), []

    async def leave():
        now = asyncio.get_running_loop().time
        one = alerter(sink=sink, pager=pager, operator=operator,
                      on_undelivered=lambda a, n: lost.append((a.tenant_id, n)))
        work = asyncio.ensure_future(one.raise_alert("kiln_cold", tenant_id="t1"))
        await asyncio.sleep(at)
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await work
        left_at = now()
        await asyncio.sleep(9)
        return left_at, one._pages, len(one._carried), await one.raise_alert("kiln_cold", tenant_id="t1")
    assert timed(leave())[0] == (at, {}, 0, False)
    assert [len(door.given) for door in (sink, pager, operator)] == [1, 1, 1]
    assert lost == [("t1", 1)] * how_many and said(caplog) == []


def test_a_page_whose_caller_left_is_told_when_its_time_is_over():
    lost = []

    async def leave():
        one = alerter(pager=Hangs(), on_undelivered=lambda a, n: lost.append((a.tenant_id, n)))
        work = asyncio.ensure_future(one.raise_alert("kiln_cold", tenant_id="t1"))
        await asyncio.sleep(1)
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await work
        assert lost == []
        await asyncio.sleep(3.5)
        return one._pages
    assert timed(leave())[0] == {} and lost == [("t1", 1)]


def test_at_whatever_step_the_caller_leaves_the_alert_is_told_once_or_was_never_raised():
    ends = set()
    for step in range(40):
        doors = Door(), Door(), Door()

        async def leave():
            one = alerter(sink=doors[0], pager=doors[1], operator=doors[2])
            work = asyncio.ensure_future(one.raise_alert("kiln_cold", tenant_id="t1"))
            for _ in range(step):
                await asyncio.sleep(0)
            work.cancel()
            await asyncio.wait({work})
            for _ in range(40):
                await asyncio.sleep(0)
            return bool(one._last)
        latched = timed(leave())[0]
        assert [len(door.given) for door in doors] == [latched] * 3, step
        ends.add(latched)
    assert ends == {False, True}


@pytest.mark.parametrize("where, lines", [("sink", []), ("pager", ["t1"])])
def test_a_loop_that_ends_says_the_alert_it_cut(where, lines, caplog):
    lost = []

    async def work():
        one = alerter(**{where: Hangs()}, on_undelivered=lambda a, _: lost.append(a.tenant_id))
        waits = asyncio.ensure_future(one.raise_alert("kiln_cold", tenant_id="t1"))
        for _ in range(9):
            await asyncio.sleep(0)
        assert not waits.done()
    asyncio.run(work())
    assert said(caplog) == ["event=ops_alert_failed kind=kiln_cold error=CancelledError"] and lost == lines


@pytest.mark.parametrize("seconds", [0, -1, math.inf, math.nan, None, True], ids=str)
def test_a_bound_that_is_not_one_is_refused(seconds):
    with pytest.raises(ValueError):
        alerter(within_s=seconds)
    with pytest.raises(ValueError):
        TenantOperatorDelivery(TEXTS, directory(Tenants()), send=Door(), within_s=seconds)


# ── one attempt ─────────────────────────────────────────────────────────────────────────────
def test_the_callers_own_cancellation_passes_and_takes_the_call_with_it():
    slow = Hangs()

    async def leave():
        work = asyncio.ensure_future(attempt(slow, 100))
        await asyncio.sleep(1)
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await work
        await asyncio.sleep(0)
        return slow.stopped
    assert timed(leave()) == (1, 1.0)


def test_how_a_stopped_call_ended_is_read_and_never_logged(caplog):
    async def twice():
        first = await attempt(Hangs(Boom()), 1)
        return first, await attempt(Door(Boom()), 1), await attempt(Door(7), 1)
    ((nothing, late), (none, raised), (seven, fine)), took = timed(twice())
    assert (nothing, type(late), none, type(raised), seven, fine, took) == (
        None, TimeoutError, None, Boom, 7, None, 1)
    import gc
    gc.collect()
    assert caplog.records == []


# ── the operators ───────────────────────────────────────────────────────────────────────────
def three():
    return Tenants(t1=tenant("ana-1", "fr"), t2=tenant("bea-2"), t3=tenant("cid-3"))


def test_an_operator_whose_channel_hangs_is_failed_and_the_others_are_told(caplog):
    caplog.set_level("INFO")
    told, rows = [], Door()

    async def send(company, operator, _text):
        if company == "t1":
            await asyncio.sleep(3600)
        told.append((operator, asyncio.get_running_loop().time()))
        return True
    one = TenantOperatorDelivery(TEXTS, directory(three()), send=send, broadcast_deployment_alerts=True,
                                 audit=rows, digest=str, within_s=2)
    assert timed(one.deliver(Alert("van_lost", tenant_id=BOX))) == (True, pytest.approx(2))
    assert told == [("bea-2", 0.0), ("cid-3", 0.0)]
    assert sorted((row.target, "failed" in row.detail) for (row,) in rows.given) == [
        ("ana-1", True), ("bea-2", False), ("cid-3", False)]
    assert [line.split("tenant=")[1] for line in said(caplog)] == [
        "t2 operator=bea-2 outcome=delivered error=-", "t3 operator=cid-3 outcome=delivered error=-",
        "t1 operator=ana-1 outcome=failed error=TimeoutError"]


def test_a_store_that_hangs_costs_the_language_and_not_the_page(caplog):
    class Slow(Tenants):
        reads = 0

        async def get(self, tenant_id):
            self.reads += 1
            if self.reads > 1:
                await asyncio.sleep(3600)
            return self.configs[tenant_id]
    send = Door()
    one = TenantOperatorDelivery(TEXTS, directory(Slow(t1=tenant("ana-1", "fr", "Clay"))), send=send,
                                 within_s=2)
    assert timed(one.deliver(Alert("kiln_cold", tenant_id="t1"))) == (True, pytest.approx(2))
    assert send.given == [("t1", "ana-1", "Pottery · this company\nThe kiln went cold.\n→ Light it again.")]


@pytest.mark.parametrize("broadcast", [False, True], ids=["one", "every"])
def test_a_store_that_never_answers_is_a_line(broadcast, caplog):
    class Silent:
        get = list_tenants = Hangs()
    one = TenantOperatorDelivery(TEXTS, directory(Silent()), send=Door(), within_s=2,
                                 broadcast_deployment_alerts=broadcast)
    about = BOX if broadcast else "t1"
    assert timed(one.deliver(Alert("van_lost", tenant_id=about))) == (False, pytest.approx(2))
    assert said(caplog)[0] == "event=ops_alert_operator_unresolved kind=van_lost tenant=- error=TimeoutError"


def test_a_row_that_never_ends_costs_no_page(caplog):
    send = Door()
    one = TenantOperatorDelivery(TEXTS, directory(three()), send=send, audit=Hangs(), within_s=2)
    assert timed(one.deliver(Alert("van_lost", tenant_id="t1"))) == (True, pytest.approx(2))
    assert len(send.given) == 1
    assert said(caplog) == ["event=ops_alert_delivered_audit_failed kind=van_lost error=TimeoutError"]


async def test_an_alerter_that_cannot_be_asked_is_a_line(caplog):
    class Odd:
        @property
        def raise_alert(self):
            raise Boom()
    assert await raise_if_wired(Odd(), "kiln_cold", tenant_id="t1") is False
    assert said(caplog) == ["event=ops_alert_seam_failed kind=undeclared_1618ace8 error=Boom"]
