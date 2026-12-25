"""What a host emits: one stamped, timed log line format, and one structured event per turn.

Across the stack the rule is **libs emit, host configures**: a library calls
``logging.getLogger("<package>.<module>")`` with ``key=value`` messages and creates no handler. This
module is the host's side of that contract, ready to use:

* :func:`configure_logging` attaches one handler to the **real root logger** (so the request-context
  filter stamps *every* record, whatever its logger name) with a text or JSON formatter, and sets
  levels **per package**: the cogno libraries are sibling roots (``cogno_anima``,
  ``cogno_synapse``…), with no shared parent.
* :class:`RequestContextFilter` puts the current ``tenant`` / ``identity`` / ``channel`` on each
  record, from contextvars; :func:`bind_request` sets them for the duration of a turn, with the
  identity as a DIGEST and never in clear.

The **metrics seam** (:class:`MetricsSink` + :class:`TurnEvent`) is the light, infra-agnostic seam
every backend hangs off: the host emits one event per turn (route, stop reason, tokens, latency) to
an injected sink. :class:`NullMetricsSink` is the default, :class:`LoggingMetricsSink` writes one
line, :class:`~cogno_observability.PrometheusMetricsSink` and
:class:`~cogno_observability.OTelTraceSink` read the same event, and :class:`FanOutMetricsSink`
composes several. Metadata only: the event has no field for what anybody said.

**Parameters.** The digest of an identifier (:data:`~cogno_observability.access_log.Digest`), the
level and the format are the caller's. This module reads no environment. The JSON output is
stdlib-only.
"""

from __future__ import annotations

import contextvars
import json
import logging
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Protocol, runtime_checkable

from cogno_observability.access_log import (Digest, ensure_access_log_redaction,
                                            install_http_client_redaction,
                                            install_memory_library_redaction)

__all__ = ["DEPLOYMENT_PACKAGE_LEVELS", "FanOutMetricsSink", "LoggingMetricsSink", "MetricsSink",
           "NullMetricsSink", "RequestContextFilter", "StageSample", "TEXT_FORMAT",
           "TIMESTAMP_FORMAT", "ToolSample", "TurnEvent", "bind_request", "channel_var",
           "configure_logging", "configure_process_logging", "identity_var", "parse_level",
           "tenant_var", "turn_event_dict"]

# ── the request context, stamped onto every record ───────────────────────────────────────────
tenant_var: contextvars.ContextVar[str] = contextvars.ContextVar("tenant", default="SYSTEM")
identity_var: contextvars.ContextVar[str] = contextvars.ContextVar("identity", default="offline")
channel_var: contextvars.ContextVar[str] = contextvars.ContextVar("channel", default="cli")

_CTX_FIELDS = ("tenant", "identity", "channel")


class RequestContextFilter(logging.Filter):
    """Stamp the current request's tenant/identity/channel onto each record (for tracing)."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.tenant = tenant_var.get()
        record.identity = identity_var.get()
        record.channel = channel_var.get()
        return True


#: The ONE timestamp shape, shared by both formats. It carries the UTC OFFSET on purpose: a store
#: often keeps UTC while a log is written in local time, and a reader must never have to know which
#: clock wrote the line.
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S%z"

#: The text format. ``asctime`` comes FIRST: a line has to answer "when" and "which delivery" at
#: once, because nothing joins two lines that answer one each.
TEXT_FORMAT = ("%(asctime)s [%(levelname)-5s] [%(tenant)s:%(identity)s] [%(channel)s] "
               "[%(name)s] %(message)s")


class _JsonFormatter(logging.Formatter):
    """Minimal stdlib JSON formatter — one object per line (Loki/ELK/Datadog friendly)."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": self.formatTime(record, TIMESTAMP_FORMAT),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for f in _CTX_FIELDS:
            if hasattr(record, f):
                payload[f] = getattr(record, f)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


#: The attribute that marks this module's own handler on the root, so a second call finds it.
_MARK = "_cogno_observability"


