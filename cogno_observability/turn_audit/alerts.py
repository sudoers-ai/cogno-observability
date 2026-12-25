"""The daily alert rule: closed, deterministic, no model.

Two things live here: what ONE contact day COUNTS (:meth:`AlertRule.day_counters`, over the turns the
one reader classified and the indicators computed from them, never a second definition of either),
and whether those counts are an ALERT against the days before it (:meth:`AlertRule.evaluate_day`).

A minimum and maximum over a few daily points alarms on noise: a day with three turns and two
exhausted loops leaves the range by chance. The rule is an EXACT binomial tail against the rate
ACCUMULATED over the baseline.

====================  ==========================================================================
rule                  fires when (``x``/``n`` = the day, ``Σx``/``Σn`` = the baseline)
====================  ==========================================================================
``binomial_tail``     ``x >= min_x``, ``Σx > 0`` and ``P(X >= x | n, p0 = Σx/Σn) < alpha``: alert
``never_seen``        ``Σx == 0`` and ``x >= min_x``: alert
``new_net``           a net or rule NAME with ``Σx == 0`` and ``1 <= x < min_x``: warning
``cost_per_turn``     ``n >= cost_min_turns`` and the day's cost per turn above ``cost_factor``
                      times the baseline's: alert
``volume_spike``      ``n > spike_factor`` times the busiest baseline day: alert
====================  ==========================================================================

**"Insufficient" is not zero and not "ok".** Before any rule runs: a baseline that is not whole, one
with fewer than ``min_baseline_turns`` turns, and a day with no turn each answer ``insufficient`` with
its reason and no signal. Silence never alerts here; whether the system was up is another
instrument's question.

**What was not measured is said** (``unmeasured``): a counter whose own denominator is too small to be
a baseline, a cost nobody read, and a count too large for the exact tail
(:attr:`AlertThresholds.max_exact_turns`).

**The baseline is the latest days WITH TURNS**, not the latest calendar days: a weekend at zero must
neither dilute the window nor shorten it. It has a calendar ceiling, because a rate from two months
ago is not a baseline. :attr:`AlertNames.calendar` is the twin that says what the rule is NOT.

Pure: no I/O, no clock. A malformed document never raises: a count that is not a count is 0.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from math import comb
from typing import Any, Iterable, Mapping, Optional, Sequence

from cogno_observability.turn_audit.names import AlertNames
from cogno_observability.turn_audit.outcomes import VERDICT_BOOLEAN, OutcomeTurn, Outcomes

__all__ = ["AlertRule", "AlertThresholds", "binomial_tail"]

_MAX_REACH_DAYS = 3660
_MAX_FLOAT_COUNT = 10 ** 15


@dataclass(frozen=True)
class AlertThresholds:
    """The numbers of the rule. None that judges has a default: a threshold nobody chose judges in
    nobody's name. ``max_exact_turns`` is the one that has, because it judges nothing.

    ``alpha`` is a :class:`~fractions.Fraction`, because the tail is exact and the comparison has no
    rounding to hide behind. ``max_exact_turns`` bounds the arithmetic, which holds the caller's
    thread and takes four times as long for twice the turns: a day with more turns than that, or a
    baseline that averages more per day, is ``unmeasured`` for the tail (the spike rule still reads
    it). ``None`` removes the bound, and the work then grows with whatever number a stored document
    holds."""

    baseline_days: int
    baseline_max_calendar_days: int
    min_baseline_turns: int
    min_x: int
    alpha: Fraction
    cost_min_turns: int
    cost_factor: int
    spike_factor: int
    max_exact_turns: "Optional[int]" = 5000

    def __post_init__(self) -> None:
        whole = ["baseline_days", "baseline_max_calendar_days", "min_baseline_turns", "min_x",
                 "cost_min_turns", "cost_factor", "spike_factor"]
        if self.max_exact_turns is not None:
            whole.append("max_exact_turns")
        for name in whole:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"AlertThresholds.{name}: a whole number of at least 1")
        if not self.baseline_days <= self.baseline_max_calendar_days <= _MAX_REACH_DAYS:
            raise ValueError("AlertThresholds: baseline_days <= baseline_max_calendar_days <= "
                             f"{_MAX_REACH_DAYS}")
        if not isinstance(self.alpha, Fraction) or not 0 < self.alpha < 1:
            raise ValueError("AlertThresholds.alpha: a Fraction between 0 and 1")

    def as_dict(self) -> "dict[str, Any]":
        """What a verdict carries, so that a stored one says what it was judged by."""
        out: "dict[str, Any]" = {
            "baseline_days": self.baseline_days,
            "baseline_max_calendar_days": self.baseline_max_calendar_days,
            "min_baseline_turns": self.min_baseline_turns, "min_x": self.min_x,
            "alpha": float(self.alpha), "cost_min_turns": self.cost_min_turns,
            "cost_factor": self.cost_factor, "spike_factor": self.spike_factor}
        if self.max_exact_turns is not None:
            out["max_exact_turns"] = self.max_exact_turns
        return out


def _n(value: Any) -> int:
    """A count, or 0: never a bool, never negative, never a float that happens to be whole."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def _map(value: Any) -> "Mapping[str, Any]":
    return value if isinstance(value, Mapping) else {}


