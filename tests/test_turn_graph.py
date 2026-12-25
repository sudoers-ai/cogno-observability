"""The turn graph in shadow, and the proof that the comparator can DISAGREE.

A shadow that always agrees is not measuring, it is copying, and the two produce the same
percentage. So half of these tests put a KNOWN difference in the cost record and require it to
come out, with the right name, in the right place. The other half holds what keeps the two
readings apart: the file of the facts must not touch the cost record. Every trace is invented.
"""

from __future__ import annotations

import ast
import itertools
import pathlib

import pytest

from cogno_observability import turn_graph
from cogno_observability.turn_graph import (NODES, TERMINALS, UNREADABLE_REASONS, Step, TurnFacts,
                                            align, compare_trace, expected_path, facts_from_trace,
                                            observed_path, observed_terminal)
from cogno_observability.turn_graph.compare import (OBSERVED_NO_EXIT, OBSERVED_SYNTHETIC,
                                                    OBSERVED_TERMINALS, OBSERVED_VOICED,
                                                    TERMINAL_EXPECTS, VERDICT_AGREE,
                                                    VERDICT_EXTRA, VERDICT_MISSING,
                                                    VERDICT_UNDECIDABLE, VERDICTS, Cell)
from cogno_observability.turn_graph.graph import (TERMINAL_HANDOFF, TERMINAL_PII_BLOCKED,
                                                  TERMINAL_SCOPE_BLOCKED, TERMINAL_VOICED,
                                                  UNREADABLE_MULTI_RUN, UNREADABLE_NO_CALL_ORDER,
                                                  UNREADABLE_NO_GUARDS, UNREADABLE_NO_PERCEPTION,
                                                  ExpectedWalk, as_int)

_PACKAGE = pathlib.Path(turn_graph.__file__).resolve().parent


def _stage(stage: str, seq: int, *, attempt: int = 0, model: str = "a-model") -> dict:
    entry = {"stage": stage, "seq": seq, "model": model, "slot": "final"}
    if attempt:
        entry["attempt"] = attempt
    return entry


def _trace(*, route: str = "EGO", verdicts=(True,), held: bool = False, committed: bool = False,
           id_blocked: bool = False, superego_blocked: bool = False, scope: bool = False,
           stages=None) -> dict:
    """A minimal trace whose two records agree: the starting point of every mutation below."""
    trace: dict = {
        "noumeno": {}, "ner": {},
        "id": {"blocked": id_blocked, "route": route},
        "superego": {"blocked": superego_blocked},
        "ego": {"held": [{"tool": "a_tool"}] if held else []},
        "guards": {"judge_approved": verdicts[-1] if verdicts else True,
                   "judge_attempts": len(verdicts) + (1 if held else 0),
                   "committed": committed},
    }
    if verdicts:
        trace["judge"] = {"ledger": [{"attempt": i, "approved": v}
                                     for i, v in enumerate(verdicts, 1)]}
    if stages is not None:
        trace["stages"] = stages
        return trace
    calls: "list[tuple[str, int]]" = [("noumeno", 0), ("ner", 0), ("id", 0)]
    if scope:
        calls.append(("superego_scope", 0))
    if route == "EGO":
        for k, _ in enumerate(verdicts, 1):
            calls += [("ego", k), ("superego_judge", k)]
        if held:
            calls.append(("ego", len(verdicts) + 1))
    calls.append(("superego_voice", 0))
    trace["stages"] = [_stage(name, seq, attempt=k) for seq, (name, k) in enumerate(calls, 1)]
    return trace


def _mutated(trace: dict, change) -> dict:
    """A copy of the trace with ``change`` applied to its COST record only."""
    rows = [dict(e) for e in trace["stages"]]
    change(rows)
    return {**trace, "stages": rows}


def _first(rows: "list[dict]", stage: str) -> int:
    return next(i for i, e in enumerate(rows) if e["stage"] == stage)


# ── what keeps the two readings apart ────────────────────────────────────────────────────────

