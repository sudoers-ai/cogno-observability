"""The daily rule: the exact tail, each rule at its threshold, and what is never called "ok"."""

from __future__ import annotations

import json
from datetime import date, timedelta
from fractions import Fraction
from math import comb

import pytest

from cogno_observability.turn_audit import AlertNames, AlertRule, AlertThresholds, Outcomes
from cogno_observability.turn_audit.alerts import binomial_tail
from cogno_observability.turn_audit.outcomes import OutcomeTurn, TurnSignals
from turn_audit_fixtures import DAY, OUT, RULE, SATISFACTION, back, marks, thresholds


def doc(day: date = DAY, turns: int = 0, *, nets=None, rules=None, any_net=None, amount=None,
        promises=None, **classes) -> dict:
    out = RULE.empty_day(day)
    out["turns"] = turns
    out["by_outcome"].update(classes)
    out["nets"] = {"any": sum((nets or {}).values()) if any_net is None else any_net,
                   "by_name": dict(nets or {}), "rules": dict(rules or {})}
    out["cost"] = None if amount is None else {"amount": amount}
    out["promises"] = promises
    return out


def week(turns: int = 8, **more) -> list:
    """Five baseline days of eight turns each: whole, and above the floor of twenty."""
    return [doc(back(i), turns, **more) for i in range(5, 0, -1)]


def judge(today, base, **more):
    return RULE.evaluate_day(today, base, closed=True, **more)


def fired(verdict) -> dict:
    return {s["counter"]: s["rule"] for s in verdict["signals"]}


# ── the tail ────────────────────────────────────────────────────────────────────────────────
def test_the_tail_by_hand():
    # P(X>=2 | 4, 1/2) = (6 + 4 + 1) / 16 ;  P(X>=4 | 4, 1/3) = 1/81 ;  P(X>=1 | 3, 1/4) = 1 - 27/64
    assert binomial_tail(2, 4, 1, 2) == Fraction(11, 16)
    assert binomial_tail(4, 4, 1, 3) == Fraction(1, 81)
    assert binomial_tail(1, 3, 1, 4) == Fraction(37, 64)


def test_the_edges_of_the_tail():
    assert [binomial_tail(*a) for a in ((0, 3, 1, 2), (-4, 3, 1, 2), (4, 3, 1, 2), (1, 3, 0, 2),
                                        (3, 3, 2, 2), (0, 0, 1, 2))] == [1, 1, 0, 0, 1, 1]
    assert (binomial_tail(1, 3, 1, 1), binomial_tail(1, 3, 0, 1)) == (1, 0)
    for bad in ((1, 3, 3, 2), (1, 3, -1, 2), (1, 3, 1, 0), (1, 3, 0, 0), (1, -1, 1, 2)):
        with pytest.raises(ValueError):
            binomial_tail(*bad)


def test_both_sides_of_the_sum_equal_the_textbook():
    for n in (1, 3, 11, 26):
        for num, den in ((1, 6), (3, 7), (12, 13)):
            p = Fraction(num, den)
            for x in range(1, n + 1):
                assert binomial_tail(x, n, num, den) == sum(
                    (comb(n, k) * p ** k * (1 - p) ** (n - k) for k in range(x, n + 1)), Fraction(0))


# ── what is not judged ──────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("today, base, reason", [
    (doc(turns=9, stall=9), week()[1:], "base_incomplete"),
    (doc(turns=9, stall=9), week(3), "base_below_minimum"),
    (doc(turns=0), week(), "day_without_turns"),
    (doc(turns=9, stall=9), [], "base_incomplete"), (None, week(), "day_without_turns")],
    ids=["short", "thin", "silent", "new", "unreadable"])
def test_insufficient_has_its_reason_and_no_signal(today, base, reason):
    verdict = judge(today, base)
    assert (verdict["status"], verdict["reason"], verdict["signals"]) == ("insufficient", reason, [])


