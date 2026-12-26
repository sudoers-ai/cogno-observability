"""A condition is declared, raised once per company and wait, written down first and then carried."""

from __future__ import annotations

import functools
import logging
import math

import pytest

from cogno_observability.alerts import (Alert, AlertFrame, Alerts, AlertTexts, AuditAlertSink, Condition,
                                        LoggingAlertSink, build_transport, raise_if_wired)
from cogno_observability.alerts.conditions import fill, kind_name, pick, positive_seconds, shown
from cogno_observability.audit import InMemoryAuditStore
from alerts_fixtures import BOX, CONDITIONS, FRAMES, KILN, TEXTS, TOKEN, Boom, Clock, Door

LOG = "cogno_observability.alerts.conditions"


def said(caplog) -> list:
    return [r.getMessage().split(" — ")[0] for r in caplog.records]


# ── the declaration ─────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("kind, places", [("kiln_cold", ()), ("Kiln cold", ("x",)), ("", ("x",)),
                                          ("k" * 41, ("x",))], ids=["nowhere", "words", "none", "long"])
def test_a_condition_has_a_closed_name_and_a_place_that_raises_it(kind, places):
    with pytest.raises(ValueError):
        Condition(kind, {"en": "x"}, {"en": "y"}, places)
    assert Condition("k" * 40, {}, {}, ("x",)).what_in("en") == ""


@pytest.mark.parametrize("language, found", [("fr", "B"), ("fr-CA", "B"), (" FR_ca ", "B"), ("en", "A"),
                                             ("de", "A"), ("", "A"), (None, "A")], ids=str)
def test_a_text_is_picked_by_the_family_of_the_language(language, found):
    assert pick({"en": "A", "fr": "B"}, language, "en") == found


def test_a_reader_is_never_shown_an_empty_line_for_want_of_a_translation():
    assert pick({"fr": "B", "en": "A"}, "de", "en") == "A"
    assert pick({"en": "", "fr": "B"}, "en", "en") == "B" and pick({}, "en", "en") == ""
    assert pick({"de": "", "fr": "", "it": "C"}, "xx", "en") == "C"


def test_a_value_that_holds_a_brace_is_a_value():
    assert fill("{a} and {b} and {c}", a="{b}", b=2) == "{b} and 2 and {c}"


def test_a_kind_and_a_wait():
    assert (kind_name("Van Lost!"), kind_name(None), kind_name("x" * 60)) == (
        "van_lost_", "undeclared", "x" * 40)
    assert positive_seconds("w", 3) == 3.0 and positive_seconds("w", 0.5) == 0.5
    for bad in (0, -1, math.nan, math.inf, 1e12, 10 ** 400, True, "3", None):
        with pytest.raises(ValueError):
            positive_seconds("w", bad)


# ── the message ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("alert, language, name, text", [
    (Alert("kiln_cold", tenant_id="t1"), "en", "Clay & Co",
     "Pottery · Clay & Co\nThe kiln went cold.\n→ Light it again."),
    (Alert("kiln_cold", tenant_id="t1"), "fr-CA", "",
     "Poterie · cette entreprise\nLe four est froid.\n→ Rallumez-le."),
    (Alert("kiln_cold", tenant_id=BOX), "de", "Clay & Co",
     "Pottery · the platform\nThe kiln went cold.\n→ Light it again."),
    (Alert("van_lost", tenant_id=f" {BOX} "), "fr", "",
     "Poterie · la plateforme\nThe van does not answer.\n→ Call the driver."),
    (Alert("van_lost"), "en", "",
     "Pottery · this company\nThe van does not answer.\n→ Call the driver."),
    (Alert("other", "n=1", "t1"), "en", "", "Pottery · this company\n(unrecognised condition)")],
    ids=["named", "unnamed", "deployment", "padded", "nobody", "unknown"])
def test_what_a_person_reads(alert, language, name, text):
    assert TEXTS.render(alert, language, tenant_name=name) == text