def test_facts_never_read_the_cost_record():
    """The rule is about the SOURCE, so it is checked in the source. A test that only mutated the
    cost record would pass over a ``graph.py`` that read it for a decision that happened not to
    move. Docstrings are left out: they talk about the column, and the rule is about the code."""
    tree = ast.parse((_PACKAGE / "graph.py").read_text(encoding="utf-8"))
    docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                  if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef))
                  and node.body and isinstance(node.body[0], ast.Expr)
                  and isinstance(node.body[0].value, ast.Constant)}
    named = [node for node in ast.walk(tree)
             if (isinstance(node, ast.Constant) and node.value == "stages"
                 and id(node) not in docstrings)
             or (isinstance(node, ast.Name) and node.id == "stages")
             or (isinstance(node, ast.Attribute) and node.attr == "stages")]
    assert not named, "graph.py read the cost record: the two sides are no longer independent"

    trace = _trace()
    before = facts_from_trace(trace)
    trace["stages"] = []
    assert facts_from_trace(trace) == before


def test_no_module_of_the_package_imports_the_shadow():
    """It is a parallel reader: while nothing else imports it, nothing here can be on the path of a
    turn, neither by mistake nor by convenience."""
    root = _PACKAGE.parent
    offenders = []
    for path in root.rglob("*.py"):
        if "turn_graph" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                     [node.module or "", *(a.name for a in node.names)]
                     if isinstance(node, ast.ImportFrom) else [])
            if any("turn_graph" in n for n in names):
                offenders.append(path.name)
    assert offenders == []


def test_a_coherent_turn_agrees_step_by_step():
    result = compare_trace(_trace())
    assert result.tokens == [] and result.diverged is False
    assert result.agreed == result.compared == 6
    assert result.expected_labels == ["noumeno", "ner", "id", "superego_scope", "ego@1",
                                      "superego_judge@1", "superego_voice"]
    assert result.observed_labels == ["noumeno", "ner", "id", "ego@1", "superego_judge@1",
                                      "superego_voice"]
    assert result.stamped_attempts == 2
    assert (result.terminal_expected, result.terminal_observed) == (TERMINAL_VOICED,
                                                                    OBSERVED_VOICED)


# ── the proof: it DISAGREES when a known difference is put there ─────────────────────────────

def test_a_dropped_judge_call_is_caught():
    trace = _trace(verdicts=(False, True))
    assert compare_trace(trace).tokens == []
    mutated = _mutated(trace, lambda rows: rows.pop(_first(rows, "superego_judge")))
    assert compare_trace(mutated).tokens == ["missing:superego_judge"]


def test_a_dropped_voice_call_is_caught_and_so_is_the_exit():
    mutated = _mutated(_trace(), lambda rows: rows.pop())
    result = compare_trace(mutated)
    assert result.tokens == ["missing:superego_voice",
                             f"terminal:{TERMINAL_VOICED}->{OBSERVED_NO_EXIT}"]
    assert result.diverged


def test_an_extra_call_at_the_end_is_caught():
    mutated = _mutated(_trace(), lambda rows: rows.append(_stage("ego", 99, attempt=2)))
    result = compare_trace(mutated)
    assert "extra:ego" in result.tokens
    assert result.cells[-1].observed == Step("ego", 2) and result.cells[-1].expected is None


def test_a_swapped_attempt_is_one_token_and_not_a_missing_plus_an_extra():
    def swap(rows):
        rows[_first(rows, "ego")]["attempt"] = 8
    assert compare_trace(_mutated(_trace(verdicts=(False, True)), swap)).tokens == ["attempt:ego"]


def test_one_extra_call_in_the_middle_costs_one_token_and_not_a_cascade():
    """Position by position, one extra node shifts everything after it and one divergence reads as
    four. The alignment by common subsequence is what this count proves."""
    def insert(rows):
        rows.insert(4, _stage("ego", 0, attempt=9))
        for i, row in enumerate(rows, 1):
            row["seq"] = i
    assert compare_trace(_mutated(_trace(verdicts=(False, False, True)), insert)).tokens == [
        "extra:ego"]


