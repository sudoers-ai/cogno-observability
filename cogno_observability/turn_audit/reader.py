"""Reading the persisted traces an audit needs.

The audits are pure: they are handed a turn and its trace. Getting the traces out of the store is
where the cost lives. Asked once per TURN, a session of a hundred turns runs a hundred queries that
each return all hundred traces, and nothing in the answer shows it. So the loop is written here:
one read per page of a scope (:func:`traces_by_session`), and one per SESSION as the fallback
(:func:`traces_for_session`).

**This module opens no connection and names no database.** The store is the caller's, and so is the
connection the witness is read through: :func:`trace_stamps` asks the server whether that connection
is read-only and refuses to use one that is not.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, AsyncContextManager, Awaitable, Callable, Mapping, Optional, Sequence

from cogno_observability.turn_audit.pairing import STAMP_SQL

__all__ = ["DEFAULT_PAGE", "NotReadOnly", "count_rows", "page_size", "stamps_reader",
           "trace_stamps", "traces_by_session", "traces_for_session"]

#: One page of traces per round trip: big enough that an ordinary scope is one query, small enough
#: that a pathological one does not bring unbounded JSON into memory.
DEFAULT_PAGE = 500


class NotReadOnly(RuntimeError):
    """The connection handed over can write, or did not say that it cannot."""


def page_size(page: Any) -> int:
    """``page`` as a page size. Zero or less would read the same page for ever, so it is refused."""
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise ValueError("page: a whole number of at least 1")
    return page


async def traces_by_session(store: Any, scopes: "Sequence[str]", *,
                            since: "Optional[datetime]" = None, page: int = DEFAULT_PAGE,
                            stats: "Optional[dict[str, int]]" = None,
                            ) -> "dict[tuple[str, str], dict[int, dict]]":
    """``(scope, session_id) → {turn_n: trace}`` for every scope, in one read per scope page.

    ``store.admin_traces(scope, since=, limit=, offset=)`` answers ``(batch, total)``. A store without
    it gets an EMPTY dict, and that is the contract: the caller then reads per session.
    ``stats``, when given, is incremented in place: ``reads`` (round trips) and ``rows``."""
    size = page_size(page)
    out: "dict[tuple[str, str], dict[int, dict]]" = {}
    if not hasattr(store, "admin_traces"):
        return out
    for scope in scopes:
        offset = 0
        while True:
            batch, total = await store.admin_traces(scope, since=since, limit=size, offset=offset)
            if stats is not None:
                stats["reads"] = stats.get("reads", 0) + 1
                stats["rows"] = stats.get("rows", 0) + len(batch)
            for tr in batch:
                out.setdefault((tr.scope, tr.session_id), {})[tr.turn_n] = tr.trace
            offset += size
            if not batch or offset >= total:
                break
    return out


async def traces_for_session(store: Any, scope: str, session_id: str) -> "dict[int, dict]":
    """``{turn_n: trace}`` for ONE session. Called once per session, never once per turn."""
    return {tr.turn_n: tr.trace
            for tr in await store.traces_for_session(session_id, scope=scope)}


async def _require_read_only(conn: Any) -> None:
    try:
        row = await (await conn.execute("show transaction_read_only")).fetchone()
        answer = row[0] if row else None
    except Exception:  # noqa: BLE001 — a server that did not answer has not said it is read-only
        answer = None
    if answer != "on":
        raise NotReadOnly("the connection is not read-only: open it with "
                          "default_transaction_read_only=on")


async def trace_stamps(conn: Any, *, verify_read_only: bool = True) -> "list[dict[str, Any]]":
    """``(scope, session_id, turn_n, created_at, x)`` for EVERY row of ``turn_traces``: the witness
    :class:`~cogno_observability.turn_audit.pairing.PairCheck` needs. Four scalar columns and no JSON,
    so the whole table is one cheap read.

    ``conn`` is an open async connection of the caller's, read-only. ``verify_read_only=False`` skips
    the question to the server, and then nothing here notices a connection that can write."""
    if verify_read_only is not False:
        await _require_read_only(conn)
    cur = await conn.execute(STAMP_SQL)
    cols = [d.name for d in (cur.description or ())]
    return [dict(zip(cols, r)) for r in await cur.fetchall()]


async def count_rows(conn: Any, statement: str, params: "Sequence[Any] | Mapping[str, Any]", *,
                     verify_read_only: bool = True) -> int:
    """The first column of the one row ``statement`` answers, as a count; 0 for no row.

    For a number a deployment keeps OUTSIDE the trace (the handovers its own table opened, say), to
    show beside the trace's own. The statement is the caller's, and its values go in ``params``,
    never inside the text. ``verify_read_only`` is :func:`trace_stamps`'s."""
    if verify_read_only is not False:
        await _require_read_only(conn)
    row = await (await conn.execute(statement, params)).fetchone()
    return int(row[0]) if row else 0


def stamps_reader(connect: "Optional[Callable[[], AsyncContextManager[Any]]]", *,
                  verify_read_only: bool = True,
                  ) -> "Optional[Callable[[], Awaitable[list[dict[str, Any]]]]]":
    """The witness as a zero-argument reader, for :meth:`PairCheck.load`. ``connect`` answers an async
    context manager over a read-only connection; ``None`` when the deployment has no such store."""
    if connect is None:
        return None

    async def _read() -> "list[dict[str, Any]]":
        async with connect() as conn:
            return await trace_stamps(conn, verify_read_only=verify_read_only)

    return _read