def test_twenty_turns_are_enough_and_a_partial_baseline_is_a_named_choice():
    assert judge(doc(turns=1), week(4))["status"] == "ok"
    assert judge(doc(turns=1), week(20)[:1], require_full=False)["status"] == "ok"
    loose = AlertRule(OUT, thresholds(), require_full=False)
    assert loose.evaluate_day(doc(turns=1), week(20)[:1], closed=False)["closed"] is False
    assert judge(doc(turns=1), week(20)[:1], mode="calendar")["status"] == "ok"


# ── each rule, at its threshold ─────────────────────────────────────────────────────────────
def test_the_rate_rule_needs_the_tail_under_alpha_and_two_events():
    base = week(stall=1)                       # 5 in 40, one eighth
    # P(X>=2 | 2, 1/8) = 1/64 < 1/20 ;  P(X>=2 | 4, 1/8) = 1 - 7^4/8^4 - 4·7^3/8^4 = 323/4096 > 1/20
    hit = judge(doc(turns=2, stall=2), base)
    assert fired(hit) == {"outcome:stall": "binomial_tail"} and hit["status"] == "alert"
    assert hit["signals"][0] == {"counter": "outcome:stall", "level": "alert", "rule": "binomial_tail",
                                 "x": 2, "n": 2, "base_x": 5, "base_n": 40, "p0": 0.125,
                                 "tail": 0.015625}
    assert judge(doc(turns=4, stall=2), base)["status"] == "ok"
    assert judge(doc(turns=1, stall=1), week(400, stall=1))["status"] == "ok"
    assert judge(doc(turns=2, stall=3), base)["status"] == "ok"      # more events than turns


def test_a_tail_equal_to_alpha_is_not_an_alert():
    base = week(4, stall=1) + []
    # 5 in 20 is one quarter: P(X>=2 | 2, 1/4) = 1/16
    at = AlertRule(OUT, thresholds(alpha=Fraction(1, 16)))
    over = AlertRule(OUT, thresholds(alpha=Fraction(1, 15)))
    assert at.evaluate_day(doc(turns=2, stall=2), base, closed=True)["status"] == "ok"
    assert over.evaluate_day(doc(turns=2, stall=2), base, closed=True)["status"] == "alert"


def test_a_class_never_seen_alerts_at_two_and_is_silent_at_one():
    assert fired(judge(doc(turns=9, exhausted=2), week())) == {"outcome:exhausted": "never_seen"}
    assert judge(doc(turns=9, exhausted=1), week())["status"] == "ok"


def test_only_the_classes_that_alert_do():
    for name in OUT.names.outcomes:
        found = fired(judge(doc(turns=9, **{name: 5}), week()))
        assert bool(found) is (name in RULE.alert_outcomes), name
    assert RULE.alert_outcomes == ("handoff", "refused", "exhausted", "stall", "undetermined")


def test_a_new_name_warns_once_and_alerts_at_two():
    one = judge(doc(turns=9, nets={"fresh": 1}), week())
    assert fired(one) == {"net:fresh": "new_net"} and one["status"] == "warning"
    assert fired(judge(doc(turns=9, rules={"price": 1}), week())) == {"rule:price": "new_net"}
    two = judge(doc(turns=9, nets={"fresh": 2}, any_net=1), week())
    assert fired(two) == {"net:fresh": "never_seen"} and two["status"] == "alert"
    assert judge(doc(turns=9, any_net=1), week())["status"] == "ok"
    assert judge(doc(turns=9, nets={"known": 1}), week(nets={"known": 1}))["status"] == "ok"


