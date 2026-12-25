"""One message for many alerts that say one thing: exactly one is taken whenever one can be, and none is lost
in silence."""

from __future__ import annotations

import asyncio
import itertools
import logging
from types import SimpleNamespace as Row

import pytest

from cogno_observability.alerts import (Alerts, ConditionDelivery, TelegramAlertDelivery,
                                        TenantOperatorDelivery)
from cogno_observability.alerts.grouped import HELD, OneOfMany
from alerts_fixtures import (BOX, CONDITIONS, TEXTS, TOKEN, Boom, Clock, Door, Hangs, OneDelivery, Tenants,
                             directory, tenant, timed)

TAKEN = 200


@pytest.fixture(autouse=True)
def no_filters_left():
    client = logging.getLogger("httpx")
    before = list(client.filters)
    yield
    client.filters[:] = before


class Carrier:
    """The k-th request gets the k-th answer: a status, an error to raise, or ``hang``. Then 200."""

    def __init__(self, *answers, seconds=0.0):
        self.answers, self.seconds, self.asked, self.took, self.texts = answers, seconds, 0, 0, []

    def __call__(self, *, timeout):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def request(self, _method, _url, *, json):
        answer = self.answers[self.asked] if self.asked < len(self.answers) else TAKEN
        self.asked += 1
        await asyncio.sleep(3600 if answer == "hang" else self.seconds)
        if isinstance(answer, Exception):
            raise answer
        if answer == TAKEN:
            self.took += 1
            self.texts.append(json["text"])
        return Row(status_code=answer)


def loop_clock():
    return asyncio.get_running_loop().time()


def pager(carrier, **more):
    values = dict(token=TOKEN, chat_id="chat-7", client_factory=carrier, cooldown_s=60, timeout_s=4,
                  now=loop_clock)
    values.update(more)
    return TelegramAlertDelivery(TEXTS, **values)


def raised(carrier, companies, *, at_once, within_s=10, kind="kiln_cold"):
    """``companies`` alerts of one condition through an alerter: what the hook was told."""
    told: list = []

    async def go():
        one = Alerts(CONDITIONS, deployment_id=BOX, cooldown_s=60, delivery=pager(carrier),
                     armed=lambda: True, within_s=within_s, now=loop_clock,
                     on_undelivered=lambda alert, how_many: told.append(how_many))
        work = [one.raise_alert(kind, tenant_id=f"t{n}") for n in range(companies)]
        if at_once:
            assert await asyncio.gather(*work) == [True] * companies
        else:
            assert [await each for each in work] == [True] * companies
    timed(go())
    return told


@pytest.mark.parametrize("failure", [503, Boom()], ids=["refused", "raised"])
def test_exactly_one_page_is_taken_whichever_sends_fail(failure):
    for companies in range(1, 7):
        for fails in itertools.product((False, True), repeat=companies):
            carrier = Carrier(*(failure if fail else TAKEN for fail in fails), seconds=0.01)
            told = raised(carrier, companies, at_once=True)
            assert carrier.took == (not all(fails)), fails
            assert carrier.asked == (companies if all(fails) else fails.index(False) + 1), fails
            assert told == ([companies] if all(fails) else []), fails


@pytest.mark.parametrize("before", [1, 2, 25, 49, 50])
def test_fifty_companies_and_the_first_sends_fail(before):
    carrier = Carrier(*[503] * before, seconds=0.01)
    assert raised(carrier, 50, at_once=True) == ([50] if before == 50 else [])
    assert (carrier.took, carrier.asked) == ((0, 50) if before == 50 else (1, before + 1))


def test_one_after_the_other_the_first_that_can_be_taken_is(caplog):
    for fails in itertools.product((False, True), repeat=5):
        carrier = Carrier(*(503 if fail else TAKEN for fail in fails))
        raised(carrier, 5, at_once=False)
        assert carrier.took == (not all(fails)), fails
        assert carrier.asked == (5 if all(fails) else fails.index(False) + 1), fails


