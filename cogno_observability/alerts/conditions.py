"""A condition the system must SAY OUT LOUD: its declaration, its dedupe and its one emission point.

A process knows things a log line carries badly: a provider refused for money, a send failed at the
one door every send goes through, a public address stopped answering. A line is truncated on the next
restart and read by whoever happens to look. :meth:`Alerts.raise_alert` writes the condition down in
every sink and offers it to whoever may carry it to a person. It decides nothing about the work in
progress, sits in no one's path, and never raises: every caller is already inside a failure handler.

**The conditions are the deployment's.** A table of :class:`Condition` is passed in: what happened,
who has to act, and in which languages. An alert whose remedy nobody wrote down is a notification.

**The dedupe is a latch**, keyed by ``(kind, tenant)``: a wedged provider fails every turn, and one
tenant's dead channel must not silence another's. It is local to the process. What it swallows is
counted (:attr:`Alerts.suppressed`).

**What travels.** ``Alert.detail`` is EVIDENCE: a count, a state, a class name. It is reduced to those
characters (:func:`~cogno_observability.alerts.redaction.clean_value`), and no alert, however it was
built, holds anything shaped like a bot token. ``verbatim_detail=True`` keeps the caller's text as it
came, for a deployment whose every caller passes a closed word already: what a provider or a person
wrote then reaches the log and the audit trail.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence, Tuple, runtime_checkable

from cogno_observability.access_log import Digest
from cogno_observability.alerts.redaction import clean_value, one_line
from cogno_observability.audit import AuditEvent
from cogno_observability.exc_log import error_class

__all__ = ["Alert", "AlertDelivery", "AlertFrame", "AlertSink", "AlertTexts", "Alerts",
           "AuditAlertSink", "Condition", "LoggingAlertSink", "build_transport", "fill", "kind_name",
           "pick", "positive_seconds", "raise_if_wired", "shown"]

log = logging.getLogger(__name__)

_KIND = re.compile(r"[^a-z0-9_]+")
_FIELD = re.compile(r"\{([a-z_]+)\}")


# ── small shared pieces ─────────────────────────────────────────────────────────────────────
def kind_name(kind: Any) -> str:
    """A kind as it may be written: ``[a-z0-9_]``, at most 40 characters."""
    return _KIND.sub("_", str(kind or "").lower())[:40] or "undeclared"


def positive_seconds(name: str, value: Any) -> float:
    """``value`` as a length of time. Zero, a negative, NaN and infinity are refused: a wait of zero
    floods, and one that never ends is a silence nobody chose."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name}: a number of seconds")
    if not 0 < value < 1e12:                       # NaN is on neither side of anything
        raise ValueError(f"{name}: a finite number of seconds above zero")
    return float(value)


def shown(digest: "Optional[Digest]", value: str) -> str:
    """An identifier as a log line may carry it: the digest the host passes, ``-`` without one."""
    if digest is None or not value:
        return "-"
    try:
        return str(digest(value))
    except Exception:  # noqa: BLE001 — a log field is never the reason an alert dies
        return "-"


def _head(language: Any) -> str:
    return str(language or "").strip().lower().replace("_", "-").split("-", 1)[0]


def pick(texts: "Mapping[str, Any]", language: Any, default: str) -> Any:
    """The entry of ``texts`` for ``language``, by its family (``pt-BR`` and ``pt_br`` read ``pt``); the
    one for ``default`` when there is none; then any entry that is not empty. ``""`` for an empty
    table."""
    found = texts.get(_head(language)) or texts.get(default)
    return found or next((v for v in texts.values() if v), "")


def fill(template: str, **values: Any) -> str:
    """``template`` with each ``{name}`` replaced once. A value that holds a brace is a value, and a
    name nobody gave stays as it was written."""
    return _FIELD.sub(lambda m: str(values.get(m.group(1), m.group(0))), template)


