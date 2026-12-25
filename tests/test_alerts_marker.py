"""Free text planted in every field an alert has reaches no line, no row and no message.

A password, a key and a sentence somebody wrote have no shape a filter could look for, so the test does
not look for shapes: it writes one invented word, and one invented number, into each field of each kind
of alert, with every option at its default, and searches everything that came out."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Row

import pytest

from cogno_observability.alerts import (Alert, Alerts, AlertTexts, AuditAlertSink, AvailabilityMonitor,
                                        Condition, ConditionDelivery, CountedNotice, Ledger,
                                        LoggingAlertSink, NoticeTexts, Reading, Target,
                                        TelegramAlertDelivery, TenantOperatorDelivery, declare)
from cogno_observability.alerts.targets import (FAILING, OK, READING_STATES, health_reading,
                                                loop_readings, queue_reading)
from alerts_fixtures import BOX, TOKEN, Door, OneDelivery, Tenants, directory, tenant

WORD, NUMBER = "zqxmarker", "739184"
#: What a person, a provider or a careless caller puts where evidence goes.
TEXTS = [WORD, WORD.upper(), f"password={WORD}", f"n=3 {WORD}", f"{WORD}=3", f"3 {WORD} 4", f"kiln={WORD},ok",
         f"kiln:{WORD}", f"{WORD}:3", f"my code is {NUMBER}", f"error={WORD}.{WORD}", f"a\n{WORD}\u2028b",
         f"dear {WORD}, call me on +00 {NUMBER} {NUMBER}", f"/bot{TOKEN}/{WORD}", f"{WORD}-" * 40,
         f"{WORD} " * 400, f"{NUMBER}{NUMBER}", f"undeclared {WORD}", NUMBER, f"word,{NUMBER}", f"3 {NUMBER} 3",
         f"00 {NUMBER} {NUMBER}", f"(00) {NUMBER}-3", f"undeclared:{NUMBER}", f"undeclared={NUMBER}"]

KINDS = {kind: Condition(kind, {"en": "It stopped."}, {"en": "Start it."}, ("watch",))
         for kind in ("kiln_cold", "van_lost")}
ALERT_TEXTS = AlertTexts(KINDS, deployment_id=BOX)
AT = datetime(2031, 5, 14, 10, tzinfo=timezone.utc)


class Said(RuntimeError):
    """An error whose message is somebody's text."""


class Everything:
    """Whatever left: the sent texts, the stored rows, the signals, and what a method answered."""

    def __init__(self, caplog):
        self.caplog, self.found = caplog, []
        caplog.set_level(logging.DEBUG)

    async def __call__(self, *given):
        self.found.append(given)
        return True
    record = __call__

    def outputs(self) -> list:
        lines = [(r.getMessage(), r.args, r.exc_text, r.stack_info) for r in self.caplog.records]
        return [repr(thing) for thing in (*self.found, *lines)]


def leaked(outputs) -> list:
    found = [o for o in outputs if WORD in o.lower() or NUMBER in o]
    print(f"marker: {len(found)} of {len(outputs)} outputs")
    return found


def store():
    return Tenants(t1=tenant("ana-1", "en", "Clay"), home=tenant("root-1", "en", "Home"))


class Client:
    def __init__(self, out):
        self.out = out

    def __call__(self, *, timeout):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def request(self, _method, _url, *, json):
        await self.out(json)
        return Row(status_code=200)


def everywhere(out, one) -> "list[Alerts]":
    """One alerter per delivery to a person, each with both sinks."""
    def pager():
        return TelegramAlertDelivery(ALERT_TEXTS, token=TOKEN, chat_id="chat-7", client_factory=Client(out),
                                     cooldown_s=60, timeout_s=4)
    by_channel = [TenantOperatorDelivery(ALERT_TEXTS, directory(store()), send=out, audit=out,
                                         platform_tenant=lambda: "home", broadcast_deployment_alerts=told)
                  for told in (False, True)]
    by_notice = ConditionDelivery(ALERT_TEXTS, directory(store()), delivery=one, slot_s=1800,
                                  platform_tenant=lambda: "home", clock=lambda: AT)
    return [Alerts(KINDS, deployment_id=BOX, cooldown_s=60, delivery=pager(), armed=lambda: True,
                   operator_delivery=operator,
                   sinks=[LoggingAlertSink(KINDS), AuditAlertSink(out, actor="watcher")])
            for operator in (*by_channel, by_notice)]


@pytest.fixture(autouse=True)
def the_clients_loggers_as_they_were():
    from cogno_observability.alerts.redaction import CLIENT_LOGGERS, COMPRESSED_HEADER_LOGGERS
    names = [*CLIENT_LOGGERS, *COMPRESSED_HEADER_LOGGERS]
    before = {name: list(logging.getLogger(name).filters) for name in names}
    yield
    for name, filters in before.items():
        logging.getLogger(name).filters[:] = filters