def test_the_message_says_neither_the_id_nor_the_evidence_and_has_an_end():
    text = TEXTS.render(Alert("kiln_cold", "n=77", "tenant-9"), "en")
    assert "tenant-9" not in text and "77" not in text and "kiln_cold" not in text
    assert len(TEXTS.render(Alert("kiln_cold", tenant_id="t"), "en", tenant_name="x" * 900)) == 300
    plain = AlertTexts(CONDITIONS, deployment_id=BOX)
    assert plain.render(Alert("van_lost", tenant_id=BOX)).startswith("ALERT · the platform\n")
    assert len(plain.render(Alert("x", tenant_id="t"), tenant_name="x" * 9000)) == 4096


def test_the_texts_need_an_id_for_the_deployment_and_a_length():
    for settings in ({"deployment_id": ""}, {"deployment_id": " "}, {"deployment_id": BOX, "max_chars": 0},
                     {"deployment_id": BOX, "max_chars": True}, {"deployment_id": BOX, "max_chars": 9.5}):
        with pytest.raises(ValueError):
            AlertTexts(CONDITIONS, **settings)
    assert AlertTexts({}, deployment_id=BOX, max_chars=1, frames={"en": AlertFrame()}).render(
        Alert("x")) == "A"


# ── raising ─────────────────────────────────────────────────────────────────────────────────
def alerts(clock=None, **more):
    values = dict(deployment_id=BOX, cooldown_s=60, now=clock or Clock())
    values.update(more)
    return Alerts(CONDITIONS, **values)


async def test_once_per_condition_and_company_and_wait():
    clock, sink = Clock(1000), Door()
    one = alerts(clock, sinks=(sink,))

    async def twice(kind, tenant):
        return [await one.raise_alert(kind, tenant_id=tenant) for _ in range(2)]
    assert await twice("kiln_cold", "t1") == [True, False]
    assert await twice("kiln_cold", "t2") == [True, False]
    assert await twice("van_lost", "t1") == [True, False]
    assert await twice("van_lost", BOX) == [True, False]
    assert await one.raise_alert("kiln_cold", tenant_id="t1") is False       # and the first one holds
    clock.at = 1059.9
    assert await one.raise_alert("van_lost", tenant_id=BOX) is False
    assert one.suppressed == 6 and len(sink.given) == 4
    clock.at = 1060
    assert await one.raise_alert("van_lost", tenant_id=BOX) is True
    assert len(one._last) == 1                             # what is over is not kept


@pytest.mark.parametrize("nobody", ["", " ", "\t\n", None, 0], ids=repr)
async def test_an_alert_about_nobody_is_refused_and_said(nobody, caplog):
    sink, pager, operator = Door(), Door(), Door()
    one = alerts(sinks=(sink,), delivery=pager, armed=lambda: True, operator_delivery=operator)
    assert await one.raise_alert("kiln_cold", tenant_id=nobody) is False
    assert await raise_if_wired(one, "kiln_cold", tenant_id=nobody) is False
    assert sink.given == pager.given == operator.given == [] and one._last == {}
    assert said(caplog) == ["event=ops_alert_refused kind=kiln_cold reason=no_company"] * 2
    assert await one.raise_alert("kiln_cold", tenant_id=one.deployment_id) is True


async def test_a_company_whose_id_looks_like_a_token_is_not_another_one():
    store, sink = InMemoryAuditStore(), Door()
    one = alerts(sinks=(sink, AuditAlertSink(store, actor="watcher")), deployment_id=f" {BOX} ")
    companies = [f"10020030:{name}-pottery-of-the-north" for name in ("ash", "birch")] + ["c\n1", "c 1"]
    assert [await one.raise_alert("kiln_cold", tenant_id=c) for c in companies] == [True] * 4
    assert [alert.tenant_id for (alert,) in sink.given] == companies
    assert [len(await store.recent(c)) for c in companies] == [1] * 4
    assert await one.raise_alert("van_lost", tenant_id=BOX) is True
    assert one.deployment_id == BOX == AlertTexts({}, deployment_id=f"{BOX} ").deployment_id


