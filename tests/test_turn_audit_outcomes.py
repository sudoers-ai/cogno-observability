"""How a turn ended, and the contact-day indicators: every rule, its order, and its denominator."""

from __future__ import annotations

import dataclasses
from datetime import timedelta

import pytest

from cogno_observability.turn_audit import (ChoiceSection, OutcomeNames, Outcomes, OutcomeTurn,
                                            SatisfactionRule)
from cogno_observability.turn_audit.outcomes import (NO_SIGNALS, TurnSignals, is_task_turn,
                                                     outcome_recorded)
from turn_audit_fixtures import DAY, NOON, OUT, SATISFACTION, day_satisfaction, marks

ORDER = OUT.names.outcomes


def ended(stop="completed", **more):
    return {"outcome": {"stop_reason": stop, **more}}


#: One trace per rule, each holding ALSO the evidence of every rule after it, so the order is what
#: decides.
LAYERS = [
    ("handoff", ended("human_handoff")),
    ("refused", ended("scope_blocked")),
    ("exhausted", {"guards": {"exhaustion_reason": "budget"}}),
    ("stall", {"grounding": {"outcome": "gave_up"}}),
    ("awaiting_confirmation", {"ego": {"held": [{"tool": "book"}]}}),
    ("asked", {"menu_question": {"rendered": 2}}),
    ("resolved_write", {"guards": {"committed": True}}),
    ("resolved_read", {"ego": {"tools": [{"tool": "find", "ok": True}]}}),
    ("resolved_reply", {"ego": {"ran": True}}),
]


def merge(*parts):
    out: dict = {}
    for part in parts:
        for key, block in part.items():
            out[key] = {**out.get(key, {}), **block}
    return out


@pytest.mark.parametrize("name", [name for name, _ in LAYERS])
def test_the_first_rule_that_matches_wins(name):
    at = [n for n, _ in LAYERS].index(name)
    later = [part for n, part in reversed(LAYERS[at + 1:]) if n != "resolved_write" or at > 4]
    if name in ("exhausted", "stall"):
        later = [part for n, part in reversed(LAYERS[at + 1:])]
    assert OUT.turn_outcome(merge(*later, LAYERS[at][1])) == name


def test_the_alphabet_is_closed_and_in_the_order_the_rules_are_tried():
    assert ORDER == (*[name for name, _ in LAYERS], "undetermined")
    assert OUT.names.resolved == {"resolved_write", "resolved_read", "resolved_reply"}


@pytest.mark.parametrize("trace", [None, "text", [], {}, {"ego": "x"}, {"ego": {"ran": 1}}],
                         ids=["none", "text", "list", "empty", "no-block", "ran-is-not-true"])
def test_what_cannot_be_read_is_undetermined_and_never_resolved(trace):
    assert OUT.turn_outcome(trace) == "undetermined"


def test_a_rule_that_raises_is_doubt():
    class Bad(dict):
        def get(self, *_):
            raise RuntimeError("no")
    assert OUT.turn_outcome(Bad()) == "undetermined"
    assert OUT.turn_signals(Bad()) == NO_SIGNALS


@pytest.mark.parametrize("block", [{"needs_handoff": True}, {"handoff_session_id": "h-1"}],
                         ids=["the-signal", "the-session"])
def test_a_handoff_the_stop_reason_does_not_say_is_read_all_the_same(block):
    assert OUT.turn_outcome(ended("completed", **block)) == "handoff"


@pytest.mark.parametrize("block", [{"needs_handoff": 1}, {"handoff_session_id": "  "},
                                   {"handoff_session_id": 7}], ids=["not-true", "blank", "number"])
def test_what_only_resembles_a_handoff_is_not_one(block):
    assert OUT.turn_outcome(ended("completed", **block)) == "undetermined"


