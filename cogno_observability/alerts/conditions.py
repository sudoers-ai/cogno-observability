"""A condition the system must SAY OUT LOUD: its declaration, its dedupe and its one emission point.

A process knows things a log line carries badly: a provider refused for money, a send failed at the
one door every send goes through, a public address stopped answering. A line is truncated on the next
restart and read by whoever happens to look. :meth:`Alerts.raise_alert` writes the condition down in
every sink and offers it to whoever may carry it to a person. It decides nothing about the work in
progress, holds it for a bounded time only, and never raises: every caller is already inside a failure
handler.

**The conditions are the deployment's.** A table of :class:`Condition` is passed in: what happened,
who has to act, and in which languages. An alert whose remedy nobody wrote down is a notification. A
condition with several causes may have a remedy for each (:attr:`Condition.by_reason`), and the alert then
tells the one of the reason that fired.

**An alert is about somebody.** ``tenant_id`` is one company, or the id the deployment reserved for
itself (``deployment_id``). An empty or blank one is a caller that does not know, and it is refused and
said: read as the deployment, it would reach people that company never named.

**The dedupe is a latch**, keyed by ``(kind, tenant)``: a wedged provider fails every turn, and one
tenant's dead channel must not silence another's. It is local to the process. What it swallows is
counted (:attr:`Alerts.suppressed`).

**What travels.** ``Alert.detail`` is EVIDENCE: the words its condition declares (:attr:`Condition.words`) and
the whole numbers they name. Anything else, a password, a telephone number or a message a person wrote, is
replaced by one fixed word when the alert is built (:func:`~cogno_observability.alerts.redaction.evidence`), and a
kind no table declares travels as a digest of its name.

``verbatim_detail=True`` is DANGEROUS and off. It keeps the caller's text as it came, without a bot
token and on one line: whatever a provider or a person wrote then reaches the log and the audit trail,
and stays there. It is for a deployment whose every caller passes a closed word already, and only
``True`` itself turns it on.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import re
import time
from dataclasses import InitVar, dataclass, field
from typing import (Any, Callable, Collection, List, Mapping, Optional, Protocol, Sequence, Tuple,
                    runtime_checkable)

from cogno_observability.access_log import Digest
from cogno_observability.alerts.bounded import attempt
from cogno_observability.alerts.grouped import HELD, OneOfMany
from cogno_observability.alerts.redaction import (UNDECLARED, declared_name, declared_words, evidence,
                                                  flat, one_line)
from cogno_observability.audit import AuditEvent
from cogno_observability.exc_log import error_class

__all__ = ["Alert", "AlertDelivery", "AlertFrame", "AlertSink", "AlertTexts", "Alerts",
           "AuditAlertSink", "Condition", "LoggingAlertSink", "build_transport", "fill", "group_of",
           "kind_name", "of_the_deployment", "pick", "plain_hook", "positive_seconds", "raise_if_wired",
           "reserved_id", "shown"]

log = logging.getLogger(__name__)

_KIND = re.compile(r"[^a-z0-9_]+")
_FIELD = re.compile(r"\{([a-z_]+)\}")
#: The name the evidence gives its reasons under, and how they are written there.
_REASON = "error"
_REASONS = re.compile(rf"(?:^|\s){_REASON}=(\S+)")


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


def plain_hook(name: str, hook: Any) -> Any:
    """``hook``, which is called and never awaited. One declared ``async def`` would never run, and nobody
    would be told, so it is refused (a ``TypeError``): a function, a method, an object or a ``partial`` of one."""
    call = hook
    while isinstance(call, functools.partial):
        call = call.func
    for one in (call, getattr(type(call), "__call__", None)):
        if inspect.iscoroutinefunction(one) or inspect.isasyncgenfunction(one):
            raise TypeError(f"{name}: a plain function, because it is called and not awaited; one declared "
                            "`async def` would never run")
    return hook


def reserved_id(deployment_id: Any) -> str:
    """The id an alert about the deployment itself is filed under. A blank one is refused: every alert
    without a company would then be the deployment's."""
    found = str(deployment_id or "").strip()
    if not found:
        raise ValueError("deployment_id: the id an alert about the deployment is filed under")
    return found


