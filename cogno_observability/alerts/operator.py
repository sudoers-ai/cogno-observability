"""The alert reaches the PERSON a tenant named for it, over the tenant's own channel.

Two deliveries, both :class:`~cogno_observability.alerts.conditions.AlertDelivery`:

* :class:`TenantOperatorDelivery` sends through the door the host gives it, once per operator;
* :class:`ConditionDelivery` hands the alert to the ONE delivery the availability notices use
  (``deliver_one``: a claim, a stored outcome, the operator lookup), so one outage has one owner.

**Who is told.** An alert about a company goes to that company's operator, and to nobody when it named
none: paging whichever employee sorts first is a recipient nobody chose. An alert about the DEPLOYMENT
goes to the platform's operator. One about nobody (an empty id) is refused and said. ``broadcast_deployment_alerts=True`` sends it to the operator of every
tenant instead: each customer then learns of a state of the machine, which is right only where every
tenant belongs to one house.

**Nothing here raises, and nothing here raises an alert.** A send that fails is an outcome, and an alert
nobody was named for is a line (``ops_alert_no_operator``): silence would look like a delivery."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Collection, List, Optional, Tuple

from cogno_observability.access_log import Digest
from cogno_observability.alerts.bounded import attempt
from cogno_observability.alerts.conditions import (Alert, AlertDelivery, AlertTexts, positive_seconds,
                                                   reserved_id, shown)
from cogno_observability.alerts.ledger import instant, slot_of, utc
from cogno_observability.alerts.redaction import clean_value
from cogno_observability.audit import AuditEvent
from cogno_observability.exc_log import error_class

__all__ = ["ConditionDelivery", "DELIVERED", "FAILED", "TenantDirectory", "TenantOperatorDelivery",
           "UNDELIVERED"]

log = logging.getLogger(__name__)

DELIVERED = "delivered"        #: the door took it, which is not a person having read it
UNDELIVERED = "undelivered"    #: the door said no
FAILED = "failed"              #: the door raised


class TenantDirectory:
    """What a delivery reads of a tenant: its operator, its language and its name.

    ``store`` has ``async get(tenant_id)`` and ``async list_tenants()`` (pairs of id and
    configuration). The three readers take a configuration: where a deployment keeps each of the three is
    its own business. ``deployment_id`` is never a tenant."""

    def __init__(self, store: Any, *, deployment_id: str, operator_of: "Callable[[Any], str]",
                 language_of: "Callable[[Any], str]", name_of: "Callable[[Any], str]") -> None:
        self._store = store
        self.deployment_id = reserved_id(deployment_id)
        self._operator_of, self._language_of, self._name_of = operator_of, language_of, name_of

    def is_tenant(self, tenant_id: str) -> bool:
        return bool(tenant_id) and tenant_id != self.deployment_id

    def _operator(self, config: Any) -> str:
        return "" if config is None else str(self._operator_of(config) or "").strip()

    async def operator(self, tenant_id: str) -> str:
        """The operator this tenant named, ``""`` for nobody. Raises when the store does."""
        return self._operator(await self._store.get(tenant_id)) if self.is_tenant(tenant_id) else ""

    async def operators(self) -> "List[Tuple[str, str]]":
        """``(tenant, operator)`` for every tenant that named one. Raises when the store does."""
        found = []
        for tenant_id, config in await self._store.list_tenants():
            tenant_id = str(tenant_id or "").strip()
            operator = self._operator(config) if self.is_tenant(tenant_id) else ""
            if operator:
                found.append((tenant_id, operator))
        return found

    async def reader(self, tenant_id: str, alert: Alert) -> "Tuple[str, str]":
        """``(language, company name)`` for whoever reads ``alert`` at ``tenant_id``. The name is given
        only when the alert is about that same company: one tenant is never told another's name. Never
        raises: ``("", "")`` lets the texts use their own default."""
        if not self.is_tenant(tenant_id):
            return "", ""
        try:
            config = await self._store.get(tenant_id)
            if config is None:
                return "", ""
            name = self._name_of(config) if alert.tenant_id.strip() == tenant_id else ""
            return str(self._language_of(config) or ""), str(name or "")
        except Exception:  # noqa: BLE001 — a page never fails for want of a language
            return "", ""


def _about_nobody(texts: AlertTexts, alert: Alert) -> bool:
    """Has this alert no company? It is then said, and told to no one."""
    if alert.tenant_id.strip():
        return False
    log.warning("event=ops_alert_refused kind=%s reason=no_company", texts.kind_of(alert))
    return True


def _nobody_named(texts: AlertTexts, alert: Alert) -> None:
    """Say that this alert has a company, or is the deployment's, and that nobody is named for it."""
    log.warning("event=ops_alert_no_operator kind=%s about=%s", texts.kind_of(alert),
                "deployment" if texts.of_the_deployment(alert) else "company")


