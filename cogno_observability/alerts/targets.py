"""What is watched, and what one look at it says.

A :class:`Target` declares a thing a process can see of itself, with its hysteresis and its remedy. A
:class:`Reading` is one look: ``ok``, ``failing`` or ``insufficient``. **No data is a state of its own**:
it never opens an incident and never closes one, so a source that cannot answer returns ``insufficient``
and never ``ok``.

The functions below turn the shapes a host already has (a queue's heartbeat, a count of failed probes, a
notebook of loops, a health payload) into readings. Each takes the target's name; none reads anything."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Collection, List, Mapping

from cogno_observability.alerts.conditions import pick
from cogno_observability.alerts.ledger import subject_name
from cogno_observability.alerts.redaction import (clean_value, declared_name, declared_words,
                                                  evidence, one_word)

__all__ = ["FAILING", "INSUFFICIENT", "OK", "READING_STATES", "READING_WORDS", "Reading", "Target",
           "alive_reading", "declare", "health_reading", "loop_readings", "probe_reading",
           "queue_reading"]

OK = "ok"
FAILING = "failing"
INSUFFICIENT = "insufficient"
READING_STATES = (OK, FAILING, INSUFFICIENT)
#: The words the readers below write by themselves: every target knows them.
READING_WORDS = frozenset({
    "queued", "beat_age_s", "none", "reachable", "health_unreachable", "unconfirmed", "consecutive",
    "failed_ticks", "error", "ok", "degraded", "axes", "answered", "read_failed"})

_TARGET = re.compile(r"[a-z_]{1,40}")


@dataclass(frozen=True)
class Target:
    """One declared target. ``what``, ``who_acts`` and ``short`` (its name in a sentence) are read by a
    PERSON, so each is ``{language: text}``; ``threshold`` is the ruler in words, for an admin view.

    ``words`` is the vocabulary of its readings beyond :data:`READING_WORDS` (the states of a notebook,
    the classes of its errors, the axes of a health payload) and ``subjects`` the names it can be about
    (the background loops). A value outside the first is one fixed word and a name outside the second a
    digest: neither is written as it came."""

    name: str
    what: "Mapping[str, str]"
    who_acts: "Mapping[str, str]"
    short: "Mapping[str, str]"
    open_after: int               #: failing readings in a row before an incident opens
    close_after: int              #: ok readings in a row before it closes
    threshold: str = ""
    default_language: str = "en"
    words: "Collection[str]" = ()
    subjects: "Collection[str]" = ()

    def __post_init__(self) -> None:
        if isinstance(self.subjects, str):
            raise ValueError("subjects: a collection of names, not one text")
        object.__setattr__(self, "words", declared_words(self.words) | READING_WORDS)
        object.__setattr__(self, "subjects", frozenset(map(subject_name, self.subjects)))
        if not _TARGET.fullmatch(self.name) or self.name == "snapshot":
            raise ValueError("a target's name is written with a-z and _ (40 at most), and is not "
                             "'snapshot'")
        for runs in (self.open_after, self.close_after):
            if isinstance(runs, bool) or not isinstance(runs, int) or runs < 1:
                raise ValueError("open_after and close_after are whole numbers of at least 1")

    def told(self, reading: "Reading") -> "Reading":
        """``reading`` as it may be stored, logged and sent: declared words, whole numbers and names."""
        return Reading(reading.target, reading.state,
                       subject=declared_name(reading.subject, self.subjects) if reading.subject else "",
                       value=evidence(reading.value, declared_words(self.words)))

    def what_in(self, language: str) -> str:
        return str(pick(self.what, language, self.default_language))

    def who_acts_in(self, language: str) -> str:
        return str(pick(self.who_acts, language, self.default_language))

    def short_in(self, language: str) -> str:
        return str(pick(self.short, language, self.default_language))


def declare(*targets: Target) -> "Mapping[str, Target]":
    """The table of targets. A name declared twice is refused."""
    table = {t.name: t for t in targets}
    if len(table) != len(targets):
        raise ValueError("two targets with one name are one incident told as two")
    return table


@dataclass(frozen=True)
class Reading:
    """What one source says about one target right now. ``value`` keeps only the characters of counts,
    states and class names; ``subject`` only those of a name. What leaves the process is the narrower
    :meth:`Target.told`."""

    target: str
    state: str
    subject: str = ""
    value: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "subject", subject_name(self.subject))
        object.__setattr__(self, "value", clean_value(self.value))


def queue_reading(target: str, status: Any) -> Reading:
    """A worker's queue, from ``{"queued", "beat_age_s", "stalled"}``."""
    if not isinstance(status, Mapping):
        return Reading(target, INSUFFICIENT)
    age = status.get("beat_age_s")
    try:
        queued = int(status.get("queued") or 0)
        beat = "none" if age is None else f"{float(age):.0f}"
    except (TypeError, ValueError, OverflowError):
        return Reading(target, INSUFFICIENT)
    return Reading(target, FAILING if status.get("stalled") else OK,
                   value=f"queued={queued} beat_age_s={beat}")


def probe_reading(target: str, failures: Any, *, advertised: bool, confirm: int) -> Reading:
    """An address, from a probe's count of consecutive failures. ``confirm`` is the probe's own rule:
    fewer than that many is not confirmed, and is no data. Nothing ``advertised`` is nothing to ask."""
    if not advertised or isinstance(failures, bool) or not isinstance(failures, int):
        return Reading(target, INSUFFICIENT)
    if failures <= 0:
        return Reading(target, OK, value="reachable")
    if failures >= confirm:
        return Reading(target, FAILING, value=f"health_unreachable consecutive={failures}")
    return Reading(target, INSUFFICIENT, value=f"unconfirmed consecutive={failures}")


def loop_readings(target: str, snapshot: Any, *, bad: "Collection[str]", ok: str) -> "List[Reading]":
    """One reading per background loop, from ``{name: {"state", "failures", "error"}}``. ``bad`` and
    ``ok`` are the notebook's own words; any other state is no data."""
    out: "List[Reading]" = []
    if not isinstance(snapshot, Mapping):
        return out
    for name in sorted(snapshot, key=str):
        row = snapshot[name]
        if not isinstance(row, Mapping):
            continue
        state, subject = str(row.get("state") or ""), subject_name(name) or "unnamed"
        if state in bad:
            failed = row.get("failures")
            value = f"{state} failed_ticks={failed if type(failed) is int else 0}"
            if row.get("error"):
                value += f" error={one_word(row.get('error'))}"
            out.append(Reading(target, FAILING, subject=subject, value=value))
        else:
            out.append(Reading(target, OK if state == ok else INSUFFICIENT, subject=subject,
                               value="ok" if state == ok else ""))
    return out


def health_reading(target: str, payload: Any, *, owned_elsewhere: "Collection[str]" = ()) -> Reading:
    """A health payload's own verdict (``{"status", "degraded": [axis, …]}``), without the axes another
    target already speaks for."""
    if not isinstance(payload, Mapping) or "status" not in payload:
        return Reading(target, INSUFFICIENT)
    axes = sorted(str(a) for a in (payload.get("degraded") or ()) if str(a) not in owned_elsewhere)
    if axes:
        return Reading(target, FAILING, value="degraded axes=" + ",".join(map(one_word, axes)))
    return Reading(target, OK, value="ok")


def alive_reading(target: str, alive: Any) -> Reading:
    """A live read: ``True`` answered, ``False`` failed or timed out, anything else was not asked."""
    if alive is True:
        return Reading(target, OK, value="answered")
    if alive is False:
        return Reading(target, FAILING, value="read_failed")
    return Reading(target, INSUFFICIENT)
