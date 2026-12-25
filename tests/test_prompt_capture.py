"""One section of the voice's prompt around a flagged turn, and only there; and never in a log.

The detector and the function that cuts the section out are parameters, so these tests pass small
ones of their own; where ``cogno_anima`` is installed, the last group runs the real ones. Every name,
number and sentence is invented.
"""

from __future__ import annotations

import ast
import gc
import logging
import pathlib
import re
import traceback
import warnings
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from cogno_observability import prompt_capture as PC
from cogno_observability.prompt_capture import (CAPTURE_KEYS, CAPTURE_TTL, ENVELOPE_FLAG,
                                                SWEEP_FAILURES_BEFORE_ERROR, PromptKeep, capture,
                                                redact_for_storage, sweep_forever)

T0 = datetime(2030, 1, 2, 12, 0, tzinfo=timezone.utc)
SC_A, SC_B = "acme/contact-1", "globex/contact-2"
#: What the section says; a line or a foreign trace that carries any of it is the failure.
WORDS = "Zorbina lives in Quexada"
DOCUMENT = "AB-123456"
PROMPT = f"# Request\nwrite\n\n# Context\n[MEMORIES]\n{WORDS}, document {DOCUMENT}\n\n# Task\ngo"


def detector():
    """Two rules, one as text and one compiled, as a detector may hold either."""
    return [SimpleNamespace(pattern=r"\b[A-Z]{2}-\d{6}\b", pii_type="NATIONAL_ID"),
            SimpleNamespace(pattern=re.compile(r"\b\d{4}(?: \d{4}){3}\b"), pii_type="CREDIT_CARD")]


def voice_block(prompt: str, slug: str) -> str:
    """One section by slug, header included; ``""`` when it did not render."""
    assert slug == "context"
    return next((f"# {s}".rstrip() for s in prompt.split("# ") if s.startswith("Context")), "")


def _ctx(*, flagged: bool, prompt: str = PROMPT) -> SimpleNamespace:
    return SimpleNamespace(superego_result=SimpleNamespace(
        prompt_text=prompt, adjustments=[ENVELOPE_FLAG] if flagged else ["another:adjustment"]))


def _capture(keep, *, flagged: bool, session: str = "s1", turn: int = 1, scope: str = SC_A, **kw):
    kw = {"now": T0, "voice_block": voice_block, "detector": detector, **kw}
    return capture(kw.pop("ctx", None) or _ctx(flagged=flagged), keep=keep, session_id=session,
                   turn_n=turn, scope=scope, **kw)


# ── redaction ────────────────────────────────────────────────────────────────────────────────

def test_every_rule_of_the_detector_masks_with_its_own_label():
    out = redact_for_storage(f"id {DOCUMENT}, card 1234 5678 9012 3456", detector)
    assert out == "id [NATIONAL_ID MASKED], card [CREDIT_CARD MASKED]"


@pytest.mark.parametrize("phone", ["11 987654321", "1133334444", "11 3333-4444", "11.98765.4321"])
def test_a_phone_with_an_area_code_is_masked_whatever_the_detector_knows(phone):
    assert redact_for_storage(f"call {phone} now", lambda: []) == "call [PHONE MASKED] now"


def test_the_detectors_rule_runs_first_and_wins_the_label():
    """Eleven bare digits fit both. Order decides the LABEL, and the detector is the source of it."""
    eleven = [SimpleNamespace(pattern=r"\b\d{11}\b", pii_type="NATIONAL_ID")]
    assert redact_for_storage("n 12945678909", lambda: eleven) == "n [NATIONAL_ID MASKED]"
    assert redact_for_storage("n 12945678909", lambda: []) == "n [PHONE MASKED]"


@pytest.mark.parametrize("shape", [
    "2030-01-02", "12/03/1978", "1.234,56", "14:30", "0000-4000-8000-000000000001", "2023 2024",
    "order 4321-A", "1234 5678 9012 3456", "123456789012"])
def test_the_phone_rule_does_not_eat_another_run_of_digits(shape):
    assert redact_for_storage(f"note: {shape} end", lambda: []) == f"note: {shape} end"


def test_what_has_no_pattern_survives_and_that_is_the_stated_ceiling():
    text = "Zorbina, asthmatic, born 12/03/1978, lives at 120 Flower Street"
    assert redact_for_storage(text, detector) == text


def test_the_detector_is_asked_on_every_use_and_only_when_there_is_text():
    asked = []

    def counting():
        asked.append(1)
        return []
    assert redact_for_storage("", counting) == "" and asked == []
    redact_for_storage("a", counting)
    redact_for_storage("b", counting)
    assert len(asked) == 2


