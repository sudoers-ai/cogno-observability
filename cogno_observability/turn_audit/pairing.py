"""Is this trace really THIS turn's? The check every offline audit runs first.

A turn and its trace are joined by coordinate, ``(scope, session_id, turn_n)``, and a coordinate is
not a witness that the two rows describe the same turn: a store that once overwrote a trace on an
occupied coordinate kept the first one's ``created_at``. The original is gone, so there is no right
pair to show. The honest move is to refuse to audit a turn against another turn's trace, and to COUNT
the refusal.

A pair is trusted only when TWO independent facts hold:

1. **the row was not rewritten** (:func:`rewritten_flags`). In PostgreSQL a row never touched since
   its insert has an ``xmin`` that grows with ``created_at``, so a row whose ``xmin`` exceeds the
   smallest ``xmin`` of every row created AFTER it was written again later;
2. **the trace heard what the turn says was said**: ``noumeno.original`` equals the stored input. The
   one accepted disagreement is an OPENING, where the agent speaks first: the stored input is empty
   and the trace's is one of the opening markers the deployment writes.

Both, because each is blind where the other sees: the first cannot flag the most recently created row,
and the second passes a rewrite whose two turns said the same words ("yes", "ok").

**Without the first fact nothing is trusted.** When no witness was given, or its read failed, every
pair is refused under :data:`NO_WITNESS`.

``trust_text_alone=True`` is DANGEROUS and off. It accepts the second fact alone, and a trace that was
written again over a turn that said the same words is then read as that turn's own: what the audit says
of it is about another turn, and nothing in the result shows which. It is for a store where nothing
rewrites a trace, only ``True`` itself turns it on, and :meth:`PairCheck.coverage` still says the witness
was not read.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Collection, Iterable, Mapping, Optional, Sequence

from cogno_observability.exc_log import error_class

__all__ = ["NO_WITNESS", "PairCheck", "PairVerdict", "REWRITTEN", "STAMP_SQL", "TEXT_DISAGREES",
           "UNTRUSTED_REASONS", "WITNESS_ABSENT", "WITNESS_NOT_RUN", "WITNESS_UNAVAILABLE",
           "WITNESS_XMIN", "mark_rewritten", "pair_is_trustworthy", "rewritten_coordinates",
           "rewritten_flags"]

log = logging.getLogger(__name__)

#: Why a pair is not trusted, in precedence order. A pair that fails two counts once, under the first.
REWRITTEN = "rewritten"
TEXT_DISAGREES = "text_disagrees"
NO_WITNESS = "no_witness"
#: The reasons a pair can have when the text alone may be trusted; :data:`NO_WITNESS` joins them when
#: it may not.
UNTRUSTED_REASONS = (REWRITTEN, TEXT_DISAGREES)

#: Where the first fact came from, reported beside every count: the witness was read, there was none
#: to read, or the read FAILED. "Nobody could have known" and "we tried and could not" are different
#: answers, and neither is "nothing was rewritten".
WITNESS_XMIN = "xmin"
WITNESS_ABSENT = "absent"
WITNESS_UNAVAILABLE = "unavailable"
#: For a caller that never got as far as the check.
WITNESS_NOT_RUN = "not_run"

#: The columns the detector reads, for EVERY row of the memory library's ``turn_traces``: a window cut
#: to one tenant can only RAISE the minimum it compares against, and so hide a rewrite. In the order
#: :func:`rewritten_flags` expects: ``created_at``, then ``id`` for the ties.
STAMP_SQL = """
select scope, session_id, turn_n, created_at, xmin::text::bigint as x
from turn_traces
order by created_at, id
"""


def rewritten_flags(xmins: "Sequence[int]") -> "list[bool]":
    """For rows IN CREATED ORDER, which were rewritten after creation: those whose ``xmin`` is greater
    than the smallest ``xmin`` among the rows created after them.

    The last row has nothing after it and is never flagged. ``xmin`` is a 32-bit transaction id:
    across a wraparound the comparison means nothing."""
    flags = [False] * len(xmins)
    after: "Optional[int]" = None
    for i in range(len(xmins) - 1, -1, -1):
        x = int(xmins[i])
        flags[i] = after is not None and x > after
        after = x if after is None else min(after, x)
    return flags


def mark_rewritten(rows: "list[dict[str, Any]]", *, xmin: str = "x",
                   created_at: str = "created_at") -> "list[dict[str, Any]]":
    """Set ``row["rewritten"]`` on every row that carries an ``xmin``, and return ``rows``.

    The sort is STABLE, so a caller that ordered the rows by ``(created_at, id)`` keeps its tie order.
    A row without an ``xmin`` keeps the ``rewritten`` it came with."""
    stamped = [r for r in rows if r.get(xmin) is not None]
    stamped.sort(key=lambda r: r[created_at])
    for row, flag in zip(stamped, rewritten_flags([r[xmin] for r in stamped])):
        row["rewritten"] = flag
    return rows


def rewritten_coordinates(stamps: "Iterable[Mapping[str, Any]]") -> "set[tuple[str, str, int]]":
    """``(scope, session_id, turn_n)`` of every rewritten row, from :data:`STAMP_SQL`'s rows."""
    return {(str(r["scope"]), str(r["session_id"]), int(r["turn_n"]))
            for r in mark_rewritten([dict(s) for s in stamps]) if r.get("rewritten")}