async def test_nothing_somebody_wrote_leaves_with_an_alert(caplog):
    out, one, raised = Everything(caplog), OneDelivery(), 0
    for text in TEXTS:
        for about in ("t1", BOX):
            for kind in KINDS:
                for alerts in everywhere(out, one):                     # planted in the evidence
                    raised += await alerts.raise_alert(kind, tenant_id=about, detail=text)
            for alerts in everywhere(out, one):                         # and in the name of the alert
                raised += await alerts.raise_alert(text, tenant_id=about, detail=text)
    out.found += [(vars(call),) for call in one.calls]
    assert raised == len(TEXTS) * 2 * 3 * 3 and len(out.outputs()) > 1000
    assert leaked(out.outputs())[:1] == []


async def test_nothing_somebody_wrote_leaves_with_an_alert_built_by_hand(caplog):
    out, one = Everything(caplog), OneDelivery()
    for text in TEXTS:
        for kind in KINDS:
            alert = Alert(kind, text, "t1")
            out.found.append((alert,))
            await LoggingAlertSink(KINDS).record(alert)
            await LoggingAlertSink(KINDS).record(Alert(text, text, "t1"))
            await AuditAlertSink(out, actor="watcher").record(alert)
            for alerts in everywhere(out, one):
                await alerts._operator.deliver(alert)
                await alerts._operator.deliver(Alert(text, text, "t1"))
                await alerts._delivery.deliver(Alert(text, text, "t1"))
    out.found += [(vars(call),) for call in one.calls]
    assert len(out.outputs()) > 500 and leaked(out.outputs())[:1] == []


TARGETS = declare(*(Target(name, {"en": "It fell."}, {"en": "Look."}, {"en": "It"}, 1, 1)
                    for name in ("oven", "loops")))


async def test_nothing_somebody_wrote_leaves_with_a_reading(caplog):
    out, one = Everything(caplog), OneDelivery(on=True)
    for number, text in enumerate(TEXTS):
        now, state = [AT + timedelta(days=number)], [FAILING]

        async def source():
            row = {"state": "dead" if state[0] == FAILING else "fine", "failures": 2, "error": text}
            return [Reading("oven", state[0], text, text), Reading(text, OK, text, text),
                    Reading("oven", text, text, text), text,
                    *loop_readings("loops", {text: row, "sweep": row}, bad=("dead",), ok="fine"),
                    health_reading("oven", {"status": text, "degraded": [text, "db"]}),
                    health_reading("oven", {"status": text, "degraded": [text]}),
                    queue_reading("oven", {"queued": 3, "beat_age_s": 9, "stalled": state[0] == FAILING})]
        monitor = AvailabilityMonitor(TARGETS, NoticeTexts(TARGETS), Ledger(TARGETS), delivery=one, store=one,
                                      sources=[source], tenant=lambda: "home", retry_s=600,
                                      snapshot_slot_s=1800, lookback_days=1, loop_target="loops",
                                      clock=lambda: now[0], mono=lambda: 0.0)
        for state[0] in (FAILING, OK):
            now[0] += timedelta(minutes=1)
            out.found += [(event,) for event in await monitor.run_once()]
            out.found += [(row,) for row in (*monitor.summary(), monitor.snapshot_facts())]
    out.found += [(vars(call),) for call in one.calls]
    phases = {call.signal["phase"] for call in one.calls}
    assert phases == {"down", "recovered", "snapshot"} and len(out.outputs()) > 300
    assert leaked(out.outputs())[:1] == [] and set(READING_STATES) >= {FAILING, OK}


async def test_nothing_somebody_wrote_leaves_with_a_count(caplog):
    out, one = Everything(caplog), OneDelivery()
    notice = CountedNotice("jobs_dropped", delivery=one, render=lambda t, d, s: repr(s), error_name=str,
                           slot_s=1800, clock=lambda: AT)
    for text in TEXTS:
        await notice("t1", {text: 2, "Refused": 1})
    out.found += [(vars(call),) for call in one.calls]
    assert len(one.calls) == len(TEXTS) and leaked(out.outputs())[:1] == []


async def test_an_error_that_quotes_somebody_is_its_class(caplog):
    out = Everything(caplog)
    for text in TEXTS:
        broken = Door(default=Said(text))
        pager = TelegramAlertDelivery(ALERT_TEXTS, token=TOKEN, chat_id="chat-7", client_factory=broken,
                                      cooldown_s=60, timeout_s=4)
        for operator in (broken, TenantOperatorDelivery(ALERT_TEXTS, directory(store()), send=broken,
                                                        audit=broken),
                         ConditionDelivery(ALERT_TEXTS, directory(store()), delivery=broken, slot_s=60,
                                           platform_tenant=lambda: "home")):
            alerts = Alerts(KINDS, deployment_id=BOX, cooldown_s=60, sinks=[broken], delivery=pager,
                            armed=lambda: True, operator_delivery=operator)
            assert await alerts.raise_alert("kiln_cold", tenant_id="t1", detail=text) is True
    assert len(out.outputs()) >= len(TEXTS) * 8 and leaked(out.outputs())[:1] == []