# ── only around a flag ───────────────────────────────────────────────────────────────────────

def test_an_ordinary_turn_stores_nothing():
    assert _capture(PromptKeep(), flagged=False) == {}
    assert _capture(None, flagged=False) == {}


def test_a_flagged_turn_stores_the_section_redacted_with_the_instant_it_expires():
    got = _capture(PromptKeep(), flagged=True)
    assert got == {
        "prompt_context": f"# Context\n[MEMORIES]\n{WORDS}, document [NATIONAL_ID MASKED]",
        "prompt_context_expires_at": (T0 + CAPTURE_TTL).isoformat()}
    assert CAPTURE_TTL == timedelta(days=7)


def test_the_neighbour_goes_with_it_and_every_key_is_a_listed_one():
    keep = PromptKeep()
    _capture(keep, flagged=False, turn=1)
    got = _capture(keep, flagged=True, turn=2)
    assert got["prompt_context_prev"]["turn_n"] == 1 and WORDS in got["prompt_context_prev"]["text"]
    assert tuple(got) == CAPTURE_KEYS
    # …and a flagged turn is itself the neighbour of the next one
    assert _capture(keep, flagged=True, turn=3)["prompt_context_prev"]["turn_n"] == 2


def test_the_flag_and_the_retention_are_the_callers_when_it_says_so():
    got = _capture(None, flagged=False, flag="another:adjustment", ttl=timedelta(hours=1))
    assert got["prompt_context_expires_at"] == (T0 + timedelta(hours=1)).isoformat()
    assert _capture(None, flagged=True, flag="another:adjustment") == {}


def test_a_turn_with_no_voice_or_no_prompt_has_nothing_to_cut():
    def never(*a):
        raise AssertionError("asked for a section of nothing")
    assert _capture(PromptKeep(), flagged=True, ctx=SimpleNamespace(), voice_block=never) == {}
    for nothing in ("", None):
        ctx = _ctx(flagged=True, prompt=nothing)
        assert _capture(None, flagged=True, ctx=ctx, voice_block=never)["prompt_context"] == ""
    bare = SimpleNamespace(superego_result=SimpleNamespace(prompt_text=PROMPT, adjustments=None))
    assert _capture(None, flagged=True, ctx=bare) == {}


def test_without_a_clock_the_stamp_is_aware_and_in_the_future():
    stamp = _capture(None, flagged=True, now=None)["prompt_context_expires_at"]
    left = datetime.fromisoformat(stamp) - datetime.now(timezone.utc)
    assert timedelta(days=6, hours=23) < left <= CAPTURE_TTL


# ── the neighbour belongs to the same scope ──────────────────────────────────────────────────

def test_a_foreign_scope_gets_nothing_back_under_a_shared_session_id():
    """A session id can be the caller's own, so two contacts can share one. The control is in the
    test above: under its own scope the same id does pair."""
    keep = PromptKeep()
    _capture(keep, flagged=False, session="shared", scope=SC_A)
    got = _capture(keep, flagged=True, session="shared", turn=2, scope=SC_B)
    assert "prompt_context_prev" not in got
    # the intruder's turn rebound the session, so the first contact is refused the intruder's words
    assert "prompt_context_prev" not in _capture(keep, flagged=True, session="shared", scope=SC_A)


@pytest.mark.parametrize("blank", ["", None])
def test_two_owners_in_one_session_and_the_blank_one_clears_and_never_inherits(blank):
    """One session id, two contacts, and the second turn does not know whose it is. Neither the text
    of the first may reach that turn, nor the text of that turn the first contact's next trace."""
    keep = PromptKeep()
    theirs = PROMPT.replace(WORDS, "Quimbo collects lighthouses")
    _capture(keep, flagged=False, session="shared", scope=SC_A)
    unknown = _capture(keep, flagged=True, session="shared", turn=2, scope=blank,
                       ctx=_ctx(flagged=True, prompt=theirs))
    assert "Quimbo" in unknown["prompt_context"] and "prompt_context_prev" not in unknown
    assert keep.previous("shared", SC_A) is None and keep.previous("shared", blank) is None
    back = _capture(keep, flagged=True, session="shared", turn=3, scope=SC_A)
    assert "prompt_context_prev" not in back and "Quimbo" not in repr(back)
    assert set(keep._by_session) == set(keep._scope_of) == {"shared"}
    # the pair: with the owner said on both turns, the neighbour is there
    assert _capture(keep, flagged=True, session="shared", turn=4,
                    scope=SC_A)["prompt_context_prev"]["turn_n"] == 3


