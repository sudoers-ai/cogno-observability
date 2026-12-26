"""Redaction of the log lines OTHER libraries write: no credential, no contact id, no name.

Three kinds of line leave a process without the host having written them, and each one may carry a
value that must not reach a log, the one store a deletion request does not reach:

* **the server's access line**: one per request and one per WebSocket, with the PATH and the QUERY
  STRING (:class:`AccessLogRedaction`: every query value is masked unless the host names it as one to
  keep, and the path segments the host's own table of :class:`SecretRoute` names);
* **the HTTP client's line**: one per outbound request, with the whole URL, at DEBUG the response
  headers, and when a request fails the exception, whose text quotes the header or the URL it is about
  (:class:`HttpClientRedaction`);
* **the memory library's line**: a ``scope=`` (which holds the contact's id) or a ``label=`` (which
  may be a person's name) (:class:`MemoryLibraryRedaction`).

Each is a LOGGER filter and not a handler's: it holds whatever the level is and whatever handler a
deployment adds later. A filter never drops a record and never raises. All three **fail closed**: a
line one of them cannot rewrite, or that could not be formatted afterwards, becomes a fixed text, with
nothing of what it said, of its exception or of its extras. The fixed text is how a failure is seen
and counted.

**What is a parameter.** The table of routes and the names of the query parameters worth reading are
the host's, because the routes are; with neither, no query value is written. The digest that
turns a scope into something that can be logged is the host's too, so the redacted line joins the
host's own lines about the same contact. Without a digest, the value is left out altogether.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Optional, Tuple, Union
from urllib.parse import unquote_plus

from cogno_observability.exc_log import error_class

__all__ = ["ACCESS_LINE_UNREADABLE", "ACCESS_LOGGER", "Digest", "HTTP_CLIENT_LINE_UNREADABLE",
           "HTTP_CLIENT_LOGGERS", "MEMORY_LIBRARY_LINE_UNREADABLE", "MEMORY_LIBRARY_LOGGERS",
           "QUERY_VALUE_MASKED", "RATE_LIMIT_LOGGER", "SERVER_LOGGERS", "WEBSOCKET_LOGGER",
           "AccessLogRedaction", "HttpClientRedaction", "MemoryLibraryRedaction", "SecretRoute",
           "ensure_access_log_redaction", "install_access_log_redaction",
           "install_http_client_redaction", "install_memory_library_redaction",
           "redact_http_client", "redact_memory_library"]

#: What a host passes to turn an identifier into something a line may carry: a short, stable,
#: one-way digest. The same identifier gives the same digest, so two lines about one contact still
#: join. It must be total (never raise) and answer ``""`` for an empty value.
Digest = Callable[[str], str]


def _each_arg(args: Any, clean: "Callable[[object], object]") -> Any:
    """``record.args`` with ``clean`` applied to every value, in the shape it came in: a tuple, or the
    mapping of a ``%(name)s`` format (``logging`` stores a single mapping as the args themselves).
    Raises on any other shape: args nobody read are not args with nothing to mask."""
    if isinstance(args, Mapping):
        return {name: clean(value) for name, value in args.items()}
    if isinstance(args, tuple):
        return tuple(clean(value) for value in args)
    raise TypeError("the args of a record are a tuple or a mapping")


def _clean_arg(value: object, redact: "Callable[[str], str]") -> object:
    """``value`` as a line would write it, redacted, when that changes it, and ``value`` itself when it
    does not: nothing in a number is masked, so it stays a number, for ``%d``."""
    rendered = str(value)
    cleaned = redact(rendered)
    return cleaned if cleaned != rendered else value


#: The attributes every record has, read off the class: ``makeLogRecord`` asks the record factory, whose own
#: fields are extras. A ``message`` an earlier handler wrote is not one of them.
_RECORD_FIELDS = frozenset(vars(logging.LogRecord("", 0, "", 0, "", (), None)))


def _fail_closed(record: logging.LogRecord, line: str, args: "tuple[object, ...]" = ()) -> None:
    """The record as ``line`` and nothing of what it said: not its args, its exception or its stack. An
    extra keeps its name, which a handler's format may ask for, and loses its value (a number reads 0)."""
    record.msg, record.args = line, args
    record.exc_info = record.exc_text = record.stack_info = None
    for name, value in list(vars(record).items()):
        if name not in _RECORD_FIELDS:              # `type`: an `isinstance` asks a lazy object for its class
            setattr(record, name, 0 if type(value) in (int, float, bool) else "[redacted]")


