"""A process that watches itself: one incident, one alert, and the recovery is said too.

An incident OPENS after ``open_after`` failing readings in a row and CLOSES after ``close_after`` ok ones;
no data moves nothing. Opening hands ONE ``down`` notice to the delivery and closing ONE ``recovered``
notice, which says since when and for how long. When the delivery turns on, ONE snapshot says what is
already wrong, so an incident in progress is not invisible.

**Nothing here sends.** ``delivery`` has ``deliver_one(tenant, day, signal, render=…, facts=…)``, which
answers one word of its own closed list, and ``delivering()``, whose ``True`` means a notice may leave. The
claim, the stored outcome, the recipient and the audit row are its own.

**Nothing here waits for ever.** A source, a read of the rows, a language and a notice have ``timeout_s``
each. A source that hangs, or raises, is one line, and what it speaks for is ``unmeasured`` until it answers
again: never the last thing it said, which may have been ``ok``.

**The host being DOWN is not here, and cannot be**: a dead process sends nothing. That watch belongs to
something outside it."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import (Any, Awaitable, Callable, Collection, Dict, Iterable, List, Mapping, Optional,
                    Sequence, Set, Tuple)

from cogno_observability.alerts.bounded import STEP_S, attempt, within
from cogno_observability.alerts.conditions import fill, kind_name, pick, positive_seconds
from cogno_observability.alerts.ledger import (DOWN, RECOVERED, Ledger, instant, parse_instant, slot_of,
                                               utc)
from cogno_observability.alerts.redaction import (UNDECLARED, clean_value, declared_name,
                                                  declared_words)
from cogno_observability.alerts.targets import (FAILING, INSUFFICIENT, OK, READING_STATES, Reading,
                                                Target)
from cogno_observability.exc_log import error_class

__all__ = ["AvailabilityMonitor", "CountedNotice", "NoticeFrame", "NoticeTexts", "RETRY_OUTCOMES",
           "SNAPSHOT", "UNMEASURED", "UNRECORDED", "answered", "facts_of", "interval_from", "run_forever"]

log = logging.getLogger(__name__)

SNAPSHOT = "snapshot"
#: The state of a target whose source did not answer in the last pass. ``insufficient`` is a source that
#: answered that it has no data. Neither opens nor closes anything.
UNMEASURED = "unmeasured"
#: A notice this process could not write down: the ledger was unreadable. Asked again.
UNRECORDED = "unrecorded"
#: The outcomes after which a notice is offered again while it still matters: the door said no, or there
#: was nobody, or no door, to ask.
RETRY_OUTCOMES = frozenset({"undelivered", "failed", "no_door", "no_operator", "rehearsal_held"})


# ── the text ────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class NoticeFrame:
    """The words around a target, in one language."""

    platform: str = "the platform"
    down_head: str = "DOWN · {platform}"
    remedy: str = "→ {who_acts}"
    unknown: str = "(unrecognised check)"
    recovered_head: str = "RECOVERED · {platform}"
    recovered: str = "{subject} is working again."
    unknown_subject: str = "A check"
    untold: str = "(the alert that this had gone wrong was not delivered)"
    snapshot: "Tuple[str, ...]" = (
        "SELF-MONITORING IS ON",
        "From now on each problem is said once, and its recovery too; what is counted below is "
        "happening now and will not be repeated.",
        "routines: {loops_ok} ok, {loops_bad} with a problem, {loops_nodata} with no data yet",
        "other checks failing now: {failing}", "open problems: {open}")


class NoticeTexts:
    """The notice a person reads: simple words, no target name, no reading, no instant. A snapshot gives
    counts, never the names of routines: ``{loops_ok}``, ``{loops_bad}``, ``{loops_nodata}``, ``{failing}``,
    ``{unmeasured}`` (the targets nobody could read) and ``{open}``."""

    def __init__(self, targets: "Mapping[str, Target]",
                 frames: "Optional[Mapping[str, NoticeFrame]]" = None, *, default_language: str = "en",
                 max_chars: int = 4096) -> None:
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
            raise ValueError("max_chars: a whole number of at least 1")
        self.targets = targets
        self._frames = dict(frames or {"en": NoticeFrame()})
        self._default, self._max = default_language, max_chars

    def render(self, signal: "Mapping[str, Any]", language: str = "") -> str:
        frame = pick(self._frames, language, self._default)
        spec = self.targets.get(str(signal.get("target") or ""))
        if signal.get("phase") == SNAPSHOT:
            counts = {"loops_ok": _count(signal.get("loops_ok")),
                      "loops_bad": len(signal.get("loops_degraded") or ()),
                      "loops_nodata": _count(signal.get("loops_nodata")),
                      "failing": len(signal.get("targets_failing") or ()),
                      "unmeasured": len(signal.get("unmeasured") or ()),
                      "open": _count(signal.get("open"))}
            lines = [fill(line, **counts) for line in frame.snapshot]
        elif signal.get("phase") == RECOVERED:
            subject = spec.short_in(language) if spec is not None else frame.unknown_subject
            lines = [fill(frame.recovered_head, platform=frame.platform),
                     fill(frame.recovered, subject=subject)]
            if not signal.get("told"):
                lines.append(frame.untold)
        else:
            lines = [fill(frame.down_head, platform=frame.platform)]
            if spec is None:
                lines.append(frame.unknown)
            else:
                lines += [spec.what_in(language), fill(frame.remedy, who_acts=spec.who_acts_in(language))]
        return "\n".join(lines)[:self._max]


def _count(value: Any) -> str:
    return str(value) if type(value) is int else "-"


def facts_of(signal: "Mapping[str, Any]") -> "Dict[str, Any]":
    """What a stored row keeps of an incident: closed keys, nothing else."""
    return {k: signal.get(k) for k in ("target", "subject", "phase", "value", "since", "at",
                                       "duration_s")}


# ── the monitor ─────────────────────────────────────────────────────────────────────────────
@dataclass
class _Incident:
    day: str
    k: Optional[int]                           # None: never written down
    since: str
    down_outcome: str = ""
    attempted_at: float = float("-inf")


@dataclass
class _Run:
    fail_run: int = 0
    ok_run: int = 0
    state: str = INSUFFICIENT
    value: str = ""
    incident: Optional[_Incident] = None


@dataclass
class _Pending:
    """A notice the door did not take, offered again on the retry cadence."""

    day: str
    signal: "Dict[str, Any]" = field(default_factory=dict)
    attempted_at: float = float("-inf")


Source = Callable[[], Awaitable[Iterable[Reading]]]
Key = Tuple[str, str]


class AvailabilityMonitor:
    """Read every source, keep the hysteresis, hand each transition to the ONE delivery.

    * ``store.list_alerts(tenant, since=, until=)`` answers the rows the delivery wrote;
    * ``tenant()`` is whose operator is told and whose rows hold the incidents. An empty answer reads and
      sends NOTHING: an incident is never filed under nobody, and never read across tenants;
    * ``language_of(tenant)`` answers the reader's language; without it, or when it fails, the texts'
      default;
    * ``loop_target`` names the target whose subjects are background loops, for the snapshot;
    * ``clock`` gives the instants a notice carries, ``mono`` the retry cadence. The hysteresis is counted
      in READINGS, so a clock that steps opens and closes nothing;
    * ``timeout_s`` is what each source, each read of the rows, each language and each notice may take. A
      notice that was cut short is ``unrecorded``, and is offered again under the same key.

    :meth:`tick` never raises."""

    def __init__(self, targets: "Mapping[str, Target]", texts: NoticeTexts, ledger: Ledger, *,
                 delivery: Any, store: Any, sources: "Sequence[Source]", tenant: "Callable[[], str]",
                 retry_s: float, snapshot_slot_s: float, lookback_days: int, loop_target: str = "",
                 language_of: "Optional[Callable[[str], Awaitable[str]]]" = None,
                 clock: "Optional[Callable[[], datetime]]" = None,
                 mono: "Optional[Callable[[], float]]" = None, level: str = "alert",
                 rule: str = "availability", delivered: str = "delivered",
                 retry_outcomes: "Collection[str]" = RETRY_OUTCOMES, timeout_s: float = STEP_S) -> None:
        if isinstance(lookback_days, bool) or not isinstance(lookback_days, int) or not (
                1 <= lookback_days <= 3660):
            raise ValueError("lookback_days: a whole number between 1 and 3660")
        self._targets, self._texts, self._ledger = targets, texts, ledger
        self._delivery, self._store, self._sources = delivery, store, tuple(sources)
        self._tenant, self._language_of, self._loops = tenant, language_of, loop_target
        self._now = clock or (lambda: datetime.now(timezone.utc))
        self._mono = mono or time.monotonic
        self._retry_s = positive_seconds("retry_s", retry_s)
        self._slot_s = positive_seconds("snapshot_slot_s", snapshot_slot_s)
        self._timeout_s = positive_seconds("timeout_s", timeout_s)
        self._lookback = timedelta(days=lookback_days)
        self._level, self._rule, self._told = level, rule, delivered
        self._retry = frozenset(retry_outcomes) | {UNRECORDED}
        self._runs: "Dict[Key, _Run]" = {}
        #: What each source spoke for the last time it answered.
        self._speaks_for: "List[Set[Key]]" = [set() for _ in self._sources]
        self._pending: "Dict[Key, _Pending]" = {}
        self._loaded = False
        self._ticked_at: Optional[float] = None
        self._announced = False
        self._snapshot: Optional[_Pending] = None

    # ── what a health route reads ───────────────────────────────────────────────────────────
    def reading_state(self, target: str, subject: str = "", *,
                      max_age_s: "Optional[float]" = None) -> str:
        """The last reading of a target; ``insufficient`` when there is none, or when the last pass is
        older than ``max_age_s``: a stale ``ok`` is not an ``ok``. ``unmeasured`` when its source did not
        answer in the last pass."""
        run = self._runs.get((target, subject))
        if run is None or self._ticked_at is None:
            return INSUFFICIENT
        if max_age_s is not None and not self._mono() - self._ticked_at <= max_age_s:
            return INSUFFICIENT
        return run.state

    def summary(self) -> "List[Dict[str, Any]]":
        """One row per ``(target, subject)`` seen: its last reading, and whether an incident is open."""
        return [{"target": target, "subject": subject, "state": run.state, "value": run.value,
                 "failing_readings": run.fail_run, "ok_readings": run.ok_run,
                 "open": run.incident is not None,
                 "since": run.incident.since if run.incident else "",
                 "down_outcome": run.incident.down_outcome if run.incident else ""}
                for (target, subject), run in sorted(self._runs.items())]

    def snapshot_facts(self) -> "Dict[str, Any]":
        """What this process sees right now, in closed names and counts. ``unmeasured`` names the targets whose
        source did not answer: they are in no other list, and such a loop counts as one with no data."""
        loops = {s: run.state for (t, s), run in self._runs.items() if t == self._loops}
        states = list(loops.values())
        return {"loops_ok": states.count(OK),
                "loops_degraded": sorted(n for n, state in loops.items() if state == FAILING),
                "loops_nodata": states.count(INSUFFICIENT) + states.count(UNMEASURED),
                "targets_failing": sorted(t for (t, _s), run in self._runs.items()
                                          if t != self._loops and run.state == FAILING),
                "unmeasured": sorted({t for (t, _s), run in self._runs.items() if run.state == UNMEASURED}),
                "open": sum(run.incident is not None for run in self._runs.values())}

    def delivering(self) -> bool:
        """May a notice leave? A switch that cannot be read is off."""
        try:
            return self._delivery.delivering() is True
        except Exception:  # noqa: BLE001 — see the docstring
            return False

    # ── one pass ────────────────────────────────────────────────────────────────────────────
    async def run_once(self) -> "List[Dict[str, str]]":
        """:meth:`tick`, then :meth:`announce`: one pass of the loop."""
        return [*await self.tick(), *await self.announce()]

    async def tick(self) -> "List[Dict[str, str]]":
        """One pass over every source. Returns the notices handed over:
        ``[{target, subject, phase, outcome}]``."""
        events: "List[Dict[str, str]]" = []
        read: "Set[Key]" = set()
        silent: "Set[Key]" = set()
        try:
            readings: "List[Tuple[int, Any]]" = []
            for number, source in enumerate(self._sources):
                try:
                    readings += [(number, reading) for reading in await within(source, self._timeout_s)]
                    self._speaks_for[number] = set()
                except Exception as exc:  # noqa: BLE001 — a source that cannot be read says nothing
                    silent |= self._speaks_for[number]
                    log.warning("event=availability_source_failed source=%s error=%s",
                                clean_value(getattr(source, "__name__", "source")), error_class(exc))
            await self._load()
            for number, reading in readings:
                if (not isinstance(reading, Reading) or reading.target not in self._targets
                        or reading.state not in READING_STATES):
                    state = getattr(reading, "state", "")
                    log.warning("event=availability_undeclared target=%s state=%s",
                                declared_name(getattr(reading, "target", ""), self._targets),
                                state if state in READING_STATES else UNDECLARED)
                    continue
                told = self._targets[reading.target].told(reading)
                self._speaks_for[number].add((told.target, told.subject))
                read.add((told.target, told.subject))
                events.extend(await self._step(told))
            events.extend(await self._retry_recoveries())
        except Exception as exc:  # noqa: BLE001 — the loop goes on to its next reading
            silent = set(self._runs)               # what this pass did not reach was not measured by it
            log.warning("event=availability_tick_failed error=%s", error_class(exc))
        for key in silent - read:
            self._runs[key].state, self._runs[key].value = UNMEASURED, ""
        self._ticked_at = self._mono()
        return events

    async def announce(self) -> "List[Dict[str, str]]":
        """The snapshot of ONE activation: at the first pass with the delivery on. One the door did not
        take is offered again on the retry cadence, under the same key. Never raises."""
        try:
            if not self.delivering():
                self._announced, self._snapshot = False, None          # the next activation is a new one
                return []
            if not self._announced:
                now, facts = utc(self._now()), self.snapshot_facts()
                degraded, failing = facts["loops_degraded"], facts["targets_failing"]
                unmeasured = facts["unmeasured"]
                self._snapshot = _Pending(day=now.date().isoformat(), signal={
                    "counter": f"{self._ledger.prefix}{SNAPSHOT}#{slot_of(now, self._slot_s)}",
                    "level": self._level, "rule": self._rule, "target": SNAPSHOT, "subject": "",
                    "phase": SNAPSHOT, "since": "", "at": instant(now),
                    "value": (f"loops_ok={facts['loops_ok']} "
                              f"loops_degraded={','.join(degraded) or '-'} "
                              f"loops_nodata={facts['loops_nodata']} "
                              f"targets_failing={','.join(failing) or '-'} open={facts['open']}"
                              + (f" unmeasured={','.join(unmeasured)}" if unmeasured else "")),
                    **facts})
                self._announced = True
            pending = self._snapshot
            if pending is None or self._mono() - pending.attempted_at < self._retry_s:
                return []
            pending.attempted_at = self._mono()
            outcome = await self._deliver(pending.day, pending.signal)
            if outcome not in self._retry:
                self._snapshot = None
            return [_event((SNAPSHOT, ""), SNAPSHOT, outcome)]
        except Exception as exc:  # noqa: BLE001 — the loop goes on
            log.warning("event=availability_snapshot_failed error=%s", error_class(exc))
            return []

    def _recipient(self) -> str:
        tenant = str(self._tenant() or "").strip()
        if not tenant:
            raise ValueError("nobody to file an incident under")
        return tenant

    async def _rows(self) -> "List[Mapping[str, Any]]":
        today = utc(self._now()).date()
        tenant = self._recipient()
        rows = await within(lambda: self._store.list_alerts(
            tenant, since=today - self._lookback, until=today + timedelta(days=1)), self._timeout_s)
        return [r for r in rows if self._ledger.owns(r)]

    async def _load(self) -> None:
        """Once per process: adopt the incidents the ledger says are still open."""
        if self._loaded:
            return
        try:
            rows = await self._rows()
        except Exception as exc:  # noqa: BLE001 — tried again on the next pass
            log.warning("event=availability_ledger_unreadable error=%s", error_class(exc))
            return
        for found in self._ledger.incidents(rows):
            if found[DOWN] is None or found[RECOVERED] is not None:
                continue
            run = self._runs.setdefault((found["target"], found["subject"]), _Run())
            run.incident = _Incident(day=found["day"], k=found["k"], since=found["since"],
                                     down_outcome=found[DOWN], attempted_at=self._mono())
        self._loaded = True

    async def _step(self, reading: Reading) -> "List[Dict[str, str]]":
        key = (reading.target, reading.subject)
        run = self._runs.setdefault(key, _Run())
        run.state, run.value = reading.state, reading.value
        if reading.state == INSUFFICIENT:
            return []
        target = self._targets[reading.target]
        if reading.state == FAILING:
            run.fail_run, run.ok_run = run.fail_run + 1, 0
            if run.fail_run < target.open_after:
                return []
            if run.incident is None:
                return await self._open(key, run)
            if (run.incident.down_outcome in self._retry
                    and self._mono() - run.incident.attempted_at >= self._retry_s):
                return await self._send_down(key, run, run.incident)
            return []
        run.ok_run, run.fail_run = run.ok_run + 1, 0
        if run.incident is None or run.ok_run < target.close_after:
            return []
        return await self._close(key, run, run.incident)

    async def _open(self, key: Key, run: _Run) -> "List[Dict[str, str]]":
        now = utc(self._now())
        day, since = now.date().isoformat(), instant(now)
        try:
            rows = await self._rows()
        except Exception as exc:  # noqa: BLE001 — remembered here, written when the ledger answers
            _unrecorded(key, DOWN, exc)
            run.incident = _Incident(day=day, k=None, since=since, down_outcome=UNRECORDED,
                                     attempted_at=self._mono())
            return [_event(key, DOWN, UNRECORDED)]
        found = self._ledger.open_incident(rows, *key)
        if found is None:
            run.incident = _Incident(day=day, k=self._ledger.next_k(rows, *key, day), since=since)
        else:                                  # another process opened it: the same incident
            run.incident = _Incident(day=found["day"], k=found["k"], since=found["since"] or since,
                                     down_outcome=found[DOWN])
            if run.incident.down_outcome not in self._retry:
                run.incident.attempted_at = self._mono()
                return []
        return await self._send_down(key, run, run.incident)

    async def _numbered(self, key: Key, incident: _Incident, phase: str) -> bool:
        """Has the incident its number, asking the ledger for one when it opened without it?"""
        if incident.k is None:
            try:
                incident.k = self._ledger.next_k(await self._rows(), *key, incident.day)
            except Exception as exc:  # noqa: BLE001 — still unreadable: the next pass asks again
                _unrecorded(key, phase, exc)
                return False
        return True

    async def _send_down(self, key: Key, run: _Run, incident: _Incident) -> "List[Dict[str, str]]":
        incident.attempted_at = self._mono()
        if not await self._numbered(key, incident, DOWN):
            return []
        incident.down_outcome = await self._deliver(
            incident.day, self._signal(key, incident, DOWN, value=run.value))
        return [_event(key, DOWN, incident.down_outcome)]

    async def _close(self, key: Key, run: _Run, incident: _Incident) -> "List[Dict[str, str]]":
        now = utc(self._now())
        if not await self._numbered(key, incident, RECOVERED):
            return []
        began = parse_instant(incident.since)
        signal = self._signal(
            key, incident, RECOVERED, at=instant(now), told=incident.down_outcome == self._told,
            duration_s=None if began is None else max(0, int((now - began).total_seconds())))
        outcome = await self._deliver(incident.day, signal)
        if outcome == UNRECORDED:
            return []                          # still open: asked again on the next ok reading
        run.incident = None
        self._pending.pop(key, None)
        if outcome in self._retry:
            self._pending[key] = _Pending(day=incident.day, signal=signal, attempted_at=self._mono())
        return [_event(key, RECOVERED, outcome)]

    async def _retry_recoveries(self) -> "List[Dict[str, str]]":
        events: "List[Dict[str, str]]" = []
        for key, pending in list(self._pending.items()):
            run = self._runs.get(key)
            if run is not None and run.incident is not None:
                del self._pending[key]         # it fell again: the old recovery is moot
                continue
            if self._mono() - pending.attempted_at < self._retry_s:
                continue
            pending.attempted_at = self._mono()
            outcome = await self._deliver(pending.day, pending.signal)
            if outcome not in self._retry:
                del self._pending[key]
            events.append(_event(key, RECOVERED, outcome))
        return events

    def _signal(self, key: Key, incident: _Incident, phase: str, **extra: Any) -> "Dict[str, Any]":
        return {"counter": self._ledger.counter_of(*key, incident.k or 0, phase),
                "level": self._level, "rule": self._rule, "target": key[0], "subject": key[1],
                "phase": phase, "since": incident.since, **extra}

    async def _language(self, tenant: str) -> str:
        ask = self._language_of
        if ask is None:
            return ""
        found, _ = await attempt(lambda: ask(tenant), self._timeout_s)
        try:
            return str(found or "")
        except Exception:  # noqa: BLE001 — a notice never fails for want of a language
            return ""

    async def _deliver(self, day: str, signal: "Mapping[str, Any]") -> str:
        try:
            tenant = self._recipient()
            language = await self._language(tenant)
            return str(await within(lambda: self._delivery.deliver_one(
                tenant, day, signal, render=lambda _t, _d, s: self._texts.render(s, language),
                facts=facts_of), self._timeout_s))
        except Exception as exc:  # noqa: BLE001 — nothing propagates out of an alert
            _unrecorded((signal["target"], signal["subject"]), signal["phase"], exc)
            return UNRECORDED


def _event(key: Key, phase: str, outcome: str) -> "Dict[str, str]":
    return {"target": key[0], "subject": key[1], "phase": phase, "outcome": outcome}


def _unrecorded(key: Key, phase: str, exc: BaseException) -> None:
    log.warning("event=availability_unrecorded target=%s subject=%s phase=%s error=%s", key[0],
                key[1] or "-", phase, error_class(exc))


# ── a condition that is a COUNT ─────────────────────────────────────────────────────────────
class CountedNotice:
    """One notice per tenant and ``slot_s`` saying HOW MANY things a pass gave up on, by error class.

    Called with ``(tenant_id, {error: count})``. ``error_name`` names each error, and ``words`` is every
    name it may give: any other is counted as ``undeclared``, so the text of an error never travels. A
    count that is not a positive whole number is dropped. The signal's key is
    ``<prefix><kind>#<slot>``. Returns the delivery's outcome, ``""`` when there was nothing to say or
    no company to say it to, and the second is a line. The delivery has ``timeout_s``. Never raises."""

    def __init__(self, kind: str, *, delivery: Any, render: "Callable[[str, str, Any], str]",
                 error_name: "Callable[[Any], str]", slot_s: float,
                 clock: "Optional[Callable[[], datetime]]" = None, prefix: str = "condition.",
                 level: str = "alert", rule: str = "condition",
                 words: "Collection[str]" = (), timeout_s: float = STEP_S) -> None:
        if kind != kind_name(kind):
            raise ValueError("a kind is written with a-z, 0-9 and _ (40 at most)")
        self._kind, self._delivery, self._render, self._error_name = kind, delivery, render, error_name
        self._slot_s, self._words = positive_seconds("slot_s", slot_s), declared_words(words)
        self._now = clock or (lambda: datetime.now(timezone.utc))
        self._prefix, self._level, self._rule = prefix, level, rule
        self._timeout_s = positive_seconds("timeout_s", timeout_s)

    def counted(self, errors: Any) -> "Dict[str, int]":
        """``{error class: count}`` as it may be stored and sent."""
        out: "Dict[str, int]" = {}
        for name, count in (errors.items() if isinstance(errors, Mapping) else ()):
            if type(count) is int and count > 0:
                known = self._error_name(name)
                known = known if isinstance(known, str) and known in self._words else UNDECLARED
                out[known] = out.get(known, 0) + count
        return dict(sorted(out.items()))

    async def __call__(self, tenant_id: str, errors: "Mapping[str, int]") -> str:
        try:
            tenant, counted = str(tenant_id or "").strip(), self.counted(errors)
            if not counted:
                return ""
            if not tenant:
                log.warning("event=counted_notice_refused kind=%s reason=no_company", self._kind)
                return ""
            now, total = utc(self._now()), sum(counted.values())
            signal = {"counter": f"{self._prefix}{self._kind}#{slot_of(now, self._slot_s)}",
                      "level": self._level, "rule": self._rule, "kind": self._kind,
                      "detail": clean_value(f"count={total} errors=" + ",".join(
                          f"{name}:{count}" for name, count in counted.items())),
                      "count": total, "errors": counted, "at": instant(now)}
            return str(await within(lambda: self._delivery.deliver_one(
                tenant, now.date().isoformat(), signal, render=self._render,
                facts=lambda sig: {k: sig.get(k)
                                   for k in ("kind", "detail", "count", "errors", "at")}),
                self._timeout_s))
        except Exception as exc:  # noqa: BLE001 — a notice is never why the pass died
            log.warning("event=counted_notice_failed kind=%s error=%s", self._kind, error_class(exc))
            return UNRECORDED


# ── the loop ────────────────────────────────────────────────────────────────────────────────
def interval_from(raw: Any, default: float) -> float:
    """Seconds between readings from a setting. An unreadable, infinite or non-positive one is the
    DEFAULT, and is said: a typo must not be why a process stopped watching itself."""
    text = str(raw if raw is not None else "").strip()
    if not text:
        return default
    try:
        value = float(text)
    except ValueError:
        value = 0.0
    if not math.isfinite(value) or value <= 0:
        log.warning("event=availability_bad_interval — using the default of %s s", default)
        return default
    return value


async def answered(read: "Callable[[], Awaitable[Any]]", *, timeout_s: float) -> bool:
    """Did a live read answer in time? One that does not stop when it is told to is not waited for either.
    Never raises; a cancellation still unwinds."""
    _, error = await attempt(read, timeout_s)
    if error is not None:                          # a failed read IS the reading
        log.warning("event=availability_read_failed error=%s", error_class(error))
    return error is None


async def run_forever(monitor: AvailabilityMonitor, *, every_s: float,
                      on_start: "Optional[Callable[[], Any]]" = None,
                      on_tick: "Optional[Callable[[Optional[BaseException]], None]]" = None,
                      sleep: "Optional[Callable[[float], Any]]" = None) -> None:
    """Sleep, read, judge. It sleeps FIRST: a process that just started has loops that have not run yet.
    ``on_start`` and ``on_tick`` are the host's; one that raises is named, and the watch goes on."""
    every_s, wait = positive_seconds("every_s", every_s), sleep or asyncio.sleep
    log.info("event=availability_started interval_s=%s mode=%s", every_s,
             "deliver" if monitor.delivering() else "shadow")
    if on_start is not None:
        _host_call("on_start", on_start)
    while True:
        await wait(every_s)
        await monitor.run_once()
        if on_tick is not None:
            _host_call("on_tick", on_tick, None)


def _host_call(name: str, call: "Callable[..., Any]", *args: Any) -> None:
    try:
        call(*args)
    except Exception as exc:  # noqa: BLE001 — see run_forever
        log.warning("event=availability_hook_failed hook=%s error=%s", name, error_class(exc))