def test_every_owner_in_turn_leaves_only_its_own_section():
    keep = PromptKeep()
    for turn, scope in enumerate((SC_A, SC_B, "", SC_B, SC_A), start=1):
        keep.remember("shared", turn, f"section {turn}", scope=scope)
        others = {SC_A, SC_B} - {scope}
        assert all(keep.previous("shared", o) is None for o in others)
        assert keep.previous("shared", scope) == ((turn, f"section {turn}") if scope else None)


def test_the_owner_is_a_required_argument_everywhere():
    keep = PromptKeep()
    with pytest.raises(TypeError, match="scope"):
        keep.remember("s", 1, "a section")                 # type: ignore[call-arg]
    with pytest.raises(TypeError, match="scope"):
        keep.previous("s")                                 # type: ignore[call-arg]
    with pytest.raises(TypeError, match="scope"):
        capture(_ctx(flagged=True), keep=keep, session_id="s", turn_n=1,  # type: ignore[call-arg]
                voice_block=voice_block, detector=detector)
    assert keep.previous("unknown", SC_A) is None


def test_nothing_is_kept_without_a_session_or_a_section():
    keep = PromptKeep()
    keep.remember("", 1, "a section", scope=SC_A)
    keep.remember("s", 1, "", scope=SC_A)
    assert keep.forget_scope(SC_A) == 0


def test_an_erasure_reaches_every_session_of_the_scope_and_no_other():
    keep = PromptKeep()
    for session, scope in (("a1", SC_A), ("a2", SC_A), ("b1", SC_B)):
        keep.remember(session, 1, "a section", scope=scope)
    assert keep.forget_scope("") == 0
    assert keep.forget_scope(SC_A) == 2 and keep.forget_scope(SC_A) == 0
    assert keep.previous("a1", SC_A) is None and keep.previous("b1", SC_B) == (1, "a section")
    assert (keep.forget("b1"), keep.forget("b1")) == (1, 0)
    assert keep._scope_of == {}                            # forgotten means the owner too


def test_the_keep_is_bounded_by_use_and_so_is_its_index():
    keep = PromptKeep(max_sessions=2)
    keep.remember("old", 1, "x", scope=SC_A)
    keep.remember("mid", 1, "x", scope=SC_A)
    keep.remember("old", 2, "y", scope=SC_A)               # used again: "mid" is now the oldest
    keep.remember("new", 1, "x", scope=SC_A)
    assert keep.previous("mid", SC_A) is None and keep.previous("old", SC_A) == (2, "y")
    assert set(keep._scope_of) == set(keep._by_session) == {"old", "new"}


# ── the sweep ────────────────────────────────────────────────────────────────────────────────

class _Stop(Exception):
    """Ends ``sweep_forever`` after the passes a test wants."""


def _passes(n: int, slept: "list[float] | None" = None):
    left = {"n": n}

    async def sleep(seconds):
        if slept is not None:
            slept.append(seconds)
        left["n"] -= 1
        if left["n"] <= 0:
            raise _Stop
    return sleep


class _Conn:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _sweep(*results):
    """A ``sweep`` that answers each result in turn, raising the ones that are exceptions."""
    queue = list(results)

    async def sweep(conn):
        assert isinstance(conn, _Conn)
        result = queue.pop(0)
        if isinstance(result, Exception):
            raise result
        return result
    return sweep


async def _run(sweep, passes: int, **kw) -> None:
    with pytest.raises(_Stop):
        await sweep_forever(kw.pop("open_conn", _Conn), sweep, sleep=_passes(passes), **kw)


async def test_it_announces_the_rule_when_it_starts_and_then_stays_quiet(caplog):
    with caplog.at_level(logging.DEBUG):
        await _run(_sweep(0, 0), 2, interval_s=60)
    assert [r.getMessage() for r in caplog.records if r.name == PC.log.name] == [
        "event=prompt_capture_sweep_started interval_s=60 ttl_days=7"]


async def test_it_says_how_many_rows_it_changed_and_waits_the_interval(caplog):
    slept: "list[float]" = []
    with caplog.at_level(logging.INFO):
        with pytest.raises(_Stop):
            await sweep_forever(_Conn, _sweep(7), sleep=_passes(1, slept), ttl=timedelta(days=2))
    assert caplog.messages == ["event=prompt_capture_sweep_started interval_s=3600.0 ttl_days=2",
                               "event=prompt_capture_swept rows=7"]
    assert slept == [PC.SWEEP_INTERVAL_S]