async def test_without_a_clock_the_wait_is_of_the_machine():
    one = Alerts(CONDITIONS, deployment_id=BOX, cooldown_s=3600)
    assert [await one.raise_alert("kiln_cold", tenant_id="t1") for _ in range(2)] == [True, False]


async def test_evidence_is_the_words_of_its_condition_unless_the_host_says_otherwise():
    text = "gas n=1 it is hunter2"
    for more in ({}, *({"verbatim_detail": soft} for soft in (False, None, 1, "true", "yes", [0], object()))):
        for kind, detail in (("kiln_cold", "gas n=1 undeclared"), ("van_lost", "undeclared")):
            sink = Door()
            await alerts(sinks=(sink,), **more).raise_alert(kind, tenant_id="t1", detail=text)
            assert sink.given[0][0].detail == detail
        if more:
            assert Alert("kiln_cold", text, "t1", words=KILN, **more).detail == "gas n=1 undeclared"
    assert Alert("kiln_cold", text, "t1", verbatim_detail=True).detail == text
    sink = Door()
    await alerts(sinks=(sink,), verbatim_detail=True).raise_alert("kiln_cold", tenant_id="t1", detail=text)
    assert sink.given[0][0].detail == text
    sink = Door()
    await alerts(sinks=(sink,), verbatim_detail=True).raise_alert("kiln_cold", tenant_id="t1",
                                                                  detail=f"on /bot{TOKEN}/x\nnext")
    assert sink.given[0][0].detail == "on /bot[token]/x next"


async def test_a_kind_nobody_declared_is_raised_and_said(caplog):
    sink = Door()
    assert await alerts(sinks=(sink,)).raise_alert("What? 1", tenant_id="t1") is True
    assert sink.given[0][0].kind == "undeclared_bdf0861c"
    assert said(caplog) == ["event=ops_alert_undeclared kind=undeclared_bdf0861c"]
    assert TEXTS.kind_of(sink.given[0][0]) == "undeclared_bdf0861c"      # and it is one name all the way
    caplog.clear()

    def broken():
        raise Boom()
    assert await alerts(broken).raise_alert("What? 1", tenant_id="t1") is False
    assert said(caplog)[-1] == "event=ops_alert_failed kind=undeclared_bdf0861c error=Boom"


def test_a_condition_declares_words_and_not_a_text():
    for words in ("gas", ("two words",), ("n=1",), ("7",), ("",), (3,), ("w" * 65,), ("a\n",)):
        with pytest.raises(ValueError):
            Condition("x", {}, {}, ("y",), words=words)
    assert Condition("x", {}, {}, ("y",), words=["w" * 64, "_a.b-3"]).words == {"w" * 64, "_a.b-3"}


async def test_a_sink_that_raises_is_named_and_the_others_write(caplog):
    good, pager = Door(), Door()
    assert await alerts(sinks=(Door(Boom()), good), delivery=pager, armed=lambda: True).raise_alert(
        "kiln_cold", tenant_id="t1") is True
    assert len(good.given) == len(pager.given) == 1
    assert said(caplog) == ["event=ops_alert_sink_failed kind=kiln_cold error=Boom"]


async def test_nothing_escapes(caplog):
    def broken():
        raise Boom()
    one = alerts(broken, cooldown_s=5)
    assert await one.raise_alert("kiln_cold", tenant_id="t1") is False
    assert await one.raise_alert([], tenant_id="t1") is False
    assert said(caplog) == ["event=ops_alert_failed kind=kiln_cold error=Boom",
                            "event=ops_alert_failed kind=undeclared error=TypeError"]


@pytest.mark.parametrize("settings", [{"deployment_id": ""}, {"deployment_id": "\n"}, {"cooldown_s": 0}, {"cooldown_s": math.inf},
                                      {"cooldown_s": math.nan}], ids=str)
def test_an_alerter_that_would_flood_or_fall_silent_is_refused(settings):
    with pytest.raises(ValueError):
        alerts(**settings)


async def never(*_given):
    raise AssertionError("it is called and not awaited, so it never runs")