@pytest.mark.parametrize("first, then", [("t1", BOX), (BOX, "t1")], ids=["company-first", "deployment-first"])
@pytest.mark.parametrize("at_once", [True, False], ids=["at-once", "one-by-one"])
@pytest.mark.parametrize("kind", ["kiln_cold", "somebody_wrote_this"])
def test_the_page_of_a_company_does_not_hold_the_one_of_the_deployment(first, then, at_once, kind):
    carrier, told = Carrier(seconds=1), []

    async def go():
        one = Alerts(CONDITIONS, deployment_id=BOX, cooldown_s=60, delivery=pager(carrier),
                     armed=lambda: True, now=loop_clock, on_undelivered=lambda *lost: told.append(lost))
        work = [one.raise_alert(kind, tenant_id=who) for who in (first, then, "t2", "t3")]
        assert (await asyncio.gather(*work) if at_once else [await each for each in work]) == [True] * 4
    timed(go())
    assert sorted(text.split("\n")[0] for text in carrier.texts) == ["Pottery · one or more companies",
                                                                     "Pottery · the platform"]


def test_a_page_of_a_company_does_not_say_that_the_deployment_was_told():
    """The two come back together: the company's was taken, and the deployment's was not."""
    told: list = []

    async def go():
        one = Alerts(CONDITIONS, deployment_id=BOX, cooldown_s=60, delivery=pager(Carrier(TAKEN, 503, seconds=1)),
                     armed=lambda: True, now=loop_clock,
                     on_undelivered=lambda alert, how_many: told.append((alert.tenant_id, how_many)))
        await asyncio.gather(*(one.raise_alert("kiln_cold", tenant_id=who) for who in ("t1", BOX)))
    timed(go())
    assert told == [(BOX, 1)]


@pytest.mark.parametrize("kind", ["kiln_cold", "somebody_wrote_this"])
def test_what_a_taken_page_holds_is_not_undelivered(kind):
    """Fifty companies one after the other: the first page is taken, and 49 are held by it."""
    carrier = Carrier()
    assert raised(carrier, 50, at_once=False, kind=kind) == [] and (carrier.took, carrier.asked) == (1, 1)


def test_each_failure_is_told_until_a_page_is_taken_and_no_held_one_after_it():
    carrier = Carrier(503, 503)
    assert raised(carrier, 50, at_once=False) == [1, 1] and (carrier.took, carrier.asked) == (1, 3)


async def test_held_is_neither_taken_nor_lost():
    one = pager(Carrier(TAKEN, 503))
    answers = [await one.deliver(Row(kind=kind, tenant_id="t1")) for kind in ("kiln_cold", "kiln_cold", "van_lost")]
    assert answers[0] is True and answers[1] is HELD and answers[2] is False
    assert not HELD and HELD == False and repr(HELD) == "HELD" and one.suppressed == 1          # noqa: E712


def test_a_page_that_hangs_costs_its_own_time_and_the_next_is_sent(caplog):
    carrier = Carrier("hang")
    assert raised(carrier, 50, at_once=True, within_s=10) == [] and (carrier.took, carrier.asked) == (1, 2)
    assert [r.getMessage() for r in caplog.records] == [
        "event=ops_alert_delivery_failed kind=kiln_cold error=TimeoutError status=-"] + [
        f"event=ops_alert_delivery_held kind=kiln_cold tenant=- held={n} — another page had said it"
        for n in range(1, 49)]


def test_when_every_page_hangs_the_callers_wait_what_they_were_told_and_it_is_said_once():
    carrier = Carrier(*["hang"] * 50)
    assert raised(carrier, 50, at_once=True, within_s=10) == [50] and carrier.took == 0


def test_without_an_alerter_one_waits_for_three_pages_and_gives_up_with_a_line(caplog):
    carrier = Carrier(*["hang"] * 9)

    async def go():
        one = pager(carrier)
        return await asyncio.gather(*(one.deliver(Row(kind="van_lost", tenant_id=f"t{n}")) for n in range(9)))
    answers, took = timed(go())
    assert answers == [False] * 9 and carrier.asked == 4 and took == pytest.approx(16)      # three, and its own
    assert [r.getMessage() for r in caplog.records] == [
        "event=ops_alert_delivery_failed kind=van_lost error=TimeoutError status=-"] * 9