def _amount(value: Any) -> "Optional[float]":
    """An amount, or ``None`` when it cannot be one: not a number, negative, or not finite."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        amount = float(value)
    except OverflowError:
        return None
    return amount if math.isfinite(amount) and amount >= 0 else None


def binomial_tail(x: int, n: int, num: int, den: int) -> Fraction:
    """``P(X >= x)`` for ``X ~ Binomial(n, num/den)``, EXACT: a ratio of integers.

    ``Σ_{k=x}^{n} C(n,k) · num^k · (den-num)^(n-k) / den^n``, summed from whichever side has fewer
    terms. ``x <= 0`` is 1 and ``x > n`` is 0. A probability outside [0, 1] raises ``ValueError``.
    The cost grows with ``n``: a caller that takes ``n`` from a stored document bounds it first."""
    if den <= 0 or num < 0 or num > den or n < 0:
        raise ValueError("binomial_tail: the probability is outside [0, 1], or n is negative")
    if x <= 0:
        return Fraction(1)
    if x > n or num == 0:
        return Fraction(0)
    q = den - num
    if q == 0:
        return Fraction(1)
    if n - x + 1 <= x:                      # the upper side is the shorter: sum it directly
        term, total = comb(n, x) * num ** x * q ** (n - x), 0
        for k in range(x, n + 1):
            total += term
            term = term // q * num * (n - k) // (k + 1)    # every division is exact
        return Fraction(total, den ** n)
    term, total = q ** n, 0                 # else 1 − P(X <= x-1)
    for k in range(x):
        total += term
        term = term // q * num * (n - k) // (k + 1)
    return 1 - Fraction(total, den ** n)


class AlertRule:
    """The rule, bound to one deployment's reading (:class:`Outcomes`), thresholds and words.

    ``version`` is written into every verdict. It rises when the MEANING of a stored count, a
    threshold or the baseline changes: two rows with different versions were judged by different
    definitions. ``require_full`` says whether the baseline must hold ALL its days."""

    def __init__(self, outcomes: Outcomes, thresholds: AlertThresholds,
                 names: "Optional[AlertNames]" = None, *, version: int = 1,
                 mode: "Optional[str]" = None, require_full: bool = True) -> None:
        self.outcomes = outcomes
        self.thresholds = thresholds
        self.names = names or AlertNames()
        self.version = version
        self.mode = self.names.traffic if mode is None else mode
        self._checked_mode(self.mode)
        self.require_full = require_full
        o = outcomes.names
        #: The classes whose RATE alerts. The others are how a turn ends well, or mid-flow: reported
        #: and never alerted on. ``undetermined`` is the canary of the instrument going blind.
        self.alert_outcomes: "tuple[str, ...]" = (o.handoff, o.refused, o.exhausted, o.stall,
                                                  o.undetermined)
        #: Every status a day can have.
        self.statuses: "tuple[str, ...]" = (o.insufficient, o.ok, self.names.warning,
                                            self.names.alert)

    def _checked_mode(self, mode: str) -> str:
        if mode not in self.names.modes:
            raise ValueError(f"the baseline's mode is one of {self.names.modes}")
        return mode

    # ── what one day counts ──────────────────────────────────────────────────────────────────
    def counted_in(self, turn: OutcomeTurn) -> "frozenset[str]":
        """The turn-based rate counters this turn is an ``x`` of: the ONE predicate both the count
        and a report's ids read."""
        n = self.names
        words = self.outcomes.names
        outcome = turn.outcome if turn.outcome in words.outcomes else words.undetermined
        found = {n.net_prefix + net for net in turn.signals.nets}
        if outcome in self.alert_outcomes:
            found.add(n.outcome_prefix + outcome)
        if turn.signals.grounding_rule:
            found.add(n.grounding_prefix + turn.signals.grounding_rule)
        if turn.signals.nets:
            found.add(n.any_net)
        return frozenset(found)

    def turns_counted(self, counter: str, turns: "Iterable[OutcomeTurn]") -> "list[OutcomeTurn]":
        """The turns behind a turn-based counter's ``x``."""
        return [t for t in turns if counter in self.counted_in(t)]

    @staticmethod
    def source_deviations(turns: "Iterable[OutcomeTurn]") -> "list[OutcomeTurn]":
        """The turns whose reply got the source line and whose own trace says it should not have."""
        return [t for t in turns if t.signals.source_deviations]

    def day_counters(self, day: date, turns: "Iterable[OutcomeTurn]",
                     indicators: "Mapping[str, Any]") -> "dict[str, Any]":
        """The COUNTS of one day: numbers only, no scope, session, turn or contact id.

        ``indicators`` is :meth:`Outcomes.indicators` over the SAME turns: what it holds is read off
        it, not counted again. ``promises`` and ``cost`` are filled by the caller from their own
        sources; ``None`` is "that source was not read"."""
        n, words = self.names, self.outcomes.names
        rows = list(turns)
        ind = _map(indicators)
        exhausted = _map(ind.get(words.key_judge_exhausted))
        by_name: "Counter[str]" = Counter()
        rules: "Counter[str]" = Counter()
        choice: "Counter[str]" = Counter()
        for t in rows:
            by_name.update(t.signals.nets)
            if t.signals.grounding_rule:
                rules[t.signals.grounding_rule] += 1
            choice.update(f for f in t.signals.choice if f in self.outcomes.choice_facts)
        return {
            "day": day.isoformat(),
            "turns": _n(ind.get("turns")),
            "task_turns": _n(ind.get("task_turns")),
            "contacts": len({t.contact for t in rows}),
            "by_outcome": {o: _n(_map(ind.get("by_outcome")).get(o)) for o in words.outcomes},
            "judge": {"recovered": sum(1 for t in rows if t.signals.judge_recovered),
                      "exhausted": _n(exhausted.get("turns")),
                      "presend_exhausted": _n(exhausted.get(words.key_net_exhausted))},
            "nets": {"any": sum(1 for t in rows if t.signals.nets),
                     "by_name": dict(sorted(by_name.items())),
                     "rules": dict(sorted(rules.items()))},
            n.key_choice: self._choice_counts(choice),
            "verdict_reads": {
                n.guard_unreadable: self._unreadable([t.signals.guard_verdict_read for t in rows
                                                      if t.signals.guard_verdict_read]),
                n.judge_unreadable: self._unreadable([r for t in rows
                                                      for r in t.signals.judge_verdict_reads])},
            "model_source": self._model_sources(rows),
            "repairs": self._repairs(rows),
            "source_line": self._source_line(rows),
            n.key_unrecorded_turns: _n(ind.get(words.key_unrecorded_turns)),
            "promises": None,
            "cost": None,
        }

    def empty_day(self, day: date) -> "dict[str, Any]":
        """The counters of a day with no classified turn: every key present, at zero."""
        return self.day_counters(day, [], self.outcomes.indicators([]))

    @staticmethod
    def _unreadable(reads: "list[str]") -> "Optional[dict[str, Any]]":
        """Verdicts the strict reader could NOT read as a boolean (``x``) over the verdicts that were
        asked (``n``). ``None`` with none asked, or none recorded: that is not zero."""
        if not reads:
            return None
        by_read = Counter(reads)
        return {"x": sum(c for read, c in by_read.items() if read != VERDICT_BOOLEAN),
                "n": len(reads), "by_read": dict(sorted(by_read.items()))}

    def _repairs(self, rows: "list[OutcomeTurn]") -> "dict[str, Optional[dict[str, Any]]]":
        """Per stage: ``n`` replies that carry the list (the empty one included), ``x`` with a mark,
        ``by_mark`` replies per mark. ``None`` when no reply of the day carries the list."""
        out: "dict[str, Optional[dict[str, Any]]]" = {}
        for name, _stage in self.outcomes.names.repair_rows:
            replies = [reply for t in rows for row, found in t.signals.repairs if row == name
                       for reply in found]
            by_mark = Counter(mark for reply in replies for mark in reply)
            out[name] = {"x": sum(1 for reply in replies if reply), "n": len(replies),
                         "by_mark": dict(sorted(by_mark.items()))} if replies else None
        return out

    def _source_line(self, rows: "list[OutcomeTurn]") -> "Optional[dict[str, Any]]":
        """What the rule that names a document under the reply decided over the day, or ``None`` when
        no turn carries its mark. A turn with two deviations adds one to the total and one to each
        fact."""
        marks = self.outcomes.marks.source_marks
        by_mark = Counter(t.signals.source_cited for t in rows if t.signals.source_cited)
        if marks is None or not by_mark:
            return None
        n = self.names
        prefix = marks.skipped + ":"
        deviating = self.source_deviations(rows)
        by_fact = Counter(f for t in deviating for f in t.signals.source_deviations)
        return {marks.added: by_mark[marks.added], marks.would_add: by_mark[marks.would_add],
                marks.already: by_mark[marks.already],
                marks.skipped: dict(sorted((m[len(prefix):], c) for m, c in by_mark.items()
                                           if m.startswith(prefix))),
                n.key_deviations: len(deviating),
                n.key_deviations_by_fact: {f: by_fact[f] for f in self.outcomes.names.deviations
                                           if by_fact[f]}}

    @staticmethod
    def _model_sources(rows: "list[OutcomeTurn]") -> "Optional[dict[str, int]]":
        sources = Counter(t.signals.model_source for t in rows if t.signals.model_source)
        return dict(sorted(sources.items())) if sources else None

    def _choice_counts(self, choice: "Mapping[str, int]") -> "dict[str, Any]":
        """The facts of the questions with options, in their order. The two redirect counters are over
        the turns that asked a question that HAS a redirect mark: with none, they are ``None``. What
        reached the contact is not in a trace, so the delivered one is the caller's to fill."""
        out: "dict[str, Any]" = {f: _n(choice.get(f, 0)) for f in self.outcomes.choice_facts}
        asked = sum(out[f"{s.name}_rendered"] for s in self.outcomes.marks.choice_sections
                    if s.redirect_mark)
        if asked == 0:
            out[self.outcomes.names.redirect_avoided] = None
        out[self.names.redirect_delivered] = None
        return out

    # ── the counters of one document ─────────────────────────────────────────────────────────
    def rate(self, doc: "Mapping[str, Any]", counter: str) -> "tuple[int, int]":
        """``(x, n)`` of one rate counter on one day's document. An unknown counter is ``(0, 0)``."""
        n = self.names
        turns = _n(doc.get("turns"))
        nets = _map(doc.get("nets"))
        if counter == n.broken:
            p = _map(doc.get("promises"))
            broken = _n(p.get("broken"))
            return broken, _n(p.get("kept")) + broken + _n(p.get("uncertain"))
        if counter == n.any_net:
            return _n(nets.get("any")), turns
        for prefix, counts in ((n.outcome_prefix, doc.get("by_outcome")),
                               (n.net_prefix, nets.get("by_name")),
                               (n.grounding_prefix, nets.get("rules"))):
            if counter.startswith(prefix):
                return _n(_map(counts).get(counter[len(prefix):])), turns
        return 0, 0

    def rate_counters(self, doc: "Mapping[str, Any]") -> "list[str]":
        """Every rate counter the day could alert on: the fixed ones, then each net and rule NAME the
        day itself carries (a name seen only in the baseline has ``x = 0`` today)."""
        n = self.names
        nets = _map(doc.get("nets"))
        names = [n.outcome_prefix + o for o in self.alert_outcomes] + [n.any_net]
        for prefix, key in ((n.net_prefix, "by_name"), (n.grounding_prefix, "rules")):
            names += [prefix + k for k in sorted(k for k in _map(nets.get(key))
                                                 if isinstance(k, str))]
        return names + [n.broken]

    # ── the baseline ─────────────────────────────────────────────────────────────────────────
    def select_baseline(self, docs_by_day: "Mapping[date, Mapping[str, Any]]", day: date, *,
                        mode: "Optional[str]" = None) -> "list[Mapping[str, Any]]":
        """The days ``day`` is judged against, oldest first: never ``day`` itself nor a later one.

        In the traffic mode, the latest days that have a turn, none beyond the calendar ceiling, so
        the list is SHORTER when the ceiling cut it or the history is short. In the calendar mode,
        the calendar days before it that have a document."""
        days = self.thresholds.baseline_days
        if self._checked_mode(self.mode if mode is None else mode) == self.names.calendar:
            window = [day - timedelta(days=i) for i in range(days, 0, -1)]
            return [docs_by_day[d] for d in window if d in docs_by_day]
        floor = day - timedelta(days=self.thresholds.baseline_max_calendar_days)
        earlier = sorted((d for d in docs_by_day
                          if floor <= d < day and _n(docs_by_day[d].get("turns")) > 0),
                         reverse=True)[:days]
        return [docs_by_day[d] for d in sorted(earlier)]

    def baseline_reach(self, mode: "Optional[str]" = None) -> int:
        """How many calendar days before a day its baseline may reach: what a reader must fetch."""
        calendar = self._checked_mode(self.mode if mode is None else mode) == self.names.calendar
        return (self.thresholds.baseline_days if calendar
                else self.thresholds.baseline_max_calendar_days)

    # ── the rule ─────────────────────────────────────────────────────────────────────────────
    @staticmethod
    def _signal(counter: str, level: str, rule: str, **facts: Any) -> "dict[str, Any]":
        return {"counter": counter, "level": level, "rule": rule, "x": None, "n": None,
                "base_x": None, "base_n": None, "p0": None, "tail": None, **facts}

    def _too_large(self, n: int, base_n: int, base_days: int) -> bool:
        cap = self.thresholds.max_exact_turns
        return cap is not None and (n > cap or base_n > cap * max(1, base_days))

    def evaluate_day(self, today: "Mapping[str, Any]", baseline: "Sequence[Mapping[str, Any]]", *,
                     closed: bool, mode: "Optional[str]" = None,
                     require_full: "Optional[bool]" = None) -> "dict[str, Any]":
        """The verdict of one day against its baseline (the module's docstring has the rules).

        ``closed`` says whether the day was already over in the contact's zone when it was judged: an
        OPEN day is partial, and its verdict may change or vanish. Every key is present whatever the
        input; ``signals`` is empty unless the status is a warning or an alert."""
        n, words, limits = self.names, self.outcomes.names, self.thresholds
        mode = self._checked_mode(self.mode if mode is None else mode)
        full = self.require_full if require_full is None else require_full
        base = [d for d in baseline if isinstance(d, Mapping)]
        base_turns = sum(_n(d.get("turns")) for d in base)
        max_day = max((_n(d.get("turns")) for d in base), default=0)
        turns = _n(_map(today).get("turns"))
        out: "dict[str, Any]" = {
            "v": self.version, "status": words.insufficient, "reason": "", "closed": bool(closed),
            "baseline": {"mode": mode, "require_full": bool(full), "days": len(base),
                         "turns": base_turns, "max_day_turns": max_day},
            "signals": [], "unmeasured": [], "thresholds": limits.as_dict(),
        }
        if full and mode == n.traffic and len(base) < limits.baseline_days:
            out["reason"] = n.base_incomplete
            return out
        if base_turns < limits.min_baseline_turns:
            out["reason"] = n.base_below_minimum
            return out
        if turns == 0:
            out["reason"] = n.day_without_turns
            return out

        signals: "list[dict[str, Any]]" = []
        for counter in self.rate_counters(today):
            x, n_c = self.rate(today, counter)
            pairs = [self.rate(d, counter) for d in base]
            sx, sn = sum(p[0] for p in pairs), sum(p[1] for p in pairs)
            if sn < limits.min_baseline_turns:
                # the counter's OWN denominator is no baseline. A day another store has no row for
                # adds nothing, and "no data" must not read "never seen"
                out["unmeasured"].append(counter)
                continue
            if x < 1:
                continue
            facts = {"x": x, "n": n_c, "base_x": sx, "base_n": sn}
            if sx == 0:
                if x >= limits.min_x:
                    signals.append(self._signal(counter, n.alert, n.rule_never_seen, p0=0.0, **facts))
                elif counter != n.any_net and counter.startswith((n.net_prefix, n.grounding_prefix)):
                    signals.append(self._signal(counter, n.warning, n.rule_new_net, p0=0.0, **facts))
                continue
            if x < limits.min_x or x > n_c:
                continue
            if self._too_large(n_c, sn, len(base)):
                out["unmeasured"].append(counter)
                continue
            tail = binomial_tail(x, n_c, min(sx, sn), sn)
            if tail < limits.alpha:
                signals.append(self._signal(counter, n.alert, n.rule_tail, p0=round(sx / sn, 6),
                                            tail=float(tail), **facts))

        # cost against cost, from the same reader: a day or a baseline whose cost was not read is
        # UNMEASURED, said and never read as zero
        cost_today = _amount(_map(_map(today).get("cost")).get(n.key_amount))
        priced = [(c, _n(d.get("turns"))) for d in base
                  if (c := _amount(_map(d.get("cost")).get(n.key_amount))) is not None]
        base_cost = sum(c for c, _ in priced)
        base_cost_turns = sum(t for _, t in priced)
        if cost_today is None or base_cost_turns == 0:
            out["unmeasured"].append(n.cost)
        elif max(turns, base_cost_turns) > _MAX_FLOAT_COUNT:
            out["unmeasured"].append(n.cost)      # no float holds the count: there is no product
        elif (turns >= limits.cost_min_turns
              and cost_today * base_cost_turns > limits.cost_factor * base_cost * turns):
            signals.append(self._signal(n.cost, n.alert, n.rule_cost, x=round(cost_today, 6), n=turns,
                                        base_x=round(base_cost, 6), base_n=base_cost_turns))
        if turns > limits.spike_factor * max_day:
            signals.append(self._signal(n.volume, n.alert, n.rule_spike, x=turns, n=turns,
                                        base_x=max_day, base_n=base_turns))

        out["signals"] = signals
        out["status"] = (n.alert if any(s["level"] == n.alert for s in signals)
                         else n.warning if signals else words.ok)
        return out