def test_the_refusal_has_a_proxy_only_on_a_row_that_records_no_outcome():
    blocked = {"superego": {"blocked": True}}
    assert OUT.turn_outcome(blocked) == "refused"
    assert OUT.turn_outcome({**blocked, "ego": {"ran": True}}) == "resolved_reply"
    assert OUT.turn_outcome({**blocked, **ended()}) == "undetermined"
    assert OUT.turn_outcome(ended("pii_blocked")) == "refused"


@pytest.mark.parametrize("reason", ["", None, 3, True], ids=repr)
def test_a_reason_is_a_word(reason):
    assert OUT.turn_outcome({"guards": {"exhaustion_reason": reason}}) == "undetermined"


def test_a_net_that_swapped_the_reply_is_a_stall_only_when_it_fired():
    assert OUT.turn_outcome({"guards": {"nets": {"loop_cap": 1}}}) == "stall"
    assert OUT.turn_outcome({"guards": {"nets": {"loop_cap": 0, "other_net": 3}}}) == "undetermined"


def test_a_held_call_beside_a_write_is_a_write():
    assert OUT.turn_outcome({"ego": {"held": [{}]}, "guards": {"committed": True}}) == "resolved_write"


def test_asked_reads_the_clarification_and_each_section_and_never_the_guards():
    assert OUT.turn_outcome(ended("needs_clarification")) == "asked"
    assert OUT.turn_outcome({"shelf_question": {"rendered": 1}}) == "asked"
    assert OUT.turn_outcome({"shelf_question": {"rendered": 0}}) == "undetermined"
    assert OUT.turn_outcome({"scope": {"did_you_mean": {"rendered": 3}}}) == "undetermined"


def test_a_read_of_a_discarded_attempt_is_a_read_of_the_turn():
    assert OUT.turn_outcome({"ego": {"discarded_tools": [{"ok": True}]}}) == "resolved_read"
    assert OUT.turn_outcome({"ego": {"discarded_tools": [{"ok": 1}, "x"]}}) == "undetermined"
    assert OUT.turn_outcome({"ego": {"tools": ["x", {"ok": True}]}}) == "resolved_read"


def test_task_and_recorded():
    assert is_task_turn({"ner": {"intent": "ACTION_REQUEST"}})
    assert is_task_turn({"ner": {"intent": "INFORMATION_REQUEST"}})
    assert not is_task_turn({"ner": {"intent": "SOCIAL"}})
    assert is_task_turn(None) is False and is_task_turn({}) is False
    assert outcome_recorded(ended()) and not outcome_recorded({"outcome": "x"})
    assert not outcome_recorded(None)


LEDGER = {"judge": {"approved": True, "ledger": [
    {"approved": False, "verdict_read": "boolean", "repairs": ["fixed:superego_judge", "free text"]},
    {"approved": False, "source": "outbox_net", "verdict_read": "boolean", "repairs": []},
    {"approved": False, "skipped": "budget", "verdict_read": "boolean", "repairs": []},
    {"approved": True, "verdict_read": "string", "repairs": [], "fast_repairs": []},
    "not a row"]}}


def test_the_judge_is_not_charged_with_what_a_net_or_nobody_rejected():
    assert OUT.judge_facts(LEDGER) == {"judge_rejections": 1, "presend_rejections": 1}
    assert OUT.judge_facts(None) == {"judge_rejections": 0, "presend_rejections": 0}


def test_a_source_that_is_not_a_declared_net_is_the_judge():
    rows = [{"approved": False, "source": s} for s in ("judge", ["outbox_net"], None, "outbox_net")]
    assert OUT.judge_facts({"judge": {"ledger": rows}}) == {"judge_rejections": 3, "presend_rejections": 1}


def test_the_reads_and_the_recovery_are_the_judges_own():
    found = OUT.turn_signals(LEDGER)
    assert found.judge_verdict_reads == ("boolean", "string")
    assert found.judge_recovered is True
    still = {"judge": {**LEDGER["judge"], "approved": False}}
    assert OUT.turn_signals(still).judge_recovered is False
    clean = {"judge": {"approved": True, "ledger": [{"approved": True}]}}
    assert OUT.turn_signals(clean).judge_recovered is False
    assert OUT.turn_signals(clean).judge_verdict_reads == ()