# ── the edges of the graph ───────────────────────────────────────────────────────────────────

def test_the_held_attempt_runs_without_a_judge():
    result = compare_trace(_trace(verdicts=(), held=True))
    assert result.tokens == []
    assert "ego@1" in result.expected_labels
    assert not any(label.startswith("superego_judge") for label in result.expected_labels)


def test_a_rejected_turn_that_committed_expects_no_voice_at_all():
    walk = expected_path(facts_from_trace(_trace(verdicts=(False,), committed=True)))
    assert walk.terminal == TERMINAL_HANDOFF and "superego_voice" not in walk.labels()
    # …and a cost record that shows the voice on that branch is a divergence of the exit too
    tokens = compare_trace(_trace(verdicts=(False,), committed=True)).tokens
    assert tokens == ["extra:superego_voice", f"terminal:{TERMINAL_HANDOFF}->{OBSERVED_VOICED}"]


def test_a_rejected_turn_that_wrote_nothing_still_voices():
    walk = expected_path(facts_from_trace(_trace(verdicts=(False,), committed=False)))
    assert walk.terminal == TERMINAL_VOICED and walk.labels()[-1] == "superego_voice"


def test_a_pii_block_stops_before_the_scope_guard():
    trace = _trace(id_blocked=True, superego_blocked=True, verdicts=(), stages=[
        _stage("noumeno", 1), _stage("ner", 2), _stage("id", 3),
        _stage("superego_voice", 4, model="none")])
    walk = expected_path(facts_from_trace(trace))
    assert walk.terminal == TERMINAL_PII_BLOCKED and "superego_scope" not in walk.labels()
    assert facts_from_trace(trace).scope_blocked is False
    assert compare_trace(trace).tokens == []


def test_a_scope_block_expects_a_synthetic_exit():
    """``model="none"`` is an exit that called no model. Read as a call, it would say the voice ran
    on a turn that was blocked before it."""
    trace = _trace(route="SUPEREGO", verdicts=(), superego_blocked=True, stages=[
        _stage("noumeno", 1), _stage("ner", 2), _stage("id", 3), _stage("superego_scope", 4),
        _stage("superego_voice", 5, model="none")])
    result = compare_trace(trace)
    assert (result.terminal_expected, result.terminal_observed) == (TERMINAL_SCOPE_BLOCKED,
                                                                    OBSERVED_SYNTHETIC)
    assert result.tokens == [] and "superego_voice" not in result.observed_labels


@pytest.mark.parametrize("scope", [True, False])
def test_the_scope_guard_is_undecidable_when_it_did_not_block(scope):
    """Both ways, it ran and it did not run: the row does not say whether one was configured."""
    result = compare_trace(_trace(scope=scope))
    verdicts = [c.verdict for c in result.cells
                if (c.expected or c.observed).node == "superego_scope"]
    assert verdicts == [VERDICT_UNDECIDABLE] and result.tokens == []
    assert result.undecidable == 1 and result.agreed == result.compared == 6


def test_an_ego_that_ran_off_route_is_reported():
    """The route says SUPEREGO and the EGO ran all the same. If ``ego_expected`` also accepted
    "there was a judge", this class would be invisible by construction."""
    trace = _trace(route="SUPEREGO")
    trace["stages"] = _trace(route="EGO")["stages"]
    assert compare_trace(trace).tokens == ["extra:ego", "extra:superego_judge"]


def test_every_fact_comes_from_its_own_field():
    trace = _trace(verdicts=(False,), held=True, committed=True, superego_blocked=True)
    assert facts_from_trace(trace) == TurnFacts(
        perceived=True, id_blocked=False, route="EGO", scope_blocked=True, judge_verdicts=(False,),
        judge_attempts=2, judge_approved=False, held=True, committed=True)
    trace["id"]["route"] = None
    assert facts_from_trace(trace).route == ""
    assert TurnFacts() == TurnFacts(perceived=False, id_blocked=False, scope_blocked=False,
                                    judge_attempts=0, held=False, committed=False)


