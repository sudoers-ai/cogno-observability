"""Reading the turns and traces the outcome indicators need: ONE read, for every caller.

The turns of each scope, newest first, cut to the window by the CONTACT's day; then ONE trace read
per scope, bounded by the oldest turn kept; a turn whose trace is not among those rows sends its
session to the session's own read. A turn is classified only against ITS OWN trace
(:class:`~cogno_observability.turn_audit.pairing.PairCheck`): a refused pair is counted under its
reason and classified nowhere. A turn with no trace at all is counted too (``traces_missing``): it is
not an ``undetermined`` turn, it is one the indicators cannot see, and the two must not share a
number.
"""

from __future__ import annotations

from datetime import date, datetime, timezone, tzinfo
from typing import Any, Awaitable, Callable, Mapping, Optional, Sequence

from cogno_observability.turn_audit.outcomes import Outcomes, OutcomeTurn
from cogno_observability.turn_audit.pairing import PairCheck
from cogno_observability.turn_audit.reader import (DEFAULT_PAGE, page_size, traces_by_session,
                                                   traces_for_session)

__all__ = ["collect", "contact_day", "report"]


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def contact_day(stamp: Any, tz: tzinfo) -> "Optional[date]":
    """The calendar day ``stamp`` falls on in ``tz``, the contact's and never the server's. ``None``
    when the store gave no instant: filing that turn under today would invent a row. A naive instant
    is read as UTC."""
    return _aware(stamp).astimezone(tz).date() if isinstance(stamp, datetime) else None


async def collect(sessions: Any, tenant_id: str, *, outcomes: Outcomes, tz: tzinfo,
                  skip_scope: "Callable[[str], bool]", since: "Optional[date]" = None,
                  until: "Optional[date]" = None,
                  stamps: "Optional[Callable[[], Awaitable[Any]]]" = None,
                  pair_check: "type[PairCheck]" = PairCheck,
                  channel_of: "Optional[Mapping[str, str]]" = None, page: int = DEFAULT_PAGE,
                  observe: "Optional[Callable[[OutcomeTurn, Any, Any], None]]" = None,
                  ) -> "tuple[list[OutcomeTurn], dict[str, Any]]":
    """``(turns, coverage)`` of one tenant, ``since`` and ``until`` inclusive contact days.

    * ``sessions``: the memory store (``admin_scopes``, ``admin_turns``, ``admin_traces``,
      ``traces_for_session``);
    * ``skip_scope(scope)``: is this scope NOT the tenant's (the platform's own conversations, say)?
      A scope is read only when the answer is ``False`` itself;
    * ``stamps``: the witness reader of :func:`~cogno_observability.turn_audit.reader.stamps_reader`;
    * ``pair_check``: :class:`PairCheck`, or the deployment's subclass with its two settings;
    * ``channel_of``: a scope's channel, from the caller's directory. A turn carries none;
    * ``observe``: called once per CLASSIFIED turn with ``(the classified turn, the store's turn, its
      trace)``, after the classification and without any say in it.

    ``coverage`` says what was read and what was not classified, and why."""
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise ValueError("tenant_id: the read is of ONE tenant, and an empty id names none")
    size = page_size(page)
    pairs = await pair_check.load(stamps)
    out: "list[OutcomeTurn]" = []
    cov: "dict[str, Any]" = {"scopes": 0, "turns_read": 0, "turns_undated": 0, "traces_missing": 0,
                             "classified": 0}
    if sessions is None or not hasattr(sessions, "admin_scopes"):
        cov.update(pairs.coverage())
        return out, cov
    scopes = [s for s in await sessions.admin_scopes(tenant_id) if skip_scope(s) is False]
    cov["scopes"] = len(scopes)
    for scope in scopes:
        by_session: "dict[str, list[tuple[Any, date]]]" = {}
        offset = 0
        while True:
            batch, total = await sessions.admin_turns(scope, limit=size, offset=offset)
            for t in batch:
                cov["turns_read"] += 1
                day = contact_day(getattr(t, "created_at", None), tz)
                if day is None:
                    cov["turns_undated"] += 1
                    continue
                if (since is not None and day < since) or (until is not None and day > until):
                    continue
                by_session.setdefault(str(t.session_id), []).append((t, day))
            offset += size
            if not batch or offset >= total:
                break
            oldest = contact_day(getattr(batch[-1], "created_at", None), tz)
            if since is not None and oldest is not None and oldest < since:
                break                   # newest first: every later page is older
        if not by_session:
            continue
        # every turn kept has an instant: one without it was counted as undated above
        bound = _aware(min(t.created_at for ts in by_session.values() for t, _ in ts))
        scoped = await traces_by_session(sessions, [scope], since=bound if since else None,
                                         page=size)
        channel = str((channel_of or {}).get(scope) or "")
        for session_id, session_turns in by_session.items():
            traces = scoped.get((scope, session_id), {})
            if any(t.turn_n not in traces for t, _ in session_turns):
                traces = await traces_for_session(sessions, scope, session_id)
            for t, day in session_turns:
                trace = traces.get(t.turn_n)
                if not trace:
                    cov["traces_missing"] += 1
                    continue
                if not pairs.admits(scope=scope, session_id=session_id, turn_n=t.turn_n,
                                    user_input=t.user_input, trace=trace):
                    continue
                turn = outcomes.classify_turn(
                    contact=scope, day=day, trace=trace, created_at=t.created_at, turn_n=t.turn_n,
                    channel=channel, feedback=int(getattr(t, "feedback", 0) or 0),
                    session_id=session_id)
                out.append(turn)
                cov["classified"] += 1
                if observe is not None:
                    observe(turn, t, trace)
    cov.update(pairs.coverage())
    return out, cov


def report(turns: "Sequence[OutcomeTurn]", coverage: "Mapping[str, Any]", *, outcomes: Outcomes,
           ceilings: "Mapping[str, str]", since: "Optional[date]", until: "Optional[date]",
           tz_name: str, answers: "Optional[Sequence[Mapping[str, Any]]]" = None) -> "dict[str, Any]":
    """The document a screen and a command line print: totals, per day, per persona, per channel and
    per skill, with the alphabet beside them.

    ``ceilings`` says, per indicator, what its number CANNOT see, in the deployment's own words, so a
    zero on the screen can be told from an absence. It has no default: pass ``{}`` to publish none."""
    rows = list(answers or [])
    per_day: "dict[str, list[OutcomeTurn]]" = {}
    for t in turns:
        per_day.setdefault(t.day.isoformat(), []).append(t)
    return {
        "since": since.isoformat() if since else None,
        "until": until.isoformat() if until else None,
        "tz": tz_name,
        "unit": "contact_day",
        "outcomes": list(outcomes.names.outcomes),
        "ceilings": dict(ceilings),
        "totals": outcomes.indicators(turns, rows),
        "by_day": {d: outcomes.indicators(ts, rows) for d, ts in sorted(per_day.items())},
        "by_persona": outcomes.indicators_by(turns, "persona", rows),
        "by_channel": outcomes.indicators_by(turns, "channel", rows),
        "by_skill": outcomes.failures_by_skill(turns),
        "satisfaction_sources": list(outcomes.satisfaction_rule.sources),
        "coverage": dict(coverage),
    }