def test_repairs_have_one_entry_per_reply_and_an_empty_list_is_a_reply():
    trace = {**LEDGER, "ner": {"repairs": []}, "noumeno": {"repairs": "x"},
             "scope": {"repairs": ["fixed:superego_scope"],
                       "did_you_mean": {"repairs": ["fixed:superego_select"]}}}
    assert OUT.repairs_of(trace) == (
        ("ner", ((),)), ("guard", (("fixed:superego_scope",),)),
        ("judge", (("fixed:superego_judge",), ())), ("judge_fast", ((),)),
        ("selector", (("fixed:superego_select",),)))
    assert OUT.repairs_of(None) == ()


def test_without_a_table_of_marks_a_mark_is_counted_and_its_text_never_kept():
    blind = Outcomes(marks(closed_repairs=None), SATISFACTION)
    assert blind.repairs_of({"ner": {"repairs": ["what somebody wrote", 4]}}) == (
        ("ner", (("other", "other"),)),)


def test_sentiment():
    def said(word):
        return {"ner": {"sentiment": word}}
    assert [OUT.negative_sentiment(said(w)) for w in ("UPSET", "FLAT", "GLAD", "?")] == [
        True, False, False, False]
    assert OUT.valence_of(said("GLAD")) == 0.9 and OUT.valence_of(said("?")) is None
    assert OUT.valence_of(None) is None and OUT.negative_sentiment(None) is False


def test_a_name_that_is_not_a_name_is_filed_as_other():
    found = OUT.turn_signals({"guards": {"nets": {"ok_net": 1, "Ana said hi": 2, "quiet": 0,
                                                  "x" * 65: 1}, "model_source": "a b"},
                              "grounding": {"rule": "price.v2"},
                              "scope": {"verdict_read": "missing"}})
    assert found.nets == ("ok_net", "other")
    assert (found.model_source, found.grounding_rule, found.guard_verdict_read) == (
        "other", "price.v2", "missing")
    assert OUT.turn_signals({"grounding": {"rule": 5}}) == OUT.turn_signals(None) == NO_SIGNALS
    assert OUT.turn_signals({"guards": {"nets": {7: 1}}}).nets == ("other",)
    assert OUT.turn_signals({"guards": {"nets": {"x" * 64: 1}}}).nets == ("x" * 64,)
    assert OUT.turn_signals({"guards": {"model_source": ""}}) == NO_SIGNALS
    assert OUT.turn_signals({"guards": {"nets": {"": 1}}}).nets == ("other",)


def test_the_facts_of_the_questions_with_options():
    assert OUT.choice_facts == (
        "menu_rendered", "shelf_rendered", "guard_rendered", "menu_offered", "shelf_offered",
        "menu_chosen", "shelf_chosen", "read_with_choice", "redirect_avoided")
    assert OUT.turn_signals({"menu_question": {"rendered": 1}}).choice == ("menu_rendered",)
    unmarked = {"shelf_question": {"rendered": 1}, "superego": {"adjustments": [""]}}
    assert OUT.turn_signals(unmarked).choice == ("shelf_rendered",)
    assert OUT.turn_signals({"menu_question": {"offered": 1}}).choice == ("menu_offered",)
    asked = {"menu_question": {"rendered": 1}, "superego": {"adjustments": ["cut:elsewhere"]}}
    assert OUT.turn_signals(asked).choice == ("menu_rendered", "redirect_avoided")
    other = {"shelf_question": {"rendered": 1}, "superego": {"adjustments": ["cut:elsewhere"]}}
    assert OUT.turn_signals(other).choice == ("shelf_rendered",)
    answered = {"menu_question": {"offered": 2, "chosen": True}, "shelf_question": {"chosen": 1},
                "scope": {"did_you_mean": {"rendered": 1}}}
    assert OUT.turn_signals(answered).choice == ("guard_rendered", "menu_offered", "menu_chosen")
    read = {**answered, "ego": {"tools": [{"ok": True}]}}
    assert "read_with_choice" in OUT.turn_signals(read).choice


