"""Redaction of the log lines OTHER libraries write: no credential, no contact id, no name.

Three kinds of line leave a process without the host having written them, and each one may carry a
value that must not reach a log, the one store a deletion request does not reach:

* **the server's access line**: one per request, with the PATH and the QUERY STRING
  (:class:`AccessLogRedaction`, over the host's own table of :class:`SecretRoute`);
* **the HTTP client's line**: one per outbound request, with the whole URL, and at DEBUG the
  response headers (:class:`HttpClientRedaction`);
* **the memory library's line**: a ``scope=`` (which holds the contact's id) or a ``label=`` (which
  may be a person's name) (:class:`MemoryLibraryRedaction`).

Each is a LOGGER filter and not a handler's: it holds whatever the level is and whatever handler a
deployment adds later. A filter never drops a record and never raises. The two that rewrite a line
they did not shape (the client's and the memory library's) **fail closed**: a line they cannot
rewrite keeps a fixed message and no args.

**What is a parameter.** The table of routes is the host's, because the routes are. The digest that
turns a scope into something that can be logged is the host's too, so the redacted line joins the
host's own lines about the same contact. Without a digest, the value is left out altogether.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Callable, Iterable, Optional, Tuple
from urllib.parse import unquote_plus

__all__ = ["ACCESS_LOGGER", "Digest", "HTTP_CLIENT_LINE_UNREADABLE", "HTTP_CLIENT_LOGGERS",
           "MEMORY_LIBRARY_LINE_UNREADABLE", "MEMORY_LIBRARY_LOGGERS", "RATE_LIMIT_LOGGER",
           "AccessLogRedaction", "HttpClientRedaction", "MemoryLibraryRedaction", "SecretRoute",
           "install_access_log_redaction", "install_http_client_redaction",
           "install_memory_library_redaction", "redact_http_client", "redact_memory_library"]

#: What a host passes to turn an identifier into something a line may carry: a short, stable,
#: one-way digest. The same identifier gives the same digest, so two lines about one contact still
#: join. It must be total (never raise) and answer ``""`` for an empty value.
Digest = Callable[[str], str]

# ── the SERVER's access line ─────────────────────────────────────────────────────────────────

#: uvicorn's access logger: one line per request, carrying the path and the query string.
ACCESS_LOGGER = "uvicorn.access"

#: The logger of ``cogno_sync``'s rate limiter: ``event=rate_limited key=… path=<path>`` on every
#: 429, outside the access logger. A host whose limited prefix holds a secret route installs the
#: redaction here too.
RATE_LIMIT_LOGGER = "cogno_sync.asgi"


@dataclass(frozen=True)
class SecretRoute:
    """One row of a host's table: a route whose access line would carry a credential or a contact's
    id.

    ``template`` is the route as mounted, prefix included (``/hook/{key}``). ``path`` names the
    template's parameters whose SEGMENT is masked; a parameter not named there is kept as written.
    ``query`` names the query parameters whose VALUE is masked on this route only. A template
    matches a PREFIX of the path, so one row covers every route under it."""

    template: str
    path: Tuple[str, ...] = ()
    query: Tuple[str, ...] = ()


#: One path segment as a server writes it (``urllib.parse.quote``: never a raw space, ``?``, ``#``,
#: ``"`` or an encoded ``/``).
_SEGMENT = r"[^\s?#\"/]+"
_PARAM = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

_Replacer = Callable[["re.Match[str]"], str]
_Rule = Tuple["re.Pattern[str]", _Replacer]


def _route_pattern(template: str) -> "tuple[str, list[str]]":
    """The template as a pattern (literals escaped, each ``{name}`` one captured segment) and
    the parameter names in order."""
    parts = _PARAM.split(template)
    return ("".join(re.escape(p) if i % 2 == 0 else f"({_SEGMENT})" for i, p in enumerate(parts)),
            parts[1::2])


def _mask_segments(names: "list[str]", masked: "frozenset[str]") -> _Replacer:
    def replace(m: "re.Match[str]") -> str:
        out, pos = [], m.start()
        for i, name in enumerate(names, start=1):
            if name in masked:
                a, b = m.span(i)
                out += [m.string[pos:a], f"[{name}]"]
                pos = b
        out.append(m.string[pos:m.end()])
        return "".join(out)
    return replace


def _mask_query(params: "Tuple[str, ...]") -> _Replacer:
    """Masks the VALUE of every ``name=value`` pair whose name, decoded and case-folded, is one
    of ``params`` (a repeated parameter is masked every time). A pair is split on ``&``, the one
    separator Starlette reads; every other byte of the query is kept."""
    labels = {p.casefold(): p for p in params}

    def replace(m: "re.Match[str]") -> str:
        pairs = []
        for pair in m.group("query").split("&"):
            name, eq, _ = pair.partition("=")
            label = labels.get(unquote_plus(name).casefold())
            pairs.append(f"{name}=[{label}]" if eq and label else pair)
        a, b = m.span("query")
        return m.string[m.start():a] + "&".join(pairs) + m.string[b:m.end()]
    return replace


def _compile(route: SecretRoute) -> "tuple[list[_Rule], list[_Rule]]":
    pattern, names = _route_pattern(route.template)
    unknown = set(route.path) - set(names)
    if unknown or not (route.path or route.query):
        raise ValueError(f"access_log: row {route.template!r} masks nothing it has: "
                         f"{sorted(unknown) or 'no path and no query parameter'}")
    segs = ([(re.compile(pattern, re.IGNORECASE), _mask_segments(names, frozenset(route.path)))]
            if route.path else [])
    # The query is matched to the whitespace that ends the request target (a raw query may hold
    # a `"`, so a quote does not end it).
    query = ([(re.compile(pattern + r"[^\s?]*\?(?P<query>\S*)", re.IGNORECASE),
               _mask_query(route.query))] if route.query else [])
    return segs, query


class AccessLogRedaction(logging.Filter):
    """A host's table of secret routes, as a function (:meth:`redact`) and as the logger filter that
    applies it.

    The line reads ``[<name>]`` in place of each masked value (``/hook/[key]``, ``?code=[code]``) and
    every other byte is the server's. **A parameter that is in no row is written as it came**: the
    table is the whole protection, so a host keeps a test that reads its own routes and fails on one
    nobody classified.

    ``ValueError`` on an empty table, and on a row that masks nothing it has (a name that is not in
    its template, or neither a path nor a query parameter): a filter that looks installed and masks
    nothing is worse than none.

    The rows are applied in order, every row's segments first and every row's query after: a segment
    rule never consumes the query, so a masked value cannot hide another row's match from it. A row
    one segment wide masks the literal of a longer one, so ``/hook/ops/{key}`` goes BEFORE
    ``/hook/{key}``.
    """

    def __init__(self, routes: Iterable[SecretRoute]) -> None:
        super().__init__()
        self.routes: "tuple[SecretRoute, ...]" = tuple(routes)
        if not self.routes:
            raise ValueError("access_log: the table of secret routes is empty")
        compiled = [_compile(r) for r in self.routes]
        self._rules: "list[_Rule]" = [rule for segs, _ in compiled for rule in segs] + \
                                     [rule for _, query in compiled for rule in query]

    def redact(self, text: str) -> str:
        """``text`` with every masked value of the table replaced by its ``[name]``. The match is
        unanchored and case-insensitive: a path under a proxy's prefix, or spelled in another case
        (which still reaches the log as a 404), is masked too. Masking too much is the safe side."""
        for pattern, replace in self._rules:
            text = pattern.sub(replace, text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        """Rewrites the record. uvicorn passes the path in ``args`` and its formatter unpacks five of
        them, so the tuple keeps its shape. ``msg`` is rewritten only when there are no ``args``:
        rewriting a format string could take a placeholder out of it, and the record would then fail
        to format."""
        try:
            if isinstance(record.args, tuple) and record.args:
                record.args = tuple(self.redact(a) if isinstance(a, str) else a
                                    for a in record.args)
            elif isinstance(record.msg, str):
                record.msg = self.redact(record.msg)
        except Exception:  # noqa: BLE001 — a redactor must never cost the process its log
            return True
        return True


def install_access_log_redaction(routes: Iterable[SecretRoute],
                                 logger_name: str = ACCESS_LOGGER) -> None:
    """Install the redaction of ``routes`` on ``logger_name``, once per table (a second table on the
    same logger is added beside the first, and both mask).

    A LOGGER filter: ``uvicorn.run``'s ``dictConfig`` replaces a logger's handlers and keeps its
    filters, so installing it when the app is built covers the server that runs it."""
    new = AccessLogRedaction(routes)
    target = logging.getLogger(logger_name)
    if not any(isinstance(f, AccessLogRedaction) and f.routes == new.routes
               for f in target.filters):
        target.addFilter(new)


# ── the HTTP CLIENT's line ───────────────────────────────────────────────────────────────────
# ``httpx`` writes ``HTTP Request: GET <the whole URL> "HTTP/1.1 200 OK"`` at INFO on every request,
# and an outbound URL carries ids, page tokens and credentials in its path and query. Pinning the
# logger to WARNING hides the line and guarantees nothing: a level is undone by any debug run. The
# redaction does not depend on the level: the line keeps the method, the scheme and host, the
# version and the status, and the path and query read ``/[redacted]``. ``httpcore`` (DEBUG only)
# never prints the request URL, but its ``receive_response_headers`` line prints the response
# HEADERS, and a ``Location`` carries a URL; the header list reads ``[headers]``. httpcore logs on
# one child logger per module, and a logger filter applies only to records logged ON that logger, so
# each child is named.

#: The loggers of the HTTP client (``httpx`` and the ``httpcore`` modules under it).
HTTP_CLIENT_LOGGERS: Tuple[str, ...] = (
    "httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy",
    "httpcore.socks")

#: What an HTTP client line reads when it could not be rewritten: fixed text, no args.
HTTP_CLIENT_LINE_UNREADABLE = "HTTP client line [redacted]"

#: ``scheme://[userinfo@]authority`` followed by a path, a query or a fragment: the authority is
#: kept (without the userinfo, which is a credential), everything after it is not.
_URL_TAIL = re.compile(r"(?i)\b((?:https?|wss?)://)(?:[^\s/?#@'\"]*@)?([^\s/?#'\"]+)"
                       r"([/?#][^\s'\"]*)?")
#: httpcore's rendering of a header list: ``[(b'name', b'value'), …]``.
_HEADER_LIST = re.compile(r"\[\(b['\"].*\)\]")


def _strip_url(m: "re.Match[str]") -> str:
    return m.group(1) + m.group(2) + ("/[redacted]" if m.group(3) else "")


def redact_http_client(text: str) -> str:
    """The text with every URL cut to its scheme and host, and every httpcore header list
    replaced by ``[headers]``. Pure; text without either comes back unchanged."""
    text = _URL_TAIL.sub(_strip_url, text)
    return _HEADER_LIST.sub("[headers]", text)


class HttpClientRedaction(logging.Filter):
    """Rewrites an HTTP client record through :func:`redact_http_client`, in ``msg`` AND in every
    ``args`` entry: httpx passes the URL as an ``httpx.URL`` object in ``args`` and renders it with
    ``%s``, so a filter that rewrote the format string alone would leak at format time. An arg is
    replaced only when its rendering changes, so a number stays a number for ``%d``. Never drops a
    record and never raises.

    **It fails CLOSED.** When the rewrite raises (an arg whose ``str()`` raises), the record keeps a
    FIXED message and no args: passing the original args on would let the handler's ``handleError``
    print them (and the URL in them) to stderr when it, too, fails to format."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = redact_http_client(record.msg)
            if isinstance(record.args, tuple) and record.args:
                out: "list[object]" = []
                for a in record.args:
                    if isinstance(a, (int, float)):
                        out.append(a)
                        continue
                    rendered = str(a)
                    cleaned = redact_http_client(rendered)
                    out.append(cleaned if cleaned != rendered else a)
                record.args = tuple(out)
        except Exception:  # noqa: BLE001 — a redactor must never cost the process its log
            record.msg, record.args = HTTP_CLIENT_LINE_UNREADABLE, ()
            return True
        return True


