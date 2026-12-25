"""One carrier: what is posted, what counts as taken, and the wait per condition."""

from __future__ import annotations

import asyncio
import logging
import math
from types import SimpleNamespace as Row

import pytest

from cogno_observability.alerts import (HELD, Alert, Alerts, AlertTexts, TelegramAlertDelivery,
                                        configured_transport)
from alerts_fixtures import BOX, CONDITIONS, TEXTS, TOKEN, Boom, Clock, Door, timed


class Client:
    """Answers each request with the next status, or raises it."""

    def __init__(self, *answers):
        self.answers, self.sent, self.timeouts = list(answers), [], []

    def __call__(self, *, timeout):
        self.timeouts.append(timeout)
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def request(self, method, url, *, json):
        self.sent.append((method, url, json))
        answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, Exception):
            raise answer
        return Row(status_code=answer)


@pytest.fixture(autouse=True)
def no_filters_left():
    client = logging.getLogger("httpx")
    before = list(client.filters)
    yield
    client.filters[:] = before


def pager(client, clock=None, **more):
    values = dict(token=TOKEN, chat_id="chat-7", client_factory=client, cooldown_s=60, timeout_s=4,
                  now=clock or Clock())
    values.update(more)
    return TelegramAlertDelivery(TEXTS, **values)


async def test_the_request():
    client = Client()

    async def reader():
        return "fr"
    assert await pager(client, language_of=reader).deliver(Alert("kiln_cold", "n=1", BOX)) is True
    assert client.sent == [("POST", f"https://api.telegram.org/bot{TOKEN}/sendMessage", {
        "chat_id": "chat-7", "text": "Poterie · la plateforme\nLe four est froid.\n→ Rallumez-le."})]
    assert client.timeouts == [4.0]


@pytest.mark.parametrize("language, text", [
    ("en", "Pottery · one or more companies\nThe kiln went cold.\n→ Light it again."),
    ("fr", "Poterie · une ou plusieurs entreprises\nLe four est froid.\n→ Rallumez-le.")])
async def test_the_page_of_a_company_stands_for_every_company(language, text):
    async def reader():
        return language
    client = Client()
    assert await pager(client, language_of=reader).deliver(Alert("kiln_cold", tenant_id="t1")) is True
    assert client.sent[0][2]["text"] == text
    plain = AlertTexts(CONDITIONS, deployment_id=BOX).render(Alert("x", tenant_id="t1"), shared=True)
    assert plain == "ALERT · one or more companies\n(unrecognised condition)"


@pytest.mark.parametrize("digest, shown", [(lambda v: f"#{v}", "#t2"), (None, "-")], ids=["digest", "none"])
async def test_a_day_of_two_companies_is_one_page_a_wait_and_a_line_for_the_other(digest, shown, caplog):
    """The same two fail all day, and the first is always the first: no page is about the second alone."""
    clock, client, told = Clock(), Client(), []
    one = Alerts(CONDITIONS, deployment_id=BOX, cooldown_s=1800, now=clock, armed=lambda: True,
                 delivery=pager(client, clock, cooldown_s=1800, digest=digest),
                 on_undelivered=lambda *lost: told.append(lost))
    for clock.at in range(0, 24 * 3600, 60):
        for who in ("t1", "t2"):
            await one.raise_alert("kiln_cold", tenant_id=who)
    assert [c[2]["text"].split("\n")[0] for c in client.sent] == ["Pottery · one or more companies"] * 48
    assert [r.getMessage() for r in caplog.records] == [
        f"event=ops_alert_delivery_held kind=kiln_cold tenant={shown} held={n} — another page had said it"
        for n in range(1, 49)] and told == []


async def test_the_line_of_a_page_that_was_held_names_no_kind_nobody_declared(caplog):
    one = pager(Client())
    for text in ("somebody wrote this", "and this"):
        await one.deliver(Alert(text, tenant_id="t1"))
    [line] = [r.getMessage() for r in caplog.records]
    assert line.startswith("event=ops_alert_delivery_held kind=undeclared_") and "this" not in line.split(" — ")[0]


async def test_a_page_never_fails_for_want_of_a_language():
    async def broken():
        raise Boom()

    async def nobody():
        return None
    for reader in (broken, nobody, None):
        client = Client()
        assert await pager(client, language_of=reader).deliver(Alert("van_lost")) is True
        assert client.sent[0][2]["text"].startswith("Pottery")