class TenantOperatorDelivery:
    """Send an alert to the operator(s) named for it, through ``send(tenant, operator, text)``.

    ``send`` answers ``True`` itself when the channel took the message; any other answer is
    ``undelivered``. One log line per operator, with the ids as the ``digest`` the host passes, and one
    row in ``audit`` (the kind and the outcome, never the evidence and never the text).

    Several operators are told at the same time, each within ``within_s``: a channel that hangs is that
    operator's ``failed`` and nobody else's wait. A reading of the store and a row have as long each."""

    def __init__(self, texts: AlertTexts, directory: TenantDirectory, *,
                 send: "Callable[[str, str, str], Awaitable[Any]]",
                 platform_tenant: "Optional[Callable[[], str]]" = None,
                 broadcast_deployment_alerts: bool = False, audit: Any = None, actor: str = "",
                 audit_action: str = "alert.delivered", digest: "Optional[Digest]" = None,
                 within_s: float = 3.0) -> None:
        self._texts, self._directory, self._send = texts, directory, send
        self._platform_tenant = platform_tenant
        self._broadcast = broadcast_deployment_alerts is True
        self._audit, self._actor, self._action = audit, actor, audit_action
        self._digest, self._within_s = digest, positive_seconds("within_s", within_s)

    async def deliver(self, alert: Alert) -> bool:
        """Did the door take it for AT LEAST one operator? Never raises."""
        try:
            if _about_nobody(self._texts, alert):
                return False
            recipients = await self._recipients(alert)
            if recipients is not None and not recipients:
                _nobody_named(self._texts, alert)
            outcomes = await asyncio.gather(*(self._one(alert, tenant, operator)
                                              for tenant, operator in recipients or ()))
            return DELIVERED in outcomes
        except Exception as exc:  # noqa: BLE001 — an alert is never a second outage
            log.warning("event=ops_alert_operator_delivery_failed kind=%s error=%s",
                        self._texts.kind_of(alert), error_class(exc))
            return False

    async def _bounded(self, call: "Callable[[], Awaitable[Any]]") -> Any:
        answer, error = await attempt(call, self._within_s)
        if error is not None:
            raise error if isinstance(error, Exception) else RuntimeError(error_class(error))
        return answer

    async def _recipients(self, alert: Alert) -> "Optional[List[Tuple[str, str]]]":
        """An empty list is nobody named. A store that cannot be read is ``None``, and is said: guessing a
        recipient is the one thing worse than paging no one."""
        tenant = alert.tenant_id.strip()
        try:
            if self._texts.of_the_deployment(alert):
                if self._broadcast:
                    return await self._bounded(self._directory.operators)
                tenant = str((self._platform_tenant() if self._platform_tenant else "") or "").strip()
            operator = await self._bounded(lambda: self._directory.operator(tenant))
            return [(tenant, operator)] if operator else []
        except Exception as exc:  # noqa: BLE001 — see the docstring
            log.warning("event=ops_alert_operator_unresolved kind=%s tenant=%s error=%s",
                        self._texts.kind_of(alert),
                        shown(self._digest, tenant or self._directory.deployment_id), error_class(exc))
            return None

    async def _one(self, alert: Alert, tenant: str, operator: str) -> str:
        found, _ = await attempt(lambda: self._directory.reader(tenant, alert), self._within_s)
        language, name = found or ("", "")         # a page never fails for want of a language
        kind, error = self._texts.kind_of(alert), "-"

        async def say() -> Any:
            return await self._send(tenant, operator,
                                    self._texts.render(alert, language, tenant_name=name))
        answer, failure = await attempt(say, self._within_s)
        outcome = DELIVERED if answer is True else UNDELIVERED
        if failure is not None:                    # the door raised, or did not answer
            outcome, error = FAILED, error_class(failure)
        log.log(logging.INFO if outcome == DELIVERED else logging.WARNING,
                "event=ops_alert_delivered kind=%s tenant=%s operator=%s outcome=%s error=%s",
                kind, shown(self._digest, tenant), shown(self._digest, operator), outcome, error)
        if self._audit is not None:
            _, failure = await attempt(lambda: self._audit.record(AuditEvent(
                tenant_id=tenant, action=self._action, actor=self._actor, target=operator,
                detail=json.dumps({"kind": kind, "outcome": outcome}),
                created_at=alert.created_at)), self._within_s)
            if failure is not None:                # the row is best-effort, like every sink
                log.warning("event=ops_alert_delivered_audit_failed kind=%s error=%s", kind,
                            error_class(failure))
        return outcome