def test_the_cost_rule_at_its_factor_and_its_floor():
    base = week(amount=4.0)                    # 20 over 40 turns: half a unit a turn
    assert judge(doc(turns=4, amount=4.0), base)["status"] == "ok"
    over = judge(doc(turns=4, amount=4.01), base)
    assert fired(over) == {"cost_per_turn": "cost_per_turn"}
    assert (over["signals"][0]["x"], over["signals"][0]["base_x"]) == (4.01, 20.0)
    assert judge(doc(turns=3, amount=400.0), base)["status"] == "ok"
    cents = judge(doc(turns=4, amount=0.5), week(amount=0.02))
    assert fired(cents) == {"cost_per_turn": "cost_per_turn"}
    half = judge(doc(turns=4, amount=4.01), base[:4] + week()[4:])       # one day was not priced
    assert half["signals"][0]["base_n"] == 32


@pytest.mark.parametrize("amount", [None, "4", True, -1.0, float("nan"), float("inf"), 10 ** 400],
                         ids=["none", "text", "bool", "negative", "nan", "inf", "huge"])
def test_a_cost_that_is_not_one_is_unmeasured_and_never_zero(amount):
    today = doc(turns=9)
    today["cost"] = {"amount": amount}
    assert "cost_per_turn" in judge(today, week(amount=1.0))["unmeasured"]
    assert "cost_per_turn" in judge(doc(turns=9, amount=1.0), week())["unmeasured"]


def test_the_spike_is_against_the_busiest_day():
    base = week()[:4] + [doc(back(1), 10)]
    assert judge(doc(turns=40), base)["status"] == "ok"
    spike = judge(doc(turns=41), base)["signals"][0]
    assert (spike["rule"], spike["x"], spike["base_x"], spike["base_n"]) == ("volume_spike", 41, 10, 42)


def test_promises_have_a_denominator_of_their_own():
    kept = {"kept": 4, "broken": 0, "uncertain": 1}
    broken = {"kept": 1, "broken": 2, "uncertain": 0}
    assert fired(judge(doc(turns=9, promises=broken), week(promises=kept))) == {
        "promises:broken": "never_seen"}
    thin = judge(doc(turns=9, promises=broken), week()[:4] + [doc(back(1), 8, promises=kept)])
    assert "promises:broken" in thin["unmeasured"] and not thin["signals"]


def test_a_count_too_large_for_the_exact_tail_is_said_and_not_computed():
    base = week(400, stall=1)
    assert "outcome:stall" not in judge(doc(turns=400, stall=390), base)["unmeasured"]
    over = judge(doc(turns=401, stall=390), base)
    assert over["unmeasured"][0] == "outcome:stall" and not over["signals"]
    wide = judge(doc(turns=9, stall=9), week(401, stall=1))
    assert wide["unmeasured"][0] == "outcome:stall"
    giant = judge(doc(turns=10 ** 3000, stall=10 ** 2999, amount=3.0), week(stall=1, amount=1.0))
    assert giant["unmeasured"] == ["outcome:stall", "promises:broken", "cost_per_turn"]
    assert fired(giant) == {"volume": "volume_spike"}
    unbounded = AlertRule(OUT, thresholds(max_exact_turns=None))
    assert "max_exact_turns" not in unbounded.thresholds.as_dict()
    assert fired(unbounded.evaluate_day(doc(turns=401, stall=390), base, closed=True)) == {
        "outcome:stall": "binomial_tail"}


# ── the baseline ────────────────────────────────────────────────────────────────────────────
def test_the_baseline_is_the_latest_days_with_turns_inside_the_ceiling():
    docs = {back(i): doc(back(i), 0 if i in (1, 3) else i) for i in range(-1, 20)}
    docs[DAY], docs[back(4)] = doc(DAY, 9), doc(back(4), 1)
    assert [d["turns"] for d in RULE.select_baseline(docs, DAY)] == [7, 6, 5, 1, 2]
    far = {back(i): doc(back(i), i) for i in (11, 12, 13)}
    assert [d["turns"] for d in RULE.select_baseline(far, DAY)] == [12, 11]