@pytest.mark.parametrize("status, taken, shown", [
    (200, True, 200), (299, True, 299), (199, False, 199), (300, False, 300), (401, False, 401),
    (0, False, 0), (None, False, 0), ("200", False, 0), (True, False, 0), (-200, False, -200)], ids=repr)
async def test_only_a_2xx_is_taken(status, taken, shown, caplog):
    client = Client(status, status)
    one = pager(client)
    assert await one.deliver(Alert("kiln_cold")) is taken
    assert await one.send_notice("a notice") is taken
    assert [r.getMessage() for r in caplog.records] == ([] if taken else [
        f"event=ops_alert_delivery_refused kind=kiln_cold status={shown}",
        f"event=ops_notice_refused status={shown}"])


async def test_the_wait_is_per_condition_and_starts_when_the_page_was_taken():
    clock, client = Clock(1000), Client(500, Boom(), 200)
    one = pager(client, clock)
    answers = [await one.deliver(Alert("kiln_cold", tenant_id=t)) for t in ("t1", "t2", "t3", "t4")]
    assert answers == [False, False, True, False] and one.suppressed == 1
    assert await one.deliver(Alert("van_lost")) is True
    clock.at = 1059.9
    assert await one.deliver(Alert("kiln_cold")) is HELD
    clock.at = 1060
    assert await one.deliver(Alert("kiln_cold")) is True
    assert one.suppressed == 2 and len(client.sent) == 5


class Slow(Client):
    """A client that takes ``seconds`` before each answer."""

    def __init__(self, *answers, seconds=1.0):
        super().__init__(*answers)
        self.seconds = seconds

    async def request(self, method, url, *, json):
        self.sent.append((method, url, json))
        await asyncio.sleep(self.seconds)
        answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, Exception):
            raise answer
        return Row(status_code=answer)


def test_fifty_companies_at_the_same_moment_are_one_page():
    client, sink = Slow(), Door()

    async def all_at_once():
        one = pager(client, now=lambda: asyncio.get_running_loop().time())
        alerts = Alerts(CONDITIONS, deployment_id=BOX, cooldown_s=60, sinks=[sink], delivery=one,
                        armed=lambda: True)
        raised = await asyncio.gather(*(alerts.raise_alert("kiln_cold", tenant_id=f"t{n}")
                                        for n in range(50)))
        assert await one.deliver(Alert("van_lost", tenant_id=BOX)) is True    # another condition's is its own
        return raised, one.suppressed
    (raised, held), _ = timed(all_at_once())
    assert raised == [True] * 50 and len(sink.given) == 50
    assert [c[2]["text"].split("\n")[1] for c in client.sent] == ["The kiln went cold.",
                                                                "The van does not answer."]
    assert held == 49


@pytest.mark.parametrize("failure", [503, Boom()], ids=["refused", "raised"])
def test_when_a_page_was_not_taken_the_next_of_those_who_waited_is_sent(failure):
    client = Slow(failure, 200)

    async def one_then_another():
        one = pager(client, now=lambda: asyncio.get_running_loop().time())
        first = await asyncio.gather(*(one.deliver(Alert("kiln_cold", tenant_id=t))
                                       for t in ("t1", "t2", "t3")))
        return first, await one.deliver(Alert("kiln_cold", tenant_id="t4")), one.suppressed
    (first, then, held), _ = timed(one_then_another())
    assert first == [False, True, HELD] and first[2] is then is HELD and held == 2 and len(client.sent) == 2


async def test_kinds_nobody_declared_are_one_page_and_one_slot():
    client = Client()
    one = pager(client)
    answers = [await one.deliver(Alert(f"kind_{n}", tenant_id="t1")) for n in range(50)]
    assert answers == [True] + [False] * 49 and len(client.sent) == 1
    assert await one.deliver(Alert("van_lost", tenant_id="t1")) is True


def test_a_page_cut_short_gives_its_slot_back():
    client = Slow(seconds=3600)

    async def cut():
        one = pager(client, now=lambda: asyncio.get_running_loop().time())
        alerts = Alerts(CONDITIONS, deployment_id=BOX, cooldown_s=1, delivery=one, armed=lambda: True,
                        within_s=4)
        await alerts.raise_alert("kiln_cold", tenant_id="t1")
        await asyncio.sleep(0)
        client.seconds = 0
        return await one.deliver(Alert("kiln_cold", tenant_id="t2"))
    assert timed(cut())[0] is True and len(client.sent) == 2


