"""A condition with several causes tells the remedy of the reason that fired, and says when it has none."""

from __future__ import annotations

import itertools
import logging

import pytest

from cogno_observability.alerts import (Alert, AlertFrame, Alerts, AlertTexts, AuditAlertSink, Condition,
                                        ConditionDelivery, LoggingAlertSink, TelegramAlertDelivery,
                                        TenantOperatorDelivery, raise_if_wired)
from cogno_observability.audit import InMemoryAuditStore
from alerts_fixtures import (BOX, CONDITIONS, FRAMES, TOKEN, Clock, Door, OneDelivery, Tenants,
                             directory, tenant)

REMEDIES = {"too_thin": {"en": "Add a coat.", "fr": "Ajoutez une couche."},
            "too_hot": {"en": "Open the vent.", "fr": "Ouvrez la trappe."},
            "wrong_batch": {"en": "Send the batch back."}}


def glaze(**more):
    values = dict(words=("trays",), by_reason=REMEDIES)
    values.update(more)
    return Condition("glaze_off", {"en": "The glaze is off.", "fr": "L'émail est raté."},
                     {"en": "Ask the glazer.", "fr": "Demandez à l'émailleur."}, ("glaze:check",), **values)


GLAZE = glaze()
TABLE = {**CONDITIONS, "glaze_off": GLAZE}
SPEAKS = AlertTexts(TABLE, deployment_id=BOX, frames=FRAMES)
GENERIC = "Ask the glazer."


def alert(detail, about="t1"):
    return Alert("glaze_off", detail, about, words=GLAZE.words)


def said(caplog) -> list:
    return [r.getMessage().split(" — ")[0] for r in caplog.records]


# ── the declaration ─────────────────────────────────────────────────────────────────────────
def test_a_reason_is_a_word_of_the_evidence_without_being_repeated():
    assert GLAZE.words == {"trays", "error", "too_thin", "too_hot", "wrong_batch"}
    assert alert("error=too_hot trays=3 told by somebody").detail == "error=too_hot trays=3 undeclared"
    assert glaze(by_reason={}).words == {"trays"}, "a condition without reasons declares nothing more"
    assert glaze(words=()).words == {"error", *REMEDIES}


@pytest.mark.parametrize("by_reason", [
    {"too_hot": {}}, {"too_hot": {"en": ""}}, {"too_hot": "Open the vent."}, {"too hot": {"en": "x"}},
    {"a,b": {"en": "x"}}, {"": {"en": "x"}}, {3: {"en": "x"}}, {"undeclared": {"en": "x"}}, None, ["too_hot"],
    {"too_thin": {"en": "x"}, "too_hot": {"en": None}}], ids=repr)
def test_a_reason_that_could_never_be_told_is_refused_when_it_is_declared(by_reason):
    with pytest.raises(ValueError):
        glaze(by_reason=by_reason)


def test_what_was_declared_is_what_is_told():
    table = {"too_hot": {"en": "Open the vent."}}
    one = glaze(by_reason=table)
    table["too_hot"]["en"] = "Something else."
    del table["too_hot"]
    assert one.remedies_in("en", "error=too_hot") == ["Open the vent."]


# ── which remedy ────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize("n", [1, 2, 3])
def test_each_reason_that_fired_is_told_with_its_own_remedy_and_in_its_order(n, language):
    for reasons in itertools.permutations(REMEDIES, n):
        told = [REMEDIES[r].get(language, REMEDIES[r]["en"]) for r in reasons]
        text = SPEAKS.render(alert(f"trays=2 error={','.join(reasons)}"), language, tenant_name="Clay & Co")
        assert text.split("\n") == [FRAMES[language].head.format(company="Clay & Co"), GLAZE.what_in(language),
                                    *(f"→ {one}" for one in told)]


@pytest.mark.parametrize("detail, reason, told", [
    ("", "missing", [GENERIC]), ("trays=2", "missing", [GENERIC]), ("error=", "missing", [GENERIC]),
    ("error=,", "missing", [GENERIC]), ("errors=too_hot", "missing", [GENERIC]),
    ("terror=too_hot", "missing", [GENERIC]),
    ("too_hot", "missing", [GENERIC]), ("my error=too_hot", "", ["Open the vent."]),
    ("error=other", "undeclared", [GENERIC]), ("error=too_hot:3", "undeclared", [GENERIC]),
    ("error=TOO_HOT", "undeclared", [GENERIC]), ("error=other,too_hot", "undeclared", ["Open the vent."]),
    ("error=too_hot,other", "undeclared", ["Open the vent."]), ("error=too_hot,", "", ["Open the vent."]),
    ("error=too_hot error=too_thin", "", ["Open the vent."]), (None, "missing", [GENERIC]),
    ("error=too_hot,too_hot,too_thin,too_hot", "", ["Open the vent.", "Add a coat."]),
    ("error=trays", "undeclared", [GENERIC]), ("Error=too_hot", "missing", [GENERIC]),
    (7, "missing", [GENERIC]), (b"error=too_hot", "missing", [GENERIC])], ids=repr)