def test_a_language_that_hangs_costs_a_quarter_of_the_time_and_not_the_page():
    carrier = Carrier()
    answer, took = timed(pager(carrier, language_of=Hangs()).deliver(Row(kind="van_lost", tenant_id="t1")))
    assert answer is True and took == pytest.approx(1) and carrier.took == 1


def test_a_notice_has_an_end_too(caplog):
    answer, took = timed(pager(Carrier("hang")).send_notice("a notice"))
    assert answer is False and took == pytest.approx(4)
    assert [r.getMessage() for r in caplog.records] == ["event=ops_notice_failed error=TimeoutError status=-"]


# ── the operator of a company ───────────────────────────────────────────────────────────────
def two_companies():
    return directory(Tenants(t1=tenant("ana-1", "en", "Clay"), t2=tenant("bea-2"), home=tenant("root-1")))


@pytest.mark.parametrize("at_once", [True, False], ids=["at-once", "one-by-one"])
@pytest.mark.parametrize("by_notice", [False, True], ids=["channel", "notices"])
def test_fifty_names_nobody_declared_are_one_message_to_the_operator(at_once, by_notice, caplog):
    send, one, sink = Door(), OneDelivery(), Door()
    operator = (ConditionDelivery(TEXTS, two_companies(), delivery=one, slot_s=1800, platform_tenant=lambda: "home")
                if by_notice else TenantOperatorDelivery(TEXTS, two_companies(), send=send))
    clock = Clock()

    async def go():
        alerts = Alerts(CONDITIONS, deployment_id=BOX, cooldown_s=60, sinks=[sink], now=clock,
                        operator_delivery=operator)
        work = [alerts.raise_alert(f"wrote this {n}", tenant_id=who) for n in range(50) for who in ("t1", "t2")]
        work.append(alerts.raise_alert("van_lost", tenant_id="t1"))                # a declared one is its own
        assert (await asyncio.gather(*work) if at_once else [await each for each in work]) == [True] * 101
        clock.at = 60
        await alerts.raise_alert("wrote this 7", tenant_id="t1")                   # and the wait has an end
    timed(go())
    told = [(c.tenant, c.text) for c in one.calls] if by_notice else [(t, text) for t, _, text in send.given]
    unknown = "(unrecognised condition)"
    assert sorted(told) == [("t1", f"Pottery · Clay\n{unknown}")] * 2 + [
        ("t1", "Pottery · Clay\nThe van does not answer.\n→ Call the driver."),
        ("t2", f"Pottery · this company\n{unknown}")]
    assert len({alert.kind for (alert,) in sink.given}) == 51 and len(sink.given) == 102      # each is written
    held = [r.getMessage() for r in caplog.records if "ops_alert_operator_held" in r.getMessage()]
    assert len(held) == 98 and held[-1].endswith(
        "held=98 — the same message had just been taken for this company")


@pytest.mark.parametrize("answer", [False, Boom()], ids=["refused", "raised"])
def test_a_message_the_operator_was_not_given_holds_no_other(answer):
    send = Door(answer, answer)

    async def go():
        alerts = Alerts(CONDITIONS, deployment_id=BOX, cooldown_s=60, now=loop_clock,
                        operator_delivery=TenantOperatorDelivery(TEXTS, two_companies(), send=send))
        await asyncio.gather(*(alerts.raise_alert(f"wrote this {n}", tenant_id="t1") for n in range(5)))
    timed(go())
    assert len(send.given) == 3


async def test_an_operator_that_holds_by_itself_is_not_counted_here(caplog):
    alerts = Alerts(CONDITIONS, deployment_id=BOX, cooldown_s=60, operator_delivery=Door(HELD, HELD))
    assert await alerts.raise_alert("van_lost", tenant_id="t1") is True
    assert caplog.records == []