def install_http_client_redaction(loggers: Iterable[str] = HTTP_CLIENT_LOGGERS) -> None:
    """Install :class:`HttpClientRedaction` on every logger named, once each.
    :func:`cogno_observability.events.configure_logging` calls it."""
    for name in loggers:
        target = logging.getLogger(name)
        if not any(isinstance(f, HttpClientRedaction) for f in target.filters):
            target.addFilter(HttpClientRedaction())


# ── the MEMORY LIBRARY's line ────────────────────────────────────────────────────────────────
# ``cogno_engram`` names a scope in its maintenance and consolidation lines (``scope=%s``), and a
# scope is ``{tenant}:{contact}[:{persona}]``: on a phone channel the contact IS the phone number.
# One line of its Postgres adapter also names a node of the knowledge map (``label=%s``), which may
# be a person's name. The library logs on one child logger per module, and a logger filter applies
# only to records logged ON that logger, so each child is named.

#: The loggers of ``cogno_engram``. A host pins this against the version it installs, and passes its
#: own list when that version logs on more.
MEMORY_LIBRARY_LOGGERS: Tuple[str, ...] = (
    "cogno_engram", "cogno_engram.hypnos", "cogno_engram.ingest", "cogno_engram.maintenance",
    "cogno_engram.postgres", "cogno_engram.reranker", "cogno_engram.write_loss")