async def test_it_sleeps_on_the_loop_when_nobody_passes_a_sleep(monkeypatch):
    slept: "list[float]" = []
    monkeypatch.setattr("asyncio.sleep", _passes(1, slept))
    with pytest.raises(_Stop):
        await sweep_forever(_Conn, _sweep(0), interval_s=9)
    assert slept == [9]


async def test_consecutive_failures_become_an_error_and_one_good_pass_resets_them(caplog):
    boom = PermissionError
    ticks: list = []
    with caplog.at_level(logging.WARNING):
        await _run(_sweep(boom("a"), boom("b"), 0, boom("c"), boom("d"), boom("e"), boom("f")), 7,
                   on_tick=ticks.append)
    failed = [(r.levelname, r.getMessage().split("consecutive=")[1]) for r in caplog.records]
    assert failed == [("WARNING", "1 threshold=3"), ("WARNING", "2 threshold=3"),
                      ("WARNING", "1 threshold=3"), ("WARNING", "2 threshold=3"),
                      ("ERROR", "3 threshold=3"), ("ERROR", "4 threshold=3")]
    assert SWEEP_FAILURES_BEFORE_ERROR == 3
    assert [type(t).__name__ for t in ticks] == ["PermissionError"] * 2 + ["NoneType"] + [
        "PermissionError"] * 4


async def test_a_callback_that_raises_ends_neither_the_loop_nor_the_count(caplog, capsys):
    """Both calls: after a pass that went well and after one that failed on an error QUOTING the row.
    The loop runs to the last pass, and the only text of either error that gets out is its class."""
    quoting = ValueError(f"invalid input syntax: {WORDS}")
    seen: "list[object]" = []

    def broken(error):
        seen.append(error)
        raise RuntimeError(f"the health check died on {error}") from error
    with caplog.at_level(logging.DEBUG):
        await _run(_sweep(0, quoting, quoting, 0, quoting), 5, on_tick=broken)
    assert seen == [None, quoting, quoting, None, quoting]
    lines = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    tick = "event=prompt_capture_tick_failed error=RuntimeError"
    failed = "event=prompt_capture_sweep_failed error=ValueError consecutive={} threshold=3".format
    assert lines == [tick, failed(1), tick, failed(2), tick, tick, failed(1), tick]
    assert WORDS not in _said(caplog.records) + "".join(capsys.readouterr())


async def test_what_ends_the_loop_from_the_callback_does_not_carry_the_passs_error():
    """A ``BaseException`` (a shutdown) does go through; the report of it must not quote the row."""
    def leaving(error):
        raise KeyboardInterrupt
    try:
        await sweep_forever(_Conn, _sweep(ValueError(WORDS)), sleep=_passes(9), on_tick=leaving)
    except KeyboardInterrupt as exc:
        report = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    assert "KeyboardInterrupt" in report and WORDS not in report


async def test_a_result_that_is_no_count_is_a_failed_pass_and_is_not_printed(caplog, capsys):
    with caplog.at_level(logging.DEBUG):
        await _run(_sweep(WORDS, None, 2), 3)
    assert [r.getMessage().split(" ")[0] for r in caplog.records][1:] == [
        "event=prompt_capture_sweep_failed", "event=prompt_capture_swept"]
    assert WORDS not in _said(caplog.records) + "".join(capsys.readouterr())


async def test_a_connection_that_does_not_open_is_a_failed_pass_too(caplog):
    opened = {"n": 0}

    def open_conn():
        opened["n"] += 1
        if opened["n"] == 2:                               # the first call is the shape's probe
            raise ConnectionError("refused")
        return _Conn()
    with caplog.at_level(logging.WARNING):
        await _run(_sweep(0), 2, open_conn=open_conn)
    assert caplog.messages == [
        "event=prompt_capture_sweep_failed error=ConnectionError consecutive=1 threshold=3"]


async def test_a_coroutine_factory_is_refused_loudly_instead_of_retried(caplog):
    async def connect():
        return _Conn()                                     # pragma: no cover — never awaited
    with warnings.catch_warnings(record=True) as warned:
        warnings.simplefilter("always")
        with caplog.at_level(logging.DEBUG), pytest.raises(TypeError, match="coroutine"):
            await sweep_forever(connect, _sweep())
        gc.collect()
    assert [w for w in warned if "never awaited" in str(w.message)] == []
    with pytest.raises(TypeError, match="object"):
        await sweep_forever(object, _sweep())
    assert caplog.messages == [], "it announced a rule that cannot run"