async def never_too(*_given):
    yield


class Never:
    async def __call__(self, *_given):
        raise AssertionError("neither does this one")

    async def method(self, *_given):
        raise AssertionError("nor this")


@pytest.mark.parametrize("where", ["on_undelivered", "armed"])
@pytest.mark.parametrize("hook", [never, never_too, Never(), Never().method, functools.partial(never, 1),
                                  functools.partial(functools.partial(Never(), 1), 2)],
                         ids=["function", "generator", "object", "method", "partial", "partial-of-an-object"])
def test_a_hook_that_would_never_run_is_refused_when_it_is_given(where, hook):
    with pytest.raises(TypeError, match=f"^{where}: "):
        alerts(**{where: hook})


async def test_a_plain_hook_is_taken_whatever_it_is():
    class Counter:
        told = 0

        def __call__(self, _alert, how_many):
            self.told += how_many
    count = Counter()
    for hook in (count, count.__call__, functools.partial(count), lambda *told: count(*told)):
        await alerts(delivery=Door(False), armed=lambda: True, on_undelivered=hook).raise_alert(
            "kiln_cold", tenant_id="t1")
    assert count.told == 4


# ── carrying ────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("armed", [None, lambda: False, lambda: 1, lambda: "true"],
                         ids=["no-switch", "off", "one", "text"])
async def test_the_pager_leaves_only_when_the_switch_says_true_itself(armed, caplog):
    pager, lost = Door(), Door()
    await alerts(delivery=pager, armed=armed, on_undelivered=lambda *t: lost.given.append(t)).raise_alert(
        "kiln_cold", tenant_id="t1")
    assert pager.given == [] and lost.given == []
    assert said(caplog) == ["event=ops_alert_delivery_disabled kind=kiln_cold"]


async def test_without_a_pager_nothing_is_said(caplog):
    assert await alerts(armed=lambda: True, sinks=(Door(),)).raise_alert("kiln_cold", tenant_id="t1") is True
    assert caplog.records == []


async def test_a_pager_wired_without_a_switch_is_off(caplog):
    pager = Door()
    assert await alerts(delivery=pager).raise_alert("kiln_cold", tenant_id="t1") is True
    assert pager.given == [] and said(caplog) == ["event=ops_alert_delivery_disabled kind=kiln_cold"]


def test_the_deployment_is_its_own_id_whatever_is_around_it():
    assert [TEXTS.of_the_deployment(Alert("van_lost", tenant_id=who)) for who in (
        BOX, f" {BOX}\t", f"{BOX}-2", "t1", " ", "")] == [True, True, False, False, False, False]


async def test_an_alert_with_nowhere_to_go_is_said(caplog):
    assert await alerts().raise_alert("kiln_cold", tenant_id="t1", detail="gas") is True
    assert [r.getMessage() for r in caplog.records] == [
        "event=ops_alert_unheard kind=kiln_cold — no sink and no delivery is wired: this line is all there "
        "is of it"]
    caplog.clear()
    for one in ({"sinks": (Door(),)}, {"delivery": Door(), "armed": lambda: True},
                {"operator_delivery": Door()}):
        await alerts(**one).raise_alert("kiln_cold", tenant_id="t1")
    assert caplog.records == []


@pytest.mark.parametrize("answer, lost, lines", [
    (True, 0, []), (False, 1, []), (1, 1, []), (None, 1, []),
    (Boom(), 1, ["event=ops_alert_delivery_failed kind=kiln_cold error=Boom"])],
    ids=["taken", "refused", "one", "none", "raised"])
async def test_an_alert_the_pager_did_not_take_is_told(answer, lost, lines, caplog):
    told: list = []
    await alerts(delivery=Door(answer), armed=lambda: True, on_undelivered=lambda *t: told.append(t)).raise_alert(
        "kiln_cold", tenant_id="t1")
    assert [(a.kind, n) for a, n in told] == [("kiln_cold", 1)] * lost and said(caplog) == lines
    assert await alerts(delivery=Door(False), armed=lambda: True).raise_alert(
        "kiln_cold", tenant_id="t1") is True


