"""One carrier: what is posted, what counts as taken, and the wait per condition."""

from __future__ import annotations

import logging
import math
from types import SimpleNamespace as Row

import pytest

from cogno_observability.alerts import Alert, TelegramAlertDelivery, configured_transport
from alerts_fixtures import BOX, TEXTS, TOKEN, Boom, Clock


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
    assert await one.deliver(Alert("kiln_cold")) is False
    clock.at = 1060
    assert await one.deliver(Alert("kiln_cold")) is True
    assert one.suppressed == 2 and len(client.sent) == 5


async def test_without_a_clock_the_wait_is_of_the_machine():
    client = Client()
    one = configured_transport(TEXTS, token=TOKEN, chat_id="chat-7", client_factory=client,
                               cooldown_s=3600, timeout_s=4)
    assert [await one.deliver(Alert("van_lost")) for _ in range(2)] == [True, False]


async def test_a_notice_is_not_held_and_has_an_end_and_no_token():
    client = Client()
    one = pager(client)
    for text in ("first", "x" * 900, f"see /bot{TOKEN}/y"):
        assert await one.send_notice(text) is True
    assert [c[2]["text"] for c in client.sent] == ["first", "x" * 300, "see /bot[token]/y"]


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
