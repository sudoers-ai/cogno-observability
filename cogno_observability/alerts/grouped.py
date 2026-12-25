"""Many alerts that say one thing are one message: the first of them that is TAKEN.

Fifty companies lose one provider in the same second, and one message says it. Whoever is held because of
another message must not be lost with it, so while one is on its way the others wait to learn how it ended:
when it was taken they are held, and when it was not the next of them is sent, until one is taken or each
has tried."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any, Awaitable, Callable, Deque, Dict, Hashable, Optional

__all__ = ["HELD", "Held", "OneOfMany"]


class Held(int):
    """The answer about a message that was not sent because another had said it: neither taken nor lost. It
    equals ``False``, so a caller that only asks whether this one left need not know it."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "HELD"


HELD = Held(0)


class _Line:
    """The messages of one key: one on its way, those who wait for how it ends, and when one was taken."""

    __slots__ = ("taken_at", "waiting")

    def __init__(self) -> None:
        self.taken_at: Optional[float] = None
        self.waiting: "Deque[asyncio.Future[bool]]" = deque()


class OneOfMany:
    """One message per key at a time, and none for ``hold_s`` after one was taken.

    One that finds another on its way waits for its end, ``patience_s`` at most (a ``TimeoutError``). Nothing
    is awaited between the look and the taking of a turn, and a turn that is cut short, or handed to somebody
    who has just left, goes to the next. Both lengths are checked by whoever builds it."""

    def __init__(self, hold_s: float, patience_s: float,
                 now: "Optional[Callable[[], float]]" = None) -> None:
        self._hold_s, self._patience_s = hold_s, patience_s
        self._now = now or time.monotonic
        self._lines: "Dict[Hashable, _Line]" = {}
        #: How many were held because another message had said it.
        self.held = 0

    def _holds(self, line: _Line) -> bool:
        """Is a message of ``line`` on its way, or taken less than ``hold_s`` ago?"""
        return line.taken_at is None or self._now() - line.taken_at < self._hold_s

    async def send(self, key: Hashable, message: "Callable[[], Awaitable[Any]]") -> int:
        """Did ``message()`` answer ``True`` itself? :data:`HELD` for one that another had said, and what it
        raises is raised."""
        line = self._lines.get(key)
        if line is None or not self._holds(line):
            self._lines = {k: other for k, other in self._lines.items() if self._holds(other)}
            line = self._lines[key] = _Line()
        elif line.taken_at is not None or not await self._turn(key, line):
            self.held += 1
            return HELD
        taken = False
        try:
            taken = await message() is True
            return taken
        finally:                                   # one that was cancelled gives its turn to the next too
            self._over(key, line, taken)

    async def _turn(self, key: Hashable, line: _Line) -> bool:
        """Wait for the message on its way: ``True`` when it is this one's turn to be sent."""
        turn: "asyncio.Future[bool]" = asyncio.get_running_loop().create_future()
        line.waiting.append(turn)
        try:
            await asyncio.wait({turn}, timeout=self._patience_s)
        except BaseException:
            if turn.done() and turn.result():      # it had just been given the turn
                self._over(key, line, False)
            turn.cancel()
            raise
        if not turn.done():
            turn.cancel()
            raise TimeoutError()
        return turn.result()

    def _over(self, key: Hashable, line: _Line, taken: bool) -> None:
        """A message ended: tell all who wait that it was taken, or the first of them that it is next."""
        while line.waiting:
            turn = line.waiting.popleft()
            if not turn.done():
                turn.set_result(not taken)
                if not taken:
                    return
        del self._lines[key]
        if taken:
            line.taken_at = self._now()
            self._lines[key] = line