# ── the declaration ─────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Condition:
    """One declared condition: what happened, who has to act, and where it is detected.

    ``what`` and ``who_acts`` are read by a PERSON, so each is ``{language: text}``. ``detected_at``
    names the places that raise it: a condition nobody detects is a wish, and is refused."""

    kind: str
    what: "Mapping[str, str]"
    who_acts: "Mapping[str, str]"
    detected_at: "Tuple[str, ...]"
    default_language: str = "en"

    def __post_init__(self) -> None:
        if not self.detected_at:
            raise ValueError("a condition nobody detects is a wish")
        if self.kind != kind_name(self.kind):
            raise ValueError("a condition's kind is written with a-z, 0-9 and _ (40 at most)")

    def what_in(self, language: str) -> str:
        return str(pick(self.what, language, self.default_language))

    def who_acts_in(self, language: str) -> str:
        return str(pick(self.who_acts, language, self.default_language))


@dataclass(frozen=True)
class Alert:
    """One raised alert. ``tenant_id`` is the company it is about, or the deployment's own id. No field
    keeps a bot token or a control character, whoever builds it."""

    kind: str
    detail: str = ""
    tenant_id: str = ""
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        for name in ("kind", "detail", "tenant_id"):
            object.__setattr__(self, name, one_line(getattr(self, name)))


@dataclass(frozen=True)
class AlertFrame:
    """The words around a condition, in one language."""

    head: str = "ALERT · {company}"
    remedy: str = "→ {who_acts}"
    platform: str = "the platform"
    unnamed: str = "this company"
    unknown: str = "(unrecognised condition)"


class AlertTexts:
    """The message a person reads: the conditions' table, the frames, and what the platform is called.

    Simple words in the reader's language: what happened, then the remedy. It carries no event name, no
    internal id and no ``detail``: those are for the log line. A company whose name is not known is
    "this company" and never its id. ``max_chars`` is the carrier's own limit unless a shorter one is
    given."""

    def __init__(self, conditions: "Mapping[str, Condition]", *, deployment_id: str,
                 frames: "Optional[Mapping[str, AlertFrame]]" = None, default_language: str = "en",
                 max_chars: int = 4096) -> None:
        if not deployment_id:
            raise ValueError("deployment_id: the id an alert about the deployment is filed under")
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
            raise ValueError("max_chars: a whole number of at least 1")
        self.conditions = dict(conditions)
        self.deployment_id = deployment_id
        self.default_language = default_language
        self.max_chars = max_chars
        self._frames = dict(frames or {"en": AlertFrame()})

    def of_the_deployment(self, alert: Alert) -> bool:
        """Is this alert about the deployment, and not about one company?"""
        tenant = alert.tenant_id.strip()
        return not tenant or tenant == self.deployment_id

    def render(self, alert: Alert, language: str = "", *, tenant_name: str = "") -> str:
        """Pure: the language and the name are resolved by whoever delivers."""
        frame = pick(self._frames, language, self.default_language)
        company = (frame.platform if self.of_the_deployment(alert) else tenant_name or frame.unnamed)
        lines = [fill(frame.head, company=company)]
        condition = self.conditions.get(alert.kind)
        if condition is None:
            lines.append(frame.unknown)
        else:
            lines += [condition.what_in(language),
                      fill(frame.remedy, who_acts=condition.who_acts_in(language))]
        return "\n".join(lines)[:self.max_chars]


# ── who writes it down, who carries it ──────────────────────────────────────────────────────
@runtime_checkable
class AlertSink(Protocol):
    """Where a raised alert is written down. Best-effort: one that raises is named and skipped."""

    async def record(self, alert: Alert) -> None: ...


@runtime_checkable
class AlertDelivery(Protocol):
    """What may carry an alert to a person.

    ``True`` means the CARRIER accepted it, which is not a person having read it: nothing built on this
    may report that somebody was notified. Anything else means it did not go out. An implementation
    must not raise."""

    async def deliver(self, alert: Alert) -> bool: ...


