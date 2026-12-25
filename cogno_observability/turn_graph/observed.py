"""The OBSERVED path: what the turn's cost record says ran, and in which order.

The other half of the shadow. It reads ONLY ``trace["stages"]``, the list with one entry per model
call, and returns the sequence of nodes. It does not read the ledger, the ``guards`` or the route:
what this file knows about the turn is what the turn cost.

Three things in that list mislead whoever reads it as a sequence:

**1. A ``superego_voice`` of ZERO cost is not the voice.** An exit that called no model (a scope
block, a host that stopped the pipeline with an answer ready) is stamped
``stage="superego_voice", model="none"``. Read as a call, it says the voice ran on a turn that was
blocked BEFORE it. ``model == "none"`` tells them apart, and it is the only field that does.

**2. Without ``seq`` the list is NOT the order of the calls.** The canonical slots come first and
each one keeps the attempt that SURVIVED, so on a row without the stamp the ``ego`` at the top is
the last attempt and the one below is the first. Only when EVERY entry carries ``seq`` can they be
put in the real order. A row without the stamp is therefore unreadable as a sequence, and saying so
is the only honest reading of it. It has a price that must travel with the number: whatever class
of turns only ever appears without the stamp has no comparable row, and an agreement rate says
nothing about it.

**3. A re-stepped turn has TWO runs in the same list, and they cannot be separated.** When a repair
runs the turn again, the winning run absorbs the cost of the losing one. Each run has its own
``seq`` counter, both starting at 1, and ordering by ``seq`` INTERLEAVES them. No other field
separates them either. Those rows stay out, counted, with the reason written down: ``multi_run``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from cogno_observability.turn_graph.graph import (
    NODE_ID,
    NODE_NER,
    NODE_NOUMENO,
    NODE_VOICE,
    NODES,
    UNREADABLE_MULTI_RUN,
    UNREADABLE_NO_CALL_ORDER,
    Step,
    as_int,
)

#: The model name stamped on an exit that called no model. A constant and not a loose literal: the
#: day the writer renames it, every synthetic exit starts counting as a call to the voice, in
#: silence and in favour of the agreement.
SYNTHETIC_MODEL = "none"

# The PERCEPTION nodes run exactly once per run of the turn, so a repeated one is the signature of a
# re-step. It is the cheapest detector there is, and it does not depend on any repair mark.
_PERCEPTION = (NODE_NOUMENO, NODE_NER, NODE_ID)


@dataclass
class ObservedWalk:
    """The path read off the cost record, and what that record cannot say."""

    steps: "list[Step]" = field(default_factory=list)
    unreadable: str = ""
    # The turn left by a SYNTHETIC terminal (an answer with no model call). It is not a node: it is
    # a mark on the exit, and it lives here because only the cost record sees it.
    synthetic_terminal: bool = False
    # How many entries carried a stamped `attempt`. Attempts can be compared over these only, and
    # without the number nobody knows which fraction the comparison spoke about.
    stamped_attempts: int = 0

    def labels(self) -> "list[str]":
        return [s.label() for s in self.steps]


def _rows(trace: "Mapping[str, Any]") -> "list[Mapping[str, Any]]":
    stages = trace.get("stages") if isinstance(trace, Mapping) else None
    if not isinstance(stages, Sequence) or isinstance(stages, (str, bytes)):
        return []
    return [e for e in stages if isinstance(e, Mapping)]


def observed_path(trace: "Mapping[str, Any]") -> ObservedWalk:
    """Reads ``trace["stages"]`` as a sequence of nodes, or says why it cannot."""
    rows = _rows(trace)
    if not rows:
        return ObservedWalk(unreadable=UNREADABLE_NO_CALL_ORDER)

    known = [e for e in rows if str(e.get("stage") or "") in NODES]
    if not known:
        return ObservedWalk(unreadable=UNREADABLE_NO_CALL_ORDER)

    # (2) the order is the order only when ALL of them carry `seq`. Asked of the KNOWN entries,
    # which are the ones that enter the path: an entry of a stage this graph does not model cannot
    # make unreadable a sequence it reads whole.
    if not all(as_int(e.get("seq")) > 0 for e in known):
        return ObservedWalk(unreadable=UNREADABLE_NO_CALL_ORDER)

    # (3) two runs in the same list.
    for node in _PERCEPTION:
        if sum(1 for e in known if e.get("stage") == node) > 1:
            return ObservedWalk(unreadable=UNREADABLE_MULTI_RUN)

    steps: "list[Step]" = []
    synthetic = False
    stamped = 0
    for entry in sorted(known, key=lambda e: as_int(e.get("seq"))):
        node = str(entry.get("stage") or "")
        if node == NODE_VOICE and str(entry.get("model") or "") == SYNTHETIC_MODEL:
            # (1) a synthetic answer. It marks the exit and does NOT enter the path.
            synthetic = True
            continue
        attempt = as_int(entry.get("attempt"))
        if attempt:
            stamped += 1
        steps.append(Step(node, attempt))
    return ObservedWalk(steps=steps, synthetic_terminal=synthetic, stamped_attempts=stamped)