async def test_the_operator_needs_no_switch_and_comes_after_the_record(caplog):
    order: list = []

    class Note:
        def __init__(self, name):
            self.name = name

        async def record(self, alert):
            order.append(self.name)
        deliver = record
    await alerts(sinks=(Note("sink"),), delivery=Note("pager"), armed=lambda: True,
                 operator_delivery=Note("operator")).raise_alert("kiln_cold", tenant_id="t1")
    assert order == ["sink", "pager", "operator"]
    one = alerts(operator_delivery=Door(Boom()))
    assert await one.raise_alert("kiln_cold", tenant_id="t1") is True
    assert said(caplog) == ["event=ops_alert_operator_delivery_failed kind=kiln_cold error=Boom"]


# ── the two sinks ───────────────────────────────────────────────────────────────────────────
async def test_the_line_has_the_remedy_and_the_company_only_as_the_host_digests_it(caplog):
    alert = Alert("kiln_cold", "n=1", "tenant-9", words=KILN)
    await LoggingAlertSink(CONDITIONS).record(alert)
    await LoggingAlertSink(CONDITIONS, digest=lambda v: f"#{len(v)}", language="fr").record(alert)
    await LoggingAlertSink(CONDITIONS, logger=logging.getLogger("host.alerts")).record(Alert("other"))
    assert [(r.name, r.levelname, r.getMessage()) for r in caplog.records] == [
        (LOG, "WARNING", "event=ops_alert kind=kiln_cold tenant=- detail=n=1 — Light it again."),
        (LOG, "WARNING", "event=ops_alert kind=kiln_cold tenant=#8 detail=n=1 — Rallumez-le."),
        ("host.alerts", "WARNING", "event=ops_alert kind=undeclared_d9298a10 tenant=- detail= — ")]


def test_a_digest_that_raises_costs_the_field_and_not_the_line():
    def broken(_value):
        raise Boom()
    assert (shown(broken, "t1"), shown(None, "t1"), shown(str.upper, "t1"), shown(str.upper, "")) == (
        "-", "-", "T1", "-")
    assert shown(str, "a\nevent=x") == "a event=x"                      # an id begins no line of its own


async def test_the_audit_row():
    store = InMemoryAuditStore()
    await AuditAlertSink(store, actor="watcher", prefix="out.").record(
        Alert("van_lost", "n=2", "t1", created_at=9.0, words=("n",)))
    [row] = await store.recent("t1")
    assert (row.tenant_id, row.action, row.actor, row.target, row.detail, row.created_at) == (
        "t1", "out.van_lost", "watcher", "van_lost", "n=2", 9.0)
    for nobody in ("", " "):
        with pytest.raises(ValueError):
            await AuditAlertSink(store, actor="watcher").record(Alert("van_lost", tenant_id=nobody))
    assert await store.recent("") == []


# ── the seams a host calls ──────────────────────────────────────────────────────────────────
async def test_the_seam_tolerates_what_is_not_an_alerter(caplog):
    for thing in (None, object()):
        assert await raise_if_wired(thing, "kiln_cold", tenant_id="t1") is False
    sink = Door()
    assert await raise_if_wired(alerts(sinks=(sink,)), "kiln_cold", tenant_id="t1", detail="n=3") is True
    assert (sink.given[0][0].tenant_id, sink.given[0][0].detail) == ("t1", "n=3")
    assert caplog.records == []

    class Raises:
        async def raise_alert(self, *_a, **_k):
            raise Boom()

    class Vague:
        async def raise_alert(self, *_a, **_k):
            return "yes"
    assert await raise_if_wired(Raises(), "kiln_cold", tenant_id="t1") is False
    assert await raise_if_wired(Vague(), "kiln_cold", tenant_id="t1") is False
    assert said(caplog) == ["event=ops_alert_seam_failed kind=undeclared_1618ace8 error=Boom"]


