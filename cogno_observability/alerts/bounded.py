"""One call to a destination, for so long and no longer.

An alert is raised inside work that is already in trouble. A destination that hangs (a channel, a
database, a client whose own budget is longer than the caller's patience) must not make that work wait,
and one that breaks must not cost the others theirs. :func:`attempt` gives each its own task, its own
time and its own ending, and answers with what happened: it raises nothing but the caller's own
cancellation."""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Optional, Set, Tuple

from cogno_observability.exc_log import error_class

__all__ = ["STEP_S", "attempt", "within"]

#: How long one step outside the process has when nobody said: a read, a send, a row.
STEP_S = 3.0

#: The calls that were told to stop and have not yet: a task nobody holds can be collected while it runs.
_STOPPING: "Set[asyncio.Task[Any]]" = set()


async def _made(call: "Callable[[], Awaitable[Any]]") -> Any:
    return await call()


def _ended(task: "asyncio.Task[Any]") -> None:
    """Read how it ended, so that the loop does not log an error nobody waited for: that line would carry
    the text of the exception."""
    _STOPPING.discard(task)
    if not task.cancelled():
        task.exception()


def _stop(task: "asyncio.Task[Any]") -> None:
    _STOPPING.add(task)
    task.add_done_callback(_ended)
    task.cancel()


async def attempt(call: "Callable[[], Awaitable[Any]]",
                  seconds: float) -> "Tuple[Any, Optional[BaseException]]":
    """``(answer, None)``, or ``(None, error)`` when ``call()`` raised, was cancelled from inside, or did
    not answer in ``seconds`` (a ``TimeoutError``).

    The wait ends at ``seconds`` even when the call does not: it is told to stop and is not waited for. A
    call that blocks the loop itself cannot be bounded by anything running on that loop."""
    task = asyncio.ensure_future(_made(call))
    try:
        await asyncio.wait({task}, timeout=seconds)
    except BaseException:                      # the caller was cancelled: what it started ends with it
        _stop(task)
        raise
    if not task.done():
        _stop(task)
        return None, TimeoutError()
    if task.cancelled():
        return None, asyncio.CancelledError()
    error = task.exception()
    return (None, error) if error is not None else (task.result(), None)


async def within(call: "Callable[[], Awaitable[Any]]", seconds: float) -> Any:
    """The answer of :func:`attempt`, or its error, raised. One that is not an ``Exception`` (a call that was
    cancelled from inside) is raised as a ``RuntimeError`` with its class: it ends the call, and not the work
    around it."""
    answer, error = await attempt(call, seconds)
    if error is not None:
        raise error if isinstance(error, Exception) else RuntimeError(error_class(error))
    return answer
