"""Every WORD this package writes, in one place, with an English default.

The rules of :mod:`~cogno_observability.turn_audit.outcomes` and
:mod:`~cogno_observability.turn_audit.alerts` are the same whatever their results are called. What a
class, a status or a key of a document is called is the deployment's: its rows are already stored
and its screens already read them. So a rule never spells a word. It reads a field of
:class:`OutcomeNames` or :class:`AlertNames`, and a deployment with words of its own passes its own.

Two words of one group that are equal would merge two different facts into one count, in silence. A
group with a repeated word, or a word that is not a short non-empty string, is refused at
construction.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, Tuple

__all__ = ["AlertNames", "OutcomeNames"]

_MAX_WORD = 64


def _check(owner: Any, *groups: "Tuple[str, ...]") -> None:
    for f in fields(owner):
        word = getattr(owner, f.name)
        if not isinstance(word, str) or not word.strip() or len(word) > _MAX_WORD:
            raise ValueError(f"{type(owner).__name__}.{f.name}: a word is a non-empty string of at "
                             f"most {_MAX_WORD} characters")
    for group in groups:
        words = [getattr(owner, name) for name in group]
        if len(set(words)) != len(words):
            raise ValueError(f"{type(owner).__name__}: two of {', '.join(group)} share one word")


_CLASSES = ("handoff", "refused", "exhausted", "stall", "awaiting_confirmation", "asked",
            "resolved_write", "resolved_read", "resolved_reply", "undetermined")
_ROWS = ("row_noumeno", "row_ner", "row_guard", "row_judge", "row_judge_fast", "row_selector")
_DEVIATIONS = ("judge_not_approved", "net_acted", "stop_not_completed")
_INDICATORS = ("key_resolution", "key_handoff", "key_judge_exhausted", "key_satisfaction",
               "key_negative_sentiment", "key_unrecorded_turns")
#: The keys of the indicators' document that are not words of a deployment. A name equal to one of
#: them would overwrite it.
_FIXED = frozenset({"turns", "task_turns", "contact_days", "task_days", "min_contact_days",
                    "min_turns", "by_outcome"})


@dataclass(frozen=True)
class OutcomeNames:
    """The words of the classes, the facts beside them and the indicators' document."""

    # the ten classes, in the order the rules are tried
    handoff: str = "handoff"
    refused: str = "refused"
    exhausted: str = "exhausted"
    stall: str = "stall"
    awaiting_confirmation: str = "awaiting_confirmation"
    asked: str = "asked"
    resolved_write: str = "resolved_write"
    resolved_read: str = "resolved_read"
    resolved_reply: str = "resolved_reply"
    undetermined: str = "undetermined"
    # the status of a rate
    ok: str = "ok"
    insufficient: str = "insufficient"
    # what a name that is not a name is filed under
    other: str = "other"
    # the facts of a question that offered options
    read_with_choice: str = "read_with_choice"
    redirect_avoided: str = "redirect_avoided"
    # the rows of the repairs a stage made to a model's reply
    row_noumeno: str = "noumeno"
    row_ner: str = "ner"
    row_guard: str = "guard"
    row_judge: str = "judge"
    row_judge_fast: str = "judge_fast"
    row_selector: str = "selector"
    # what a reply with a source line contradicts
    judge_not_approved: str = "judge_not_approved"
    net_acted: str = "net_acted"
    stop_not_completed: str = "stop_not_completed"
    # the keys of the indicators' document
    key_resolution: str = "resolution"
    key_handoff: str = "handoff"
    key_judge_exhausted: str = "judge_exhausted"
    key_satisfaction: str = "satisfaction"
    key_negative_sentiment: str = "negative_sentiment"
    key_unrecorded: str = "unrecorded"
    key_unrecorded_turns: str = "unrecorded_turns"
    key_net_exhausted: str = "net_exhausted"

    def __post_init__(self) -> None:
        _check(self, _CLASSES, _ROWS, _DEVIATIONS, _INDICATORS, ("ok", "insufficient"),
               ("read_with_choice", "redirect_avoided"))
        if _FIXED & {getattr(self, name) for name in _INDICATORS}:
            raise ValueError("OutcomeNames: an indicator is called like a count of the document")

    @property
    def outcomes(self) -> "Tuple[str, ...]":
        """The closed alphabet of the classes, in precedence order."""
        return tuple(getattr(self, name) for name in _CLASSES)

    @property
    def resolved(self) -> "frozenset[str]":
        return frozenset({self.resolved_write, self.resolved_read, self.resolved_reply})

    @property
    def deviations(self) -> "Tuple[str, ...]":
        return tuple(getattr(self, name) for name in _DEVIATIONS)

    @property
    def repair_rows(self) -> "Tuple[Tuple[str, str], ...]":
        """``(row, stage)`` in the order a report prints them: ``stage`` is the key of the stage's
        own table of marks. The fast judge is a row of its own and shares the judge's table: it is
        another model answering the same question."""
        return ((self.row_noumeno, "noumeno"), (self.row_ner, "ner"),
                (self.row_guard, "superego_scope"), (self.row_judge, "superego_judge"),
                (self.row_judge_fast, "superego_judge"), (self.row_selector, "superego_select"))


@dataclass(frozen=True)
class AlertNames:
    """The words of the daily rule and of the day's document."""

    # the baseline's two windows
    calendar: str = "calendar"
    traffic: str = "traffic"
    # the levels of a signal, which are also the day's worst status
    alert: str = "alert"
    warning: str = "warning"
    # why a day is not judged
    base_incomplete: str = "base_incomplete"
    base_below_minimum: str = "base_below_minimum"
    day_without_turns: str = "day_without_turns"
    # the rules
    rule_tail: str = "binomial_tail"
    rule_never_seen: str = "never_seen"
    rule_new_net: str = "new_net"
    rule_cost: str = "cost_per_turn"
    rule_spike: str = "volume_spike"
    # the counters. ``any_net`` holds a character no net's name can, so no net is ever read as it
    outcome_prefix: str = "outcome:"
    net_prefix: str = "net:"
    grounding_prefix: str = "rule:"
    any_net: str = "net:*"
    broken: str = "promises:broken"
    cost: str = "cost_per_turn"
    volume: str = "volume"
    source_deviation: str = "source:deviation"
    # the keys of the day's document
    key_choice: str = "choice"
    key_amount: str = "amount"
    key_unrecorded_turns: str = "unrecorded_turns"
    key_deviations: str = "deviations"
    key_deviations_by_fact: str = "deviations_by_fact"
    guard_unreadable: str = "guard_verdict_unreadable"
    judge_unreadable: str = "judge_verdict_unreadable"
    redirect_delivered: str = "redirect_delivered"

    def __post_init__(self) -> None:
        _check(self, ("calendar", "traffic"), ("alert", "warning"),
               ("base_incomplete", "base_below_minimum", "day_without_turns"),
               ("rule_tail", "rule_never_seen", "rule_new_net", "rule_cost", "rule_spike"),
               ("outcome_prefix", "net_prefix", "grounding_prefix", "any_net", "broken", "cost",
                "volume", "source_deviation"),
               ("key_deviations", "key_deviations_by_fact"),
               ("guard_unreadable", "judge_unreadable"))

    @property
    def modes(self) -> "Tuple[str, str]":
        return (self.calendar, self.traffic)

    @property
    def reasons(self) -> "Tuple[str, str, str]":
        return (self.base_incomplete, self.base_below_minimum, self.day_without_turns)

    @property
    def rules(self) -> "Tuple[str, ...]":
        return (self.rule_tail, self.rule_never_seen, self.rule_new_net, self.rule_cost,
                self.rule_spike)