def test_the_wait_counts_from_when_the_page_was_taken_and_one_on_its_way_holds_however_long():
    client = Slow(seconds=50)

    async def late():
        one = pager(client, now=lambda: asyncio.get_running_loop().time(), timeout_s=100)
        assert await one.deliver(Alert("kiln_cold", tenant_id="t1")) is True          # taken at 50
        await asyncio.sleep(59)
        early = await one.deliver(Alert("kiln_cold", tenant_id="t2"))                 # 109: still held
        client.answers[:], client.seconds = [500, 200], 70
        await asyncio.sleep(1)
        slow = asyncio.ensure_future(one.deliver(Alert("kiln_cold", tenant_id="t3")))  # 110 to 180, refused
        await asyncio.sleep(61)
        client.seconds = 30
        second = await one.deliver(Alert("kiln_cold", tenant_id="t4"))                # 171, sent 180 to 210
        return early, await slow, second, await one.deliver(Alert("kiln_cold", tenant_id="t5"))
    assert timed(late()) == ((False, False, True, False), 210.0)


async def test_without_a_clock_the_wait_is_of_the_machine():
    client = Client()
    one = configured_transport(TEXTS, token=TOKEN, chat_id="chat-7", client_factory=client,
                               cooldown_s=3600, timeout_s=4)
    assert [await one.deliver(Alert("van_lost")) for _ in range(2)] == [True, False]


async def test_a_notice_is_not_held_and_has_an_end_and_no_token():
    client = Client()
    one = pager(client)
    for text in ("first", "x" * 900, f"see /bot{TOKEN}/y", f"see {TOKEN[:20]}"):
        assert await one.send_notice(text) is True
    assert [c[2]["text"] for c in client.sent] == ["first", "x" * 300, "see /bot[token]/y", "see [token]"]


async def test_what_is_not_an_alert_is_a_line_and_not_a_raise(caplog):
    assert await pager(Client()).deliver(None) is False
    assert [r.getMessage() for r in caplog.records] == [
        "event=ops_alert_delivery_failed kind=undeclared error=AttributeError status=-"]


@pytest.mark.parametrize("settings", [
    {"token": ""}, {"token": "short"}, {"chat_id": ""}, {"chat_id": "  "}, {"chat_id": None},
    {"cooldown_s": 0}, {"cooldown_s": math.inf}, {"timeout_s": 0}, {"timeout_s": math.nan},
    {"api_base": "http://api.example.test"}, {"api_base": "https://"}, {"api_base": ""},
    {"api_base": "https://user:word@example.com"}, {"api_base": "https://api.example.test?x=1"},
    {"api_base": "https://api.example.test#x"}, {"api_base": "https://[bad"},
    {"api_base": "ftp://api.example.test", "allow_http": True},
    {"api_base": "http://api.example.test", "allow_http": 1}], ids=str)
def test_a_transport_that_would_fail_or_leak_is_refused_when_it_is_built(settings):
    with pytest.raises(ValueError) as told:
        pager(Client(), **settings)
    assert TOKEN not in str(told.value) and "user:word" not in str(told.value)


async def test_an_address_without_tls_is_a_named_choice():
    client = Client()
    assert await pager(client, api_base="http://localhost:8081/", allow_http=True).deliver(
        Alert("van_lost")) is True
    assert client.sent[0][1] == f"http://localhost:8081/bot{TOKEN}/sendMessage"
    client = Client()
    await pager(client, api_base="https://bots.example.test/v1/").deliver(Alert("van_lost"))
    assert client.sent[0][1] == f"https://bots.example.test/v1/bot{TOKEN}/sendMessage"


@pytest.mark.parametrize("token, chat, lines", [
    ("", "", []), (None, None, []), (" ", " ", []),
    (TOKEN, "", ["event=ops_alert_transport_half_configured missing=chat"]),
    ("", "chat-7", ["event=ops_alert_transport_half_configured missing=token"])],
    ids=["neither", "none", "blank", "no-chat", "no-token"])
def test_half_a_configuration_is_said_without_either_value(token, chat, lines, caplog):
    assert configured_transport(TEXTS, token=token, chat_id=chat) is None
    assert [r.getMessage().split(" — ")[0] for r in caplog.records] == lines
    assert TOKEN not in caplog.text and "chat-7" not in caplog.text


async def test_both_settings_are_a_transport():
    client = Client()
    one = configured_transport(TEXTS, token=f" {TOKEN} ", chat_id=" chat-7 ", client_factory=client,
                               cooldown_s=60, timeout_s=4)
    assert await one.deliver(Alert("van_lost")) is True
    assert client.sent[0][1].endswith(f"/bot{TOKEN}/sendMessage")
    assert client.sent[0][2]["chat_id"] == "chat-7"