# ── the SERVER's access line ─────────────────────────────────────────────────────────────────

#: uvicorn's access logger: one line per request, carrying the path and the query string.
ACCESS_LOGGER = "uvicorn.access"

#: Where uvicorn writes the line of a WebSocket (``"WebSocket <path?query>" [accepted]``, ``403``): its
#: general logger, and not the access one.
WEBSOCKET_LOGGER = "uvicorn.error"

#: The two loggers of the server that carry a request target.
SERVER_LOGGERS: Tuple[str, ...] = (ACCESS_LOGGER, WEBSOCKET_LOGGER)

#: The logger of ``cogno_sync``'s rate limiter: its ``rate_limited`` line (``key=… path=<path>``) on every
#: 429, outside the access logger. A host whose limited prefix holds a secret route installs the
#: redaction here too.
RATE_LIMIT_LOGGER = "cogno_sync.asgi"

#: What a line of the server reads when it could not be rewritten.
ACCESS_LINE_UNREADABLE = "access line [redacted]"

#: The same line for a record with uvicorn's five args: ``AccessFormatter`` unpacks five of them, so
#: they stay five, and the format writes the last one, the status.
_ACCESS_LINE_OF_FIVE = "%.0s" * 4 + ACCESS_LINE_UNREADABLE + " %d"

#: What a query value reads when no row names its parameter and the host did not ask to keep it.
QUERY_VALUE_MASKED = "[redacted]"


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


#: One path segment. A server writes it quoted (``urllib.parse.quote``: never a raw space, ``?``, ``#``
#: or an encoded ``/``); a line with the decoded path may hold a quotation mark, so none ends it.
_SEGMENT = r"[^\s?#/]+"
#: A query string, from the ``?`` to the whitespace that ends the request target.
_QUERY = re.compile(r"\?(?P<query>\S+)")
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


#: A request target with a query: a whole run of non-whitespace, tried once, from its first character.
_TARGET_WITH_QUERY = re.compile(r"(?<!\S)\S*\?\S*")


def _mask_query(route: "re.Pattern[str]", params: "Tuple[str, ...]") -> _Replacer:
    """Masks the VALUE of every ``name=value`` pair whose name, decoded and case-folded, is one
    of ``params`` (a repeated parameter is masked every time), in the query of the first path that
    ``route`` is found in. A pair is split on ``&``, the one separator Starlette reads; every other byte of
    the query is kept. The route is SEARCHED in each part, not tried from each of its repetitions to the end
    of the target: whoever sends the request chooses how long that is."""
    labels = {p.casefold(): p for p in params}

    def mask(pair: str) -> str:
        name, eq, _ = pair.partition("=")
        label = labels.get(unquote_plus(name).casefold())
        return f"{name}=[{label}]" if eq and label else pair

    def replace(m: "re.Match[str]") -> str:
        parts = m.group(0).split("?")
        for i, part in enumerate(parts[:-1], start=1):
            if route.search(part):
                return "?".join(parts[:i]) + "?" + "&".join(map(mask, "?".join(parts[i:]).split("&")))
        return m.group(0)
    return replace


def _compile(route: SecretRoute) -> "tuple[list[_Rule], list[_Rule]]":
    pattern, names = _route_pattern(route.template)
    unknown = set(route.path) - set(names)
    if unknown or not (route.path or route.query):
        raise ValueError(f"access_log: row {route.template!r} masks nothing it has: "
                         f"{sorted(unknown) or 'no path and no query parameter'}")
    found = re.compile(pattern, re.IGNORECASE)
    segs = [(found, _mask_segments(names, frozenset(route.path)))] if route.path else []
    # The query is matched to the whitespace that ends the request target (a raw query may hold
    # a `"`, so a quote does not end it).
    query = [(_TARGET_WITH_QUERY, _mask_query(found, route.query))] if route.query else []
    return segs, query