def test_the_calendar_twin_counts_silent_days_and_not_missing_ones():
    docs = {back(i): doc(back(i), i % 2) for i in (0, 1, 2, 5, 6)}
    assert [d["day"] for d in RULE.select_baseline(docs, DAY, mode="calendar")] == [
        back(5).isoformat(), back(2).isoformat(), back(1).isoformat()]
    assert (RULE.baseline_reach(), RULE.baseline_reach("calendar")) == (12, 5)
    assert AlertRule(OUT, thresholds(), mode="calendar").baseline_reach() == 5


def test_an_unknown_mode_is_refused_everywhere():
    for call in (lambda: RULE.select_baseline({}, DAY, mode="week"), lambda: RULE.baseline_reach("x"),
                 lambda: judge(doc(), [], mode="x"), lambda: AlertRule(OUT, thresholds(), mode="x")):
        with pytest.raises(ValueError):
            call()


# ── what a day counts ───────────────────────────────────────────────────────────────────────
def turn(n, outcome="resolved_read", contact="t/1", **signals) -> OutcomeTurn:
    return OutcomeTurn(contact=contact, day=DAY, order=("", n), outcome=outcome, task=True,
                       recorded=n != 0, signals=TurnSignals(**signals))


TURNS = [
    turn(0, "stall", nets=("a", "b"), model_source="routing", guard_verdict_read="boolean",
         judge_verdict_reads=("boolean", "string"), repairs=(("judge", (("m1", "m2"), ())),),
         choice=("menu_rendered", "redirect_avoided", "a fact of tomorrow")),
    turn(1, contact="t/2", nets=("a",), grounding_rule="price", source_cited="put",
         source_deviations=("net_acted", "stop_not_completed"), judge_recovered=True),
    turn(2, "tomorrow", source_cited="left_out:long"), turn(3, "exhausted", source_cited="there")]


def test_the_days_document():
    found = RULE.day_counters(DAY, TURNS, OUT.indicators(TURNS))
    assert (found["day"], found["turns"], found["task_turns"], found["contacts"]) == (
        DAY.isoformat(), 4, 4, 2)
    assert found["nets"] == {"any": 2, "by_name": {"a": 2, "b": 1}, "rules": {"price": 1}}
    assert found["judge"] == {"recovered": 1, "exhausted": 0, "presend_exhausted": 0}
    assert found["verdict_reads"] == {
        "guard_verdict_unreadable": {"x": 0, "n": 1, "by_read": {"boolean": 1}},
        "judge_verdict_unreadable": {"x": 1, "n": 2, "by_read": {"boolean": 1, "string": 1}}}
    assert found["model_source"] == {"routing": 1} and found["unrecorded_turns"] == 1
    assert found["repairs"]["judge"] == {"x": 1, "n": 2, "by_mark": {"m1": 1, "m2": 1}}
    assert found["repairs"]["ner"] is None
    assert found["source_line"] == {"put": 1, "could_put": 0, "there": 1, "left_out": {"long": 1},
                                    "deviations": 1,
                                    "deviations_by_fact": {"net_acted": 1, "stop_not_completed": 1}}
    assert found["choice"]["menu_rendered"] == 1 and found["choice"]["redirect_avoided"] == 1
    assert "a fact of tomorrow" not in found["choice"] and found["choice"]["redirect_delivered"] is None
    assert found["promises"] is None and found["cost"] is None
    assert "t/1" not in json.dumps(found) and "t/2" not in json.dumps(found)


def test_the_days_document_counts_every_class_in_the_order_of_the_alphabet():
    by_outcome = RULE.day_counters(DAY, TURNS, OUT.indicators(TURNS))["by_outcome"]
    assert list(by_outcome) == list(OUT.names.outcomes)
    assert {name: n for name, n in by_outcome.items() if n} == {"stall": 1, "resolved_read": 1,
                                                                "exhausted": 1, "undetermined": 1}


