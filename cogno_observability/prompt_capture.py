"""Keep one section of the voice's prompt, redacted, but only around a turn that flagged.

Some defects show in one turn out of hundreds and never offline, and what differs is the CONTENT the
model read. This module keeps that content next to the anomaly it might explain: when a turn
carries the flag, the trace gets the section of THIS turn and the section of the previous turn of the
same session, because a capture with nothing to compare against explains nothing.

**Four rules bound the exposure.** Only around a flag (an ordinary turn stores nothing). Only for
:data:`CAPTURE_TTL`, enforced by a loop that RUNS and says so (:func:`sweep_forever`). Only redacted
(:func:`redact_for_storage`). And **a captured prompt is never logged**: no line of this module, on
any path, carries a byte of the section, nor the message of an exception, which may quote it.

**What stays in a stored section is more than "redacted" suggests**, and an operator has to know it
before treating the blob as scrubbed: the contact's own words and their name, health information
(free prose has no pattern), a date of birth, a street address. Read :func:`redact_for_storage`
before storing anything.

**Parameters.** The PII detector and the function that cuts one section out of a prompt belong to the
library that owns each (``cogno_anima``), and the host passes them. The statement that removes
expired keys is the host's too: this module opens no connection and holds no SQL.
"""

from __future__ import annotations

import inspect
import logging
import re
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Iterable, Optional, Protocol, Union

from cogno_observability.exc_log import error_class

__all__ = ["CAPTURE_KEYS", "CAPTURE_TTL", "CONTEXT_BLOCK", "ENVELOPE_FLAG", "KEEP_MAX",
           "PiiPattern", "PromptKeep", "SWEEP_FAILURES_BEFORE_ERROR", "SWEEP_INTERVAL_S",
           "capture", "redact_for_storage", "sweep_forever"]

log = logging.getLogger("cogno_observability.prompt_capture")

#: How long a captured section is worth keeping: long enough to notice a flag on a dashboard and come
#: and look, short enough that a diagnostic aid does not become an archive.
CAPTURE_TTL = timedelta(days=7)

#: Sessions whose last section is held in case their NEXT turn flags. Bounded: an unbounded map keyed
#: by session is a slow leak in a long-lived process.
KEEP_MAX = 200

#: The adjustment ``cogno_anima``'s voice stamps when a reply arrived inside a JSON envelope.
ENVELOPE_FLAG = "voice:json_unwrapped"

#: The slug of the voice's ``# Context`` section.
CONTEXT_BLOCK = "context"

#: The keys :func:`capture` returns: what a host's sweep has to remove, and nothing else of the row.
CAPTURE_KEYS = ("prompt_context", "prompt_context_expires_at", "prompt_context_prev")


class PiiPattern(Protocol):
    """One rule of a PII detector: a regular expression (text or compiled) and the type it labels."""

    @property
    def pattern(self) -> "Union[str, re.Pattern[str]]": ...

    @property
    def pii_type(self) -> str: ...


# ONE supplementary pattern, and it is storage-only: it never reaches a risk score or a reply.
#
# It covers the Brazilian phone written WITH an area code and with none of the punctuation a stricter
# rule asks for (parentheses, `+55`, a leading `9`): ten or eleven digits, bare or cut by one space,
# dot or hyphen, the ordinary way a landline and a mobile are typed. The `\b` on both ends is what
# keeps it narrow: it claims only a run of exactly 10 or 11 digits standing on its own, so it cannot
# bite a piece out of a longer number. A wider variant, without the area code, chops structured
# identifiers in half and splits a card written in groups of four.
_BR_PHONE_BARE = re.compile(r"\b\d{2}[\s.\-]?9?\d{4}[\s.\-]?\d{4}\b")


def redact_for_storage(text: str, detector: "Callable[[], Iterable[PiiPattern]]") -> str:
    """Mask the shapes ``detector`` knows, plus ONE storage-only phone rule, as ``[<TYPE> MASKED]``.

    ``detector`` returns the rules and is called on every use, so a pattern added there is masked here
    the same day. The local rule runs AFTER them, never before: the canonical rule claims its text
    first and always wins the LABEL.

    By SHAPE and not by validity, the opposite of a check over a reply: nobody reads this as a reply,
    so a number that merely LOOKS like a document is masked even when its checksum says it is not
    one. Costing a diagnostic a masked number beats storing a real one.

    **This is not a redaction guarantee.** It removes the machine-readable identifiers the detector
    has a pattern for. It does NOT remove what has no pattern: health information written in prose, a
    biometric, a date of birth (a date like any other), a street name, and a person's name. The
    retention rule and the host's own erasure path are what bound the exposure, not this function.
    """
    if not text:
        return text
    for pat in detector():
        text = re.sub(pat.pattern, f"[{pat.pii_type} MASKED]", text)
    return _BR_PHONE_BARE.sub("[PHONE MASKED]", text)