class AccessLogRedaction(logging.Filter):
    """What a server's access line may say, as a function (:meth:`redact`) and as the logger filter
    that applies it.

    **Every query value is masked** (``?limit=[redacted]``; a pair with no ``=`` whole) but those whose
    parameter is named in ``keep_query``, matched decoded and case-folded, on any route. The names stay,
    so the line still says what was asked. ``mask_query=False`` turns that off, for a host whose table
    classifies every parameter it has: the query is then written as it came but for the rows' own.

    **A path segment is masked only by a row** of ``routes``, on both settings: nothing in a path says
    which segment is an id. The line reads ``[<name>]`` for what a row names (``/hook/[key]``,
    ``?code=[code]``, whatever ``keep_query`` says), and every other byte is the server's. A host keeps a
    test that reads its own routes and fails on a path parameter nobody classified.

    ``ValueError`` on a row that masks nothing it has (a name that is not in its template, or neither
    a path nor a query parameter), and when there is no row and ``mask_query`` is off: a filter that
    looks installed and masks nothing is worse than none. Also when ``keep_query`` comes with
    ``mask_query`` off, where it would mean nothing.

    The rows are applied in order, every row's segments first and every row's query after: a segment
    rule never consumes the query, so a masked value cannot hide another row's match from it. A row
    one segment wide masks the literal of a longer one, so ``/hook/ops/{key}`` goes BEFORE
    ``/hook/{key}``.
    """

    def __init__(self, routes: Iterable[SecretRoute] = (), *, keep_query: Iterable[str] = (),
                 mask_query: bool = True) -> None:
        super().__init__()
        self.routes: "tuple[SecretRoute, ...]" = tuple(routes)
        self.keep_query = frozenset(name.casefold() for name in keep_query)
        self.mask_query = mask_query
        if not mask_query and not self.routes:
            raise ValueError("access_log: no route and mask_query off, so nothing would be masked")
        if not mask_query and self.keep_query:
            raise ValueError("access_log: keep_query says nothing when mask_query is off")
        #: What a row already wrote: the only values the rule over the whole query leaves alone.
        self._labels = frozenset(f"[{name}]" for r in self.routes for name in r.query)
        compiled = [_compile(r) for r in self.routes]
        self._rules: "list[_Rule]" = [rule for segs, _ in compiled for rule in segs] + \
                                     [rule for _, query in compiled for rule in query]

    def redact(self, text: str) -> str:
        """``text`` with every masked value of the table replaced by its ``[name]``. The match is
        unanchored and case-insensitive: a path under a proxy's prefix, or spelled in another case
        (which still reaches the log as a 404), is masked too. Masking too much is the safe side."""
        for pattern, replace in self._rules:
            text = pattern.sub(replace, text)
        return _QUERY.sub(self._mask_unkept, text) if self.mask_query else text

    def _mask_unkept(self, m: "re.Match[str]") -> str:
        """The query with the value of every pair masked but the kept ones and a row's own label."""
        pairs = []
        for pair in m.group("query").split("&"):
            name, eq, value = pair.partition("=")
            if (not pair or value in self._labels
                    or unquote_plus(name).casefold() in self.keep_query):
                pairs.append(pair)
            else:
                pairs.append(f"{name}={QUERY_VALUE_MASKED}" if eq else QUERY_VALUE_MASKED)
        return "?" + "&".join(pairs)

    def filter(self, record: logging.LogRecord) -> bool:
        """Rewrites the record. uvicorn passes the path in ``args`` and its formatter unpacks five of
        them, so the args keep their shape (:func:`_each_arg`). ``msg`` is rewritten only when there
        are no ``args``: rewriting a format string could take a placeholder out of it, and the record
        would then fail to format.

        **It fails CLOSED.** When the rewrite raises, when the args are neither a tuple nor a mapping,
        and when the rewritten record does not format, the line reads :data:`ACCESS_LINE_UNREADABLE`:
        passed on, ``logging``'s ``handleError`` would print its text to stderr. Of uvicorn's five args
        only the status stays, after the fixed text (0 when it is not one)."""
        try:
            if record.args:
                record.args = _each_arg(record.args, lambda a: _clean_arg(a, self.redact))
            else:
                record.msg = _clean_arg(record.msg, self.redact)
            record.getMessage()
        except Exception:  # noqa: BLE001 — a redactor must never cost the process its log
            self._close(record)
        return True

    @staticmethod
    def _close(record: logging.LogRecord) -> None:
        if not (isinstance(record.args, tuple) and len(record.args) == 5):
            return _fail_closed(record, ACCESS_LINE_UNREADABLE)
        status: Any = record.args[4]
        # `http.HTTPStatus` is an int too; `type`, since `isinstance` asks a lazy object for its class
        known = issubclass(type(status), int) and 100 <= status <= 599
        _fail_closed(record, _ACCESS_LINE_OF_FIVE, ("[redacted]",) * 4 + (int(status) if known else 0,))