def configure_logging(
    *,
    level: int = logging.INFO,
    fmt: str = "text",
    package_levels: Optional[Mapping[str, int]] = None,
    stream: Optional[object] = None,
    force: bool = False,
    exclusive: bool = False,
    digest: Optional[Digest] = None,
    access_log: bool = True,
) -> logging.Handler:
    """Set up host-side logging: one root handler with the request-context filter and a text or JSON
    formatter, plus optional per-package levels (``{"cogno_synapse": logging.WARNING}``).

    Idempotent: a second call without ``force`` reuses the existing handler. ``fmt`` is ``"text"``
    (human) or ``"json"`` (aggregation). Returns the handler so a host can tweak it.

    It also installs the redactions that hold at ANY level (:mod:`cogno_observability.access_log`):
    the HTTP client's lines carry no path, no query and no header, and the memory library's carry no
    contact and no name. ``digest`` is what the second one writes in place of a scope; without it the
    scope is left out.

    The server's lines, the access one and the WebSocket's, carry no query VALUE. Which values are
    worth reading, and which path segments are secret, is the host's to say, before or after this
    call, with :func:`~cogno_observability.access_log.install_access_log_redaction`; a segment is
    masked by nothing else. ``access_log=False`` leaves the server's loggers alone, for a host that
    configures each of them itself.

    ``exclusive`` drops every OTHER handler already on the root. Some packages call
    ``logging.basicConfig`` at IMPORT (the ``mcp`` SDK installs a ``RichHandler`` that way), and then
    every line is written TWICE, once column-wrapped, which drops exactly the ``key=value`` tail that
    identifies it. It is OFF by default: removing foreign handlers is right for a process that OWNS
    its stderr and wrong inside a test runner, whose capture is a root handler of its own.
    :func:`configure_process_logging` turns it on.
    """
    install_http_client_redaction()
    install_memory_library_redaction(digest)
    if access_log:
        ensure_access_log_redaction()
    root = logging.getLogger()
    existing = next((h for h in root.handlers if getattr(h, _MARK, False)), None)
    if existing is not None and not force:
        root.setLevel(level)
        _apply_package_levels(package_levels)
        return existing
    if existing is not None:
        root.removeHandler(existing)
    if exclusive:
        for foreign in [h for h in root.handlers if not getattr(h, _MARK, False)]:
            root.removeHandler(foreign)

    handler: logging.Handler = logging.StreamHandler(stream)  # type: ignore[arg-type]
    setattr(handler, _MARK, True)
    handler.addFilter(RequestContextFilter())
    handler.setFormatter(_JsonFormatter() if fmt.lower() == "json"
                         else logging.Formatter(TEXT_FORMAT, datefmt=TIMESTAMP_FORMAT))
    root.addHandler(handler)
    root.setLevel(level)
    _apply_package_levels(package_levels)
    return handler


def _apply_package_levels(package_levels: Optional[Mapping[str, int]]) -> None:
    for package, lvl in (package_levels or {}).items():
        logging.getLogger(package).setLevel(lvl)


def parse_level(raw: str) -> int:
    """A level as an operator writes it, a name (``"debug"``) or a number (``"10"``), as the number
    ``logging`` wants. Anything else is ``INFO``."""
    raw = raw.strip()
    # The number first: ``getLevelName`` maps NAMES to numbers, and answers the string "Level 20"
    # for a numeric string.
    try:
        return int(raw)
    except ValueError:
        named = logging.getLevelName(raw.upper())
        return named if isinstance(named, int) else logging.INFO


#: The ceilings a process of the stack starts with: chatty per-request and per-stage INFO lines are
#: kept out, so the log of a deployment stays signal. A host passes its own to change them.
DEPLOYMENT_PACKAGE_LEVELS: Mapping[str, int] = {
    "cogno_synapse": logging.WARNING,   # one generate_done INFO per request
    "cogno_anima": logging.WARNING,     # one INFO per stage boundary
    "mcp": logging.WARNING,             # the SDK's stdio server
    "httpx": logging.WARNING,
}


def configure_process_logging(
    *,
    level: str = "INFO",
    fmt: str = "text",
    digest: Optional[Digest] = None,
    package_levels: Mapping[str, int] = DEPLOYMENT_PACKAGE_LEVELS,
    access_log: bool = True,
) -> logging.Handler:
    """:func:`configure_logging` for a process that owns its stderr: a chat server, or a standalone
    worker. ``level`` and ``fmt`` are the texts an operator wrote (:func:`parse_level`); reading them
    from the environment is the caller's.

    One function and not one per entry point, so every process of a deployment has the same line,
    the same level parsing and the same ceilings."""
    return configure_logging(level=parse_level(level), fmt=fmt, exclusive=True, digest=digest,
                             package_levels=package_levels, access_log=access_log)


