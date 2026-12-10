"""What an exception may put in a LOG LINE: its CLASS and, for a stage that could not parse a
model's reply, its MARK — never its message.

``cogno_anima.errors.StageParseError`` is raised when the NOUMENO (or another JSON stage) cannot
use the model's reply. Its message QUOTES that reply (the first 120 characters) and ``.raw`` keeps
the whole of it: text a model wrote about a contact's turn. Formatted with ``%s``, or carried by
``log.exception``/``exc_info=True`` (whose traceback ends with the message), it lands in the log
stream — the one store a deletion request does not reach.

The two fields that are safe anywhere are the exception's class and ``StageParseError.mark``:
``<family>:<field>`` from the stage's closed table (``cogno_anima.repairs``), never a byte of the
value. :func:`error_mark` reads the mark and keeps it only when it IS a member of that table, so
a carrier that put something else under the same attribute cannot reach the log through here.

**A channel's credential rides in a URL, and a URL rides in the exception's text.** The
Telegram Bot API puts the bot token in the PATH (``https://api.telegram.org/bot<TOKEN>/getFile``),
and httpx writes the request URL into the message ``raise_for_status`` raises. Two helpers:

* :func:`http_status` — the HTTP status an exception carries (``HTTPStatusError.response``), or
  ``"-"``. With the class, it is what a line writes where it used to write the message.
* :func:`mask_bot_token` — for a line that keeps a platform's error VERBATIM on purpose
  (``outbound_failed``) and receives it as a STRING (``SendResult.error``): the bot segment
  becomes ``/bot[token]``, and nothing else of the text moves.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["error_class", "error_mark", "http_status", "inner_exceptions", "mask_bot_token", "walk"]


def _closed_marks() -> "frozenset[str]":
    try:
        from cogno_anima.repairs import VALID_NOUMENO_UNREADABLE, VALID_REPAIRS
    except Exception:  # noqa: BLE001 — an anima without the table: no mark is known
        return frozenset()
    return frozenset(VALID_NOUMENO_UNREADABLE) | frozenset(VALID_REPAIRS)


#: How many exceptions :func:`walk` visits at most. The real shape is two or three deep (a
#: ``TaskGroup``'s ``ExceptionGroup`` around the SDK error); the bound is against a cycle.
_MAX_WALK = 24


def inner_exceptions(exc: Any) -> "list[BaseException]":
    """The LEAVES of an ``ExceptionGroup``, recursively, in order; the exception itself when it is
    not a group. A group's own ``__cause__``/``__context__`` are not leaves.

    It exists because the pipeline runs two stages in a ``TaskGroup`` and a failing stage arrives
    wrapped: a provider's 404 for a deprecated model once reached the log as
    ``error=ExceptionGroup`` and nothing else. Never raises."""
    out: "list[BaseException]" = []
    try:
        stack: "list[Any]" = [exc]
        while stack and len(out) < _MAX_WALK:
            current = stack.pop(0)
            members = getattr(current, "exceptions", None)
            if isinstance(current, BaseException) and isinstance(members, (tuple, list)) and members:
                stack[0:0] = list(members)
            elif isinstance(current, BaseException):
                out.append(current)
    except Exception:  # noqa: BLE001 — a log field, never the reason a request dies
        return out
    return out


def walk(exc: Any) -> "list[BaseException]":
    """The exception and everything it wraps: group members, ``__cause__`` and ``__context__``,
    breadth-first, each once. Never raises."""
    out: "list[BaseException]" = []
    try:
        seen: "set[int]" = set()
        queue: "list[Any]" = [exc]
        while queue and len(out) < _MAX_WALK:
            current = queue.pop(0)
            if not isinstance(current, BaseException) or id(current) in seen:
                continue
            seen.add(id(current))
            out.append(current)
            queue.extend(getattr(current, "exceptions", None) or ())
            queue.append(current.__cause__)
            queue.append(current.__context__)
    except Exception:  # noqa: BLE001
        return out
    return out


def error_class(exc: Any) -> str:
    """The CLASS a log line writes for ``exc``. A group is opened down to its leaves:
    ``ExceptionGroup[NotFoundError]``, or ``ExceptionGroup[A,B]`` for several (in order, each
    class once). A class name is code, never a byte of the message. Never raises."""
    try:
        own = type(exc).__name__
        members = getattr(exc, "exceptions", None)
        if not (isinstance(members, (tuple, list)) and members):
            return own
        names: "list[str]" = []
        for leaf in inner_exceptions(exc):
            name = type(leaf).__name__
            if name not in names:
                names.append(name)
        return f"{own}[{','.join(names)}]" if names else own
    except Exception:  # noqa: BLE001
        return "-"


def error_mark(exc: Any) -> str:
    """The exception's ``.mark`` when it is a member of the anima's closed table; ``"-"``
    otherwise (no mark, ``None``, or a value outside the table). A GROUP is opened: the first
    leaf that carries a member of the table gives the mark (a NOUMENO ``StageParseError`` raised
    inside the ``TaskGroup`` used to read ``-``). Never raises: a log line must not be the reason
    a request dies."""
    try:
        marks = _closed_marks()
        for candidate in [exc, *inner_exceptions(exc)]:
            mark = getattr(candidate, "mark", None)
            if isinstance(mark, str) and mark in marks:
                return mark
        return "-"
    except Exception:  # noqa: BLE001
        return "-"


def http_status(exc: Any) -> str:
    """The HTTP status code of the response an exception carries (``httpx.HTTPStatusError``),
    as digits; ``"-"`` when there is none (a transport failure, any other exception, a carrier
    whose ``response`` is not a response). Never raises."""
    try:
        code = getattr(getattr(exc, "response", None), "status_code", None)
        return str(code) if isinstance(code, int) and not isinstance(code, bool) else "-"
    except Exception:  # noqa: BLE001 — a log field, never the reason a request dies
        return "-"


#: A Bot API path segment: ``/bot`` then a run up to the next ``/`` (any content — a segment that
#: begins with ``bot`` and is followed by a path is masked, the safe side), OR the token's own shape
#: (``<digits>:<secret>``) wherever it ends — a quoted URL, a query. Prose is left alone: ``/bottom
#: of``, ``/docs/bot-guide`` and ``robot/`` have neither shape.
_BOT_SEGMENT = re.compile(r"/bot(?:[^/\s'\"]+(?=/)|\d+:[A-Za-z0-9_-]+)")


def mask_bot_token(text: Any) -> str:
    """``text`` with every Bot API token segment written ``/bot[token]``. Idempotent; total: a
    ``None`` is ``""`` and nothing here raises."""
    try:
        return _BOT_SEGMENT.sub("/bot[token]", "" if text is None else str(text))
    except Exception:  # noqa: BLE001
        return ""
