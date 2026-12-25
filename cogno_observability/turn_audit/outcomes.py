"""How each turn ENDED, and the contact-day indicators built on it.

One definition, for the screen, the command line and the daily job that read it. The alphabet is
closed and the first rule that matches wins (:attr:`OutcomeNames.outcomes`, in that order). A trace
that matches none, or that cannot be read, is ``undetermined`` and never a resolved one: a screen
that files the unknown under "resolved" congratulates itself.

==========================  ====================================================================
class                       rule over the persisted trace
==========================  ====================================================================
``handoff``                 ``outcome.stop_reason == "human_handoff"``, or
                            ``outcome.needs_handoff``, or a session id in
                            ``outcome.handoff_session_id``. A row WITHOUT ``outcome`` has no
                            proxy: it is never read as a handoff, and the indicators say how
                            many such rows a number stands on
``refused``                 ``outcome.stop_reason`` is the scope guard's or the PII gate's; on a
                            row without ``outcome``, ``superego.blocked`` and no ``ego.ran``
``exhausted``               ``guards.exhaustion_reason``: the correction loop ran out
``stall``                   a grounding outcome or a net of :class:`TraceMarks` that swapped the
                            reply for a fixed sentence
``awaiting_confirmation``   ``ego.held`` is not empty and ``guards.committed`` is false
``asked``                   ``outcome.stop_reason == "needs_clarification"``, or a question with
                            options was rendered (:class:`ChoiceSection`)
``resolved_write``          ``guards.committed``
``resolved_read``           a call with ``ok`` in ``ego.tools`` or ``ego.discarded_tools``: a
                            read of a discarded attempt is a read of the turn
``resolved_reply``          ``ego.ran`` and nothing above
``undetermined``            nothing above, or the trace is unreadable
==========================  ====================================================================

The question with options that the scope guard asks (``scope.did_you_mean``) is not one of the
``asked``: it exists only on a refused turn, which rule 2 matches first.

**A task turn** is one whose ``ner.intent`` is in :data:`TASK_INTENTS`. Every turn is counted by
class; only task turns enter the denominator of a rate.

**The unit of the indicators is the CONTACT DAY**: one contact on one calendar day in the zone the
caller chose.

* **resolution**: days with a task turn whose LAST task turn is resolved (or awaits a confirmation
  that a later turn of the same day gave) and with no handoff that day. A day that holds a row
  written before ``outcome`` cannot say it had no handoff, so ``rate`` counts only the fully
  recorded days, and ``upper_rate``, over all, is a CEILING beside it.
* **handoff**: days with a task turn and a handoff. The same blind days make ``floor_rate`` a FLOOR.
* **satisfaction**: one source per day, by the precedence of the :class:`SatisfactionRule` the
  deployment passes. ``rate`` reads only what the contact SAID; the model's reading of the text has
  its own ``ner_rate`` and never enters ``rate``.

**No rate below the declared floor.** Every rate goes through :meth:`Outcomes.measure`: under the
floor it is ``None`` with the status ``insufficient``, never 0 and never 100%.

Pure: no I/O, no clock, no log line. A malformed trace never raises.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable, Collection, Iterable, Mapping, Optional, Sequence

from cogno_observability.turn_audit.names import OutcomeNames

__all__ = ["ChoiceSection", "NO_SIGNALS", "OutcomeTurn", "Outcomes", "SatisfactionRule",
           "SourceMarks", "TASK_INTENTS", "TraceMarks", "TurnSignals", "VERDICT_BOOLEAN",
           "is_task_turn", "outcome_recorded"]

#: The intents whose turn is a TASK: the denominator of every rate.
TASK_INTENTS: "frozenset[str]" = frozenset({"ACTION_REQUEST", "INFORMATION_REQUEST"})

#: How a verdict was read when it was read as the model's own JSON boolean: the one value of the
#: pipeline's closed list of reads that is not an error.
VERDICT_BOOLEAN = "boolean"

_REFUSED_STOPS = frozenset({"scope_blocked", "pii_blocked"})
_COMPLETED_STOPS = frozenset({"", "completed"})
_HANDOFF_STOP = "human_handoff"
_ASKED_STOP = "needs_clarification"

#: A net, rule or tool NAME as it may be stored in a count. Anything else in a malformed row is filed
#: under the word for "other": a free string never becomes a key.
_NAME_OK = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_.-")
_MAX_NAME = 64


@dataclass(frozen=True)
class ChoiceSection:
    """A question that offered the contact options, and where the trace records it.

    ``name`` prefixes the facts (``<name>_rendered``, ``<name>_offered``, ``<name>_chosen``); ``key``
    is the section of the trace that holds ``rendered``, ``offered`` and ``chosen``.
    ``redirect_mark`` is the mark ``superego.adjustments`` carries when a sentence that sent the
    contact elsewhere was taken out of the reply to that question; ``""`` when there is none."""

    name: str
    key: str
    redirect_mark: str = ""


@dataclass(frozen=True)
class SourceMarks:
    """The closed alphabet of ``guards.source_cited``: what the rule that names a document under the
    reply decided. ``skipped`` is the word before the colon of ``<skipped>:<reason>``. ``alphabet``
    is every mark the rule can write; anything else in a row is no mark."""

    added: str
    would_add: str
    already: str
    skipped: str
    alphabet: "Collection[str]"

    def of(self, raw: Any) -> str:
        """The mark, when it is in the alphabet; ``""`` otherwise."""
        return raw if isinstance(raw, str) and raw in self.alphabet else ""


@dataclass(frozen=True)
class SatisfactionRule:
    """How ONE contact day is measured, and what its sources are called.

    ``day`` is called with ``reactions=``, ``answers=`` and ``valences=`` (three lists, oldest first)
    and answers ``(source, value)``: ``source`` one of the three words, or ``""`` when nothing was
    measured; ``value`` 1, -1 or neither. ``reaction`` and ``question`` are what the contact SAID;
    ``model`` is what a model read in the text. ``unmeasured`` is what the document calls ``""``."""

    day: "Callable[..., tuple[str, Optional[int]]]"
    reaction: str
    question: str
    model: str
    unmeasured: str = "none"

    def __post_init__(self) -> None:
        if len(set(self.sources)) != 4 or not all(self.sources):
            raise ValueError("SatisfactionRule: four different, non-empty words are needed")

    @property
    def sources(self) -> "tuple[str, str, str, str]":
        return (self.reaction, self.question, self.model, self.unmeasured)


@dataclass(frozen=True)
class TraceMarks:
    """What a deployment writes in its traces that this package cannot know, and its floors.

    None of the first six has a default. An empty ``stall_nets`` would read a turn answered with a
    fixed sentence as a resolved one, and a floor nobody chose would publish a rate nobody asked
    for: both are said on purpose or not at all.

    * ``stall_nets``: names in ``guards.nets`` that swapped the reply for a fixed sentence;
    * ``stall_grounding``: values of ``grounding.outcome`` that did the same;
    * ``net_sources``: values of ``source`` in a ``judge.ledger`` row that the judge did NOT write;
    * ``valence`` / ``negative_at_most``: the value of each ``ner.sentiment``, and at or below which
      one a message reads as negative;
    * ``min_contact_days`` / ``min_turns``: the floor of a day rate and of a turn rate.

    ``closed_repairs(marks, stage)`` keeps the repair marks of a stage's own table. Without it no
    mark is known, and each one is counted as "other"."""

    stall_nets: "Collection[str]"
    stall_grounding: "Collection[str]"
    net_sources: "Collection[str]"
    valence: "Mapping[str, float]"
    negative_at_most: float
    min_contact_days: int
    min_turns: int
    choice_sections: "Sequence[ChoiceSection]" = ()
    source_marks: "Optional[SourceMarks]" = None
    closed_repairs: "Optional[Callable[[Sequence[Any], str], Iterable[str]]]" = None

    def __post_init__(self) -> None:
        for name in ("stall_nets", "stall_grounding", "net_sources"):
            if isinstance(getattr(self, name), (str, bytes)):
                raise ValueError(f"TraceMarks.{name}: a collection of words, not one string")
        for name in ("min_contact_days", "min_turns"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"TraceMarks.{name}: a whole number of at least 1")
        if not math.isfinite(self.negative_at_most):
            raise ValueError("TraceMarks.negative_at_most: a finite number")
        names = [s.name for s in self.choice_sections]
        if len(set(names)) != len(names) or not all(names):
            raise ValueError("TraceMarks.choice_sections: each section has a name of its own")


@dataclass(frozen=True)
class TurnSignals:
    """What the daily evaluation counts off one trace BESIDE its class.

    ``nets``: the names in ``guards.nets`` that fired, sorted. ``grounding_rule``: the rule that
    rewrote the reply. ``judge_recovered``: the judge rejected at least once and the turn's verdict
    ended approved. ``choice``: the facts of :attr:`Outcomes.choice_facts` true of this turn.

    ``guard_verdict_read``: how the scope guard's verdict was read; ``""`` when no verdict was asked
    or the row predates the mark, which is never "read fine". ``judge_verdict_reads``: one entry per
    judge attempt that carries the mark. ``model_source``: why this turn ran on the model it did.

    ``repairs``: per stage, the marks of each model reply on record (:meth:`Outcomes.repairs_of`).
    ``source_cited``: the mark of :class:`SourceMarks`. ``source_deviations``: what the row says
    against its own source line."""

    nets: "tuple[str, ...]" = ()
    grounding_rule: str = ""
    judge_recovered: bool = False
    choice: "tuple[str, ...]" = ()
    guard_verdict_read: str = ""
    judge_verdict_reads: "tuple[str, ...]" = ()
    model_source: str = ""
    repairs: "tuple[tuple[str, tuple[tuple[str, ...], ...]], ...]" = ()
    source_cited: str = ""
    source_deviations: "tuple[str, ...]" = ()


NO_SIGNALS = TurnSignals()


@dataclass(frozen=True)
class OutcomeTurn:
    """One classified turn: WHO (``contact``, the scope), WHEN (``day`` in the caller's zone, and the
    order inside it), and what the trace said. ``""`` in ``persona`` or ``channel`` is unknown.

    ``session_id`` and ``signals`` are for the daily report, ``tool_failures`` for the cut by skill
    (:meth:`Outcomes.skill_failures_of`): the indicators read none of the three."""

    contact: str
    day: date
    order: tuple
    outcome: str
    task: bool
    recorded: bool
    persona: str = ""
    channel: str = ""
    judge_rejections: int = 0
    presend_rejections: int = 0
    negative: bool = False
    feedback: int = 0
    valence: "Optional[float]" = None
    session_id: str = ""
    signals: TurnSignals = field(default=NO_SIGNALS)
    tool_failures: "tuple[str, ...]" = ()


# ── small readers: tolerant of every shape a persisted row has ever had ─────────────────────
def _map(value: Any) -> "Mapping[str, Any]":
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _count(value: Any) -> int:
    return int(value) if isinstance(value, int) else 0


def outcome_recorded(trace: Any) -> bool:
    """Does the row carry an ``outcome`` block? Without it the handoff has no evidence, the refusal
    uses its proxy, and ``asked`` reads only the questions with options."""
    return isinstance(trace, Mapping) and isinstance(trace.get("outcome"), Mapping)


def is_task_turn(trace: Any) -> bool:
    """``ner.intent`` is in :data:`TASK_INTENTS`. A row with no NER block is not a task turn."""
    if not isinstance(trace, Mapping):
        return False
    return str(_map(trace.get("ner")).get("intent") or "") in TASK_INTENTS


def _read_ok(trace: "Mapping[str, Any]") -> bool:
    ego = _map(trace.get("ego"))
    return any(isinstance(call, Mapping) and call.get("ok") is True
               for call in _list(ego.get("tools")) + _list(ego.get("discarded_tools")))


def _stop_reason(trace: "Mapping[str, Any]") -> str:
    stop = _map(trace.get("outcome")).get("stop_reason")
    return stop if isinstance(stop, str) else ""


def _rate(num: int, den: int) -> float:
    return round(num / den, 4)


class Outcomes:
    """The classifier and the indicators, bound to one deployment's marks, words and measures.

    Bound once, so the screen, the command line and the job cannot be given three different
    readings of the same row. Holds no state and does no I/O."""

    def __init__(self, marks: TraceMarks, satisfaction: SatisfactionRule,
                 names: "Optional[OutcomeNames]" = None) -> None:
        self.marks = marks
        self.names = names or OutcomeNames()
        self.satisfaction_rule = satisfaction
        self._stall_nets = tuple(marks.stall_nets)
        self._stall_grounding = frozenset(marks.stall_grounding)
        self._net_sources = frozenset(marks.net_sources)
        self._sections = tuple(marks.choice_sections)
        rendered = tuple(f"{s.name}_rendered" for s in self._sections)
        offered = tuple(f"{s.name}_offered" for s in self._sections)
        chosen = tuple(f"{s.name}_chosen" for s in self._sections)
        #: The facts one turn can carry about a question with options: a closed alphabet, counts of
        #: turns only. ``<section>_rendered``: asked this turn. ``guard_rendered``: the scope
        #: guard's, on a refused turn. ``_offered`` and ``_chosen``: the ANSWERING turn.
        #: ``read_with_choice``: a pick was read and a call of the same turn came back ``ok``; it
        #: does not say the call used the pick. ``redirect_avoided``: see :class:`ChoiceSection`.
        self.choice_facts: "tuple[str, ...]" = (
            *rendered, "guard_rendered", *offered, *chosen,
            self.names.read_with_choice, self.names.redirect_avoided)
        if len(set(self.choice_facts)) != len(self.choice_facts):
            raise ValueError("a section with options is called like a fact of another")

    # ── the class ────────────────────────────────────────────────────────────────────────────
    def _asked_with_options(self, trace: "Mapping[str, Any]") -> bool:
        return any(_count(_map(trace.get(s.key)).get("rendered")) > 0 for s in self._sections)

    def _classify(self, trace: "Mapping[str, Any]") -> str:
        n = self.names
        recorded = outcome_recorded(trace)
        outcome = _map(trace.get("outcome"))
        stop = _stop_reason(trace)
        guards = _map(trace.get("guards"))
        ego = _map(trace.get("ego"))
        session = outcome.get("handoff_session_id")
        if (stop == _HANDOFF_STOP or outcome.get("needs_handoff") is True
                or (isinstance(session, str) and session.strip())):
            return n.handoff
        if recorded:
            if stop in _REFUSED_STOPS:
                return n.refused
        elif _map(trace.get("superego")).get("blocked") is True and ego.get("ran") is not True:
            return n.refused
        reason = guards.get("exhaustion_reason")
        if isinstance(reason, str) and reason:
            return n.exhausted
        nets = _map(guards.get("nets"))
        if (str(_map(trace.get("grounding")).get("outcome") or "") in self._stall_grounding
                or any(_count(nets.get(net)) > 0 for net in self._stall_nets)):
            return n.stall
        committed = guards.get("committed") is True
        if _list(ego.get("held")) and not committed:
            return n.awaiting_confirmation
        if (recorded and stop == _ASKED_STOP) or self._asked_with_options(trace):
            return n.asked
        if committed:
            return n.resolved_write
        if _read_ok(trace):
            return n.resolved_read
        if ego.get("ran") is True:
            return n.resolved_reply
        return n.undetermined

    def turn_outcome(self, trace: Any) -> str:
        """The class of one persisted trace: a member of :attr:`OutcomeNames.outcomes`, never
        anything else. A row whose shape makes a rule raise is doubt, and not the end of the
        screen."""
        if not isinstance(trace, Mapping):
            return self.names.undetermined
        try:
            return self._classify(trace)
        except Exception:  # noqa: BLE001 — see the docstring
            return self.names.undetermined

    # ── what else one trace says ─────────────────────────────────────────────────────────────
    def _of_the_judge(self, row: Any) -> bool:
        source = row.get("source")
        return not (isinstance(source, str) and source in self._net_sources)

    def judge_facts(self, trace: Any) -> "dict[str, int]":
        """What the JUDGE did on this turn: ``judge_rejections`` counts the ledger rows it rejected,
        ``presend_rejections`` the ones a net wrote. A row nobody read (``skipped``) is neither."""
        out = {"judge_rejections": 0, "presend_rejections": 0}
        if not isinstance(trace, Mapping):
            return out
        for row in _list(_map(trace.get("judge")).get("ledger")):
            if not isinstance(row, Mapping) or row.get("approved") is True or "skipped" in row:
                continue
            out["judge_rejections" if self._of_the_judge(row) else "presend_rejections"] += 1
        return out

    def valence_of(self, trace: Any) -> "Optional[float]":
        """The value of the sentiment the NER read, or ``None`` when the row carries none."""
        if not isinstance(trace, Mapping):
            return None
        return self.marks.valence.get(str(_map(trace.get("ner")).get("sentiment") or ""))

    def negative_sentiment(self, trace: Any) -> bool:
        """The NER read the message as negative. This is not satisfaction: it is one model's reading
        of one message."""
        value = self.valence_of(trace)
        return value is not None and value <= self.marks.negative_at_most

    def _name(self, raw: Any) -> str:
        if not isinstance(raw, str) or not raw or len(raw) > _MAX_NAME:
            return self.names.other
        return raw if all(ch in _NAME_OK for ch in raw) else self.names.other

    def _named(self, raw: Any) -> str:
        """``""`` when there is no string to name, the closed name otherwise."""
        return self._name(raw) if isinstance(raw, str) and raw else ""

    def _reply_repairs(self, raw: Any, stage: str) -> "tuple[tuple[str, ...], ...]":
        """``raw`` as ONE reply's marks, or ``()`` when it is not a list. A list IS a reply that was
        read, the empty one included: that is the denominator."""
        if not isinstance(raw, (list, tuple)):
            return ()
        if self.marks.closed_repairs is None:
            return (tuple(self.names.other for _ in raw),)
        return (tuple(self.marks.closed_repairs(list(raw), stage)),)

    def repairs_of(self, trace: Any) -> "tuple[tuple[str, tuple[tuple[str, ...], ...]], ...]":
        """What each stage that reads JSON had to REPAIR in the model's replies on this turn:
        ``((row, (reply, reply…)), …)`` over :attr:`OutcomeNames.repair_rows`, a ``reply`` being the
        marks of ONE reply. A row with no reply on record is left out. The judge has one reply per
        attempt it wrote, and the fast judge one per escalation."""
        if not isinstance(trace, Mapping):
            return ()
        scope = _map(trace.get("scope"))
        ledger = [row for row in _list(_map(trace.get("judge")).get("ledger"))
                  if isinstance(row, Mapping) and "skipped" not in row and self._of_the_judge(row)]
        n = self.names
        carried: "dict[str, list[Any]]" = {
            n.row_noumeno: [_map(trace.get("noumeno")).get("repairs")],
            n.row_ner: [_map(trace.get("ner")).get("repairs")],
            n.row_guard: [scope.get("repairs")],
            n.row_judge: [row.get("repairs") for row in ledger],
            n.row_judge_fast: [row.get("fast_repairs") for row in ledger],
            n.row_selector: [_map(scope.get("did_you_mean")).get("repairs")],
        }
        found = ((row, tuple(reply for raw in carried[row]
                             for reply in self._reply_repairs(raw, stage)))
                 for row, stage in n.repair_rows)
        return tuple((row, replies) for row, replies in found if replies)

    def source_deviations_of(self, trace: Any, nets: "tuple[str, ...]") -> "tuple[str, ...]":
        """What the row says against its own source line, when the reply got one: the judge did not
        approve, a net acted, or the turn did not end completed. The rule that adds the line decides
        on the same facts, so a deviation is the row contradicting the decision. ``nets`` is the
        turn's own :attr:`TurnSignals.nets`."""
        marks = self.marks.source_marks
        if not isinstance(trace, Mapping) or marks is None:
            return ()
        guards = _map(trace.get("guards"))
        if marks.of(guards.get("source_cited")) != marks.added:
            return ()
        n = self.names
        facts = {n.judge_not_approved: guards.get("judge_approved") is False,
                 n.net_acted: bool(nets),
                 n.stop_not_completed: (_stop_reason(trace) not in _COMPLETED_STOPS
                                        or _map(trace.get("outcome")).get("needs_handoff") is True)}
        return tuple(f for f in n.deviations if facts[f])

    def _choice_facts(self, trace: "Mapping[str, Any]") -> "tuple[str, ...]":
        guard = _map(_map(trace.get("scope")).get("did_you_mean"))
        adjustments = _list(_map(trace.get("superego")).get("adjustments"))
        true = {"guard_rendered"} if _count(guard.get("rendered")) > 0 else set()
        for section in self._sections:
            block = _map(trace.get(section.key))
            if _count(block.get("rendered")) > 0:
                true.add(f"{section.name}_rendered")
                if section.redirect_mark and section.redirect_mark in adjustments:
                    true.add(self.names.redirect_avoided)
            if _count(block.get("offered")) > 0:
                true.add(f"{section.name}_offered")
            if block.get("chosen") is True:
                true.add(f"{section.name}_chosen")
                if _read_ok(trace):
                    true.add(self.names.read_with_choice)
        return tuple(f for f in self.choice_facts if f in true)

    def turn_signals(self, trace: Any) -> TurnSignals:
        """:class:`TurnSignals` of one persisted trace. An unreadable row has none."""
        if not isinstance(trace, Mapping):
            return NO_SIGNALS
        try:
            guards = _map(trace.get("guards"))
            judge = _map(trace.get("judge"))
            nets = tuple(sorted({self._name(k) for k, v in _map(guards.get("nets")).items()
                                 if _count(v) > 0}))
            source_marks = self.marks.source_marks
            return TurnSignals(
                nets=nets,
                grounding_rule=self._named(_map(trace.get("grounding")).get("rule")),
                judge_recovered=(self.judge_facts(trace)["judge_rejections"] > 0
                                 and judge.get("approved") is True),
                choice=self._choice_facts(trace),
                guard_verdict_read=self._named(_map(trace.get("scope")).get("verdict_read")),
                judge_verdict_reads=tuple(
                    self._named(row.get("verdict_read")) for row in _list(judge.get("ledger"))
                    if isinstance(row, Mapping) and "skipped" not in row
                    and self._of_the_judge(row) and self._named(row.get("verdict_read"))),
                model_source=self._named(guards.get("model_source")),
                repairs=self.repairs_of(trace),
                source_cited=(source_marks.of(guards.get("source_cited"))
                              if source_marks is not None else ""),
                source_deviations=self.source_deviations_of(trace, nets))
        except Exception:  # noqa: BLE001 — one bad row is "no signal", never an outage
            return NO_SIGNALS

    def _held_tools(self, ego: "Mapping[str, Any]") -> "frozenset[str]":
        names = (self._name(_map(call).get("tool")) for key in ("held", "proposed_not_held")
                 for call in _list(ego.get(key)))
        return frozenset(name for name in names if name != self.names.other)

    def skill_failures_of(self, trace: Any) -> "tuple[str, ...]":
        """The tools that FAILED this turn, one entry per failing call, sorted.

        **A call held for the contact's confirmation is not a failure**: it ran nothing and is
        waiting. The exclusion is by tool NAME, because a trace carries no call id, so a turn with
        one held call of a tool and another call of the same tool that failed counts none for it: an
        undercount, never an invented failure. ``()`` is "nothing failed"."""
        if not isinstance(trace, Mapping):
            return ()
        ego = _map(trace.get("ego"))
        held = self._held_tools(ego)
        failed = []
        for raw in _list(ego.get("tools")):
            call = _map(raw)
            name = self._name(call.get("tool"))
            if name != self.names.other and call.get("ok") is not True and name not in held:
                failed.append(name)
        return tuple(sorted(failed))

    def classify_turn(self, *, contact: str, day: date, trace: Any,
                      created_at: "Optional[datetime]" = None, turn_n: int = 0, persona: str = "",
                      channel: str = "", feedback: int = 0, session_id: str = "") -> OutcomeTurn:
        """An :class:`OutcomeTurn` from a persisted trace: the ONE place a trace is read for the
        indicators."""
        judged = self.judge_facts(trace)
        stamp = created_at.isoformat() if isinstance(created_at, datetime) else ""
        if not persona and isinstance(trace, Mapping):
            persona = str(trace.get("persona") or "")
        return OutcomeTurn(
            contact=contact, day=day, order=(stamp, int(turn_n or 0)),
            outcome=self.turn_outcome(trace), task=is_task_turn(trace),
            recorded=outcome_recorded(trace), persona=persona, channel=channel,
            judge_rejections=judged["judge_rejections"],
            presend_rejections=judged["presend_rejections"],
            negative=self.negative_sentiment(trace), valence=self.valence_of(trace),
            feedback=feedback if feedback in (-1, 1) else 0, session_id=str(session_id or ""),
            signals=self.turn_signals(trace), tool_failures=self.skill_failures_of(trace))

    # ── the indicators ───────────────────────────────────────────────────────────────────────
    def measure(self, num: int, den: int, min_n: int) -> "tuple[Optional[float], str]":
        """``(rate, status)``: the rate only over a denominator that is positive and reaches
        ``min_n``. The one door every published rate goes through."""
        if den <= 0 or den < min_n:
            return None, self.names.insufficient
        return _rate(num, den), self.names.ok

    def day_resolved(self, turns: "Sequence[OutcomeTurn]") -> bool:
        """One contact day, its turns in any order: resolved WITHOUT a human? The last task turn is
        resolved, or it awaits a confirmation and a LATER turn of the day resolved (the "yes" is
        often not a task turn by itself), and no turn of the day is a handoff."""
        n = self.names
        ordered = sorted(turns, key=lambda t: t.order)
        tasks = [i for i, t in enumerate(ordered) if t.task]
        if not tasks or any(t.outcome == n.handoff for t in ordered):
            return False
        last = ordered[tasks[-1]].outcome
        return last in n.resolved or (
            last == n.awaiting_confirmation
            and any(t.outcome in n.resolved for t in ordered[tasks[-1] + 1:]))

    def satisfaction(self, by_day: "Mapping[tuple[str, date], Sequence[OutcomeTurn]]",
                     answers: "Iterable[Mapping[str, Any]]" = ()) -> "dict[str, Any]":
        """Satisfaction over the contact days WITH a task turn, one source per day. ``answers`` are
        rows with ``scope``, ``day`` (ISO) and ``value`` (1 or -1): what the contact answered to the
        closing question. Answers on a day outside the cut are counted, not dropped."""
        rule = self.satisfaction_rule
        asked: "dict[tuple[str, str], list[int]]" = {}
        for a in answers or ():
            v = a.get("value")
            if v in (-1, 1):
                asked.setdefault((str(a.get("scope") or ""), str(a.get("day") or "")), []).append(v)
        cells: "dict[str, dict[str, int]]" = {s: {"days": 0, "pos": 0, "neg": 0}
                                              for s in rule.sources}
        cells[rule.model]["neutral"] = 0
        outside = sum(len(v) for v in asked.values())
        for (contact, day), day_turns in by_day.items():
            if not any(t.task for t in day_turns):
                continue
            ordered = sorted(day_turns, key=lambda t: t.order)
            mine = asked.get((contact, day.isoformat()), [])
            outside -= len(mine)
            source, value = rule.day(
                reactions=[t.feedback for t in ordered if t.feedback in (-1, 1)], answers=mine,
                valences=[t.valence for t in ordered if t.valence is not None])
            cell = cells.get(source or rule.unmeasured)
            if cell is None:
                raise ValueError("SatisfactionRule.day answered a source it did not declare")
            cell["days"] += 1
            if value == 1:
                cell["pos"] += 1
            elif value == -1:
                cell["neg"] += 1
            elif source == rule.model:
                cell["neutral"] += 1
        said_pos = cells[rule.reaction]["pos"] + cells[rule.question]["pos"]
        said = said_pos + cells[rule.reaction]["neg"] + cells[rule.question]["neg"]
        model = cells[rule.model]
        floor = self.marks.min_contact_days
        rate, status = self.measure(said_pos, said, floor)
        ner_rate, ner_status = self.measure(model["pos"], model["pos"] + model["neg"], floor)
        return {"rate": rate, "status": status, "of_days": said, "pos_days": said_pos,
                "ner_rate": ner_rate, "ner_status": ner_status, "by_source": cells,
                "answers_outside": max(0, outside)}

    def indicators(self, turns: "Iterable[OutcomeTurn]",
                   answers: "Iterable[Mapping[str, Any]]" = ()) -> "dict[str, Any]":
        """The indicators and their counts over a set of classified turns.

        Every key is present whatever the input, every class at zero included: a screen that hides an
        empty column reads as "there is nothing of that kind"."""
        n = self.names
        rows = list(turns)
        by_day: "dict[tuple[str, date], list[OutcomeTurn]]" = {}
        for t in rows:
            by_day.setdefault((t.contact, t.day), []).append(t)

        task_days = resolved_days = handoff_days = handoff_no_task = blind_days = 0
        recorded_days = handoff_recorded = resolved_recorded = 0
        for day_turns in by_day.values():
            handed = int(any(t.outcome == n.handoff for t in day_turns))
            if not any(t.task for t in day_turns):
                handoff_no_task += handed
                continue
            resolved = int(self.day_resolved(day_turns))
            task_days += 1
            handoff_days += handed
            resolved_days += resolved
            if any(not t.recorded for t in day_turns):
                blind_days += 1
            else:
                recorded_days += 1
                handoff_recorded += handed
                resolved_recorded += resolved

        task_turns = [t for t in rows if t.task]
        recorded_tasks = [t for t in task_turns if t.recorded]
        resolved_turns = sum(1 for t in task_turns if t.outcome in n.resolved)
        resolved_recorded_turns = sum(1 for t in recorded_tasks if t.outcome in n.resolved)
        by_outcome = {o: 0 for o in n.outcomes}
        for t in rows:
            by_outcome[t.outcome if t.outcome in by_outcome else n.undetermined] += 1
        exhausted = [t for t in rows if t.outcome == n.exhausted]

        days, floor = self.marks.min_contact_days, self.marks.min_turns
        res_rate, res_status = self.measure(resolved_recorded, recorded_days, days)
        up_rate, up_status = self.measure(resolved_days, task_days, days)
        turn_rate, turn_status = self.measure(resolved_recorded_turns, len(recorded_tasks), floor)
        up_turn_rate, up_turn_status = self.measure(resolved_turns, len(task_turns), floor)
        h_rate, h_status = self.measure(handoff_recorded, recorded_days, days)
        f_rate, f_status = self.measure(handoff_days, task_days, days)
        return {
            "turns": len(rows),
            "task_turns": len(task_turns),
            "contact_days": len(by_day),
            "task_days": task_days,
            "min_contact_days": days,
            "min_turns": floor,
            "by_outcome": by_outcome,
            n.key_resolution: {
                "days": resolved_recorded, "of_days": recorded_days,
                "rate": res_rate, "status": res_status,
                "upper_days": resolved_days, "upper_of_days": task_days,
                "upper_rate": up_rate, "upper_status": up_status,
                "turns": resolved_recorded_turns, "of_turns": len(recorded_tasks),
                "turn_rate": turn_rate, "turn_status": turn_status,
                "upper_turns": resolved_turns, "upper_of_turns": len(task_turns),
                "upper_turn_rate": up_turn_rate, "upper_turn_status": up_turn_status,
                n.key_unrecorded: blind_days},
            n.key_handoff: {
                "days": handoff_recorded, "of_days": recorded_days,
                "rate": h_rate, "status": h_status,
                "floor_days": handoff_days, "floor_of_days": task_days,
                "floor_rate": f_rate, "floor_status": f_status,
                "handoff_days_without_task": handoff_no_task,
                n.key_unrecorded: blind_days, "floor": blind_days > 0},
            n.key_judge_exhausted: {
                "turns": sum(1 for t in exhausted if t.judge_rejections > 0),
                n.key_net_exhausted: sum(1 for t in exhausted if t.judge_rejections == 0
                                         and t.presend_rejections > 0),
                "stall": by_outcome[n.stall]},
            n.key_satisfaction: {**self.satisfaction(by_day, answers),
                                 "feedback_pos": sum(1 for t in rows if t.feedback == 1),
                                 "feedback_neg": sum(1 for t in rows if t.feedback == -1)},
            n.key_negative_sentiment: {"turns": sum(1 for t in rows if t.negative),
                                       "of_turns": len(rows)},
            n.key_unrecorded_turns: sum(1 for t in rows if not t.recorded),
        }

    def indicators_by(self, turns: "Iterable[OutcomeTurn]", key: str,
                      answers: "Iterable[Mapping[str, Any]]" = ()) -> "dict[str, dict[str, Any]]":
        """:meth:`indicators` per ``persona`` or per ``channel``. The unit stays the contact day, but
        INSIDE the cut: a contact who spoke to two personas on one day is one day of each."""
        if key not in ("persona", "channel"):
            raise ValueError("indicators_by: the key is 'persona' or 'channel'")
        groups: "dict[str, list[OutcomeTurn]]" = {}
        for t in turns:
            groups.setdefault(getattr(t, key) or "", []).append(t)
        rows = list(answers or ())
        return {k: self.indicators(v, rows) for k, v in sorted(groups.items())}

    @staticmethod
    def failures_by_skill(turns: "Iterable[OutcomeTurn]") -> "dict[str, dict[str, int]]":
        """The failures of a window by NAME, across turns: ``tool_failures`` (one per failing call)
        and ``nets_fired`` (one per turn a net fired). A turn touches many skills, so this is not a
        partition of the turns. A name with no failure is absent, never a zero."""
        tools: "dict[str, int]" = {}
        nets: "dict[str, int]" = {}
        for t in turns:
            for name in t.tool_failures:
                tools[name] = tools.get(name, 0) + 1
            for net in t.signals.nets:
                nets[net] = nets.get(net, 0) + 1
        return {"tool_failures": dict(sorted(tools.items())),
                "nets_fired": dict(sorted(nets.items()))}