class _BoundContext:
    """Context manager that sets the request contextvars and resets them on exit."""

    def __init__(self, tenant: str, identity: str, channel: str) -> None:
        self._vals = (tenant, identity, channel)
        self._tokens: "tuple[Any, ...]" = ()

    def __enter__(self) -> "_BoundContext":
        t, i, c = self._vals
        self._tokens = (tenant_var.set(t), identity_var.set(i), channel_var.set(c))
        return self

    def __exit__(self, *exc: object) -> None:
        tt, ti, tc = self._tokens
        tenant_var.reset(tt)
        identity_var.reset(ti)
        channel_var.reset(tc)


def bind_request(*, digest: Digest, tenant: str = "SYSTEM", identity: str = "",
                 channel: str = "cli") -> _BoundContext:
    """Bind the request context for a turn: every record emitted inside
    ``with bind_request(tenant=…, identity=…, digest=…):`` is stamped, and the vars reset on exit
    (async-safe).

    ``identity`` is the contact's id IN CLEAR, and it is bound as ``digest(identity)``: the field is
    stamped on EVERY line of the turn, and on a phone channel the id is the phone number. ``digest``
    is required for that reason: there is no way to bind an id as it came. An empty id binds
    ``"guest"``; outside every binding the field reads ``"offline"``. This is the field's ONE
    writer."""
    return _BoundContext(tenant or "SYSTEM", digest(identity or "") or "guest", channel or "cli")


# ── the per-turn metrics seam ────────────────────────────────────────────────────────────────
@dataclass
class StageSample:
    """One cognitive stage's cost on a turn: the per-layer breakdown a metrics sink turns into
    ``cogno_stage_duration_seconds{stage}`` / ``cogno_stage_tokens_total{stage,model}``.

    Which backend SERVED the call (a system fingerprint, a dated model name) is deliberately not
    here: those are open-cardinality values that change on their own, and the question they answer
    is about two rows of one turn, which is read in that turn's trace and not in an aggregate."""

    stage: str                   # noumeno | ner | id | ego | superego_voice | …
    model: str = ""              # the backend that ran ("provider:model" or "heuristic")
    tokens_in: int = 0
    tokens_out: int = 0
    embedding_tokens: int = 0
    # The SUBSET of ``tokens_in`` the provider served from its cache, not one more parcel. A sink
    # must NOT add it to its siblings: it is already inside ``tokens_in``. The reading this field
    # exists for is the FRACTION ``cached/in``.
    cached_tokens: int = 0
    elapsed_ms: float = 0.0
    # The provider cost (USD) of the ledger ROWS this stage became, the LLM row and the embedding
    # row, READ off the rows the meter wrote and never priced a second time. ``None`` = there was no
    # row to read, never a measured zero. A sink of per-stage SERIES must not read these: they are
    # per-ROW facts, and the turn's own total is ``TurnEvent.cost_usd``.
    cost_usd: Optional[float] = None
    embedding_cost_usd: Optional[float] = None


@dataclass
class ToolSample:
    """One tool call of the turn, as METADATA only: the unit a trace sink turns into one
    ``execute_tool`` span.

    Deliberately NOT the core's ``ToolExecution``: that record carries the call's ``arguments``, its
    ``result`` and the ``error`` TEXT, and every one of them can hold what the contact said. This DTO
    has no field that could carry them, so no sink downstream can emit them, whatever it reads.
    ``tool``/``ok`` keep the core's names so a reader of both lines them up.

    ``in_catalog`` is the host's confirmation that ``tool`` is one of the persona's tools. The name
    is the one value the MODEL produces, and the contact can steer it, so a trace sink sends it only
    on a strict ``True``.
    """

    tool: str
    ok: bool = True
    in_catalog: bool = False