def test_the_counter_of_any_net_is_turns_and_not_the_sum_of_the_names():
    one = doc(turns=9, nets={"a": 3, "b": 2}, any_net=4)
    assert RULE.rate(one, "net:*") == (4, 9) and RULE.rate(one, "net:a") == (3, 9)
    assert fired(judge(one, week())) == {"net:*": "never_seen", "net:a": "never_seen", "net:b": "never_seen"}


def test_what_nobody_recorded_is_none_and_never_zero():
    empty = RULE.empty_day(DAY)
    assert empty["source_line"] is None and empty["model_source"] is None
    assert empty["choice"]["redirect_avoided"] is None and empty["choice"]["menu_rendered"] == 0
    assert set(empty["verdict_reads"].values()) == {None} and set(empty["repairs"].values()) == {None}
    shelf = RULE.day_counters(DAY, [turn(1, choice=("shelf_rendered",))], {})
    assert shelf["choice"]["redirect_avoided"] is None        # that question has no redirect mark


def test_the_count_and_the_report_read_one_predicate():
    assert RULE.counted_in(TURNS[0]) == {"outcome:stall", "net:a", "net:b", "net:*"}
    assert RULE.counted_in(TURNS[1]) == {"net:a", "net:*", "rule:price"}
    assert RULE.counted_in(TURNS[2]) == {"outcome:undetermined"}
    assert RULE.turns_counted("net:a", TURNS) == TURNS[:2]
    assert RULE.source_deviations(TURNS) == [TURNS[1]]


def test_a_malformed_document_is_zero_and_never_raises():
    for bad in ({}, {"turns": "9"}, {"turns": 9, "nets": 3, "by_outcome": [], "promises": "x",
                                     "cost": 2}, {"turns": True}, {"turns": -4}, {"turns": 9.0}):
        assert judge(bad, week())["signals"] == []
    for none in (True, "9", 9.0, -4):
        assert judge({"turns": none}, week())["reason"] == "day_without_turns"
    odd = {"turns": 9, "nets": {"any": 0, "by_name": {3: 4, "n": "x"}}}
    assert RULE.rate_counters(odd)[5:] == ["net:*", "net:n", "promises:broken"]
    assert RULE.rate(odd, "net:n") == (0, 9) and RULE.rate(odd, "elsewhere") == (0, 0)


def test_every_word_of_a_verdict_is_from_a_closed_list():
    names = RULE.names
    verdict = judge(doc(turns=60, stall=9, nets={"n": 1}, amount=900.0), week(amount=0.1))
    assert {s["rule"] for s in verdict["signals"]} <= set(names.rules)
    assert verdict["status"] in RULE.statuses and verdict["reason"] in ("", *names.reasons)
    assert verdict["v"] == 1 and verdict["thresholds"]["alpha"] == 0.05
    assert verdict["thresholds"]["max_exact_turns"] == 400
    assert verdict["baseline"] == {"mode": "traffic", "require_full": True, "days": 5, "turns": 40,
                                   "max_day_turns": 8}


@pytest.mark.parametrize("changes", [
    {"baseline_days": 0}, {"min_x": True}, {"cost_factor": 1.5}, {"min_baseline_turns": -1},
    {"baseline_days": 13}, {"baseline_max_calendar_days": 10 ** 9}, {"alpha": 0.05},
    {"alpha": Fraction(0)}, {"alpha": Fraction(1)}, {"max_exact_turns": 0}, {"cost_min_turns": 0},
    {"cost_min_turns": 2.5}, {"spike_factor": 0}, {"spike_factor": True}], ids=str)
def test_a_threshold_that_judges_nothing_or_everything_is_refused(changes):
    with pytest.raises(ValueError):
        thresholds(**changes)


