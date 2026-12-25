"""Incidents as ROWS: the key of an outage comes from what is stored, never from one process's memory.

An incident is a pair of rows, ``<prefix><target>[.<subject>]#<k>.down`` and ``….recovered``, filed
under the day it opened; ``k`` is the next free number of that target on that day. Two processes that see
one outage read the same rows and compute the same key, so a store that lets one of them claim it says it
once. A process that restarts in the middle finds the open pair and adopts it."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Collection, Dict, Iterable, List, Mapping, Optional, Tuple

from cogno_observability.alerts.conditions import positive_seconds

__all__ = ["DOWN", "Ledger", "RECOVERED", "instant", "parse_instant", "slot_of", "subject_name", "utc"]

DOWN = "down"
RECOVERED = "recovered"

_NAME = re.compile(r"[^a-z0-9_]+")
_INSTANT = "%Y-%m-%dT%H:%M:%SZ"


def subject_name(name: Any) -> str:
    """What an incident is about, as it may be written: ``[a-z0-9_]``, at most 40 characters."""
    return _NAME.sub("_", str(name or "").strip().lower())[:40]


def utc(moment: datetime) -> datetime:
    """``moment`` in UTC. One without a zone is read as UTC: a day must not depend on the machine."""
    return (moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None
            else moment.astimezone(timezone.utc))


def instant(moment: datetime) -> str:
    return utc(moment).strftime(_INSTANT)


def parse_instant(text: Any) -> "Optional[datetime]":
    try:
        return datetime.strptime(str(text), _INSTANT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def slot_of(moment: datetime, every_s: float) -> int:
    """Which ``every_s`` slot of its UTC day ``moment`` falls in: the half of a key two processes must
    compute alike. A slot shorter than a second is one second."""
    at = utc(moment)
    return int((at.hour * 3600 + at.minute * 60 + at.second)
               // max(1.0, positive_seconds("every_s", every_s)))


class Ledger:
    """The keys and the reading of the rows, for ``targets`` under ``prefix``. Pure.

    ``shared_prefixes`` are the other families this path writes in the same table (:meth:`owns`)."""

    def __init__(self, targets: "Collection[str]", *, prefix: str = "availability.",
                 shared_prefixes: "Collection[str]" = ("condition.",)) -> None:
        if not prefix or isinstance(shared_prefixes, str) or not all(shared_prefixes):
            raise ValueError("a prefix that is empty would claim every row of the table")
        self.prefix = prefix
        self._targets = frozenset(targets)
        self._prefixes = (prefix, *shared_prefixes)
        self._counter = re.compile(re.escape(prefix) + r"([a-z_]+)(?:\.([a-z0-9_]+))?"
                                   r"#([0-9]{1,9})\.(" + f"{DOWN}|{RECOVERED})")

    def owns(self, row: Any) -> bool:
        """Did this path write that row (an incident, a snapshot, a condition)?"""
        return isinstance(row, Mapping) and str(row.get("counter") or "").startswith(self._prefixes)

    @staticmethod
    def rows_under(rows: "Iterable[Mapping[str, Any]]", prefix: str) -> "List[Dict[str, Any]]":
        """The rows under ``prefix`` as an admin view shows them."""
        return [{"day": str(r.get("day") or ""), "counter": str(r.get("counter") or ""),
                 "outcome": str(r.get("outcome") or ""), "attempts": int(r.get("attempts") or 0),
                 "facts": dict(r.get("facts") or {})}
                for r in rows if str(r.get("counter") or "").startswith(prefix)]

    def counter_of(self, target: str, subject: str, k: int, phase: str) -> str:
        name = target if not subject else f"{target}.{subject_name(subject) or 'unnamed'}"
        return f"{self.prefix}{name}#{int(k)}.{phase}"

    def parse_counter(self, counter: Any) -> "Optional[Tuple[str, str, int, str]]":
        """``(target, subject, k, phase)``, or ``None`` for a row that is not an incident's."""
        match = self._counter.fullmatch(str(counter or ""))
        if match is None or match.group(1) not in self._targets:
            return None
        return match.group(1), match.group(2) or "", int(match.group(3)), match.group(4)

    def incidents(self, rows: "Iterable[Mapping[str, Any]]") -> "List[Dict[str, Any]]":
        """The incidents the rows describe, oldest first. ``down`` and ``recovered`` are the two rows'
        outcomes, ``None`` for a row that does not exist."""
        found: "Dict[Tuple[str, str, str, int], Dict[str, Any]]" = {}
        for row in rows:
            parsed = self.parse_counter(row.get("counter"))
            if parsed is None:
                continue
            target, subject, k, phase = parsed
            day = str(row.get("day") or "")
            incident = found.setdefault((day, target, subject, k), {
                "target": target, "subject": subject, "day": day, "k": k, "since": "",
                DOWN: None, RECOVERED: None})
            incident[phase] = str(row.get("outcome") or "")
            facts = row.get("facts")
            if isinstance(facts, Mapping) and facts.get("since") and not incident["since"]:
                incident["since"] = str(facts.get("since"))
        return [found[key] for key in sorted(found)]

    def open_incident(self, rows: "Iterable[Mapping[str, Any]]", target: str,
                      subject: str) -> "Optional[Dict[str, Any]]":
        """The LATEST incident of this target with a ``down`` row and no ``recovered`` one."""
        found = [i for i in self.incidents(rows) if (i["target"], i["subject"]) == (target, subject)
                 and i[DOWN] is not None and i[RECOVERED] is None]
        return found[-1] if found else None

    def next_k(self, rows: "Iterable[Mapping[str, Any]]", target: str, subject: str, day: str) -> int:
        """The next free number of this target on ``day``, past every row of it."""
        return max((i["k"] + 1 for i in self.incidents(rows)
                    if (i["target"], i["subject"], i["day"]) == (target, subject, day)), default=0)