def test_the_verdicts_are_ordered_by_the_field_and_not_by_the_list():
    trace = _trace(verdicts=(False, True))
    trace["judge"]["ledger"].reverse()
    assert facts_from_trace(trace).judge_verdicts == (False, True)
    trace["judge"]["ledger"] = "not a list"
    assert facts_from_trace(trace).judge_verdicts == ()


def test_json_booleans_written_as_text_are_read_and_nothing_else_is():
    trace = _trace(verdicts=(False,), committed=True)
    trace["guards"].update(committed="true", judge_approved="false")
    facts = facts_from_trace(trace)
    assert facts.committed is True and facts.judge_approved is False
    trace["guards"].update(committed="yes", judge_approved=None)
    facts = facts_from_trace(trace)
    assert facts.committed is False and facts.judge_approved is None


# ── what the instrument states it cannot read ────────────────────────────────────────────────

@pytest.mark.parametrize("row", [None, "a string", ["a", "list"]])
def test_a_row_that_is_not_a_mapping_has_no_facts(row):
    assert facts_from_trace(row).unreadable == UNREADABLE_NO_GUARDS
    assert observed_path(row).unreadable == UNREADABLE_NO_CALL_ORDER


def test_a_row_without_guards_is_not_compared_and_its_reason_wins():
    trace = _trace()
    trace.pop("guards")
    assert compare_trace(trace).unreadable == UNREADABLE_NO_GUARDS
    trace["stages"] = []                       # both sides speak: the whole row's reason wins
    assert compare_trace(trace).unreadable == UNREADABLE_NO_GUARDS


def test_a_row_without_perception_has_nothing_to_walk():
    trace = _trace()
    trace.pop("ner")
    assert compare_trace(trace).unreadable == UNREADABLE_NO_PERCEPTION
    assert expected_path(TurnFacts()).unreadable == UNREADABLE_NO_PERCEPTION


@pytest.mark.parametrize("stages", [[], None, "text", [{"stage": "a_new_stage", "seq": 1}]])
def test_a_cost_record_with_no_known_entry_is_not_a_sequence(stages):
    trace = {**_trace(), "stages": stages}
    assert observed_path(trace).unreadable == UNREADABLE_NO_CALL_ORDER


def test_a_row_without_seq_cannot_be_read_as_a_sequence():
    def unstamp(rows):
        for row in rows:
            row.pop("seq")
    trace = _mutated(_trace(verdicts=(False, True)), unstamp)
    assert compare_trace(trace).unreadable == UNREADABLE_NO_CALL_ORDER


def test_the_order_is_the_stamp_and_not_the_place_in_the_list():
    trace = _mutated(_trace(verdicts=(False, True)), lambda rows: rows.reverse())
    assert compare_trace(trace).tokens == []


def test_a_re_stepped_turn_is_declared_multi_run():
    trace = _trace()
    trace["stages"] = trace["stages"] + [dict(row) for row in trace["stages"]]
    assert compare_trace(trace).unreadable == UNREADABLE_MULTI_RUN


def test_an_unknown_stage_name_does_not_make_the_row_unreadable():
    trace = _mutated(_trace(), lambda rows: rows.append({"stage": "a_new_stage", "model": "m"}))
    assert compare_trace(trace).tokens == []


@pytest.mark.parametrize("value,expected", [(3, 3), ("4", 4), (None, 0), ("x", 0), ([], 0)])
def test_an_odd_value_in_a_number_column_reads_zero(value, expected):
    assert as_int(value) == expected


# ── the alphabet ─────────────────────────────────────────────────────────────────────────────