def test_a_reason_with_no_remedy_falls_to_the_one_of_the_condition(detail, reason, told):
    assert (GLAZE.unknown_reason(detail), GLAZE.remedies_in("en", detail)) == (reason, told)


def test_a_reason_that_is_repeated_leaves_room_for_the_remedy_of_the_other():
    long = "Open the vent of the kiln, wait until the needle is in the green, and close it again by hand."
    one = glaze(by_reason={"too_hot": {"en": long}, "too_thin": {"en": "Add a coat."}})
    text = AlertTexts({"glaze_off": one}, deployment_id=BOX, max_chars=900).render(
        alert("error=" + "too_hot," * 12 + "too_thin"))
    assert text.split("\n")[2:] == [f"→ {long}", "→ Add a coat."]


async def test_the_remedy_of_the_condition_is_not_told_beside_the_one_of_a_known_reason(caplog):
    client = Client()
    pager = TelegramAlertDelivery(SPEAKS, token=TOKEN, chat_id="c", client_factory=client, cooldown_s=60, timeout_s=4)
    alerts = Alerts(TABLE, deployment_id=BOX, cooldown_s=60, armed=lambda: True, delivery=pager,
                    sinks=[LoggingAlertSink(TABLE)])
    for about, detail, told in (("t1", "error=other,too_hot", "Open the vent."), (BOX, "error=other", GENERIC)):
        assert await alerts.raise_alert("glaze_off", tenant_id=about, detail=detail)
        assert client.given[-1].split("\n")[2:] == [f"→ {told}"]
        assert [r.getMessage().split(" — ")[1] for r in caplog.records
                if "event=ops_alert " in r.getMessage()][-1] == told
    assert said(caplog).count("event=ops_alert_reason_unknown kind=glaze_off reason=undeclared") == 2


def test_a_language_the_remedy_has_not_reads_the_default_of_the_condition():
    one = glaze(default_language="fr", by_reason={"too_hot": {"en": "Open the vent.", "fr": "Ouvrez la trappe."}})
    assert one.remedies_in("de", "error=too_hot") == ["Ouvrez la trappe."]


def test_a_value_that_only_says_it_is_a_text_names_no_reason():
    class Says:
        __class__ = str

    assert (GLAZE.unknown_reason(Says()), GLAZE.remedies_in("en", Says())) == ("missing", [GENERIC])


def test_nothing_of_the_evidence_is_in_the_message():
    for detail in ("error=too_hot trays=77", "error=zqxmarker trays=77", "zqxmarker 77"):
        for one in (alert(detail), Alert("glaze_off", detail, "t1", verbatim_detail=True)):
            text = SPEAKS.render(one, "en")
            assert not any(word in text for word in ("too_hot", "zqxmarker", "77", "error"))


def test_the_frame_dresses_each_remedy_and_the_message_still_has_an_end():
    texts = AlertTexts(TABLE, deployment_id=BOX, frames={"en": AlertFrame(head="{company}", remedy="* {who_acts}")})
    both = alert("error=too_hot,too_thin", BOX)
    assert texts.render(both) == "the platform\nThe glaze is off.\n* Open the vent.\n* Add a coat."
    assert len(AlertTexts(TABLE, deployment_id=BOX, max_chars=60).render(both)) == 60


# ── every way out ───────────────────────────────────────────────────────────────────────────
class Client(Door):
    def __call__(self, *, timeout):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def request(self, _method, _url, *, json):
        self.given.append(json["text"])
        return type("Answer", (), {"status_code": 200})


@pytest.fixture(autouse=True)
def the_clients_loggers_as_they_were():
    from cogno_observability.alerts.redaction import CLIENT_LOGGERS, COMPRESSED_HEADER_LOGGERS
    before = {name: list(logging.getLogger(name).filters)
              for name in (*CLIENT_LOGGERS, *COMPRESSED_HEADER_LOGGERS)}
    yield
    for name, filters in before.items():
        logging.getLogger(name).filters[:] = filters