def test_a_source_line_is_checked_against_its_own_row():
    def row(mark, **more):
        return {"guards": {"source_cited": mark, "judge_approved": True, **more}}
    assert OUT.turn_signals(row("put")).source_cited == "put"
    assert OUT.turn_signals(row("made up")).source_cited == ""
    assert OUT.turn_signals(row(["put"], nets={"n": 1})).nets == ("n",)
    assert OUT.turn_signals(row("put")).source_deviations == ()
    bad = {**row("put", judge_approved=False, nets={"n": 1}), **ended("other_end")}
    assert OUT.turn_signals(bad).source_deviations == OUT.names.deviations
    assert OUT.turn_signals({**row("put"), **ended("completed", needs_handoff=True)}
                            ).source_deviations == ("stop_not_completed",)
    assert OUT.turn_signals({**bad, "guards": {**bad["guards"], "source_cited": "there"}}
                            ).source_deviations == ()
    without = Outcomes(marks(source_marks=None), SATISFACTION)
    assert without.turn_signals(bad).source_cited == "" and without.source_deviations_of(bad, ()) == ()
    assert OUT.source_deviations_of(None, ()) == ()


def test_a_turn_that_ended_as_it_should_is_no_deviation():
    for stop in ("completed", ""):
        row = {"guards": {"source_cited": "put", "judge_approved": True}, **ended(stop)}
        assert OUT.turn_signals(row).source_deviations == ()


def test_a_call_that_waits_for_a_yes_is_not_a_failure():
    trace = {"ego": {"tools": [{"tool": "find", "ok": False}, {"tool": "book", "ok": False},
                               {"tool": "find"}, {"tool": "list", "ok": True}, {"tool": "Ana!"}],
                     "held": [{"tool": "book"}], "proposed_not_held": [{"tool": "Ana!"}]}}
    assert OUT.skill_failures_of(trace) == ("find", "find")
    assert OUT.skill_failures_of(None) == ()
    waiting = {"ego": {"tools": [{"tool": "pay"}], "proposed_not_held": [{"tool": "pay"}]}}
    assert OUT.skill_failures_of(waiting) == ()


def test_classify_turn_reads_the_row_once_for_every_reader():
    trace = {"persona": "guide", "ner": {"intent": "ACTION_REQUEST", "sentiment": "UPSET"},
             "guards": {"committed": True}, **ended()}
    found = OUT.classify_turn(contact="t/1", day=DAY, trace=trace, created_at=NOON, turn_n=4,
                              channel="chat", feedback=9, session_id="s")
    assert (found.outcome, found.task, found.recorded) == ("resolved_write", True, True)
    assert (found.persona, found.negative, found.valence, found.feedback) == ("guide", True, -0.6, 0)
    assert found.order == (NOON.isoformat(), 4) and found.session_id == "s"
    assert OUT.classify_turn(contact="t/1", day=DAY, trace=trace, feedback=1).feedback == 1
    named = OUT.classify_turn(contact="t/1", day=DAY, trace=trace, persona="host", feedback=-1)
    assert (named.persona, named.feedback, named.order) == ("host", -1, ("", 0))
    unread = OUT.classify_turn(contact="t/1", day=DAY, trace=None, turn_n=None, session_id=None)
    assert (unread.order, unread.session_id) == (("", 0), "")
    assert (unread.outcome, unread.persona, unread.feedback) == ("undetermined", "", 0)
    assert unread.judge_rejections == unread.presend_rejections == turn("asked").presend_rejections == 0