#: What a line of the library reads when it could not be rewritten: fixed text, no args.
MEMORY_LIBRARY_LINE_UNREADABLE = "memory library line [redacted]"

#: A ``%`` placeholder, with the ``scope=`` or ``label=`` that names it when one does.
_PLACEHOLDER = re.compile(r"(?:\b(scope|label)=)?%(?:%|[-#0 +]*\d*(?:\.\d+)?[hlL]?[a-zA-Z])")
#: The same two fields written into the text itself; a value runs to the next ``key=`` or the end.
_NAMED_VALUE = re.compile(r"\b(scope|label)=(?!%)(.*?)(?=\s+[a-z_]+=|$)", re.DOTALL)


def _memory_field(name: str, value: object, digest: Optional[Digest]) -> str:
    if name == "scope" and digest is not None:
        return f"scope_sha={digest(str(value))}"
    return f"{name}=[redacted]"


def redact_memory_library(msg: str, args: "tuple[object, ...]",
                          digest: Optional[Digest] = None) -> "tuple[str, tuple[object, ...]]":
    """The format string and the args of a library line, with every ``scope=`` as
    ``scope_sha=<digest>`` (``scope=[redacted]`` when no digest is given) and every ``label=`` as
    ``[redacted]``. Pure; a line with neither comes back unchanged. Raises when the args do not
    match the placeholders."""
    kept: "list[object]" = []
    rest = iter(args)

    def _one(m: "re.Match[str]") -> str:
        if m.group(0).endswith("%%"):
            return m.group(0)
        value = next(rest)                  # too few: `StopIteration`, and the line fails closed
        if not m.group(1):
            kept.append(value)
            return m.group(0)
        kept.append(_memory_field(m.group(1), value, digest))
        return "%s"

    text = _NAMED_VALUE.sub(lambda m: _memory_field(m.group(1), m.group(2), digest), msg)
    text = _PLACEHOLDER.sub(_one, text) if args else text
    if any(True for _ in rest):
        raise ValueError("more args than placeholders")
    return text, tuple(kept)