class PromptKeep:
    """The previous turn's redacted section, per session. Bounded, in memory, transient.

    **It holds the contact's own words and their name**, which is why it also knows the SCOPE each
    session belongs to. An erasure request is about every copy, and an in-process cache is a copy: a
    host's delete path calls :meth:`forget_scope`. "Transient" is not an answer, because a process
    can live for weeks and the section survives in it until other sessions push it out.

    **A kept section always has an owner, and it is the owner of the turn it came from.** ``scope`` is
    a required argument of every method that reads or writes one, and an empty scope keeps nothing.
    """

    def __init__(self, max_sessions: int = KEEP_MAX) -> None:
        self._by_session: "OrderedDict[str, tuple[int, str]]" = OrderedDict()
        self._scope_of: "dict[str, str]" = {}
        self._max = max_sessions

    def remember(self, session_id: str, turn_n: int, block: str, *, scope: str) -> None:
        """Keep ``block`` as the session's last section, owned by ``scope``.

        An empty ``scope`` clears the session instead: the section and the owner that were there go,
        and nothing takes their place, because a section with no owner could neither be returned nor
        be reached by an erasure."""
        if not session_id:
            return
        if not scope:
            self.forget(session_id)
            return
        if not block:
            return
        self._by_session[session_id] = (turn_n, block)
        self._by_session.move_to_end(session_id)
        self._scope_of[session_id] = scope
        while len(self._by_session) > self._max:
            evicted, _ = self._by_session.popitem(last=False)
            self._scope_of.pop(evicted, None)

    def previous(self, session_id: str, scope: str) -> "Optional[tuple[int, str]]":
        """The section kept for ``session_id``, **only if it belongs to** ``scope``.

        The scope is a PARAMETER and not a convenience: a session id is often supplied by the caller
        (a public chat widget sends its own), so two contacts can share one, and a bare lookup would
        hand one contact's words to the other and let them be persisted under the wrong scope.

        **An empty scope refuses**: a caller with a blank one has no owner to prove. Losing a
        comparison is a cost; handing one contact's words to another is a breach, and only one of the
        two is recoverable.
        """
        kept = self._by_session.get(session_id)
        if kept is None or not scope or self._scope_of.get(session_id) != scope:
            return None
        return kept

    def forget(self, session_id: str) -> int:
        """Drop what is kept for one session. Returns how many sections went (0 or 1)."""
        self._scope_of.pop(session_id, None)
        return 1 if self._by_session.pop(session_id, None) is not None else 0

    def forget_scope(self, scope: str) -> int:
        """Drop every kept section belonging to ``scope``: the erasure entry point.

        By SCOPE and not by session, because the path that deletes a contact knows the contact and
        never the session ids. Every kept section has a scope, so none is out of its reach."""
        if not scope:
            return 0
        doomed = [sid for sid, sc in self._scope_of.items() if sc == scope]
        return sum(self.forget(sid) for sid in doomed)


def capture(ctx: Any, *, keep: "Optional[PromptKeep]", session_id: str, turn_n: int, scope: str,
            voice_block: "Callable[[str, str], str]",
            detector: "Callable[[], Iterable[PiiPattern]]",
            now: "Optional[datetime]" = None, flag: str = ENVELOPE_FLAG,
            ttl: timedelta = CAPTURE_TTL) -> "dict[str, Any]":
    """What to merge into the ``superego`` block of this turn's trace.

    ``{}`` on an ordinary turn: the section is only worth storing next to the anomaly it might
    explain. When ``flag`` is among the voice's adjustments, both halves go in: this turn's section
    with the instant it expires, and the previous one of the same session when there is one.

    ``voice_block(prompt, slug)`` cuts one section out of the rendered prompt
    (``cogno_anima.stages.superego.SuperegoStage.voice_prompt_block``): the headers are defined there
    and never copied here. ``detector`` is :func:`redact_for_storage`'s, and there is no way to
    capture without it.

    ``scope`` is the owner of the turn, and it is required: it is what the neighbour is checked
    against and what lets :meth:`PromptKeep.forget_scope` find what this session left in memory. An
    empty one (a turn whose contact is not known) gets no neighbour, and its turn leaves none behind.
    """
    sup = getattr(ctx, "superego_result", None)
    if sup is None:
        return {}
    prompt = str(getattr(sup, "prompt_text", "") or "")
    block = redact_for_storage(voice_block(prompt, CONTEXT_BLOCK), detector) if prompt else ""

    flagged = flag in (getattr(sup, "adjustments", None) or [])
    if not flagged:
        if keep is not None:
            keep.remember(session_id, turn_n, block, scope=scope)
        return {}

    out: "dict[str, Any]" = {
        "prompt_context": block,
        "prompt_context_expires_at": ((now or datetime.now(timezone.utc)) + ttl).isoformat(),
    }
    prev = keep.previous(session_id, scope) if keep is not None else None
    if prev is not None:
        out["prompt_context_prev"] = {"turn_n": prev[0], "text": prev[1]}
    if keep is not None:
        keep.remember(session_id, turn_n, block, scope=scope)
    return out


