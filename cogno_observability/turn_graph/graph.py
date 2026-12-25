"""The turn as a GRAPH: the nodes, the edges, and the path a turn's FACTS imply.

This is the DECLARATIVE half of the shadow. It does not read the turn's cost record (the list of
per-call entries) and holds nothing that could. It walks the pipeline's canonical graph (what
``cogno_soma.pipeline.Pipeline.run_turn`` executes) using only the DECISIONS the turn recorded,
and returns the sequence of nodes those decisions oblige.

**Why this is a measurement and not a copy.** A trace keeps the same run TWICE, by two writers:

    the DECISION record   ``trace["judge"]["ledger"]``, ``trace["guards"]``, ``trace["id"]``:
                          written by the correction loop, one entry per verdict;
    the COST record       the list of stage entries: one entry per model call.

Neither is derived from the other. A path computed from the first and compared with the second
can therefore DISAGREE, and that is what it is for (:mod:`cogno_observability.turn_graph.compare`).

**It is never on the path it checks.** Nothing here runs on a live turn and nothing on an
execution path imports it: a shadow is an independent check only while it is not the thing being
checked. ``tests/test_turn_graph.py`` holds that over the package.

The graph, as the pipeline executes it::

    NOUMENO → NER → ID ─┬─ [id.blocked]      ──────────────────────────→ ⟂ pii_blocked
                        │
                        ├─ [scope configured] → SCOPE ─ [blocked] ─────→ ⟂ scope_blocked
                        │
                        ├─ [route == EGO] → ( EGO@k → JUDGE@k )* ─┬─ [rejected and committed] → ⟂ handoff
                        │                     └ [a confirmation gate held: EGO@k, no JUDGE]
                        └──────────────────────────────────────── VOICE ⟂ voiced
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

# ── the CLOSED alphabet of the nodes ─────────────────────────────────────────────────────────
#
# Closed because whoever counts needs finite columns, and a node born from a name found in a trace
# is a node nobody can enumerate. The names are those of ``StageMetrics.stage``, which is how the
# observed side sees them; the matching is done in ``observed.py`` and not here, so this file can
# be read without the shape of the column beside it.
NODE_NOUMENO = "noumeno"
NODE_NER = "ner"
NODE_ID = "id"
NODE_SCOPE = "superego_scope"
NODE_EGO = "ego"
NODE_JUDGE = "superego_judge"
NODE_VOICE = "superego_voice"

NODES: "tuple[str, ...]" = (NODE_NOUMENO, NODE_NER, NODE_ID, NODE_SCOPE,
                            NODE_EGO, NODE_JUDGE, NODE_VOICE)

# ── the TERMINALS, which are not nodes ───────────────────────────────────────────────────────
#
# A terminal is not a call: it is the DOOR the turn left by. Keeping it out of the node sequence is
# what lets a report say "the path agrees but the exit does not": two different statements that one
# mixed vocabulary would make indistinguishable.
TERMINAL_VOICED = "voiced"
TERMINAL_PII_BLOCKED = "pii_blocked"
TERMINAL_SCOPE_BLOCKED = "scope_blocked"
TERMINAL_HANDOFF = "human_handoff"

TERMINALS: "tuple[str, ...]" = (TERMINAL_VOICED, TERMINAL_PII_BLOCKED,
                                TERMINAL_SCOPE_BLOCKED, TERMINAL_HANDOFF)

# ── why a row is not comparable ──────────────────────────────────────────────────────────────
#
# A denominator without this list is a wrong denominator. Each reason is a POPULATION and not an
# error: the row exists, it is intact, and the instrument states that it cannot read it, which is a
# different statement from "there is no divergence".
UNREADABLE_NO_GUARDS = "no_guards"          # a row with no `guards` block: no facts
UNREADABLE_NO_PERCEPTION = "no_perception"  # no `noumeno`/`ner`/`id`: nothing to walk
UNREADABLE_MULTI_RUN = "multi_run"          # the turn ran twice (a re-step): see observed.py
UNREADABLE_NO_CALL_ORDER = "no_call_order"  # no `seq`: the list is not the order of the calls

UNREADABLE_REASONS: "tuple[str, ...]" = (UNREADABLE_NO_GUARDS, UNREADABLE_NO_PERCEPTION,
                                         UNREADABLE_MULTI_RUN, UNREADABLE_NO_CALL_ORDER)


@dataclass(frozen=True)
class Step:
    """One step of the path: the node and, when the loop numbers it, the attempt.

    ``optional`` marks a node whose PRESENCE the trace does not decide. Today that is the scope
    guard alone: whether it runs depends on the persona's configuration, which the row does not
    keep. An optional step never counts as agreement nor as divergence; it goes to a bucket of its
    own. Calling it agreement would invent a hit, and calling it divergence would blame the
    measured turn for something the instrument does not know.
    """

    node: str
    attempt: int = 0
    optional: bool = False

    def same_node(self, other: "Step") -> bool:
        return self.node == other.node

    def label(self) -> str:
        return f"{self.node}@{self.attempt}" if self.attempt else self.node


@dataclass(frozen=True)
class TurnFacts:
    """The turn's DECISIONS, and no reading of the cost record.

    That separation is the whole experiment. If one fact here came from the cost record, the
    expected path would be a function of the observed one and the comparison would always agree,
    which is how a shadow stops measuring without anybody seeing it.
    ``test_facts_never_read_the_cost_record`` holds the rule over the SOURCE, not over the result.
    """

    perceived: bool = False
    id_blocked: bool = False
    route: str = ""
    scope_blocked: bool = False
    judge_verdicts: "tuple[bool, ...]" = ()
    judge_attempts: int = 0
    judge_approved: "Optional[bool]" = None
    held: bool = False
    committed: bool = False
    # For the report only: it is not part of the walk.
    unreadable: str = ""

    @property
    def ego_expected(self) -> bool:
        """The route decides, and ONLY the route.

        The temptation is to add ``judge_attempts > 0`` ("there was a judge, so there was an
        EGO"), and it erases exactly what there is to find: a turn routed to the voice whose
        executor runs all the same, because a confirmation the contact just gave has to be
        dispatched ("yes" is a social sentence, and the call it confirms still has to run). Read
        off the verdicts, that class would be invisible BY CONSTRUCTION.

        A trace has no field that says the route was overridden on purpose, so "the route was
        legitimately ignored" and "the router was wrong" look the same to whoever reads the row.
        The divergence reported here is that ambiguity, not an accusation of the router.
        """
        return self.route == "EGO"


@dataclass
class ExpectedWalk:
    """What the graph says this turn had to do."""

    steps: "list[Step]" = field(default_factory=list)
    terminal: str = TERMINAL_VOICED
    unreadable: str = ""

    def labels(self) -> "list[str]":
        return [s.label() for s in self.steps]


def _block(trace: "Mapping[str, Any]", key: str) -> "Mapping[str, Any]":
    value = trace.get(key)
    return value if isinstance(value, Mapping) else {}


def _bool(value: Any) -> bool:
    return value is True or value == "true"


def as_int(value: Any) -> int:
    """An integer out of a JSON column, or 0. It does not raise on a value that is not a number:
    the row is data, not code, and one odd row must not abort a run over all the others (there is
    a bucket for "this row could not be read")."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def facts_from_trace(trace: "Mapping[str, Any]") -> TurnFacts:
    """The facts of one persisted trace, from the DECISION blocks only.

    Returns ``unreadable`` filled in instead of raising: a row the instrument cannot read is a
    population to count, not a run to abort.
    """
    if not isinstance(trace, Mapping):
        return TurnFacts(unreadable=UNREADABLE_NO_GUARDS)
    guards = _block(trace, "guards")
    if not guards:
        # Without the `guards` block there is no `judge_approved`, `judge_attempts` or
        # `committed`, three of the five facts that decide the loop.
        return TurnFacts(unreadable=UNREADABLE_NO_GUARDS)
    if not all(k in trace for k in ("noumeno", "ner", "id")):
        return TurnFacts(unreadable=UNREADABLE_NO_PERCEPTION)

    idb = _block(trace, "id")
    sup = _block(trace, "superego")
    ego = _block(trace, "ego")
    id_blocked = _bool(idb.get("blocked"))

    ledger = _block(trace, "judge").get("ledger")
    verdicts: "list[bool]" = []
    if isinstance(ledger, Sequence) and not isinstance(ledger, (str, bytes)):
        rows = [e for e in ledger if isinstance(e, Mapping)]
        # Sorted by the `attempt` the entry itself carries, and not by its place in the list. The
        # two are the same today; the field is the statement, and the position stops being one the
        # day the list is reordered for another reason.
        rows.sort(key=lambda e: as_int(e.get("attempt")))
        verdicts = [_bool(e.get("approved")) for e in rows]

    held = bool(ego.get("held"))
    approved = guards.get("judge_approved")
    return TurnFacts(
        perceived=True,
        id_blocked=id_blocked,
        route=str(idb.get("route") or ""),
        # `superego.blocked` is the scope guard's block, unless the ID had already blocked, and
        # then it is the PII one. The order is the pipeline's: inverted, a turn blocked for PII
        # would report a scope guard that never ran.
        scope_blocked=(not id_blocked) and _bool(sup.get("blocked")),
        judge_verdicts=tuple(verdicts),
        judge_attempts=as_int(guards.get("judge_attempts")),
        judge_approved=None if approved is None else _bool(approved),
        held=held,
        committed=_bool(guards.get("committed")),
    )


def expected_path(facts: TurnFacts) -> ExpectedWalk:
    """Walks the graph with these facts. Pure: same input, same path."""
    if facts.unreadable:
        return ExpectedWalk(unreadable=facts.unreadable)
    if not facts.perceived:
        return ExpectedWalk(unreadable=UNREADABLE_NO_PERCEPTION)

    steps = [Step(NODE_NOUMENO), Step(NODE_NER), Step(NODE_ID)]

    # ⟂ PII: the ID blocks BEFORE the scope guard, so the scope guard does not run.
    if facts.id_blocked:
        return ExpectedWalk(steps, terminal=TERMINAL_PII_BLOCKED)

    # The scope guard is the one edge the row does not decide: whether one is configured belongs to
    # the persona and is not in the trace. When it BLOCKED, though, it is decidable: it ran, by
    # definition. Only the case that did not block stays optional.
    if facts.scope_blocked:
        steps.append(Step(NODE_SCOPE))
        return ExpectedWalk(steps, terminal=TERMINAL_SCOPE_BLOCKED)
    steps.append(Step(NODE_SCOPE, optional=True))

    if facts.ego_expected:
        for k, _ in enumerate(facts.judge_verdicts, 1):
            steps.append(Step(NODE_EGO, k))
            steps.append(Step(NODE_JUDGE, k))
        if facts.held:
            # A confirmation gate: the EGO held a call, the loop leaves with a SYNTHETIC verdict
            # and the judge is not called. The attempt exists in the cost record and has no entry
            # in the ledger, which is why the number of attempts and the length of the ledger
            # differ by one, on purpose.
            steps.append(Step(NODE_EGO, len(facts.judge_verdicts) + 1))
        if facts.judge_approved is False and facts.committed:
            # Rejected with a write already done: it goes to a human and the VOICE does not run.
            return ExpectedWalk(steps, terminal=TERMINAL_HANDOFF)

    steps.append(Step(NODE_VOICE))
    return ExpectedWalk(steps, terminal=TERMINAL_VOICED)