class ConditionDelivery:
    """An alert through the ONE delivery the availability notices use.

    ``delivery.deliver_one(tenant, day, signal, render=…, facts=…)`` answers one word of its own closed
    list. The signal's key is ``<prefix><kind>#<slot>``: one per condition, tenant and ``slot_s`` of the
    day, so a restart does not say an outage again and two processes share the claim.

    * a condition of a company goes to that company;
    * a condition of the deployment goes to ``platform_tenant()``, and to nobody else;
    * a deployment condition in ``owned`` is NOT sent while ``targets_delivering()`` answers ``True``
      and the platform has an operator: a target already says that fall, and its end. A read that fails
      withholds nothing;
    * ``fallback`` is asked when the platform has nobody to tell (``no_operator``): an outage of the
      deployment must reach somebody."""

    def __init__(self, texts: AlertTexts, directory: TenantDirectory, *, delivery: Any,
                 platform_tenant: "Callable[[], str]", slot_s: float,
                 owned: "Collection[str]" = (),
                 targets_delivering: "Callable[[], bool]" = lambda: False,
                 fallback: "Optional[AlertDelivery]" = None,
                 clock: "Optional[Callable[[], datetime]]" = None, prefix: str = "condition.",
                 level: str = "alert", rule: str = "condition", delivered: str = DELIVERED,
                 no_operator: str = "no_operator") -> None:
        self._texts, self._directory, self._delivery = texts, directory, delivery
        self._platform_tenant, self._slot_s = platform_tenant, slot_s
        self._owned, self._targets_delivering = frozenset(owned), targets_delivering
        self._fallback = fallback
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._prefix, self._level, self._rule = prefix, level, rule
        self._delivered, self._no_operator = delivered, no_operator
        slot_of(self._clock(), slot_s)                 # a slot that is not one is refused here

    async def deliver(self, alert: Alert) -> bool:
        """Did the door take it? Never raises."""
        try:
            if _about_nobody(self._texts, alert):
                return False
            tenant = alert.tenant_id.strip()
            of_the_deployment = self._texts.of_the_deployment(alert)
            if of_the_deployment:
                tenant = str(self._platform_tenant() or "").strip() or self._directory.deployment_id
                if (alert.kind in self._owned and self._targets_delivering() is True
                        and await self._operator_named(self._texts.kind_of(alert), tenant)):
                    return False
            now = utc(self._clock())
            kind = self._texts.kind_of(alert)
            signal = {"counter": f"{self._prefix}{kind}#{slot_of(now, self._slot_s)}",
                      "level": self._level, "rule": self._rule, "kind": kind,
                      "detail": clean_value(alert.detail), "at": instant(now)}
            language, name = await self._directory.reader(tenant, alert)
            outcome = str(await self._delivery.deliver_one(
                tenant, now.date().isoformat(), signal,
                render=lambda _t, _d, _s: self._texts.render(alert, language, tenant_name=name),
                facts=lambda sig: {k: sig.get(k) for k in ("kind", "detail", "at")}))
            if of_the_deployment and outcome == self._no_operator and self._fallback is not None:
                log.warning("event=ops_condition_fallback kind=%s — the platform named no operator",
                            kind)
                return await self._fallback.deliver(alert) is True
            if outcome == self._no_operator:
                _nobody_named(self._texts, alert)
            return outcome == self._delivered
        except Exception as exc:  # noqa: BLE001 — an alert is never a second outage
            log.warning("event=ops_alert_operator_delivery_failed kind=%s error=%s",
                        self._texts.kind_of(alert), error_class(exc))
            return False

    async def _operator_named(self, kind: str, tenant: str) -> bool:
        try:
            return bool(await self._directory.operator(tenant))
        except Exception as exc:  # noqa: BLE001 — unknown is not "named": nothing is withheld on it
            log.warning("event=ops_condition_operator_unread kind=%s error=%s", kind,
                        error_class(exc))
            return False