@pytest.mark.parametrize("names", [{"alert": "warning"}, {"net_prefix": "outcome:"}, {"volume": " "},
                                   {"rule_cost": "never_seen"}, {"calendar": "traffic"},
                                   {"guard_unreadable": "judge_verdict_unreadable"},
                                   {"key_deviations": "deviations_by_fact"},
                                   {"base_incomplete": "day_without_turns"}], ids=str)
def test_two_words_of_the_rule_are_never_one(names):
    with pytest.raises(ValueError):
        AlertNames(**names)


def test_the_work_is_bounded_when_nobody_chose_a_bound():
    values = {name: value for name, value in vars(thresholds()).items() if name != "max_exact_turns"}
    rule = AlertRule(OUT, AlertThresholds(**values))
    assert rule.thresholds.max_exact_turns == 5000 == rule.thresholds.as_dict()["max_exact_turns"]
    base = week(400, stall=1)
    over = rule.evaluate_day(doc(turns=5001, stall=4000), base, closed=True)
    assert over["unmeasured"][0] == "outcome:stall"
    assert "outcome:stall" not in rule.evaluate_day(doc(turns=5000, stall=2), base, closed=True)["unmeasured"]
    for name in values:                                    # and every number that judges is still required
        with pytest.raises(TypeError):
            AlertThresholds(**{k: v for k, v in values.items() if k != name})


def test_one_is_a_threshold_and_a_ceiling_may_be_the_baseline_itself():
    assert thresholds(baseline_days=1, min_x=1, max_exact_turns=1, cost_factor=1).min_x == 1
    assert thresholds(baseline_days=12).baseline_days == 12
    assert thresholds(baseline_max_calendar_days=3660).baseline_max_calendar_days == 3660
    with pytest.raises(ValueError):
        thresholds(baseline_max_calendar_days=3661)


def test_a_name_that_counted_nothing_is_not_new():
    assert judge(doc(turns=9, nets={"fresh": 0}, rules={"price": 0}), week())["status"] == "ok"


def test_a_free_day_is_a_measured_day():
    assert "cost_per_turn" not in judge(doc(turns=9, amount=0.0), week(amount=1.0))["unmeasured"]
    assert "cost_per_turn" not in judge(doc(turns=9, amount=1), week(amount=0.0))["unmeasured"]


def test_the_denominator_of_a_promise_is_every_one_judged():
    assert RULE.rate(doc(promises={"kept": 4, "broken": 1, "uncertain": 2}), "promises:broken") == (1, 7)


def test_the_ceiling_is_per_day_of_the_baseline_and_no_baseline_has_no_day():
    loose = AlertRule(OUT, thresholds(), require_full=False)
    one = loose.evaluate_day(doc(turns=9, stall=9), [doc(back(1), 401, stall=1)], closed=True)
    assert "outcome:stall" in one["unmeasured"]
    assert judge(doc(turns=9), [])["baseline"]["max_day_turns"] == 0


def test_what_is_written_has_six_decimals():
    thirds = judge(doc(turns=9, stall=9, amount=100 / 3), week(9, stall=3, amount=0.1234568))
    rate, cost = thirds["signals"]
    assert (rate["p0"], cost["x"], cost["base_x"]) == (0.333333, 33.333333, 0.617284)


def test_marks_of_a_rule_nobody_declared_are_not_a_block():
    silent = AlertRule(Outcomes(marks(source_marks=None), SATISFACTION), thresholds())
    assert silent.day_counters(DAY, TURNS, {})["source_line"] is None


def test_a_deployments_words_reach_the_verdict_and_the_document():
    own = AlertRule(OUT, thresholds(), AlertNames(alert="raised", rule_never_seen="first_time",
                                                  key_choice="menus"))
    verdict = own.evaluate_day(doc(turns=9, stall=5), week(), closed=True)
    assert verdict["status"] == "raised" and verdict["signals"][0]["rule"] == "first_time"
    assert "menus" in own.empty_day(DAY)


def test_days_back_is_what_it_says():
    assert back(1) == DAY - timedelta(days=1)