def test_a_classified_turn_carries_its_signals():
    trace = {"guards": {"nets": {"loop_cap": 1}, "model_source": "routing"}, **ended()}
    found = OUT.classify_turn(contact="t/1", day=DAY, trace=trace)
    assert found.signals == OUT.turn_signals(trace)
    assert (found.signals.nets, found.signals.model_source) == (("loop_cap",), "routing")


def test_a_classified_turn_carries_the_tools_that_failed():
    trace = {"ego": {"ran": True, "tools": [{"tool": "find", "ok": False}, {"tool": "list", "ok": True}]}}
    assert OUT.classify_turn(contact="t/1", day=DAY, trace=trace).tool_failures == ("find",)


def turn(outcome, *, n=0, contact="t/1", day=DAY, task=True, recorded=True, **more) -> OutcomeTurn:
    return OutcomeTurn(contact=contact, day=day, order=("", n), outcome=outcome, task=task,
                       recorded=recorded, **more)


def test_no_rate_below_the_floor_and_never_over_nothing():
    assert OUT.measure(1, 2, 3) == (None, "insufficient")
    assert OUT.measure(0, 0, 0) == (None, "insufficient")
    assert OUT.measure(1, 3, 3) == (0.3333, "ok") and OUT.measure(1, 1, 1) == (1.0, "ok")


@pytest.mark.parametrize("day, resolved", [
    ([("resolved_read", True)], True),
    ([("resolved_read", True), ("asked", True)], False),
    ([("asked", True), ("resolved_reply", True)], True),
    ([("awaiting_confirmation", True), ("resolved_write", False)], True),
    ([("resolved_write", False), ("awaiting_confirmation", True)], False),
    ([("awaiting_confirmation", True), ("resolved_write", False), ("asked", False)], True),
    ([("asked", True), ("resolved_write", False)], False),
    ([("resolved_read", True), ("handoff", False)], False),
    ([("resolved_read", False)], False),
    ([], False)], ids=str)
def test_a_day_is_resolved_by_its_last_task_turn_without_a_human(day, resolved):
    turns = [turn(o, n=i, task=t) for i, (o, t) in enumerate(day)]
    assert OUT.day_resolved(list(reversed(turns))) is resolved


def test_a_blind_day_leaves_the_rate_and_enters_its_bound():
    turns = [turn("resolved_read", contact="t/1"), turn("handoff", contact="t/2"),
             turn("resolved_read", contact="t/3", recorded=False),
             turn("handoff", contact="t/4", task=False), turn("resolved_reply", contact="t/5", n=1),
             turn("exhausted", contact="t/5", n=0, judge_rejections=2),
             turn("exhausted", contact="t/5", n=0, presend_rejections=1, negative=True, feedback=1)]
    doc = OUT.indicators(turns)
    assert (doc["turns"], doc["task_turns"], doc["contact_days"], doc["task_days"]) == (7, 6, 5, 4)
    res, hand = doc["resolution"], doc["handoff"]
    assert (res["days"], res["of_days"], res["rate"]) == (2, 3, 0.6667)
    assert (res["upper_days"], res["upper_of_days"], res["upper_rate"]) == (3, 4, 0.75)
    assert (res["turns"], res["of_turns"], res["turn_rate"]) == (2, 5, 0.4)
    assert (res["upper_turns"], res["upper_of_turns"], res["upper_turn_rate"]) == (3, 6, 0.5)
    assert (hand["days"], hand["of_days"], hand["rate"]) == (1, 3, 0.3333)
    assert (hand["floor_days"], hand["floor_of_days"], hand["floor_rate"]) == (1, 4, 0.25)
    assert (hand["handoff_days_without_task"], hand["unrecorded"], hand["floor"]) == (1, 1, True)
    assert doc["judge_exhausted"] == {"turns": 1, "net_exhausted": 1, "stall": 0}
    assert doc["negative_sentiment"] == {"turns": 1, "of_turns": 7}
    assert doc["unrecorded_turns"] == 1 and doc["satisfaction"]["feedback_pos"] == 1
    assert (doc["min_contact_days"], doc["min_turns"]) == (2, 3)


