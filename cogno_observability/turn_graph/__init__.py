"""A turn as a GRAPH, walked in SHADOW over traces that were already recorded.

A PARALLEL reader: nothing here runs on a live turn, and nothing on an execution path imports it.
From the DECISIONS a turn recorded it rebuilds the sequence of nodes the pipeline's graph obliges,
and compares it, step by step, with the COST record of the same row. The two are independent
writers of the same run, which is why the comparison can DISAGREE instead of copying.

    from cogno_observability.turn_graph import compare_trace
    result = compare_trace(trace)          # one persisted trace, a plain mapping
    result.tokens                          # the closed divergence tokens; [] when it agrees
    result.unreadable                      # why the row could not be compared, or ""

Pure: no store, no network, no clock. Reading the rows is the caller's job. The shape of the
mapping, and what each token means, is in ``docs/TURN_GRAPH.md``.
"""

from cogno_observability.turn_graph.compare import (Comparison, align, compare_trace,
                                                    observed_terminal)
from cogno_observability.turn_graph.graph import (
    NODES,
    TERMINALS,
    UNREADABLE_REASONS,
    ExpectedWalk,
    Step,
    TurnFacts,
    expected_path,
    facts_from_trace,
)
from cogno_observability.turn_graph.observed import ObservedWalk, observed_path

__all__ = [
    "Comparison", "ExpectedWalk", "NODES", "ObservedWalk", "Step", "TERMINALS", "TurnFacts",
    "UNREADABLE_REASONS", "align", "compare_trace", "expected_path", "facts_from_trace",
    "observed_path", "observed_terminal",
]