def test_the_divergence_alphabet_is_closed():
    """A token built out of what the row said would be a token nobody can enumerate, and it would
    carry the row's text into a report."""
    trace = _trace(route="SUPEREGO")
    trace["id"]["route"] = "<anything a model may have written>"
    trace["stages"] = [*_trace()["stages"][:-1]]
    tokens = compare_trace(trace).tokens
    assert tokens
    for token in tokens:
        kind, _, rest = token.partition(":")
        assert kind in ("missing", "extra", "attempt", "terminal")
        if kind == "terminal":
            left, _, right = rest.partition("->")
            assert left in TERMINALS and right in OBSERVED_TERMINALS
        else:
            assert rest in NODES


def test_the_vocabulary_is_these_words():
    """They are what a report counts by, and what the rows and the reports already written say."""
    assert NODES == ("noumeno", "ner", "id", "superego_scope", "ego", "superego_judge",
                     "superego_voice")
    assert TERMINALS == ("voiced", "pii_blocked", "scope_blocked", "human_handoff")
    assert OBSERVED_TERMINALS == ("voiced", "synthetic", "none")
    assert VERDICTS == ("agree", "missing", "extra", "attempt", "undecidable")
    assert UNREADABLE_REASONS == ("no_guards", "no_perception", "multi_run", "no_call_order")


def test_every_terminal_has_a_prediction_and_every_reason_is_listed():
    assert set(TERMINAL_EXPECTS) == set(TERMINALS)
    assert set(TERMINAL_EXPECTS.values()) == set(OBSERVED_TERMINALS)
    assert set(UNREADABLE_REASONS) == {UNREADABLE_NO_GUARDS, UNREADABLE_NO_PERCEPTION,
                                       UNREADABLE_MULTI_RUN, UNREADABLE_NO_CALL_ORDER}


def test_a_cell_names_its_node_whichever_side_carries_it():
    assert Cell(VERDICT_MISSING, expected=Step("ner")).token() == "missing:ner"
    assert Cell(VERDICT_EXTRA, observed=Step("ego", 2)).token() == "extra:ego"
    assert Cell(VERDICT_AGREE, expected=Step("id"), observed=Step("id")).token() == ""
    assert Cell(VERDICT_EXTRA).token() == VERDICT_EXTRA
    assert set(VERDICTS) >= {VERDICT_AGREE, VERDICT_MISSING, VERDICT_EXTRA, VERDICT_UNDECIDABLE}


def _longest_common(left: str, right: str) -> int:
    """The longest common subsequence, by trying them all: slow, and shares nothing with the code."""
    subsequences = {"".join(c) for n in range(len(right) + 1)
                    for c in itertools.combinations(right, n)}
    return max(n for n in range(len(left) + 1)
               for c in itertools.combinations(left, n) if "".join(c) in subsequences)


def test_the_alignment_never_reports_more_divergences_than_there_are():
    """Every pair of short walks: the agreed cells are as many as a common subsequence can have, and
    each step of each side appears once, in its own order."""
    names = {"e": "ego", "j": "superego_judge"}
    walks = ["".join(w) for n in range(5) for w in itertools.product("ej", repeat=n)]
    for left, right in itertools.product(walks, walks):
        observed = turn_graph.ObservedWalk([Step(names[c]) for c in right])
        cells = align(ExpectedWalk([Step(names[c]) for c in left]), observed)
        assert sum(c.verdict == VERDICT_AGREE for c in cells) == _longest_common(left, right)
        assert [c.expected for c in cells if c.expected] == [Step(names[c]) for c in left]
        assert [c.observed for c in cells if c.observed] == [Step(names[c]) for c in right]


def test_align_and_the_exit_work_on_walks_built_by_hand():
    observed = observed_path({"stages": [_stage("ner", 1)]})
    cells = align(ExpectedWalk([Step("noumeno"), Step("ner")]), observed)
    assert [c.token() for c in cells] == ["missing:noumeno", ""]
    assert observed_terminal(observed) == OBSERVED_NO_EXIT