@dataclass(frozen=True)
class PairVerdict:
    trusted: bool
    reason: "Optional[str]" = None


def pair_is_trustworthy(user_input: Any, trace: Any, *, rewritten: bool,
                        opening_markers: "Collection[str]" = frozenset()) -> PairVerdict:
    """May ``trace`` be read as the trace of the turn whose stored input is ``user_input``?

    ``rewritten`` is the first fact, from :func:`rewritten_coordinates` over the whole table. The text
    must be EQUAL, or the turn an opening. A trace with no readable original cannot establish the
    second fact and is not trusted."""
    if rewritten:
        return PairVerdict(False, REWRITTEN)
    noumeno = trace.get("noumeno") if isinstance(trace, Mapping) else None
    original = noumeno.get("original") if isinstance(noumeno, Mapping) else None
    if not isinstance(original, str):
        return PairVerdict(False, TEXT_DISAGREES)
    said = user_input if isinstance(user_input, str) else ""
    if original == said or (said == "" and original.strip() in opening_markers):
        return PairVerdict(True)
    return PairVerdict(False, TEXT_DISAGREES)


@dataclass
class PairCheck:
    """The check at ONE call site: admit a pair, or count it and say why.

    ``opening_markers`` and ``trust_text_alone`` are fields, so a deployment that sets them once
    subclasses this with its own defaults."""

    rewritten: "frozenset[tuple[str, str, int]]" = frozenset()
    witness: str = WITNESS_ABSENT
    untrusted: "dict[str, int]" = field(default_factory=dict)
    refused: "list[dict[str, Any]]" = field(default_factory=list)
    opening_markers: "Collection[str]" = frozenset()
    #: DANGEROUS: accept a pair on its text when the witness was not read, which a rewritten trace of the
    #: same words passes. Armed only by ``True`` itself.
    trust_text_alone: bool = False

    def __post_init__(self) -> None:
        if isinstance(self.opening_markers, str):
            raise ValueError("opening_markers: a collection of markers, not one string")
        reasons = (UNTRUSTED_REASONS if self.trust_text_alone is True
                   else (*UNTRUSTED_REASONS, NO_WITNESS))
        self.untrusted = {**{r: 0 for r in reasons}, **self.untrusted}

    @classmethod
    def from_stamps(cls, stamps: "Optional[Iterable[Mapping[str, Any]]]",
                    **settings: Any) -> "PairCheck":
        """From :data:`STAMP_SQL`'s rows; ``None`` is "no witness to read". ``settings`` are the two
        fields a deployment sets."""
        if stamps is None:
            return cls(**settings)
        return cls(rewritten=frozenset(rewritten_coordinates(stamps)), witness=WITNESS_XMIN,
                   **settings)

    @classmethod
    async def load(cls, read: "Optional[Callable[[], Awaitable[Any]]]",
                   **settings: Any) -> "PairCheck":
        """From a zero-argument witness reader (:func:`~.reader.stamps_reader`); ``None`` is absent.

        A read that FAILS does not raise: the check answers ``unavailable`` and writes the CLASS of
        the error. Whether pairs are then admitted is ``trust_text_alone``."""
        if read is None:
            return cls(**settings)
        try:
            rows = await read()
        except Exception as exc:  # noqa: BLE001 — see the docstring
            log.warning("event=pair_witness_unavailable error=%s", error_class(exc))
            return cls(witness=WITNESS_UNAVAILABLE, **settings)
        return cls.from_stamps(rows, **settings)

    def _verdict(self, coordinate: "tuple[str, str, int]", user_input: Any,
                 trace: Any) -> PairVerdict:
        if self.witness != WITNESS_XMIN and self.trust_text_alone is not True:
            return PairVerdict(False, NO_WITNESS)
        return pair_is_trustworthy(user_input, trace, rewritten=coordinate in self.rewritten,
                                   opening_markers=self.opening_markers)

    def admits(self, *, scope: str, session_id: Any, turn_n: Any, user_input: Any,
               trace: Any) -> bool:
        """``True``: audit this pair. ``False``: it was counted under its reason; skip it."""
        verdict = self._verdict((str(scope), str(session_id), int(turn_n)), user_input, trace)
        if verdict.trusted:
            return True
        reason = str(verdict.reason)
        self.untrusted[reason] = self.untrusted.get(reason, 0) + 1
        self.refused.append({"scope": scope, "session_id": session_id, "turn_n": turn_n,
                             "reason": verdict.reason})
        return False

    def coverage(self) -> "dict[str, Any]":
        """The two keys every auditor's coverage carries."""
        return {"pairs_untrusted": dict(self.untrusted), "rewrite_witness": self.witness}