# ── the retention has to be enforced by something that RUNS ──────────────────────────────────

#: How often the sweep runs. Hourly: the retention is days, so a finer cadence buys nothing and a
#: coarser one lets an expired section outlive its promise by most of a working day.
SWEEP_INTERVAL_S = 3600.0

#: How many CONSECUTIVE failed passes stop being a blip and become an outage: the point where the
#: line changes level, not the point where the loop gives up (it never does). At one pass an hour,
#: three in a row is past every failure that fixes itself and safely short of a working day. A fault
#: that never heals (a wrong DSN, a permission) must not look like a blip forever, because the
#: retention promise is then unkept in silence.
SWEEP_FAILURES_BEFORE_ERROR = 3


def _tell(on_tick: "Callable[[Optional[BaseException]], None]",
          failure: "Optional[BaseException]") -> None:
    """Hand one pass's outcome to the host's callback. What the callback raises ends here, as a line
    with its class: a health check that breaks must not take the retention down with it."""
    try:
        on_tick(failure)
    except Exception as exc:  # noqa: BLE001 — see docstring
        log.warning("event=prompt_capture_tick_failed error=%s", error_class(exc))


async def sweep_forever(open_conn: "Callable[[], Any]",
                        sweep: "Callable[[Any], Awaitable[int]]", *,
                        interval_s: float = SWEEP_INTERVAL_S,
                        ttl: timedelta = CAPTURE_TTL,
                        sleep: "Optional[Callable[[float], Any]]" = None,
                        on_tick: "Optional[Callable[[Optional[BaseException]], None]]" = None,
                        ) -> None:
    """Run ``sweep(conn)`` forever, one pass per ``interval_s``, and SAY SO when it starts.

    ``open_conn()`` returns an async CONTEXT MANAGER with the connection of one pass.
    ``sweep(conn)`` is the host's statement: it removes :data:`CAPTURE_KEYS` from the rows whose
    stamp has passed (the keys, never the row) and returns how many rows changed.

    **The start line is the point.** A sweep that only spoke when it removed something is
    indistinguishable from a sweep that never ran. The interval and the retention ride in it, so the
    log states the RULE. After that it stays quiet unless it removes something.

    **It counts its failures.** A failed pass never ends the loop, and from
    :data:`SWEEP_FAILURES_BEFORE_ERROR` in a row the line is an ERROR carrying the count; one completed
    pass resets it. The line carries the exception's CLASS and never its message: a database's error
    may quote the row it was reading, and the row is the captured prompt.

    ``on_tick(error)`` is told how each pass ended (``None`` = well), so a health check can tell a
    sweep that works from one that fails on every pass. It receives the exception itself, whose
    message may quote a row: the class is what a host may write. A callback that raises ends neither
    the loop nor the count of the passes: it is one WARNING line (``prompt_capture_tick_failed``), with
    the class of what it raised. It is called outside the handling of the pass's own error, so nothing
    it raises carries that error as its context.

    ``TypeError`` before the start line when ``open_conn()`` is not an async context manager: that is a
    wiring error, it never heals, and retrying it hourly behind a warning would hide it.
    """
    import asyncio

    probe = open_conn()
    if not hasattr(probe, "__aenter__"):
        if inspect.iscoroutine(probe):
            probe.close()      # or Python warns "coroutine was never awaited" on top of this
        raise TypeError(
            "open_conn() must return an async context manager, got "
            f"{type(probe).__name__}. A driver's `connect(...)` is often a COROUTINE: wrap it in an "
            "`asynccontextmanager`, or the sweep can never open a connection.")
    if hasattr(probe, "aclose"):
        await probe.aclose()   # the probe's own product, not entered; do not leak it

    log.info("event=prompt_capture_sweep_started interval_s=%s ttl_days=%s", interval_s, ttl.days)
    _sleep = sleep or asyncio.sleep
    failures = 0
    while True:
        failure: "Optional[BaseException]" = None
        try:
            async with open_conn() as conn:
                # `int` inside the guard: a result that is no count is a failed pass, and never an
                # argument the log handler prints because it could not format it.
                removed = int(await sweep(conn) or 0)
            if removed:
                log.info("event=prompt_capture_swept rows=%d", removed)
            failures = 0       # here and not in a `finally`: the counter means CONSECUTIVE
        except Exception as exc:  # noqa: BLE001 — retention must not take the process down
            failures += 1
            failure = exc
            # ONE event name at two levels: a second name for the serious case is how the documented
            # event ends up on the path that never carries the outage.
            level = logging.ERROR if failures >= SWEEP_FAILURES_BEFORE_ERROR else logging.WARNING
            log.log(level, "event=prompt_capture_sweep_failed error=%s consecutive=%d threshold=%d",
                    error_class(exc), failures, SWEEP_FAILURES_BEFORE_ERROR)
        if on_tick is not None:
            _tell(on_tick, failure)
        failure = None         # it may quote a row: not kept alive until the next pass
        await _sleep(interval_s)