class LoggingAlertSink:
    """One structured WARNING per alert, with the remedy in ``language``. Never durable. The company
    goes as the ``digest`` the host passes, and is left out without one."""

    def __init__(self, conditions: "Mapping[str, Condition]", *, digest: "Optional[Digest]" = None,
                 logger: "Optional[logging.Logger]" = None, language: str = "en") -> None:
        self._conditions = conditions
        self._digest = digest
        self._log = logger or log
        self._language = language

    async def record(self, alert: Alert) -> None:
        condition = self._conditions.get(alert.kind)
        self._log.warning("event=ops_alert kind=%s tenant=%s detail=%s — %s", alert.kind,
                          shown(self._digest, alert.tenant_id), alert.detail,
                          condition.who_acts_in(self._language) if condition is not None else "")


class AuditAlertSink:
    """The durable sink, over an :class:`~cogno_observability.audit.AuditStore`. The kind is in the
    ACTION (``<prefix><kind>``), so a histogram by action answers "which outage, how often"."""

    def __init__(self, audit: Any, *, actor: str, prefix: str = "alert.") -> None:
        self._audit, self._actor, self._prefix = audit, actor, prefix

    async def record(self, alert: Alert) -> None:
        await self._audit.record(AuditEvent(
            tenant_id=alert.tenant_id, action=f"{self._prefix}{alert.kind}", actor=self._actor,
            target=alert.kind, detail=alert.detail, created_at=alert.created_at))


class Alerts:
    """Raise an alert, at most once per ``(kind, tenant)`` per ``cooldown_s``, into ``sinks`` and then
    to the two deliveries.

    * ``delivery`` is the DEPLOYMENT's pager and has two locks: the object, and ``armed``, asked at each
      alert. It leaves only when ``armed()`` answers ``True`` itself. An object without that answer is a
      deployment that thinks it alerts somebody and does not, so it is said;
    * ``operator_delivery`` reaches the person a tenant named for its own alerts. It has no lock here:
      a tenant that named somebody has decided;
    * ``on_undelivered(alert)`` is told when the pager did not take an alert, for the host that counts
      how often its own pager failed.

    ``now`` is monotonic: a clock that steps neither repeats an alert nor silences one for ever."""

    def __init__(self, conditions: "Mapping[str, Condition]", *, deployment_id: str, cooldown_s: float,
                 sinks: "Sequence[AlertSink]" = (), delivery: "Optional[AlertDelivery]" = None,
                 armed: "Optional[Callable[[], bool]]" = None,
                 operator_delivery: "Optional[AlertDelivery]" = None,
                 on_undelivered: "Optional[Callable[[Alert], None]]" = None,
                 now: "Optional[Callable[[], float]]" = None, verbatim_detail: bool = False) -> None:
        if not deployment_id:
            raise ValueError("deployment_id: the id an alert about the deployment is filed under")
        self._conditions = conditions
        self.deployment_id = deployment_id
        self._cooldown = positive_seconds("cooldown_s", cooldown_s)
        self._sinks = tuple(sinks)
        self._delivery, self._armed, self._operator = delivery, armed, operator_delivery
        self._on_undelivered = on_undelivered
        self._now = now or time.monotonic
        self._verbatim = verbatim_detail is True
        self._last: "dict[tuple[str, str], float]" = {}
        #: How many alerts the latch swallowed.
        self.suppressed = 0

    def _due(self, key: "tuple[str, str]") -> bool:
        last = self._last.get(key)
        return last is None or (self._now() - last) >= self._cooldown

    async def raise_alert(self, kind: str, *, tenant_id: str, detail: str = "") -> bool:
        """Was ``kind`` RAISED? ``False`` is "inside the cooldown". Never raises.

        ``tenant_id`` is required: an alert is about one company or about the deployment, and the caller
        says which. An empty id is the deployment. A kind no table declares is raised all the same, and
        said: losing the signal is the failure this exists to remove."""
        try:
            name = kind if kind in self._conditions else kind_name(kind)
            if kind not in self._conditions:
                log.warning("event=ops_alert_undeclared kind=%s — raised, but no table declares it",
                            name)
            alert = Alert(kind=name, detail=detail if self._verbatim else clean_value(detail),
                          tenant_id=tenant_id or self.deployment_id)
            key = (alert.kind, alert.tenant_id)
            if not self._due(key):
                self.suppressed += 1
                return False
            self._last = {k: at for k, at in self._last.items() if not self._due(k)}
            self._last[key] = self._now()
            for sink in self._sinks:
                try:
                    await sink.record(alert)
                except Exception as exc:  # noqa: BLE001 — an alert is never a second outage
                    log.warning("event=ops_alert_sink_failed kind=%s error=%s", alert.kind,
                                error_class(exc))
            await self._page(alert)
            await self._tell_operator(alert)
            return True
        except Exception as exc:  # noqa: BLE001 — see the docstring
            log.warning("event=ops_alert_failed kind=%s error=%s", kind_name(kind), error_class(exc))
            return False

    async def _tell_operator(self, alert: Alert) -> None:
        """After the sinks, because the record comes before anything leaves, and inside the latch."""
        if self._operator is None:
            return
        try:
            await self._operator.deliver(alert)
        except Exception as exc:  # noqa: BLE001 — one outage must never become two
            log.warning("event=ops_alert_operator_delivery_failed kind=%s error=%s", alert.kind,
                        error_class(exc))

    async def _page(self, alert: Alert) -> None:
        if self._delivery is None:
            return
        if self._armed is None or self._armed() is not True:
            log.warning("event=ops_alert_delivery_disabled kind=%s — a transport is wired and its "
                        "switch is off; the alert stayed inside the machine", alert.kind)
            return
        try:
            accepted = await self._delivery.deliver(alert) is True
        except Exception as exc:  # noqa: BLE001 — a foreign transport; the one here never raises
            log.warning("event=ops_alert_delivery_failed kind=%s error=%s", alert.kind,
                        error_class(exc))
            accepted = False
        if not accepted and self._on_undelivered is not None:
            self._on_undelivered(alert)


