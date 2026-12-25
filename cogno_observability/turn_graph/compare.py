"""The COMPARISON, step by step, and the closed vocabulary it disagrees with.

It aligns the path the facts oblige (:mod:`~cogno_observability.turn_graph.graph`) with the path
the cost record shows (:mod:`~cogno_observability.turn_graph.observed`) and returns a verdict PER
CELL. Three things decide whether that is worth anything:

**The alignment is a longest common subsequence, not position by position.** One extra node in the
middle shifts everything after it: position by position, ONE real divergence is reported as N. An
inflated count is as useless as a zero, and more persuasive.

**An OPTIONAL step counts for neither side.** The scope guard depends on the persona's
configuration, which the row does not keep. It goes to a third bucket, reported with its number.

**The terminal is compared apart.** "Which door the turn left by" is a different statement from
"which calls it made". The graph predicts the DOOR; the cost record shows a real call to the voice,
a synthetic answer, or nothing.

The alphabet of the divergences is closed (``missing:``/``extra:``/``attempt:`` over the nodes,
``terminal:`` over the terminals): whoever counts needs finite columns, and a token built out of
what the row said is a token nobody can enumerate.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from cogno_observability.turn_graph.graph import (
    NODE_VOICE,
    TERMINAL_HANDOFF,
    TERMINAL_PII_BLOCKED,
    TERMINAL_SCOPE_BLOCKED,
    TERMINAL_VOICED,
    ExpectedWalk,
    Step,
    expected_path,
    facts_from_trace,
)
from cogno_observability.turn_graph.observed import ObservedWalk, observed_path

# ── what the COST record can say about the exit ──────────────────────────────────────────────
OBSERVED_VOICED = "voiced"          # there was a real call to the voice
OBSERVED_SYNTHETIC = "synthetic"    # an answer stamped with no model (a block, a host's own stop)
OBSERVED_NO_EXIT = "none"           # neither: the turn produced no answer here

OBSERVED_TERMINALS: "tuple[str, ...]" = (OBSERVED_VOICED, OBSERVED_SYNTHETIC, OBSERVED_NO_EXIT)

#: The PREDICTED terminal → what the cost record would have to show. It is the prediction, and it
#: can be wrong: a ``human_handoff`` that shows a call to the voice is a divergence, because the
#: voice does not run on that branch by design.
TERMINAL_EXPECTS: "dict[str, str]" = {
    TERMINAL_VOICED: OBSERVED_VOICED,
    TERMINAL_PII_BLOCKED: OBSERVED_SYNTHETIC,
    TERMINAL_SCOPE_BLOCKED: OBSERVED_SYNTHETIC,
    TERMINAL_HANDOFF: OBSERVED_NO_EXIT,
}

VERDICT_AGREE = "agree"
VERDICT_MISSING = "missing"          # the graph obliges the node, the cost does not show it
VERDICT_EXTRA = "extra"              # the cost shows a node the graph does not oblige
VERDICT_ATTEMPT = "attempt"          # the node matches, the attempt does not
VERDICT_UNDECIDABLE = "undecidable"  # it touches an optional step: neither a hit nor a miss

VERDICTS: "tuple[str, ...]" = (VERDICT_AGREE, VERDICT_MISSING, VERDICT_EXTRA,
                               VERDICT_ATTEMPT, VERDICT_UNDECIDABLE)


@dataclass(frozen=True)
class Cell:
    """One step of the comparison: what was expected, what was observed, and the verdict."""

    verdict: str
    expected: "Optional[Step]" = None
    observed: "Optional[Step]" = None

    def token(self) -> str:
        """The CLOSED token of this divergence (``""`` when there is none)."""
        if self.verdict in (VERDICT_AGREE, VERDICT_UNDECIDABLE):
            return ""
        node = (self.expected or self.observed)
        return f"{self.verdict}:{node.node}" if node else self.verdict


@dataclass
class Comparison:
    """The result over ONE trace, with the denominator beside each number."""

    cells: "list[Cell]" = field(default_factory=list)
    terminal_expected: str = ""
    terminal_observed: str = ""
    unreadable: str = ""
    expected_labels: "list[str]" = field(default_factory=list)
    observed_labels: "list[str]" = field(default_factory=list)
    stamped_attempts: int = 0

    @property
    def compared(self) -> int:
        """The steps that count: the decidable ones. This is the denominator of the agreement."""
        return sum(1 for c in self.cells if c.verdict != VERDICT_UNDECIDABLE)

    @property
    def agreed(self) -> int:
        return sum(1 for c in self.cells if c.verdict == VERDICT_AGREE)

    @property
    def undecidable(self) -> int:
        return sum(1 for c in self.cells if c.verdict == VERDICT_UNDECIDABLE)

    @property
    def tokens(self) -> "list[str]":
        """This turn's divergence tokens, the terminal's included."""
        out = [t for t in (c.token() for c in self.cells) if t]
        if self.terminal_expected and self.terminal_observed != TERMINAL_EXPECTS.get(
                self.terminal_expected, ""):
            out.append(f"terminal:{self.terminal_expected}->{self.terminal_observed}")
        return out

    @property
    def diverged(self) -> bool:
        return bool(self.tokens)


def _lcs(left: "list[Step]", right: "list[Step]") -> "list[tuple[int, int]]":
    """The ``(i, j)`` pairs of one longest common subsequence, matched by NODE.

    The attempt stays out of the matching on purpose: an ``ego@2`` observed where the graph
    expected ``ego@1`` is the SAME node with its number swapped, which is a divergence to report as
    such, and not one node missing plus one node extra.
    """
    n, m = len(left), len(right)
    table = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            table[i][j] = (table[i + 1][j + 1] + 1 if left[i].same_node(right[j])
                           else max(table[i + 1][j], table[i][j + 1]))
    pairs: "list[tuple[int, int]]" = []
    i = j = 0
    while i < n and j < m:
        if left[i].same_node(right[j]):
            pairs.append((i, j))
            i += 1
            j += 1
        elif table[i + 1][j] >= table[i][j + 1]:
            i += 1
        else:
            j += 1
    return pairs


def align(expected: ExpectedWalk, observed: ObservedWalk) -> "list[Cell]":
    """The cells, in the order of the path."""
    exp, obs = expected.steps, observed.steps
    pairs = dict(_lcs(exp, obs))
    cells: "list[Cell]" = []
    j = 0
    for i, e in enumerate(exp):
        if i in pairs:
            target = pairs[i]
            while j < target:
                cells.append(Cell(VERDICT_EXTRA, observed=obs[j]))
                j += 1
            o = obs[target]
            if e.optional:
                # It touches a step the row does not decide: neither a hit nor a miss.
                cells.append(Cell(VERDICT_UNDECIDABLE, expected=e, observed=o))
            elif e.attempt and o.attempt and e.attempt != o.attempt:
                cells.append(Cell(VERDICT_ATTEMPT, expected=e, observed=o))
            else:
                cells.append(Cell(VERDICT_AGREE, expected=e, observed=o))
            j = target + 1
        else:
            cells.append(Cell(VERDICT_UNDECIDABLE if e.optional else VERDICT_MISSING,
                              expected=e))
    while j < len(obs):
        cells.append(Cell(VERDICT_EXTRA, observed=obs[j]))
        j += 1
    return cells


def observed_terminal(observed: ObservedWalk) -> str:
    """Which door the cost record says the turn left by."""
    if observed.steps and observed.steps[-1].node == NODE_VOICE:
        return OBSERVED_VOICED
    if observed.synthetic_terminal:
        return OBSERVED_SYNTHETIC
    return OBSERVED_NO_EXIT


def compare_trace(trace: "Mapping[str, Any]") -> Comparison:
    """The shadow over ONE persisted trace. Pure: it reads no network and writes nothing."""
    exp = expected_path(facts_from_trace(trace))
    obs = observed_path(trace)
    if exp.unreadable or obs.unreadable:
        # The reason on the FACTS' side wins when both speak: it describes the whole row ("this row
        # has no `guards`"), while the cost side describes only the list.
        return Comparison(unreadable=exp.unreadable or obs.unreadable)
    return Comparison(
        cells=align(exp, obs),
        terminal_expected=exp.terminal,
        terminal_observed=observed_terminal(obs),
        expected_labels=exp.labels(),
        observed_labels=obs.labels(),
        stamped_attempts=obs.stamped_attempts,
    )
