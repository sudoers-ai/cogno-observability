"""The pure helpers that decide what an exception may put in a LOG LINE — its class, its closed
mark, its HTTP status — and the Telegram bot-token mask. Synthetic marks and tokens only; every
helper is total (never raises)."""

from __future__ import annotations

import sys

import pytest

from cogno_observability import exc_log
from cogno_observability import (error_class, error_mark, http_status, inner_exceptions,
                                 mask_bot_token, walk)

# ``ExceptionGroup`` is a builtin only on Python 3.11+. The helpers read ``.exceptions`` via
# ``getattr`` and never construct a group, so they run on 3.10; only these tests need one. It is
# fetched without a static reference so the linter (target 3.10) does not flag it undefined.
needs_group = pytest.mark.skipif(sys.version_info < (3, 11),
                                 reason="ExceptionGroup is a 3.11+ builtin")
_group = getattr(__import__("builtins"), "ExceptionGroup", None)

# A synthetic bot token: <digits>:<secret> — the Bot API shape, not a real credential.
TOKEN = "123456789:AAspelledoutSYNTHETICtokenZZ-_0"


# ── error_class ──────────────────────────────────────────────────────────────────────────────

def test_error_class_is_the_bare_class_name():
    assert error_class(ValueError("whatever the message is")) == "ValueError"
    assert error_class(KeyError("k")) == "KeyError"


@needs_group
def test_error_class_opens_a_group_to_its_leaves():
    grp = _group("boom", [ValueError("a"), KeyError("b"), ValueError("c")])
    # own name, then each leaf class once, in order
    assert error_class(grp) == "ExceptionGroup[ValueError,KeyError]"


def test_error_class_is_total():
    class _Odd:
        pass
    assert error_class(_Odd()) == "_Odd"


# ── error_mark (reads a CLOSED table; here a synthetic one via monkeypatch) ────────────────────

def test_error_mark_keeps_a_mark_only_when_it_is_in_the_closed_table(monkeypatch):
    monkeypatch.setattr(exc_log, "_closed_marks", lambda: frozenset({"family:field", "other:x"}))

    class _Marked(Exception):
        mark = "family:field"

    class _Outside(Exception):
        mark = "not:in:table"

    assert error_mark(_Marked()) == "family:field"
    assert error_mark(_Outside()) == "-"      # a value outside the table cannot reach the log
    assert error_mark(ValueError("no mark attribute")) == "-"


@needs_group
def test_error_mark_opens_a_group_for_the_first_marked_leaf(monkeypatch):
    monkeypatch.setattr(exc_log, "_closed_marks", lambda: frozenset({"family:field"}))

    class _Marked(Exception):
        mark = "family:field"

    grp = _group("g", [ValueError("a"), _Marked()])
    assert error_mark(grp) == "family:field"


def test_error_mark_without_the_table_knows_no_mark(monkeypatch):
    monkeypatch.setattr(exc_log, "_closed_marks", lambda: frozenset())

    class _Marked(Exception):
        mark = "family:field"

    assert error_mark(_Marked()) == "-"


# ── http_status ────────────────────────────────────────────────────────────────────────────────

def test_http_status_reads_the_response_code_or_a_dash():
    class _Resp:
        status_code = 413

    class _Err(Exception):
        response = _Resp()

    assert http_status(_Err()) == "413"
    assert http_status(ValueError("transport, no response")) == "-"

    class _Odd(Exception):
        response = "not a response"

    assert http_status(_Odd()) == "-"

    class _Bool(Exception):
        class response:            # noqa: N801 — a stand-in carrier
            status_code = True     # a bool is not a status code

    assert http_status(_Bool()) == "-"


# ── mask_bot_token ───────────────────────────────────────────────────────────────────────────

def test_the_mask_takes_every_bot_segment_and_nothing_that_is_not_one():
    api = f"https://api.telegram.org/bot{TOKEN}/getFile?file_id=X"
    assert mask_bot_token(api) == "https://api.telegram.org/bot[token]/getFile?file_id=X"
    download = f"https://api.telegram.org/file/bot{TOKEN}/voice/file_7.oga"
    assert mask_bot_token(download) == "https://api.telegram.org/file/bot[token]/voice/file_7.oga"
    # the token's own shape, even where no slash follows it (the end of a quoted URL, a query)
    assert mask_bot_token(f"'https://api.telegram.org/bot{TOKEN}'") == \
        "'https://api.telegram.org/bot[token]'"
    assert mask_bot_token(f"/bot{TOKEN}?x=1") == "/bot[token]?x=1"
    # a bot segment of ANY shape that a path follows is masked too (the safe side)
    assert mask_bot_token("https://api.telegram.org/botANY-shape/getMe") == \
        "https://api.telegram.org/bot[token]/getMe"
    # twice in one text; and idempotent
    twice = f"/bot{TOKEN}/a and /bot{TOKEN}/b"
    assert mask_bot_token(twice) == "/bot[token]/a and /bot[token]/b"
    assert mask_bot_token(mask_bot_token(api)) == mask_bot_token(api)
    # the ADVERSE probes: prose and paths that are not a bot segment are left alone
    for text in ("robot/arm", "the /bottom of the page", "see /docs/bot-guide",
                 "bot123:abc/x", "/bot", "/bot/", "", "a plain error with no url"):
        assert mask_bot_token(text) == text, text
    assert mask_bot_token(None) == ""        # total: a log field never raises


# ── walk / inner_exceptions ────────────────────────────────────────────────────────────────────

def test_walk_visits_the_cause_and_context_once():
    root = ValueError("root")
    try:
        try:
            raise KeyError("inner")
        except KeyError as inner:
            raise root from inner
    except ValueError as exc:
        seen = walk(exc)
    classes = [type(e).__name__ for e in seen]
    assert classes[0] == "ValueError"
    assert "KeyError" in classes
    assert len(seen) == len(set(id(e) for e in seen))   # each exactly once


@needs_group
def test_inner_exceptions_are_the_group_leaves_in_order():
    grp = _group("g", [ValueError("a"), _group("h", [KeyError("b")])])
    leaves = [type(e).__name__ for e in inner_exceptions(grp)]
    assert leaves == ["ValueError", "KeyError"]
    # a plain exception is its own only leaf
    assert [type(e).__name__ for e in inner_exceptions(ValueError("x"))] == ["ValueError"]
