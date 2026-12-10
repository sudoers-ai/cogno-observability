"""Redact the password out of a database DSN before it reaches a log line.

A DSN names which database an operator is looking at; its password is a secret that a log stream
— the one store a deletion request does not reach — must never keep. :func:`redact_dsn` removes
the password and leaves everything an operator needs to recognise the connection.
"""

from __future__ import annotations

import re

__all__ = ["redact_dsn"]

#: The password in a libpq keyword/value DSN: ``password=`` then a quoted run (with escapes) or a
#: run up to the next whitespace. ``(?i)`` so ``PASSWORD`` matches; ``(?<![\w-])`` so a key that
#: merely ends in ``password`` does not.
_KW_PASSWORD = re.compile(r"(?i)(?<![\w-])password\s*=\s*(?:'(?:[^'\\]|\\.)*'|[^\s]*)")


def redact_dsn(dsn: str) -> str:
    """A DSN an operator can recognise, with the password removed. Pure.

    Parsed rather than pattern-matched over the whole string, because the case that matters is
    the irregular one: a password containing `@` (or `:`) is exactly what a naive
    `://[^:]*:[^@]*@` would truncate, leaking its tail. The authority is cut at the first
    `/?#`, and the userinfo at the LAST `@` inside it, so a password may contain anything.
    Both DSN spellings are handled — URL and libpq keyword/value.
    """
    if not dsn:
        return ""
    i = dsn.find("://")
    if i == -1:
        return _KW_PASSWORD.sub("password=***", dsn)     # libpq keyword/value form
    head, rest = dsn[:i + 3], dsn[i + 3:]
    end = len(rest)
    for ch in "/?#":
        k = rest.find(ch)
        if k != -1:
            end = min(end, k)
    authority, tail = rest[:end], rest[end:]
    at = authority.rfind("@")
    if at != -1:
        userinfo, hostport = authority[:at], authority[at + 1:]
        user = userinfo.split(":", 1)[0]
        authority = f"{user}:***@{hostport}" if ":" in userinfo else f"{user}@{hostport}"
    return head + authority + tail