@dataclass
class TurnEvent:
    """One turn's observable outcome: the unit a host emits for dashboards and alerts.

    Deliberately a **plain DTO** (no ``cogno_anima`` import): the host fills it from the turn's
    context, and a sink reads it without depending on the cognitive types. High-cardinality ids
    (``session_id``/``identity_id``) are for **logs only**, and there as a digest: a Prometheus sink
    must NOT turn them into labels.

    Every field after the first two has a default, so an early exit stays a one-liner. A string
    field is a code out of a closed alphabet or an id, never a sentence. A fact that belongs to one
    product is not here: the host subclasses the event (``@dataclass class Event(TurnEvent): …``).
    Every sink reads by name, and :func:`turn_event_dict` carries the subclass's fields too."""

    tenant_id: str
    session_id: str
    identity_id: str = ""
    route: str = ""              # the ID stage's route (EGO/SUPEREGO/…)
    stop_reason: str = ""        # completed | semantic_cache | quota_exceeded | …
    total_tokens: int = 0
    elapsed_ms: float = 0.0
    cache_hit: bool = False
    blocked: bool = False
    # ── operations ──
    ok: bool = True                          # False on an unhandled exception mid-turn
    error: str = ""                          # the exception's CLASS name when ``ok`` is False
    cost_usd: float = 0.0                    # provider cost of the turn (0 for local models)
    drift_cumulative: float = 0.0            # the turn's cumulative drift
    drift_action: str = ""                   # none | warn | ask_user | self_correct
    tool_calls: int = 0                      # EGO tools executed this turn
    tool_failures: int = 0                   # of those, how many returned ok=False
    correction_count: int = 0                # EGO↔SUPEREGO correction retries
    handoff: bool = False                    # the turn ended in a human handoff
    persona_transfer: bool = False           # the turn started a persona transfer
    target_persona: str = ""                 # the transfer's target persona id
    # ── protection nets (the anti-fabrication layers' per-turn outcome) ──
    grounding_rule: str = ""                 # the backstop rule that rewrote the reply ("" = none)
    grounding_repaired: bool = False
    # A net accused the reply and the operator's own DIRECTIVE declared the claim, so nothing was
    # rewritten. An opening the host starts calls no tool because there is nothing to call. A value
    # that rises here without such an opening behind it is the attribution growing too wide.
    declared_by_directive: bool = False
    # The anti-repeat guard stepped the turn again and the varied answer won. A rising rate points at
    # a model or persona looping on itself upstream.
    repeat_repaired: bool = False
    provenance_refusals: int = 0             # id-provenance refusals inside the EGO loop
    # Failed lookups that a later one superseded, kept from the voice: a COUNT, never what was
    # looked up.
    superseded_miss_suppressed: int = 0
    unverified_claim: bool = False           # the review refused the draft of a no-execution turn
    # WHICH nets acted on this turn, and how often, across every attempt. The booleans above are the
    # outcome of individual nets; this is the counted record of the whole family. ``{}`` = none.
    nets: Dict[str, int] = field(default_factory=dict)
    # WHICH declared EXEMPTIONS kept a net from firing. A firing and a non-firing are counted apart:
    # folding them makes every rate over either meaningless. ``{}`` = nothing exempted.
    nets_suppressed: Dict[str, int] = field(default_factory=dict)
    # WHICH ENRICHERS the turn lost and answered without. A net changes what the contact READS; a
    # degradation changes only what the answer was built FROM, so the two are counted apart.
    degraded: Dict[str, int] = field(default_factory=dict)
    # WHY the turn ran on the models it ran on. The default is "we do not know", never a source.
    model_source: str = "unknown"
    # The stages an escalation moved onto a stronger model this turn; ``[]`` = none.
    model_escalated: List[str] = field(default_factory=list)
    # A mutating tool ran successfully on ANY attempt: the denominator ``unapproved_write`` needs.
    committed: bool = False
    unapproved_write: bool = False           # a write no attempt got approved → escalated
    committed_declared: bool = False         # ``committed`` came from the host's declaration
    # The judge's final verdict. ``False`` on every turn of a persona is a defect (the judge spends
    # tokens and its verdict changes nothing), and a rate needs both sides to show it.
    judge_approved: Optional[bool] = None    # None → no judge ran (no executor on this turn)
    judge_attempts: int = 0
    # BY WHICH DOOR a turn whose correction loop exhausted left: what the CONTACT got, and what the
    # deciding branch KNEW. Closed alphabets; "" = not applicable, not "unknown".
    exhaustion_outcome: str = ""
    exhaustion_reason: str = ""
    # Whether the reply of a turn that read a document got its source line: ``added`` |
    # ``would_add`` | ``already`` | ``skipped:<reason>``; "" when no document was read. Never a
    # title.
    source_cited: str = ""
    stages: List[StageSample] = field(default_factory=list)
    # ── for a TRACE sink ──
    # The turn's wall-clock START, epoch seconds. ``0.0`` = not known, and a trace sink then anchors
    # the turn at the moment it records instead of inventing a start.
    started_at: float = 0.0
    # Every tool call of the turn, every attempt included. ``tool_calls``/``tool_failures`` above
    # count the SURVIVING attempt: two rulers, and a dashboard built on one is not re-based by this.
    tools: List[ToolSample] = field(default_factory=list)
    # The ledger rows of the turn that belong to NO stage (spent by a TOOL), as samples, so a trace
    # adds up to the ledger. A per-stage SERIES sink must not read this.
    tool_ledger_rows: List[StageSample] = field(default_factory=list)


