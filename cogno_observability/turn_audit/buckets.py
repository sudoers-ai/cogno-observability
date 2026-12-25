"""An auditor's classes, read as four buckets an operator can act on.

An auditor answers "what shape was this turn", one precise class each. An operator asks another
question: "did we do what we said we would?". This is that translation and nothing else: no new
detection, one table and three functions. The table is the auditor's, so it is an argument.

**The doubt bucket is the default, and that is the whole design.** A class the table does not name,
and a table value that is not a bucket, land in :data:`UNCERTAIN` and never in :data:`KEPT`: a screen
that files the unknown under "we kept our promise" congratulates itself.

**"Kept" means PROBABLY.** The class behind it says that a write happened and that nothing said it was
a no-op, not that the effect was confirmed. A deployment that shows these numbers should say beside
each one what its rule cannot see.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Tuple

__all__ = ["BROKEN", "BUCKETS", "KEPT", "OUT_OF_SCOPE", "UNCERTAIN", "bucket_for", "bucket_rows",
           "summarise"]

KEPT = "kept"                  # probably done
BROKEN = "broken"              # said or implied, and it did not happen
OUT_OF_SCOPE = "out_of_scope"  # no promise was made
UNCERTAIN = "uncertain"        # the default

BUCKETS: "Tuple[str, ...]" = (BROKEN, UNCERTAIN, KEPT, OUT_OF_SCOPE)


def bucket_for(classification: Any, table: "Mapping[str, str]") -> str:
    """The bucket of a class. Unknown is :data:`UNCERTAIN`, always: a class the auditor gains tomorrow
    must neither stop the screen nor be filed as kept."""
    bucket = table.get(str(classification or "").strip(), UNCERTAIN)
    return bucket if bucket in BUCKETS else UNCERTAIN


def bucket_rows(rows: "Iterable[Any]", table: "Mapping[str, str]") -> "list[dict[str, Any]]":
    """One dict per audited turn: the turn's IDENTITY, its bucket, and the evidence behind it.

    The identity travels because a reader that notifies has to say "this turn", and above all not to
    say it twice: it dedupes by the turn it talks about, never by a watermark that can be lost.
    ``approx`` and ``capability_recorded`` say when a row is INFERRED rather than measured.

    The rows carry what the contact and the agent wrote (``user_input``, ``response``): they are for a
    screen that may show them, never for a log line."""
    out: "list[dict[str, Any]]" = []
    for row in rows or []:
        name = _text(row, "classification")
        out.append({
            "scope": _text(row, "scope"),
            "session_id": _text(row, "session_id"),
            "turn_n": int(getattr(row, "turn_n", 0) or 0),
            "created_at": _text(row, "created_at"),
            "classification": name,
            "bucket": bucket_for(name, table),
            "persona": _text(row, "persona"),
            "intent": _text(row, "intent"),
            "locale": _text(row, "locale"),
            "committed": bool(getattr(row, "committed", False)),
            "wrote_tools": list(getattr(row, "wrote_tools", None) or []),
            "noop_write": bool(getattr(row, "noop_write", False)),
            "live_rule": _text(row, "live_rule"),
            "replay_rule": _text(row, "replay_rule"),
            "user_input": _text(row, "user_input"),
            "response": _text(row, "response"),
            "approx": bool(getattr(row, "approx", False)),
            "capability_recorded": bool(getattr(row, "capability_recorded", False)),
            "ego_readonly": bool(getattr(row, "ego_readonly", False)),
        })
    return out


def _text(row: Any, name: str) -> str:
    return str(getattr(row, name, "") or "")


def summarise(classifications: "Mapping[str, int]", table: "Mapping[str, str]") -> "dict[str, int]":
    """``{class: count}`` folded into ``{bucket: count}``, every bucket present even at zero: a hidden
    column reads as "there is nothing of that kind"."""
    out = {b: 0 for b in BUCKETS}
    for name, count in (classifications or {}).items():
        out[bucket_for(name, table)] += int(count or 0)
    return out
