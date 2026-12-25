"""Who is told: the company's own operator, the platform's for the deployment, and nobody guessed."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from cogno_observability.alerts import Alert, ConditionDelivery, TenantOperatorDelivery
from alerts_fixtures import BOX, KILN, TEXTS, Boom, Door, OneDelivery, Tenants, directory, tenant

AT = datetime(2031, 5, 14, 10, 20, 30, tzinfo=timezone.utc)


def store():
    return Tenants(t1=tenant("ana-1", "fr", "Clay & Co"), t2=tenant("", "en", "Two"),
                   home=tenant("root-1", "en", "Home"), **{BOX: tenant("ghost", "en", "Box"), "": tenant("ghost", "fr", "None")})


def by_operator(send, tenants=None, **more):
    values = dict(platform_tenant=lambda: "home")
    values.update(more)
    return TenantOperatorDelivery(TEXTS, directory(tenants or store()), send=send, **values)


def said(caplog) -> list:
    return [(r.levelname, r.getMessage().split(" — ")[0]) for r in caplog.records]


async def test_a_company_is_told_about_itself_in_its_language_and_by_its_name():
    send = Door()
    assert await by_operator(send).deliver(Alert("kiln_cold", "n=1", "t1")) is True
    assert send.given == [("t1", "ana-1", "Poterie · Clay & Co\nLe four est froid.\n→ Rallumez-le.")]


async def test_nobody_named_is_nobody_told_and_is_said(caplog):
    for who in ("t2", "unknown"):
        send = Door()
        assert await by_operator(send, digest=str).deliver(Alert("kiln_cold", tenant_id=who)) is False
        assert send.given == []
    assert said(caplog) == [("WARNING", "event=ops_alert_no_operator kind=kiln_cold about=company")] * 2


async def test_a_deployment_nobody_answers_for_is_said(caplog):
    nobody = Tenants(t2=tenant("", "en", "Two"))
    for more in ({"platform_tenant": None}, {"platform_tenant": lambda: "t2"},
                 {"broadcast_deployment_alerts": True}):
        send = Door()
        assert await by_operator(send, nobody, **more).deliver(Alert("van_lost", tenant_id=BOX)) is False
        assert send.given == []
    assert said(caplog) == [("WARNING", "event=ops_alert_no_operator kind=van_lost about=deployment")] * 3


async def test_a_notice_with_nobody_to_take_it_is_said(caplog):
    one = OneDelivery("no_operator", "no_operator", "undelivered", "delivered")
    for about in ("t1", BOX, "t1", "t1"):
        await through(one).deliver(Alert("van_lost", tenant_id=about))
    assert said(caplog) == [("WARNING", "event=ops_alert_no_operator kind=van_lost about=company"),
                            ("WARNING", "event=ops_alert_no_operator kind=van_lost about=deployment")]


@pytest.mark.parametrize("about", [BOX, f" {BOX}\n"], ids=["deployment", "padded"])
async def test_the_deployment_is_the_platforms_matter_only(about):
    send = Door()
    assert await by_operator(send).deliver(Alert("van_lost", tenant_id=about)) is True
    assert send.given == [("home", "root-1",
                           "Pottery · the platform\nThe van does not answer.\n→ Call the driver.")]
    for platform in (None, lambda: "", lambda: BOX, lambda: None):
        send = Door()
        assert await by_operator(send, platform_tenant=platform).deliver(Alert("van_lost", tenant_id=BOX)) is False
        assert send.given == []


async def test_a_space_around_an_id_costs_no_page():
    send = Door()
    assert await by_operator(send).deliver(Alert("kiln_cold", tenant_id=" t1\n")) is True
    assert await by_operator(send, platform_tenant=lambda: " home ").deliver(
        Alert("van_lost", tenant_id=BOX)) is True
    assert [given[:2] for given in send.given] == [("t1", "ana-1"), ("home", "root-1")]


async def test_telling_every_operator_is_a_named_choice():
    send = Door(False, True)
    assert await by_operator(send, broadcast_deployment_alerts=True).deliver(Alert("van_lost", tenant_id=BOX)) is True
    assert [g[:2] for g in send.given] == [("t1", "ana-1"), ("home", "root-1")]
    assert "Clay & Co" not in send.given[0][2]
    for soft in (1, "yes", None):
        send = Door()
        await by_operator(send, broadcast_deployment_alerts=soft).deliver(Alert("van_lost", tenant_id=BOX))
        assert [g[0] for g in send.given] == ["home"]


@pytest.mark.parametrize("nobody", ["", " ", "\t\n", None, "\u00a0"], ids=repr)
@pytest.mark.parametrize("broadcast", [False, True], ids=["one", "every"])
async def test_an_alert_about_nobody_is_refused_and_told_to_no_one(nobody, broadcast, caplog):
    send, one = Door(), OneDelivery()
    alert = Alert("van_lost", tenant_id=nobody)
    assert await by_operator(send, broadcast_deployment_alerts=broadcast).deliver(alert) is False
    assert await through(one, fallback=by_operator(send, broadcast_deployment_alerts=True)).deliver(
        alert) is False
    assert send.given == [] and one.calls == []
    assert said(caplog) == [("WARNING", "event=ops_alert_refused kind=van_lost reason=no_company")] * 2


@pytest.mark.parametrize("answer, outcome, level, error", [
    (True, "delivered", "INFO", "-"), (False, "undelivered", "WARNING", "-"),
    (1, "undelivered", "WARNING", "-"), (Boom(), "failed", "WARNING", "Boom")],
    ids=["taken", "refused", "one", "raised"])
async def test_the_outcome_is_a_line_and_a_row(answer, outcome, level, error, caplog):
    caplog.set_level("INFO")
    audit = Door()
    delivery = by_operator(Door(answer), audit=audit, actor="watcher", audit_action="alert.told",
                           digest=lambda v: f"#{len(v)}")
    alert = Alert("kiln_cold", "evidence", "t1", created_at=5.0)
    assert await delivery.deliver(alert) is (outcome == "delivered")
    assert said(caplog) == [(level, f"event=ops_alert_delivered kind=kiln_cold tenant=#2 operator=#5 "
                                    f"outcome={outcome} error={error}")]
    [(row,)] = audit.given
    assert (row.tenant_id, row.action, row.actor, row.target, row.created_at) == (
        "t1", "alert.told", "watcher", "ana-1", 5.0)
    assert json.loads(row.detail) == {"kind": "kiln_cold", "outcome": outcome}


async def test_a_row_that_fails_costs_no_page_and_no_id_is_logged_without_a_digest(caplog):
    assert await by_operator(Door(), audit=Door(Boom())).deliver(Alert("kiln_cold", tenant_id="t1")) is True
    assert said(caplog) == [
        ("WARNING", "event=ops_alert_delivered_audit_failed kind=kiln_cold error=Boom")]
    assert "ana-1" not in caplog.text and "t1" not in caplog.text


async def test_a_store_that_cannot_be_read_yields_nobody(caplog):
    broken = store()
    broken.fails = True
    for more in ({}, {"broadcast_deployment_alerts": True}):
        for about in ("t1", BOX):
            send = Door()
            assert await by_operator(send, broken, **more).deliver(Alert("van_lost", tenant_id=about)
                                                                   ) is False
            assert send.given == []
    assert said(caplog) == [("WARNING", "event=ops_alert_operator_unresolved kind=van_lost tenant=- "
                                        "error=Boom")] * 4


async def test_the_line_says_whose_operator_it_was(caplog):
    broken = store()
    broken.fails = True
    for about in ("t1", BOX):
        await by_operator(Door(), broken, digest=str, broadcast_deployment_alerts=True).deliver(
            Alert("van_lost", tenant_id=about))
    assert [m.split(" tenant=")[1] for _, m in said(caplog)] == ["t1 error=Boom", f"{BOX} error=Boom"]


async def test_nothing_is_ever_sent_to_a_word_that_means_nobody():
    odd = store()
    odd.configs.update({"t3": tenant(None), "t4": tenant("  "), None: tenant("ghost"),
                        "None": tenant("ghost")})
    send = Door()
    await by_operator(send, odd, broadcast_deployment_alerts=True).deliver(Alert("van_lost", tenant_id=BOX))
    assert [g[0] for g in send.given] == ["t1", "home", "None"]          # the tenant called so, once
    for platform in (lambda: None, lambda: "t3"):
        send = Door()
        assert await by_operator(send, odd, platform_tenant=platform).deliver(Alert("van_lost", tenant_id=BOX)) is False
        assert send.given == []


async def test_what_is_not_an_alert_is_a_line(caplog):
    assert await by_operator(Door()).deliver(None) is False
    assert await through(OneDelivery()).deliver(None) is False
    assert said(caplog) == [("WARNING", "event=ops_alert_operator_delivery_failed kind=undeclared "
                                        "error=AttributeError")] * 2


async def test_the_reader():
    from_store = directory(store())
    alert = Alert("kiln_cold", tenant_id="t1")
    assert await from_store.reader("t1", alert) == ("fr", "Clay & Co")
    assert await from_store.reader("home", alert) == ("en", "")          # never another's name
    for nobody in ("", BOX, "unknown"):
        assert await from_store.reader(nobody, alert) == ("", "")
    broken = store()
    broken.fails = True
    assert await directory(broken).reader("t1", alert) == ("", "")
    assert await directory(broken).operator(BOX) == ""                   # not asked: not a tenant
    for blank in ("", "  ", None):
        with pytest.raises(ValueError):
            type(from_store)(store(), deployment_id=blank, operator_of=str, language_of=str, name_of=str)


# ── through the one delivery ────────────────────────────────────────────────────────────────
def through(one, tenants=None, **more):
    values = dict(platform_tenant=lambda: "home", slot_s=1800, clock=lambda: AT)
    values.update(more)
    return ConditionDelivery(TEXTS, directory(tenants or store()), delivery=one, **values)


async def test_the_signal_its_key_and_its_text():
    one = OneDelivery()
    assert await through(one).deliver(Alert("kiln_cold", "Err(x) n=1", "t1", words=KILN)) is True
    [call] = one.calls
    assert (call.tenant, call.day, call.text.splitlines()[0]) == ("t1", "2031-05-14",
                                                                  "Poterie · Clay & Co")
    assert call.signal == {"counter": "condition.kiln_cold#20", "level": "alert", "rule": "condition",
                           "kind": "kiln_cold", "detail": "undeclared n=1", "at": "2031-05-14T10:20:30Z"}
    assert call.facts == {k: call.signal[k] for k in ("kind", "detail", "at")}


@pytest.mark.parametrize("platform, filed", [("home", "home"), ("", BOX), (None, BOX)], ids=str)
async def test_a_condition_of_the_deployment_is_filed_under_the_platform(platform, filed):
    one = OneDelivery("no_operator" if filed == BOX else "delivered")
    assert await through(one, platform_tenant=lambda: platform).deliver(Alert("van_lost", tenant_id=BOX)) is (
        filed == "home")
    assert [c.tenant for c in one.calls] == [filed] and "Home" not in one.calls[0].text


@pytest.mark.parametrize("change, sent", [
    ({}, 0), ({"targets_delivering": lambda: False}, 1), ({"targets_delivering": lambda: 1}, 1),
    ({"owned": ()}, 1), ({"platform_tenant": lambda: "t2"}, 1), ({"platform_tenant": lambda: ""}, 1)],
    ids=["owned", "shadow", "not-true", "not-owned", "no-operator", "no-platform"])
async def test_a_fall_a_target_already_says_is_not_said_twice(change, sent):
    one = OneDelivery()
    settings = {"owned": ("van_lost",), "targets_delivering": lambda: True, **change}
    assert await through(one, **settings).deliver(Alert("van_lost", tenant_id=BOX)) is bool(sent)
    assert len(one.calls) == sent
    before = len(one.calls)
    assert await through(one, **settings).deliver(Alert("van_lost", tenant_id="t1")) is True
    assert len(one.calls) == before + 1                                  # a company's is always its own


async def test_a_fall_is_withheld_only_by_a_switch_somebody_gave():
    assert await through(OneDelivery(), owned=("van_lost",)).deliver(Alert("van_lost", tenant_id=BOX)) is True


async def test_without_a_clock_the_day_is_today():
    one = OneDelivery()
    assert await through(one, clock=None).deliver(Alert("kiln_cold", tenant_id="t1")) is True
    assert abs(datetime.fromisoformat(one.calls[0].day + "T12:00:00+00:00")
               - datetime.now(timezone.utc)).days < 2


async def test_an_operator_that_cannot_be_read_withholds_nothing(caplog):
    broken, one = store(), OneDelivery()
    broken.fails = True
    assert await through(one, broken, owned=("van_lost",), targets_delivering=lambda: True).deliver(
        Alert("van_lost", tenant_id=BOX)) is True
    assert said(caplog) == [("WARNING", "event=ops_condition_operator_unread kind=van_lost error=Boom")]


async def test_the_fallback_is_for_a_deployment_nobody_answers_for(caplog):
    for answer in (True, False, 1):
        fallback = Door(answer)
        one = through(OneDelivery("no_operator", "no_operator", "undelivered"), fallback=fallback)
        assert await one.deliver(Alert("van_lost", tenant_id=BOX)) is (answer is True)
        assert await one.deliver(Alert("van_lost", tenant_id="t1")) is False
        assert await one.deliver(Alert("van_lost", tenant_id=BOX)) is False
        assert len(fallback.given) == 1
    assert await through(OneDelivery("no_operator")).deliver(Alert("van_lost", tenant_id=BOX)) is False
    assert said(caplog) == [
        ("WARNING", "event=ops_condition_fallback kind=van_lost"),
        ("WARNING", "event=ops_alert_no_operator kind=van_lost about=company")] * 3 + [
        ("WARNING", "event=ops_alert_no_operator kind=van_lost about=deployment")]


async def test_a_delivery_that_raises_is_a_line(caplog):
    assert await through(OneDelivery(Boom())).deliver(Alert("kiln_cold", tenant_id="t1")) is False
    assert said(caplog) == [
        ("WARNING", "event=ops_alert_operator_delivery_failed kind=kiln_cold error=Boom")]


def test_a_slot_that_is_not_one_is_refused_when_it_is_built():
    with pytest.raises(ValueError):
        through(OneDelivery(), slot_s=0)