class _SafeDefault(AccessLogRedaction):
    """The redaction nobody configured: no row, no kept name. A host's own takes its place."""


def install_access_log_redaction(routes: Iterable[SecretRoute] = (),
                                 loggers: "Union[str, Iterable[str]]" = SERVER_LOGGERS, *,
                                 keep_query: Iterable[str] = (), mask_query: bool = True) -> None:
    """Install an :class:`AccessLogRedaction` on every logger named (one name, or several), once per
    configuration. The default is the server's two: the access line's and the WebSocket's.

    It takes the place of the default :func:`ensure_access_log_redaction` left there. Beside another
    one a host installed it is added, and both mask: a value stays in the line only when every
    filter keeps it.

    A LOGGER filter: ``uvicorn.run``'s ``dictConfig`` replaces a logger's handlers and keeps its
    filters, so installing it when the app is built covers the server that runs it."""
    new = AccessLogRedaction(routes, keep_query=keep_query, mask_query=mask_query)
    for name in ((loggers,) if isinstance(loggers, str) else loggers):
        target = logging.getLogger(name)
        for default in [f for f in target.filters if isinstance(f, _SafeDefault)]:
            target.removeFilter(default)
        if not any(isinstance(f, AccessLogRedaction)
                   and (f.routes, f.keep_query, f.mask_query)
                   == (new.routes, new.keep_query, new.mask_query) for f in target.filters):
            target.addFilter(new)


def ensure_access_log_redaction(loggers: Iterable[str] = SERVER_LOGGERS) -> None:
    """Mask every query value on each of ``loggers`` that has no :class:`AccessLogRedaction` yet.
    :func:`cogno_observability.events.configure_logging` calls it, so the order of the two calls does
    not matter: a host's own redaction is left as it is, and one installed later replaces this."""
    for name in loggers:
        target = logging.getLogger(name)
        if not any(isinstance(f, AccessLogRedaction) for f in target.filters):
            target.addFilter(_SafeDefault())


# ── the HTTP CLIENT's line ───────────────────────────────────────────────────────────────────
# ``httpx`` writes ``HTTP Request: GET <the whole URL> "HTTP/1.1 200 OK"`` at INFO on every request,
# and an outbound URL carries ids, page tokens and credentials in its path and query. Pinning the
# logger to WARNING hides the line and guarantees nothing: a level is undone by any debug run. The
# redaction does not depend on the level: the line keeps the method, the scheme and host, the
# version and the status, and the path and query read ``/[redacted]``. ``httpcore`` (DEBUG only)
# never prints the request URL, but its ``receive_response_headers`` line prints the response
# HEADERS, and a ``Location`` carries a URL; the header list reads ``[headers]``. Its ``.failed`` line
# prints the exception, and the exception of a header that could not be written quotes the whole value,
# which may be a key: the line keeps the exception's CLASS. httpcore logs on one child logger per
# module, and a logger filter applies only to records logged ON that logger, so each child is named.

#: The loggers of the HTTP client (``httpx`` and the ``httpcore`` modules under it).
HTTP_CLIENT_LOGGERS: Tuple[str, ...] = (
    "httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy",
    "httpcore.socks")

#: What an HTTP client line reads when it could not be rewritten: fixed text, no args.
HTTP_CLIENT_LINE_UNREADABLE = "HTTP client line [redacted]"

#: ``scheme://[userinfo@]authority`` followed by a path, a query or a fragment: the authority is
#: kept (without the userinfo, which is a credential), everything after it is not. **Only whitespace
#: ends a URL here**: an apostrophe is a legal character in every part of one, so a quotation mark is
#: no boundary, and one that closes the URL goes with the tail.
_URL_TAIL = re.compile(r"(?i)\b((?:https?|wss?)://)(?:[^\s/?#]*@)?([^\s/?#]+)([/?#]\S*)?")
#: httpcore's rendering of a header list: ``[(b'name', b'value'), …]``; to the end of the line when it has no end.
_HEADER_LIST = re.compile(r"\[\(b['\"](?:.*\)\]|.*)")
#: The target of a request with no host before it, as urllib3 writes it: an arg of its own, or after a space or a
#: quotation mark.
_BARE_TARGET = re.compile(r"(?<![^\s'\"])/[^\s/]\S*")
#: What stands for an exception among the args until the line is written: its class, between two marks.
_RAISED_MARK = "\0raised:"
_RAISED = re.compile(_RAISED_MARK + r"(?:([^\0]*)\0)?.*", re.DOTALL)
#: An exception written into the text, ``<Class>(<its arguments>)`` or ``<Class>: <its message>``: known by
#: the words httpcore and urllib3 put before it, or by its name. Its text has no end that can be told, so
#: the line ends with the class.
_EXCEPTION_TEXT = re.compile(r"(\bexception=[\w.]+|\bconnection broken by '[\w.]+"
                             r"|Error|Exception(?:Group)?|[a-z]Timeout)(?:\(|: ).*", re.DOTALL)