def shown(digest: "Optional[Digest]", value: str) -> str:
    """An identifier as a log line may carry it: the digest the host passes, ``-`` without one."""
    if digest is None or not value:
        return "-"
    try:
        return flat(str(digest(value)))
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
    names the places that raise it: a condition nobody detects is a wish, and is refused. ``words`` is
    the whole vocabulary of its evidence (``("queued", "state", "stuck")`` for ``queued=3 state=stuck``);
    without one an alert of this kind carries one small number at most.

    ``by_reason`` is ``{reason: {language: text}}``, for a condition with several causes and a remedy for
    each. An alert names its reasons in its evidence, ``error=<reason>`` or ``error=<reason>,<reason>``, and
    tells the remedy of each one that is declared here, in that order; when there is none it tells
    ``who_acts``. A reason is a word of the evidence and need not be repeated in ``words``. One that is not
    written like a word, or that has no text, is refused."""

    kind: str
    what: "Mapping[str, str]"
    who_acts: "Mapping[str, str]"
    detected_at: "Tuple[str, ...]"
    default_language: str = "en"
    words: "Collection[str]" = ()
    by_reason: "Mapping[str, Mapping[str, str]]" = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "by_reason", _remedies(self.by_reason))
        reasons = (_REASON, *self.by_reason) if self.by_reason else ()
        object.__setattr__(self, "words", declared_words(self.words) | declared_words(reasons))
        if not self.detected_at:
            raise ValueError("a condition nobody detects is a wish")
        if self.kind != kind_name(self.kind):
            raise ValueError("a condition's kind is written with a-z, 0-9 and _ (40 at most)")

    def what_in(self, language: str) -> str:
        return str(pick(self.what, language, self.default_language))

    def who_acts_in(self, language: str) -> str:
        return str(pick(self.who_acts, language, self.default_language))

    def remedies_in(self, language: str, detail: str = "") -> "List[str]":
        """What to do, for an alert with this evidence: the text of each reason that ``detail`` names and
        ``by_reason`` declares, each once, or ``who_acts``. Never empty, and nothing of ``detail`` is in it."""
        told = dict.fromkeys(str(pick(self.by_reason[reason], language, self.default_language))
                             for reason in _reasons_of(detail) if reason in self.by_reason)
        return list(told) or [self.who_acts_in(language)]

    def unknown_reason(self, detail: str = "") -> str:
        """Why an alert with this evidence lacks a remedy of its own: ``missing`` when it names no reason,
        ``undeclared`` when it names one that ``by_reason`` has not. ``""`` when it lacks none, and for a
        condition that has one remedy whatever the reason."""
        reasons = _reasons_of(detail)
        if not self.by_reason or (reasons and all(reason in self.by_reason for reason in reasons)):
            return ""
        return UNDECLARED if reasons else "missing"


def _remedies(by_reason: Any) -> "Mapping[str, Mapping[str, str]]":
    """``by_reason``, checked and copied: what was declared is what is told."""
    if not isinstance(by_reason, Mapping) or UNDECLARED in by_reason or not all(
            isinstance(texts, Mapping) and any(texts.values()) for texts in by_reason.values()):
        raise ValueError("by_reason: {reason: {language: text}}, with a text for each reason, and no "
                         f"reason named {UNDECLARED!r}")
    return {reason: dict(texts) for reason, texts in by_reason.items()}


def _reasons_of(detail: Any) -> "List[str]":
    """The reasons an evidence names. Total."""
    found = _REASONS.search(detail) if issubclass(type(detail), str) else None
    return [reason for reason in found[1].split(",") if reason] if found else []


@dataclass(frozen=True)
class Alert:
    """One raised alert. ``tenant_id`` is the company it is about, or the deployment's own id, exactly as
    it was given: an id is not a secret, and one changed because it looks like a token would be another
    company's. Neither of the two other texts keeps a bot token or a control character, whoever builds it.

    ``detail`` keeps ``words``, the vocabulary of the condition, and the numbers they name;
    ``verbatim_detail=True`` is DANGEROUS and keeps any text (see the module)."""

    kind: str
    detail: str = ""
    tenant_id: str = ""
    created_at: float = field(default_factory=time.time)
    words: InitVar[Collection[str]] = ()
    verbatim_detail: InitVar[bool] = False

    def __post_init__(self, words: "Collection[str]", verbatim_detail: bool) -> None:
        if verbatim_detail is not True:
            object.__setattr__(self, "detail", evidence(self.detail, declared_words(words)))
        for name in ("kind", "detail"):
            object.__setattr__(self, name, one_line(getattr(self, name)))
        object.__setattr__(self, "tenant_id", str(self.tenant_id or ""))


@dataclass(frozen=True)
class AlertFrame:
    """The words around a condition, in one language. ``companies`` heads a message that stands for every
    company of its condition (the pager's), and ``unnamed`` one about a single company with no name."""

    head: str = "ALERT · {company}"
    remedy: str = "→ {who_acts}"
    platform: str = "the platform"
    unnamed: str = "this company"
    unknown: str = "(unrecognised condition)"
    companies: str = "one or more companies"


class AlertTexts:
    """The message a person reads: the conditions' table, the frames, and what the platform is called.

    Simple words in the reader's language: what happened, then the remedy, or one line for each reason that
    has its own (``Condition.by_reason``). It carries no event name, no internal id and no ``detail``, which
    only chooses the remedies: those are for the log line. A company whose name is not known is
    "this company" and never its id, and a message for several is about "one or more companies".
    ``max_chars`` is the carrier's own limit unless a shorter one is given."""

    def __init__(self, conditions: "Mapping[str, Condition]", *, deployment_id: str,
                 frames: "Optional[Mapping[str, AlertFrame]]" = None, default_language: str = "en",
                 max_chars: int = 4096) -> None:
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
            raise ValueError("max_chars: a whole number of at least 1")
        self.conditions = dict(conditions)
        self.deployment_id = reserved_id(deployment_id)
        self.default_language = default_language
        self.max_chars = max_chars
        self._frames = dict(frames or {"en": AlertFrame()})

    def of_the_deployment(self, alert: Alert) -> bool:
        return of_the_deployment(alert, self.deployment_id)

    def group_of(self, alert: Alert) -> "Tuple[bool, str]":
        """:func:`group_of`, for the table and the deployment of these texts."""
        return group_of(alert, self.conditions, self.deployment_id)

    def kind_of(self, alert: Any) -> str:
        """The kind of ``alert`` as a line, a row or a key may carry it: a declared one, or a digest.
        Total."""
        return declared_name(getattr(alert, "kind", ""), self.conditions)

    def render(self, alert: Alert, language: str = "", *, tenant_name: str = "",
               shared: bool = False) -> str:
        """Pure: the language and the name are resolved by whoever delivers. ``shared`` is a message that
        stands for the alerts of other companies too: it names none, and says so."""
        frame = pick(self._frames, language, self.default_language)
        company = (frame.platform if self.of_the_deployment(alert) else frame.companies if shared
                   else tenant_name or frame.unnamed)
        lines = [fill(frame.head, company=company)]
        condition = self.conditions.get(alert.kind)
        if condition is None:
            lines.append(frame.unknown)
        else:
            lines.append(condition.what_in(language))
            lines += [fill(frame.remedy, who_acts=remedy)
                      for remedy in condition.remedies_in(language, getattr(alert, "detail", ""))]
        return "\n".join(lines)[:self.max_chars]


def of_the_deployment(alert: Alert, deployment_id: str) -> bool:
    """Is this alert about the deployment, and not about one company? Only its own id says so."""
    return alert.tenant_id.strip() == deployment_id


def group_of(alert: Alert, conditions: "Mapping[str, Condition]", deployment_id: str) -> "Tuple[bool, str]":
    """What makes two alerts one page: the condition, and whether it is the deployment's or a company's.

    The companies are one group, because one page says it for all of them, and says that it does. The
    deployment is another: "a company lost its provider" is not "the platform did". The kinds no table
    declares are one, because their message is the same one."""
    return (of_the_deployment(alert, deployment_id),
            alert.kind if alert.kind in conditions else UNDECLARED)


# ── who writes it down, who carries it ──────────────────────────────────────────────────────
@runtime_checkable
class AlertSink(Protocol):
    """Where a raised alert is written down. Best-effort: one that raises, or does not answer in its
    time, is named and skipped."""

    async def record(self, alert: Alert) -> None: ...


@runtime_checkable
class AlertDelivery(Protocol):
    """What may carry an alert to a person.

    ``True`` means the CARRIER accepted it, which is not a person having read it: nothing built on this
    may report that somebody was notified.
    :data:`~cogno_observability.alerts.grouped.HELD` means that another message had said the same thing.
    Anything else means it did not go out. An implementation must not raise."""

    async def deliver(self, alert: Alert) -> int: ...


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
        self._log.warning("event=ops_alert kind=%s tenant=%s detail=%s — %s",
                          declared_name(alert.kind, self._conditions),
                          shown(self._digest, alert.tenant_id), alert.detail,
                          " ".join(condition.remedies_in(self._language, alert.detail))
                          if condition is not None else "")


class AuditAlertSink:
    """The durable sink, over an :class:`~cogno_observability.audit.AuditStore`. The kind is in the
    ACTION (``<prefix><kind>``), so a histogram by action answers "which outage, how often". It is
    written as the alert has it: :class:`Alerts` has already replaced one that no table declares."""

    def __init__(self, audit: Any, *, actor: str, prefix: str = "alert.") -> None:
        self._audit, self._actor, self._prefix = audit, actor, prefix

    async def record(self, alert: Alert) -> None:
        if not alert.tenant_id.strip():
            raise ValueError("an alert about nobody is not filed")
        await self._audit.record(AuditEvent(
            tenant_id=alert.tenant_id, action=f"{self._prefix}{alert.kind}", actor=self._actor,
            target=alert.kind, detail=alert.detail, created_at=alert.created_at))


class _Pages:
    """The pages of one condition that are out at the same moment: how many there were, how many have not
    come back, and whether one said it."""

    __slots__ = ("all", "out", "said")

    def __init__(self) -> None:
        self.all, self.out, self.said = 0, 0, False


class Alerts:
    """Raise an alert, at most once per ``(kind, tenant)`` per ``cooldown_s``, into ``sinks`` and then
    to the two deliveries.

    * ``delivery`` is the DEPLOYMENT's pager and has two locks: the object, and ``armed``, asked at each
      alert. It leaves only when ``armed()`` answers ``True`` itself. An object without that answer is a
      deployment that thinks it alerts somebody and does not, so it is said;
    * ``operator_delivery`` reaches the person a tenant named for its own alerts. It has no lock here:
      a tenant that named somebody has decided. The kinds no table declares have one message between them,
      so a company is told it once per ``cooldown_s``, and each one held is a line with how many there were;
    * ``on_undelivered(alert, how_many)`` is told when the pager took no page of a condition, for the host
      that counts how often its own pager failed. The alerts of one condition that were out at the same
      moment are one call, with how many they were, and one the pager HELD, because a page had said it, is
      no failure. It is called and not awaited, like ``armed``: one declared ``async def`` is refused here;
    * ``within_s`` is the most a caller waits, whatever hangs: half of it for the sinks, which are written
      together, then half for the two deliveries, which leave together. Each destination has its own
      time and its own ending, so one that hangs or breaks neither delays nor silences another. It is
      told to stop, and named. A caller that is cancelled leaves at once, and the alert is still written and
      told, within the same time.

    ``now`` is monotonic: a clock that steps neither repeats an alert nor silences one for ever.
    ``verbatim_detail=True`` is DANGEROUS: free text then reaches every sink (see the module)."""

    def __init__(self, conditions: "Mapping[str, Condition]", *, deployment_id: str, cooldown_s: float,
                 sinks: "Sequence[AlertSink]" = (), delivery: "Optional[AlertDelivery]" = None,
                 armed: "Optional[Callable[[], bool]]" = None,
                 operator_delivery: "Optional[AlertDelivery]" = None,
                 on_undelivered: "Optional[Callable[[Alert, int], None]]" = None,
                 now: "Optional[Callable[[], float]]" = None, verbatim_detail: bool = False,
                 within_s: float = 10.0) -> None:
        self._conditions = conditions
        #: What a caller passes as ``tenant_id`` for a condition of the deployment itself.
        self.deployment_id = reserved_id(deployment_id)
        self._cooldown = positive_seconds("cooldown_s", cooldown_s)
        self._each_s = positive_seconds("within_s", within_s) / 2
        self._sinks = tuple(sinks)
        self._delivery, self._operator = delivery, operator_delivery
        self._armed = plain_hook("armed", armed)
        self._on_undelivered = plain_hook("on_undelivered", on_undelivered)
        self._now = now or time.monotonic
        self._verbatim = verbatim_detail is True
        self._last: "dict[tuple[str, str], float]" = {}
        self._pages: "dict[tuple[bool, str], _Pages]" = {}
        self._carried: "set[asyncio.Future[bool]]" = set()
        self._unnamed = OneOfMany(self._cooldown, self._each_s, self._now)
        #: How many alerts the latch swallowed.
        self.suppressed = 0

    @property
    def conditions(self) -> "Mapping[str, Condition]":
        """The table this alerter was built with."""
        return self._conditions

    def _due(self, key: "tuple[str, str]") -> bool:
        last = self._last.get(key)
        return last is None or (self._now() - last) >= self._cooldown

    async def raise_alert(self, kind: str, *, tenant_id: str, detail: str = "") -> bool:
        """Was ``kind`` RAISED? ``False`` is "inside the cooldown". Never raises.

        ``tenant_id`` is required: an alert is about one company or about the deployment, and the caller
        says which. An empty or blank one is REFUSED, with a line: nothing is written or sent under
        nobody's name. ``detail`` keeps the condition's own words and the numbers they name. A reason with no
        remedy in ``Condition.by_reason`` is said, and the condition's own remedy is told when none has one. A
        kind no table declares is raised all the same, under a digest of its name, and said: losing the signal
        is the failure this exists to remove."""
        try:
            condition = self._conditions.get(kind)
            name, tenant = declared_name(kind, self._conditions), str(tenant_id or "").strip()
            if not tenant:
                log.warning("event=ops_alert_refused kind=%s reason=no_company — an alert is about one "
                            "company, or about the deployment under its own id", name)
                return False
            if condition is None:
                log.warning("event=ops_alert_undeclared kind=%s — raised, but no table declares it",
                            name)
            alert = Alert(kind=name, detail=detail, tenant_id=tenant,
                          words=condition.words if condition is not None else (),
                          verbatim_detail=self._verbatim)
            key = (alert.kind, alert.tenant_id)
            if not self._due(key):
                self.suppressed += 1
                return False
            self._last = {k: at for k, at in self._last.items() if not self._due(k)}
            self._last[key] = self._now()
            unknown = condition.unknown_reason(alert.detail) if condition is not None else ""
            if unknown:
                log.warning("event=ops_alert_reason_unknown kind=%s reason=%s — it has no remedy of its "
                            "own in the table", name, unknown)
            if not self._sinks and self._delivery is None and self._operator is None:
                log.warning("event=ops_alert_unheard kind=%s — no sink and no delivery is wired: this "
                            "line is all there is of it", name)
            carried = asyncio.ensure_future(self._carry(alert))
            self._carried.add(carried)             # a task nobody holds can be collected while it runs
            carried.add_done_callback(self._carried.discard)
            return await asyncio.shield(carried)
        except Exception as exc:  # noqa: BLE001 — see the docstring
            log.warning("event=ops_alert_failed kind=%s error=%s",
                        declared_name(kind, self._conditions), error_class(exc))
            return False

    async def _carry(self, alert: Alert) -> bool:
        """Write it down, then tell. In a task of its own: the latch is already closed, so an alert that ended
        with its caller would be told to nobody until the next ``cooldown_s``. Only the end of the loop cuts it,
        and that is said."""
        try:
            await asyncio.gather(*(self._record(sink, alert) for sink in self._sinks))
            await asyncio.gather(self._page(alert), self._tell_operator(alert))
            return True
        except BaseException as exc:  # noqa: BLE001 — nobody may be waiting to be told
            log.warning("event=ops_alert_failed kind=%s error=%s", alert.kind, error_class(exc))
            if not isinstance(exc, Exception):
                raise
            return False

    async def _record(self, sink: AlertSink, alert: Alert) -> None:
        _, error = await attempt(lambda: sink.record(alert), self._each_s)
        if error is not None:                      # an alert is never a second outage
            log.warning("event=ops_alert_sink_failed kind=%s error=%s", alert.kind, error_class(error))

    async def _tell_operator(self, alert: Alert) -> None:
        """After the sinks, because the record comes before anything leaves, and inside the latch."""
        operator = self._operator
        if operator is None:
            return

        async def tell() -> Any:
            return await operator.deliver(alert)
        unnamed = alert.kind not in self._conditions
        answer, error = await attempt(
            (lambda: self._unnamed.send(alert.tenant_id, tell)) if unnamed else tell, self._each_s)
        if unnamed and answer is HELD:
            log.warning("event=ops_alert_operator_held kind=%s held=%s — the same message had just been "
                        "taken for this company", alert.kind, self._unnamed.held)
        if error is not None:                      # one outage must never become two
            log.warning("event=ops_alert_operator_delivery_failed kind=%s error=%s", alert.kind,
                        error_class(error))

    def _may_page(self, alert: Alert) -> bool:
        """Did the switch say ``True`` itself? One that raises did not."""
        try:
            on = self._armed is not None and self._armed() is True
        except Exception as exc:  # noqa: BLE001 — a switch that cannot be read is off, and is said
            log.warning("event=ops_alert_switch_unreadable kind=%s error=%s — read as off; the alert "
                        "stayed inside the machine", alert.kind, error_class(exc))
            return False
        if not on:
            log.warning("event=ops_alert_delivery_disabled kind=%s — a transport is wired and its "
                        "switch is off; the alert stayed inside the machine", alert.kind)
        return on

    async def _page(self, alert: Alert) -> None:
        pager = self._delivery
        if pager is None or not self._may_page(alert):
            return
        group, answer = group_of(alert, self._conditions, self.deployment_id), None
        pages = self._pages.setdefault(group, _Pages())
        pages.all, pages.out = pages.all + 1, pages.out + 1
        try:
            answer, error = await attempt(lambda: pager.deliver(alert), self._each_s)
            if error is not None:                  # a foreign transport, or one that hangs
                log.warning("event=ops_alert_delivery_failed kind=%s error=%s", alert.kind,
                            error_class(error))
        finally:                                   # a page the end of the loop cut was not taken either
            pages.out -= 1
            pages.said |= answer is True or answer is HELD
            if not pages.out:
                del self._pages[group]
                self._tell_undelivered(alert, pages)

    def _tell_undelivered(self, alert: Alert, pages: _Pages) -> None:
        """The last page of a condition came back: did none of them say it?"""
        if pages.said or self._on_undelivered is None:
            return
        try:
            self._on_undelivered(alert, pages.all)
        except Exception as exc:  # noqa: BLE001 — the host's counter is not the alert's business
            log.warning("event=ops_alert_hook_failed kind=%s error=%s", alert.kind, error_class(exc))


async def raise_if_wired(alerts: Any, kind: str, *, tenant_id: str, detail: str = "") -> bool:
    """``alerts.raise_alert(...)``, tolerating ``None`` and an object without the method: the callers
    are failure handlers, where the one thing that must not happen is a second exception. When it raises, the
    line names a ``kind`` that ``alerts.conditions`` declares, and any other by the digest of its name."""
    try:
        call = getattr(alerts, "raise_alert", None)
        if call is None:
            return False
        return await call(kind, detail=detail, tenant_id=tenant_id) is True
    except Exception as exc:  # noqa: BLE001 — an alert never breaks what it reports on
        log.warning("event=ops_alert_seam_failed kind=%s error=%s", _declared_kind(alerts, kind),
                    error_class(exc))
        return False


def _declared_kind(alerts: Any, kind: Any) -> str:
    """``kind`` as a line may carry it, whatever ``alerts`` is. Total: an alerter that shows no table declared
    nothing."""
    try:
        table = alerts.conditions
    except Exception:  # noqa: BLE001 — it is asked only because the alerter already failed
        table = None
    return declared_name(kind, table if isinstance(table, Mapping) else ())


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
