"""An invented deployment for the turn-audit tests: its marks, its floors and its closing question."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

from cogno_observability.turn_audit import (AlertRule, AlertThresholds, ChoiceSection, Outcomes,
                                            SatisfactionRule, SourceMarks, TraceMarks)

DAY = date(2031, 5, 14)
NOON = datetime(2031, 5, 14, 12, tzinfo=timezone.utc)


def day_satisfaction(*, reactions, answers, valences):
    """What was said wins over what was read; the latest of each."""
    if reactions:
        return "thumb", reactions[-1]
    if answers:
        return "survey", answers[-1]
    if valences:
        last = valences[-1]
        return "reading", 1 if last > 0 else -1 if last < 0 else 0
    return "", None


SATISFACTION = SatisfactionRule(day_satisfaction, "thumb", "survey", "reading")


def marks(**changes) -> TraceMarks:
    values = dict(
        stall_nets=("loop_cap",), stall_grounding=("gave_up",), net_sources=("outbox_net",),
        valence={"GLAD": 0.9, "FLAT": 0.0, "UPSET": -0.6}, negative_at_most=-0.6,
        min_contact_days=2, min_turns=3,
        choice_sections=(ChoiceSection("menu", "menu_question", "cut:elsewhere"),
                         ChoiceSection("shelf", "shelf_question")),
        source_marks=SourceMarks("put", "could_put", "there", "left_out",
                                 frozenset({"put", "could_put", "there", "left_out:short",
                                            "left_out:long"})),
        closed_repairs=lambda raw, stage: [m for m in raw if m == f"fixed:{stage}"])
    values.update(changes)
    return TraceMarks(**values)


OUT = Outcomes(marks(), SATISFACTION)


def thresholds(**changes) -> AlertThresholds:
    values = dict(baseline_days=5, baseline_max_calendar_days=12, min_baseline_turns=20, min_x=2,
                  alpha=Fraction(1, 20), cost_min_turns=4, cost_factor=2, spike_factor=4,
                  max_exact_turns=400)
    values.update(changes)
    return AlertThresholds(**values)


RULE = AlertRule(OUT, thresholds())


def back(days: int) -> date:
    return DAY - timedelta(days=days)