async def test_a_factory_made_with_asynccontextmanager_works_and_the_probe_opens_nothing():
    opened: "list[str]" = []

    @asynccontextmanager
    async def open_conn():
        opened.append("open")
        yield _Conn()
        opened.append("close")
    await _run(_sweep(0, 0), 2, open_conn=open_conn)
    assert opened == ["open", "close"] * 2


async def test_the_probe_is_closed_when_its_shape_can_be():
    closed: "list[int]" = []

    class _Closable(_Conn):
        async def aclose(self):
            closed.append(1)
    await _run(_sweep(0), 1, open_conn=_Closable)
    assert closed == [1]


# ── a captured prompt is never logged ────────────────────────────────────────────────────────

def _said(records) -> str:
    return "\n".join(f"{r.getMessage()} {r.msg} {r.args!r} {r.exc_info!r} {r.exc_text!r} "
                     f"{r.stack_info!r}" for r in records)


async def test_no_path_of_the_module_puts_the_section_in_a_record(caplog):
    """Every path, at DEBUG: kept, captured, paired, refused, erased, swept, and a sweep whose
    database error QUOTES the row it was reading, which is the way a stored section would get out."""
    keep = PromptKeep(max_sessions=1)
    with caplog.at_level(logging.DEBUG):
        _capture(keep, flagged=False)
        stored = _capture(keep, flagged=True, turn=2)
        _capture(keep, flagged=True, turn=3, scope=SC_B)
        _capture(keep, flagged=False, session="s2", scope=SC_B)
        keep.forget_scope(SC_B)
        quoting = ValueError(f"invalid input syntax: {stored['prompt_context']}")
        await _run(_sweep(quoting, 1, quoting, quoting, quoting), 5)
    ours = [r for r in caplog.records if r.name == PC.log.name]
    assert len(ours) == 6 and WORDS in stored["prompt_context"]
    said = _said(caplog.records)
    for secret in (WORDS, "Zorbina", "[MEMORIES]", DOCUMENT, "# Context", "invalid input", SC_A,
                   SC_B):
        assert secret not in said, secret
    assert all(r.exc_info is None for r in ours)


def test_no_log_call_of_the_module_names_a_value_that_could_carry_the_section():
    """Over the SOURCE: what a log call is given is a closed list, so a new argument is a decision
    and not a slip."""
    tree = ast.parse(pathlib.Path(PC.__file__).read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
             and n.func.value.id == "log"]
    given = {ast.unparse(a) for c in calls for a in c.args if not isinstance(a, ast.Constant)}
    assert len(calls) == 4 and all(not c.keywords for c in calls)
    assert given == {"interval_s", "ttl.days", "removed", "level", "error_class(exc)", "failures",
                     "SWEEP_FAILURES_BEFORE_ERROR"}


# ── the real detector and the real voice, where they are installed ───────────────────────────

def test_the_cores_own_detector_and_section_fit_the_two_parameters():
    detect = pytest.importorskip("cogno_anima.security.detector")
    stage = pytest.importorskip("cogno_anima.stages.superego").SuperegoStage
    header = next(line for line, slug in stage._VOICE_BLOCKS if slug == PC.CONTEXT_BLOCK)
    got = capture(_ctx(flagged=True, prompt=f"{header}\n{WORDS}, write to z@example.com"),
                  keep=None, session_id="s", turn_n=1, scope=SC_A, now=T0,
                  voice_block=stage.voice_prompt_block,
                  detector=lambda: detect.default_detector()._patterns)
    assert got["prompt_context"].startswith(header) and WORDS in got["prompt_context"]
    assert "z@example.com" not in got["prompt_context"] and "MASKED]" in got["prompt_context"]


def test_the_constants_a_host_builds_on():
    """The flag and the slug are the core's words, and the keys are what a host's statement removes."""
    assert (ENVELOPE_FLAG, PC.CONTEXT_BLOCK) == ("voice:json_unwrapped", "context")
    assert CAPTURE_KEYS == ("prompt_context", "prompt_context_expires_at", "prompt_context_prev")
    assert (PC.KEEP_MAX, PC.SWEEP_INTERVAL_S) == (200, 3600.0)
    assert PC.log.name == "cogno_observability.prompt_capture"


def test_every_name_the_module_offers_exists():
    assert [n for n in PC.__all__ if not hasattr(PC, n)] == []