#: A sentence that quotes a header the client refused, the target it gave up on, or the ``auth=(user, password)``
#: of a SOCKS proxy, to the end of the line.
_QUOTED = re.compile(r"\b((?:illegal|invalid|refused)\b[^\n]{0,80}?\bheaders?\b(?:\s+(?:name|value|line)\b)?"
                     r"|header part\b|exceeded with url\b|auth=(?=\())[\s:]*[^\s:].*", re.DOTALL | re.IGNORECASE)


def _strip_url(m: "re.Match[str]") -> str:
    return m.group(1) + m.group(2) + ("/[redacted]" if m.group(3) else "")


def _without_quotes(text: str) -> str:
    """The text without what an exception says and without a header or a target the client quotes."""
    text = _EXCEPTION_TEXT.sub(r"\1", _RAISED.sub(r"\1", text))
    return _QUOTED.sub(r"\1 [redacted]", text)


def redact_http_client(text: str) -> str:
    """The text with every URL cut to its scheme and host, a target with no host before it cut to
    ``/[redacted]``, every httpcore header list replaced by
    ``[headers]``, an exception by its class, and a header the client refused or the credential of a proxy by
    ``[redacted]``. The line ends at the last three. Pure; text with none of them comes back unchanged. The header list goes
    first: a URL inside it would otherwise take the end of the list with it."""
    text = _URL_TAIL.sub(_strip_url, _HEADER_LIST.sub("[headers]", text))
    return _BARE_TARGET.sub("/[redacted]", _without_quotes(text))


class _Raised:
    """An exception as :func:`_without_quotes` finds it in a finished line, under ``%s`` and ``%r``."""

    def __init__(self, exc: BaseException) -> None:
        self._text = f"{_RAISED_MARK}{error_class(exc)}\0"

    def __repr__(self) -> str:
        return self._text


def _mark_raised(value: object) -> object:
    return _Raised(value) if isinstance(value, BaseException) else value


class HttpClientRedaction(logging.Filter):
    """Rewrites an HTTP client record through :func:`redact_http_client`, in ``msg`` AND in every
    ``args`` entry: httpx passes the URL as an ``httpx.URL`` object in ``args`` and renders it with
    ``%s``, so a filter that rewrote the format string alone would leak at format time. An arg is
    replaced only when its rendering changes, so a number stays a number for ``%d``. Never drops a
    record and never raises.

    **An exception is its CLASS**, in the text, among the args or as ``exc_info`` (written
    ``exception=<Class>``, with no traceback: it ends with the message). A line that carries one, or a
    header the client refused, is judged as it would be written, because the quote may be in one arg and
    the words that tell it in another; it becomes one finished message with no args.

    **It fails CLOSED.** When the rewrite raises (an arg whose ``str()`` raises) or its result does not
    format, the record keeps a FIXED message and no args: passing the original args on would let the
    handler's ``handleError`` print them (and the URL in them) to stderr when it, too, fails to format."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            raised = record.exc_info[1] if record.exc_info else None
            record.exc_info = record.exc_text = None
            record.msg = _mark_raised(record.msg)
            if record.args:
                record.args = _each_arg(record.args, _mark_raised)
            said = record.getMessage()
            if _without_quotes(said) != said:
                record.msg, record.args = redact_http_client(said), ()
            else:
                record.msg = _clean_arg(record.msg, redact_http_client)
                if record.args:
                    record.args = _each_arg(record.args, lambda a: _clean_arg(a, redact_http_client))
            if raised is not None:
                record.msg = f"{record.msg} exception={error_class(raised)}"
            record.getMessage()
        except Exception:  # noqa: BLE001 — a redactor must never cost the process its log
            _fail_closed(record, HTTP_CLIENT_LINE_UNREADABLE)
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
            record.getMessage()
        except Exception:  # noqa: BLE001 — a redactor must never cost the process its log
            _fail_closed(record, MEMORY_LIBRARY_LINE_UNREADABLE)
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