def test_the_two_floors_are_not_exchanged():
    doc = OUT.indicators([turn("resolved_read", contact=f"t/{i}") for i in range(2)])
    assert doc["resolution"]["status"] == "ok" and doc["resolution"]["turn_status"] == "insufficient"


def test_an_empty_window_has_every_key_and_no_rate():
    doc = OUT.indicators([])
    assert set(doc["by_outcome"]) == set(ORDER) and not any(doc["by_outcome"].values())
    assert doc["resolution"]["rate"] is None and doc["satisfaction"]["rate"] is None
    assert doc["satisfaction"]["answers_outside"] == 0 and doc["handoff"]["floor"] is False
    unknown = OUT.indicators([turn("a class of tomorrow")])
    assert unknown["by_outcome"]["undetermined"] == 1


def test_satisfaction_never_mixes_what_was_said_with_what_was_read():
    later = DAY + timedelta(days=1)
    turns = [turn("asked", contact="t/1", feedback=-1), turn("asked", contact="t/1", n=1, feedback=1),
             turn("asked", contact="t/2", valence=0.9), turn("asked", contact="t/3", valence=-0.6),
             turn("asked", contact="t/4", valence=0.0), turn("asked", contact="t/5"),
             turn("asked", contact="t/6", task=False, feedback=-1), turn("asked", contact="t/7")]
    answers = [{"scope": "t/2", "day": DAY.isoformat(), "value": -1},
               {"scope": "t/2", "day": later.isoformat(), "value": 1},
               {"scope": "t/7", "day": DAY.isoformat(), "value": 3}]
    doc = OUT.indicators(turns, answers)["satisfaction"]
    assert (doc["rate"], doc["of_days"], doc["pos_days"]) == (0.5, 2, 1)
    assert (doc["ner_rate"], doc["ner_status"]) == (None, "insufficient")
    assert doc["by_source"] == {
        "thumb": {"days": 1, "pos": 1, "neg": 0}, "survey": {"days": 1, "pos": 0, "neg": 1},
        "reading": {"days": 2, "pos": 0, "neg": 1, "neutral": 1},
        "none": {"days": 2, "pos": 0, "neg": 0}}
    assert doc["answers_outside"] == 1


def test_every_count_is_of_its_own_kind():
    said = [("r1", 1), ("r2", 1), ("r3", -1)]
    turns = [turn("resolved_read", contact=c, feedback=f) for c, f in said]
    turns += [turn("resolved_reply", contact=c) for c in ("q1", "q2", "q3")]
    turns += [turn("asked", contact=f"m{i}", valence=v) for i, v in enumerate((0.9, 0.9, 0.9, -0.6))]
    turns += [turn("exhausted", contact="x", task=False, judge_rejections=j, presend_rejections=p)
              for j, p in ((2, 0), (0, 1), (0, 0), (1, 1), (0, 2), (0, 3))]
    answers = [{"scope": c, "day": DAY.isoformat(), "value": v}
               for c, v in (("q1", 1), ("q2", -1), ("q3", -1))]
    doc = OUT.indicators(turns, answers)
    sat = doc["satisfaction"]
    assert (sat["rate"], sat["pos_days"], sat["of_days"], sat["ner_rate"]) == (0.5, 3, 6, 0.75)
    assert (sat["feedback_pos"], sat["feedback_neg"], sat["answers_outside"]) == (2, 1, 0)
    assert doc["judge_exhausted"] == {"turns": 2, "net_exhausted": 3, "stall": 0}
    assert (doc["resolution"]["upper_turns"], doc["resolution"]["turn_rate"]) == (6, 0.6)
    by = OUT.indicators_by([dataclasses.replace(t, persona="guide") for t in turns], "persona", answers)
    assert by["guide"] == doc
    assert OUT.indicators_by(turns, "persona", None)[""]["satisfaction"]["of_days"] == 3