async def test_the_log_the_pager_and_the_operator_tell_the_same_remedies(caplog):
    client, send, one, audit = Client(), Door(), OneDelivery(), InMemoryAuditStore()
    who = directory(Tenants(t1=tenant("ana", "fr", "Clay & Co")))
    for operator in (TenantOperatorDelivery(SPEAKS, who, send=send),
                     ConditionDelivery(SPEAKS, who, delivery=one, platform_tenant=lambda: "", slot_s=60)):
        alerts = Alerts(TABLE, deployment_id=BOX, cooldown_s=60, armed=lambda: True, operator_delivery=operator,
                        sinks=[LoggingAlertSink(TABLE), AuditAlertSink(audit, actor="watcher")],
                        delivery=TelegramAlertDelivery(SPEAKS, token=TOKEN, chat_id="c", client_factory=client,
                                                       cooldown_s=60, timeout_s=4))
        assert await alerts.raise_alert("glaze_off", tenant_id="t1", detail="error=too_hot,too_thin trays=2")
    french = "Poterie · Clay & Co\nL'émail est raté.\n→ Ouvrez la trappe.\n→ Ajoutez une couche."
    assert [text for _, _, text in send.given] == [french] == [call.text for call in one.calls]
    assert client.given == ["Pottery · one or more companies\nThe glaze is off.\n→ Open the vent.\n"
                            "→ Add a coat."] * 2
    line = ("event=ops_alert kind=glaze_off tenant=- detail=error=too_hot,too_thin trays=2 — "
            "Open the vent. Add a coat.")
    assert [r.getMessage() for r in caplog.records if "event=ops_alert " in r.getMessage()] == [line] * 2
    assert not any("ops_alert_reason_unknown" in one for one in said(caplog))


@pytest.mark.parametrize("detail, reason", [("error=other trays=2", "undeclared"), ("trays=2", "missing"),
                                            ("error=other,too_hot", "undeclared"), (object(), "missing"),
                                            (None, "missing"), ("x" * 5000, "missing")],
                         ids=["other", "none", "some", "object", "null", "long"])
async def test_a_reason_with_no_remedy_is_one_line_for_each_alert_that_was_raised(detail, reason, caplog):
    sink = Door()
    alerts = Alerts(TABLE, deployment_id=BOX, cooldown_s=60, now=Clock(), sinks=[sink])
    for about in ("t1", "t1", "t2"):                              # the second is inside the wait
        await raise_if_wired(alerts, "glaze_off", tenant_id=about, detail=detail)
    assert said(caplog) == [f"event=ops_alert_reason_unknown kind=glaze_off reason={reason}"] * 2
    assert len(sink.given) == 2 and all(r.levelname == "WARNING" for r in caplog.records)


async def test_a_list_of_reasons_that_does_not_fit_the_evidence_is_one_that_named_none(caplog):
    many = {f"reason_number_{n}": {"en": f"Do {n}."} for n in range(20)}
    table, sink = {"glaze_off": glaze(by_reason=many)}, Door()
    for reasons, told in ((list(many)[:9], [f"Do {n}." for n in range(9)]), (list(many), [GENERIC])):
        await Alerts(table, deployment_id=BOX, cooldown_s=60, sinks=[sink]).raise_alert(
            "glaze_off", tenant_id="t1", detail="error=" + ",".join(reasons))
        assert table["glaze_off"].remedies_in("en", sink.given[-1][0].detail) == told
    assert said(caplog) == ["event=ops_alert_reason_unknown kind=glaze_off reason=missing"]


async def test_the_wait_of_a_company_does_not_know_the_reason():
    sink = Door()
    alerts = Alerts(TABLE, deployment_id=BOX, cooldown_s=60, now=Clock(), sinks=[sink])
    assert await alerts.raise_alert("glaze_off", tenant_id="t1", detail="error=too_hot") is True
    assert await alerts.raise_alert("glaze_off", tenant_id="t1", detail="error=too_thin") is False
    assert alerts.suppressed == 1 and len(sink.given) == 1


async def test_a_page_that_stands_for_many_tells_the_remedy_of_the_one_that_was_taken(caplog):
    """The wait of the pager is per condition, whatever the reason."""
    client = Client()
    pager = TelegramAlertDelivery(SPEAKS, token=TOKEN, chat_id="c", client_factory=client, cooldown_s=60,
                                  timeout_s=4)
    assert await pager.deliver(alert("error=too_hot")) is True
    assert not await pager.deliver(alert("error=too_thin", "t2"))
    assert len(client.given) == 1 and client.given[0].endswith("\n→ Open the vent.")
    assert said(caplog) == ["event=ops_alert_delivery_held kind=glaze_off tenant=- held=1"]