async def raise_if_wired(alerts: Any, kind: str, *, tenant_id: str, detail: str = "") -> bool:
    """``alerts.raise_alert(...)``, tolerating ``None`` and an object without the method: the callers
    are failure handlers, where the one thing that must not happen is a second exception."""
    call = getattr(alerts, "raise_alert", None)
    if call is None:
        return False
    try:
        return await call(kind, detail=detail, tenant_id=tenant_id) is True
    except Exception as exc:  # noqa: BLE001 — an alert never breaks what it reports on
        log.warning("event=ops_alert_seam_failed kind=%s error=%s", kind_name(kind), error_class(exc))
        return False


def build_transport(build: "Callable[[], Optional[AlertDelivery]]",
                    armed: "Callable[[], bool]") -> "Optional[AlertDelivery]":
    """The transport a deployment configured, or ``None``. Never raises: a pager must not be the reason
    a process did not start.

    It says, once and at the only moment that knows both facts, which of the four states this is. A
    transport with its switch off and a switch with no transport are both somebody who believes they
    configured a pager."""
    try:
        on = armed() is True
        delivery = build()
    except Exception as exc:  # noqa: BLE001 — see the docstring
        log.warning("event=ops_alert_transport_build_failed error=%s — alerts stay inside the machine",
                    error_class(exc))
        return None
    if delivery is not None and on:
        log.info("event=ops_alert_outward_armed transport=%s — an alert CAN reach a person",
                 type(delivery).__name__)
    elif delivery is not None:
        log.warning("event=ops_alert_outward_wired_but_disabled transport=%s — its switch is off; every "
                    "alert stays inside the machine", type(delivery).__name__)
    elif on:
        log.warning("event=ops_alert_outward_enabled_but_unconfigured — the switch is on and there is "
                    "no transport; every alert stays inside the machine")
    return delivery