def test_both_kinds_of_what_was_said_count_for_the_rate():
    turns = [turn("asked", contact="t/1", feedback=1), turn("asked", contact="t/2")]
    said = [{"scope": "t/2", "day": DAY.isoformat(), "value": 1}]
    assert OUT.indicators(turns, said)["satisfaction"]["rate"] == 1.0
    assert OUT.indicators(turns, None)["satisfaction"]["pos_days"] == 1


def test_a_source_nobody_declared_is_refused():
    odd = Outcomes(marks(), dataclasses.replace(SATISFACTION, day=lambda **_: ("rumour", 1)))
    with pytest.raises(ValueError):
        odd.indicators([turn("asked")])


def test_the_cuts():
    turns = [turn("resolved_read", persona="guide", channel="chat"),
             turn("asked", persona="clerk", n=1)]
    by = OUT.indicators_by(turns, "persona")
    assert list(by) == ["clerk", "guide"] and by["guide"]["resolution"]["days"] == 1
    assert list(OUT.indicators_by(turns, "channel")) == ["", "chat"]
    with pytest.raises(ValueError):
        OUT.indicators_by(turns, "contact")


def test_failures_by_skill_name_only_what_failed():
    turns = [turn("asked", tool_failures=("find", "find"), signals=TurnSignals(nets=("loop_cap",))),
             turn("asked", tool_failures=("book",), signals=TurnSignals(nets=("loop_cap", "a")))]
    assert OUT.failures_by_skill(turns) == {"tool_failures": {"book": 1, "find": 2},
                                            "nets_fired": {"a": 1, "loop_cap": 2}}


@pytest.mark.parametrize("changes", [
    {"stall_nets": "loop_cap"}, {"stall_grounding": "gave_up"}, {"net_sources": b"x"},
    {"min_contact_days": 0}, {"min_turns": True}, {"min_turns": 2.0},
    {"negative_at_most": float("nan")}, {"negative_at_most": float("inf")},
    {"choice_sections": (ChoiceSection("a", "x"), ChoiceSection("a", "y"))},
    {"choice_sections": (ChoiceSection("", "x"),)}], ids=str)
def test_marks_that_would_misread_in_silence_are_refused(changes):
    with pytest.raises(ValueError):
        marks(**changes)


def test_a_floor_of_one_is_a_floor():
    lowest = marks(min_contact_days=1, min_turns=1)
    assert (lowest.min_contact_days, lowest.min_turns) == (1, 1)


def test_a_section_called_like_another_fact_is_refused():
    with pytest.raises(ValueError):
        Outcomes(marks(choice_sections=(ChoiceSection("guard", "x"),)), SATISFACTION)


@pytest.mark.parametrize("sources", [("a", "a", "b"), ("", "a", "b"), ("a", "b", "none")], ids=str)
def test_a_satisfaction_rule_needs_four_words(sources):
    with pytest.raises(ValueError):
        SatisfactionRule(day_satisfaction, *sources)


@pytest.mark.parametrize("names", [
    {"refused": "handoff"}, {"stall": ""}, {"stall": "x" * 65}, {"asked": 3}, {"ok": "insufficient"},
    {"row_judge_fast": "judge"}, {"net_acted": "judge_not_approved"},
    {"redirect_avoided": "read_with_choice"}, {"key_resolution": "handoff"},
    {"key_satisfaction": "turns"}], ids=str)
def test_two_facts_never_share_a_word(names):
    with pytest.raises(ValueError):
        OutcomeNames(**names)


def test_a_deployments_words_reach_the_classes_and_the_document():
    assert OutcomeNames(stall="x" * 64).stall == "x" * 64
    words = OutcomeNames(refused="turned_away", key_resolution="solved", insufficient="too_few")
    own = Outcomes(marks(), SATISFACTION, words)
    assert own.turn_outcome(ended("scope_blocked")) == "turned_away"
    assert own.indicators([])["solved"]["status"] == "too_few"