@runtime_checkable
class MetricsSink(Protocol):
    """Where per-turn events go. The host injects a real backend; the default is a no-op."""

    def record(self, event: TurnEvent) -> None: ...


class NullMetricsSink:
    """Drops everything: the zero-overhead default (no observability wired)."""

    def record(self, event: TurnEvent) -> None:
        return None


class LoggingMetricsSink:
    """Emits each turn as one structured ``key=value`` INFO line (the simplest real sink).

    ``digest`` is required: a channel's session id holds the contact's id, so the line carries
    ``session_sha=`` and never the session. ``identity_id`` is not written at all."""

    def __init__(self, logger: Optional[logging.Logger] = None, *, digest: Digest) -> None:
        self._log = logger or logging.getLogger("cogno_observability.events")
        self._digest = digest

    def record(self, event: TurnEvent) -> None:
        # The optional parts are formatted into one extras string, so a new field cannot make the
        # positional args and the placeholders disagree. Each is absent when it does not apply, so a
        # reader never takes "not applicable" for a negative.
        extras: "list[str]" = []
        if event.judge_approved is not None:
            extras.append(" judge_approved=%s judge_attempts=%d" % (
                event.judge_approved, event.judge_attempts))
        if event.exhaustion_outcome:
            extras.append(" exhaustion_outcome=%s exhaustion_reason=%s" % (
                event.exhaustion_outcome, event.exhaustion_reason))
        if event.source_cited:
            extras.append(" source_cited=%s" % event.source_cited)
        if event.persona_transfer:
            extras.append(" persona_transfer=1 target_persona=%s" % event.target_persona)
        if event.committed:
            extras.append(" committed=1")
        if event.unapproved_write:
            extras.append(" unapproved_write=1")
        if event.error:
            extras.append(" error=%s" % event.error)
        self._log.info(
            "event=turn tenant=%s session_sha=%s route=%s stop_reason=%s ok=%s tokens=%d "
            "cost_usd=%.4f elapsed_ms=%.1f cache_hit=%s blocked=%s tool_calls=%d "
            "tool_failures=%d drift_action=%s handoff=%s%s",
            event.tenant_id, self._digest(event.session_id), event.route, event.stop_reason,
            event.ok, event.total_tokens, event.cost_usd, event.elapsed_ms, event.cache_hit,
            event.blocked, event.tool_calls, event.tool_failures, event.drift_action,
            event.handoff, "".join(extras))


class FanOutMetricsSink:
    """ONE :class:`MetricsSink` over several: a host has one seam, and the fleet's series and the
    traces are two consumers of the same event.

    Every sink is called, even after one raises: a metrics push that fails must not cost the turn its
    spans, nor the other way round. The FIRST exception is raised again once all of them have been
    tried, so the caller's own guard still records that a sink failed. Swallowing it here would make
    a dead sink invisible.
    """

    def __init__(self, *sinks: Optional[MetricsSink]) -> None:
        self._sinks = tuple(s for s in sinks if s is not None)

    @property
    def sinks(self) -> "tuple[MetricsSink, ...]":
        return self._sinks

    def record(self, event: TurnEvent) -> None:
        first: Optional[BaseException] = None
        for sink in self._sinks:
            try:
                sink.record(event)
            except Exception as exc:  # noqa: BLE001 — every sink gets the event; see docstring
                if first is None:
                    first = exc
        if first is not None:
            raise first


def turn_event_dict(event: TurnEvent) -> "dict[str, Any]":
    """A plain dict of a :class:`TurnEvent` (for a JSON/HTTP sink). It carries ``session_id`` and
    ``identity_id`` IN CLEAR: it is for a store the host owns, not for a log line."""
    return asdict(event)