class MemoryLibraryRedaction(logging.Filter):
    """Rewrites a record of the memory library through :func:`redact_memory_library`. Never drops
    a record and never raises; one it cannot rewrite (a digest that raises included) keeps a FIXED
    message and no args, as :class:`HttpClientRedaction` does and for its reason."""

    def __init__(self, digest: Optional[Digest] = None) -> None:
        super().__init__()
        self.digest = digest

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            args = record.args if isinstance(record.args, tuple) else (record.args,)
            record.msg, record.args = redact_memory_library(
                str(record.msg), args if record.args else (), self.digest)
        except Exception:  # noqa: BLE001 — a redactor must never cost the process its log
            record.msg, record.args = MEMORY_LIBRARY_LINE_UNREADABLE, ()
        return True


def install_memory_library_redaction(digest: Optional[Digest] = None,
                                     loggers: Iterable[str] = MEMORY_LIBRARY_LOGGERS) -> None:
    """Install :class:`MemoryLibraryRedaction` on every logger named, once each. A later call WITH a
    digest gives it to the filter already there; one without leaves that filter as it is."""
    for name in loggers:
        target = logging.getLogger(name)
        there = next((f for f in target.filters if isinstance(f, MemoryLibraryRedaction)), None)
        if there is None:
            target.addFilter(MemoryLibraryRedaction(digest))
        elif digest is not None:
            there.digest = digest