# ── the grouping by itself ──────────────────────────────────────────────────────────────────
def test_one_waits_so_long_and_no_longer():
    async def go():
        group = OneOfMany(60, 5, loop_clock)
        first = asyncio.ensure_future(group.send("k", Hangs()))
        await asyncio.sleep(0)
        with pytest.raises(TimeoutError):
            await group.send("k", Door())
        first.cancel()
        await asyncio.sleep(0)
        late = Door()
        return await group.send("k", late), len(late.given), await group.send("k", Door()), group.held
    (taken, sent, second, held), took = timed(go())
    assert (taken, sent, second, held, took) == (True, 1, False, 1, 5.0)


def test_a_turn_handed_to_one_who_left_goes_to_the_next():
    """The second is cancelled in the very moment the first gives its turn back."""
    async def go(leave_first):
        group, answers = OneOfMany(60, 100, loop_clock), Door()

        async def refused():
            await asyncio.sleep(1)
            if leave_first:
                second.cancel()
                return False
            asyncio.get_running_loop().call_soon(second.cancel)
            return False
        first = asyncio.ensure_future(group.send("k", refused))
        await asyncio.sleep(0)
        second = asyncio.ensure_future(group.send("k", answers))
        third = asyncio.ensure_future(group.send("k", answers))
        assert await first is False
        with pytest.raises(asyncio.CancelledError):
            await second
        return await third, len(answers.given)
    assert timed(go(True)) == timed(go(False)) == ((True, 1), 1.0)


def test_one_who_leaves_as_another_is_taken_gives_nothing_back():
    async def go():
        group, answers = OneOfMany(60, 100, loop_clock), Door()

        async def taken():
            await asyncio.sleep(1)
            asyncio.get_running_loop().call_soon(second.cancel)
            return True
        first = asyncio.ensure_future(group.send("k", taken))
        await asyncio.sleep(0)
        second = asyncio.ensure_future(group.send("k", answers))
        assert await first is True
        with pytest.raises(asyncio.CancelledError):
            await second
        return await group.send("k", answers), answers.given
    assert timed(go())[0] == (HELD, [])


@pytest.mark.parametrize("leaves", ["cancelled", "tired"])
def test_one_who_left_before_the_end_is_given_no_turn(leaves):
    """The second goes away while the first is still on its way, and the third is the next."""
    async def go():
        group, answers = OneOfMany(60, 5, loop_clock), Door()

        async def refused():
            await asyncio.sleep(6)
            return False
        first = asyncio.ensure_future(group.send("k", refused))
        await asyncio.sleep(0)
        second = asyncio.ensure_future(group.send("k", answers))
        await asyncio.sleep(2)
        third = asyncio.ensure_future(group.send("k", answers))
        if leaves == "cancelled":
            second.cancel()
        with pytest.raises(asyncio.CancelledError if leaves == "cancelled" else TimeoutError):
            await second
        return await third, await first, len(answers.given)
    assert timed(go()) == ((True, False, 1), 6.0)


async def test_a_key_is_its_own_and_what_is_over_is_not_kept():
    clock = Clock(1000)
    group = OneOfMany(60, 1, clock)
    assert [await group.send(k, Door()) for k in ("a", "b", "a")] == [True, True, False]
    assert await group.send("c", Door(False)) is False and set(group._lines) == {"a", "b"}
    clock.at = 1059.9
    assert await group.send("a", Door()) is HELD
    clock.at = 1060
    assert await group.send("a", Door()) is True and set(group._lines) == {"a"}
    with pytest.raises(Boom):
        await group.send("d", Door(Boom()))
    assert set(group._lines) == {"a"} and group.held == 2


async def test_a_clock_that_breaks_after_the_page_locks_nobody_out():
    def clock():
        raise Boom()
    group = OneOfMany(60, 1, clock)
    with pytest.raises(Boom):
        await group.send("a", Door())
    assert group._lines == {}
