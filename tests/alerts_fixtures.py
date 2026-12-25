"""An invented deployment for the alert tests: its conditions, its tenants and a door that records."""

from __future__ import annotations

import asyncio
import selectors
from types import SimpleNamespace as Row

from cogno_observability.alerts import AlertFrame, AlertTexts, Condition, TenantDirectory

BOX = "the-box"
#: Invented, and put together here so that no line of the repository holds the shape of a credential.
HALF = "Synthetic_" + "bot-half_" + "for-these-tests"
TOKEN = "100200300" + ":" + HALF

CONDITIONS = {
    "kiln_cold": Condition("kiln_cold", {"en": "The kiln went cold.", "fr": "Le four est froid."},
                           {"en": "Light it again.", "fr": "Rallumez-le."}, ("kiln:watch",),
                           words=("n", "error", "ValueError", "gas")),
    "van_lost": Condition("van_lost", {"en": "The van does not answer."}, {"en": "Call the driver."},
                          ("van:ping",))}
KILN = CONDITIONS["kiln_cold"].words
FRAMES = {"en": AlertFrame(head="Pottery · {company}"),
          "fr": AlertFrame(head="Poterie · {company}", platform="la plateforme",
                           unnamed="cette entreprise", unknown="(inconnu)",
                           companies="une ou plusieurs entreprises")}
TEXTS = AlertTexts(CONDITIONS, deployment_id=BOX, frames=FRAMES, max_chars=300)


class Boom(RuntimeError):
    """Its message is what must never be written anywhere."""

    def __init__(self) -> None:
        super().__init__("somebody else's words")


def tenant(operator="", language="", name=""):
    return Row(operator=operator, language=language, name=name)


class Tenants:
    def __init__(self, **configs):
        self.configs, self.fails = configs, False

    async def get(self, tenant_id):
        if self.fails:
            raise Boom()
        return self.configs.get(tenant_id)

    async def list_tenants(self):
        if self.fails:
            raise Boom()
        return list(self.configs.items())


def directory(store):
    return TenantDirectory(store, deployment_id=BOX, operator_of=lambda c: c.operator,
                           language_of=lambda c: c.language, name_of=lambda c: c.name)


class Door:
    """Records what it was given and answers what it was told to; an exception is raised."""

    def __init__(self, *answers, default=True):
        self.answers, self.default, self.given = list(answers), default, []

    async def __call__(self, *given):
        self.given.append(given)
        answer = self.answers.pop(0) if self.answers else self.default
        if isinstance(answer, Exception):
            raise answer
        return answer

    deliver = __call__
    record = __call__


class OneDelivery:
    """The delivery of the availability notices: a claim per key, and the outcome it was told."""

    def __init__(self, *outcomes, on=True):
        self.outcomes, self.on, self.calls, self.rows, self.fails = list(outcomes), on, [], [], False

    def delivering(self):
        if isinstance(self.on, Exception):
            raise self.on
        return self.on

    async def deliver_one(self, tenant_id, day, signal, *, render, facts):
        outcome = self.outcomes.pop(0) if self.outcomes else "delivered"
        if isinstance(outcome, Exception):
            raise outcome
        self.calls.append(Row(tenant=tenant_id, day=day, signal=signal, outcome=outcome,
                              text=render(tenant_id, day, signal), facts=facts(signal)))
        self.rows.append({"tenant": tenant_id, "day": day, "counter": signal["counter"],
                          "outcome": outcome, "attempts": 1, "facts": facts(signal)})
        return outcome

    async def list_alerts(self, tenant_id, *, since, until):
        if self.fails:
            raise Boom()
        return [r for r in self.rows if r["tenant"] == tenant_id
                and since.isoformat() <= r["day"] <= until.isoformat()]


class Clock:
    def __init__(self, at=0.0):
        self.at = at

    def __call__(self):
        return self.at


class _Passing(selectors.DefaultSelector):
    """Where a loop would sleep, the time it asked for has passed."""

    passed = 0.0

    def select(self, timeout=None):
        assert timeout is not None, "the loop waits for something that will never come"
        self.passed += max(0.0, timeout)
        return super().select(0)


def timed(coroutine):
    """``(answer, seconds it took)`` on a loop whose clock is a number: no test sleeps."""
    selector = _Passing()
    loop = asyncio.SelectorEventLoop(selector)
    loop.time = lambda: selector.passed
    try:
        answer = loop.run_until_complete(coroutine)
        took = selector.passed
        loop.run_until_complete(asyncio.sleep(0))                        # what was told to stop, stops
        return answer, took
    finally:
        loop.close()


class Hangs:
    """A destination that never answers, and says how it was ended."""

    def __init__(self, on_stop=None):
        self.on_stop, self.given, self.stopped = on_stop, [], 0

    async def __call__(self, *given):
        self.given.append(given)
        while True:
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                self.stopped += 1
                if self.on_stop is None:
                    raise
                if self.on_stop != "goes on":
                    raise self.on_stop from None

    deliver = __call__
    record = __call__