@pytest.mark.parametrize("kind, shown_as", [
    ("kiln_cold", "kiln_cold"), ("my password is hunter2", "undeclared_53c88962"), ("hunter2", "undeclared_f52fbd32"),
    ("739184", "undeclared_"), ("", "undeclared"), (None, "undeclared"), (["hunter2"], "undeclared")], ids=repr)
async def test_the_line_of_a_seam_that_failed_names_only_a_declared_kind(kind, shown_as, caplog):
    class Broken(Alerts):
        async def raise_alert(self, *_a, **_k):
            raise Boom()

    class Shy:
        """An alerter whose table cannot be read either."""
        @property
        def conditions(self):
            raise Boom()

        async def raise_alert(self, *_a, **_k):
            raise Boom()
    assert await raise_if_wired(Broken(CONDITIONS, deployment_id=BOX, cooldown_s=1), kind, tenant_id="t1") is False
    assert await raise_if_wired(Shy(), kind, tenant_id="t1") is False
    class Text(Broken):
        conditions = "kiln_cold is in this text"
    assert await raise_if_wired(Text(CONDITIONS, deployment_id=BOX, cooldown_s=1), "kiln", tenant_id="t1") is False
    named, unnamed, _ = (line.split("kind=")[1].split(" ")[0] for line in said(caplog))
    assert named.startswith(shown_as) and unnamed.startswith("undeclared")
    assert "hunter2" not in caplog.text and "739184" not in caplog.text
    assert said(caplog)[-1] == "event=ops_alert_seam_failed kind=undeclared_cdfe9ad5 error=Boom"


@pytest.mark.parametrize("wired, on, line", [
    (True, True, "event=ops_alert_outward_armed transport=Door"),
    (True, False, "event=ops_alert_outward_wired_but_disabled transport=Door"),
    (True, 1, "event=ops_alert_outward_wired_but_disabled transport=Door"),
    (False, True, "event=ops_alert_outward_enabled_but_unconfigured"), (False, False, None)], ids=str)
def test_the_four_states_of_a_transport_are_said_once(wired, on, line, caplog):
    caplog.set_level(logging.INFO)
    door = Door() if wired else None
    assert build_transport(lambda: door, lambda: on) is door
    assert said(caplog) == ([line] if line else [])
    assert [r.levelname for r in caplog.records] == (
        [] if line is None else ["INFO" if wired and on is True else "WARNING"])


def test_a_transport_that_cannot_be_built_never_stops_the_process(caplog):
    def broken():
        raise Boom()
    assert build_transport(broken, lambda: True) is None
    assert build_transport(Door, broken) is None
    assert said(caplog) == ["event=ops_alert_transport_build_failed error=Boom"] * 2


def test_the_frames_of_the_fixture_cover_both_languages():
    assert set(FRAMES) == {"en", "fr"}


# ── a condition with one remedy ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("detail", ["", "n=3", "error=ValueError", "error=gas,ValueError n=3", "error=other",
                                    "somebody's words"])
async def test_without_reasons_every_byte_is_the_one_of_before(detail, caplog):
    """A condition that declares no remedy by reason tells its own, whatever its evidence names."""
    kiln = CONDITIONS["kiln_cold"]
    assert kiln.words == {"n", "error", "ValueError", "gas"}
    one = Alert("kiln_cold", detail, "t1", words=kiln.words)
    assert TEXTS.render(one, "en", tenant_name="Clay & Co") == (
        "Pottery · Clay & Co\nThe kiln went cold.\n→ Light it again.")
    assert TEXTS.render(one, "fr", shared=True) == (
        "Poterie · une ou plusieurs entreprises\nLe four est froid.\n→ Rallumez-le.")
    await Alerts(CONDITIONS, deployment_id=BOX, cooldown_s=60, sinks=[LoggingAlertSink(CONDITIONS)]).raise_alert(
        "kiln_cold", tenant_id="t1", detail=detail)
    assert [r.getMessage() for r in caplog.records] == [
        f"event=ops_alert kind=kiln_cold tenant=- detail={one.detail} — Light it again."]
