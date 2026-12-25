"""A bot token never leaves the object that sends with it.

A messenger's bot API takes the token in the URL PATH (``/bot<token>/sendMessage``); there is no
header form. A URL is the most copied string of an HTTP call: the client writes it in its own log line
**when the call SUCCEEDS**, puts it in the text of the exception when it fails, and keeps it on the
request a traceback can print. So the token is held at four doors:

* **the object**: :class:`Secret` answers a fixed text to ``repr``, ``str`` and ``format``, and
  refuses to be pickled or copied;
* **the HTTP client's log line**: :class:`TokenRedaction`, a filter on every logger an HTTP client is
  known to write a request to. It rewrites the message, its arguments, the extras, the traceback and
  the stack of a record, and a record it cannot rewrite becomes a fixed line;
* **the exception**: this package never renders one. A line carries the CLASS and the HTTP status;
* **a value somebody hands in**: :func:`mask_tokens` takes out anything shaped like a token, whoever
  it belongs to, before it is stored, logged or sent.
"""

from __future__ import annotations

import logging
import re
import traceback
import urllib.parse
from typing import Any, Iterable, Mapping, Tuple

from cogno_observability.access_log import HTTP_CLIENT_LINE_UNREADABLE, HTTP_CLIENT_LOGGERS

__all__ = ["CLIENT_LOGGERS", "COMPRESSED_HEADER_LOGGERS", "MASK", "Secret", "TokenRedaction",
           "clean_value", "install_token_redaction", "mask_tokens", "one_line", "redact",
           "token_forms"]

#: What stands where a token was. A marker and not an empty string: a reader can tell a redaction from
#: a bug.
MASK = "[token]"

#: The loggers an HTTP client writes a request's target to. A logger's filters run only for the records
#: logged on it, so a child is named by itself.
CLIENT_LOGGERS: "Tuple[str, ...]" = (*HTTP_CLIENT_LOGGERS, "urllib3.connectionpool", "requests",
                                     "aiohttp.client")
#: The loggers that write an HTTP/2 request's headers COMPRESSED, at DEBUG. The path is in there and no
#: search for a token finds it, so every line of theirs becomes the fixed one.
COMPRESSED_HEADER_LOGGERS: "Tuple[str, ...]" = ("hpack.hpack", "hpack.table")

#: The alphabet a token is made of. A token outside it could end the path segment it sits in, and could
#: be spelled in a log in more ways than :func:`token_forms` lists.
_TOKEN = re.compile(r"[A-Za-z0-9_:-]{16,256}")
_COLON = r"(?::|%(?:25){0,3}3[Aa])"
_IN_A_PATH = re.compile(r"/bot\d{1,20}" + _COLON + r"[A-Za-z0-9_-]+")
_BARE = re.compile(r"(?<!\d)\d{5,20}" + _COLON + r"[A-Za-z0-9_-]{16,}")
_VALUE = re.compile(r"[^A-Za-z0-9_=.,:+ -]+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")
_MIN_HALF = 16
#: The attributes every record has. Any other was put there by ``extra=``.
_RECORD = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class Secret:
    """A value that is only ever read by :meth:`reveal`."""

    __slots__ = ("_read",)

    def __init__(self, value: str) -> None:
        self._read = lambda: value

    def reveal(self) -> str:
        return self._read()

    def __repr__(self) -> str:
        return "<secret>"

    def __format__(self, _spec: str) -> str:
        return "<secret>"

    def __reduce_ex__(self, _protocol: Any) -> Any:
        raise TypeError("a secret is neither copied nor pickled")


def checked_token(token: Any) -> str:
    """``token``, when it can be one. The error never quotes it."""
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise ValueError("the bot token is 16 to 256 letters, digits, ':', '_' or '-'")
    return token


def token_forms(secret: str) -> "Tuple[str, ...]":
    """Every spelling of ``secret`` a log line can carry, longest first: as it is, percent-encoded once
    or twice in either case, and the half after the colon by itself, which is the part that is secret."""
    if not secret:
        return ()
    once = urllib.parse.quote(secret, safe="")
    twice = urllib.parse.quote(once, safe="")
    forms = {secret, once, once.replace("%3A", "%3a"), twice, twice.replace("%253A", "%253a")}
    half = secret.rpartition(":")[2]
    if len(half) >= _MIN_HALF:
        forms.add(half)
    return tuple(sorted(forms, key=lambda f: (-len(f), f)))


def redact(text: str, secret: str, marker: str = MASK) -> str:
    """``text`` with every spelling of ``secret`` replaced. An empty secret replaces nothing: matched
    everywhere, it would turn the log into confetti."""
    for form in token_forms(secret):
        text = text.replace(form, marker)
    return text


def mask_tokens(text: Any) -> str:
    """``text`` without anything shaped like a bot token, whoever it belongs to. Total."""
    try:
        out = "" if text is None else str(text)
    except Exception:  # noqa: BLE001 — an object that cannot be written is not written
        return ""
    return _BARE.sub(MASK, _IN_A_PATH.sub("/bot" + MASK, out))


def one_line(text: Any) -> str:
    """``text`` without a token and without a control character: a value cannot begin a line of its own
    in a log."""
    return _CONTROL.sub(" ", mask_tokens(text))


def clean_value(value: Any) -> str:
    """A value as it may be stored, logged and sent: no token, only the characters of counts, states
    and class names, at most 200 of them."""
    return _VALUE.sub("_", mask_tokens(value or "")).strip()[:200]


class TokenRedaction(logging.Filter):
    """Take one token out of what an HTTP client logs. Never drops a record, and never lets one through
    that it could not read."""

    def __init__(self, secret: str, marker: str = MASK) -> None:
        super().__init__()
        self._secret = Secret(checked_token(secret))
        self._marker = marker

    def guards(self, secret: str) -> bool:
        """Is this the filter of ``secret``?"""
        return self._secret.reveal() == secret

    def _clean(self, value: Any) -> Any:
        """``value`` itself when its text does not carry the token, its redacted text when it does."""
        text = value if isinstance(value, str) else str(value)
        redacted = redact(text, self._secret.reveal(), self._marker)
        return value if redacted == text else redacted

    def _rewrite(self, record: logging.LogRecord) -> None:
        record.msg = self._clean(record.msg)
        if isinstance(record.args, Mapping):
            record.args = {k: self._clean(v) for k, v in record.args.items()}
        elif isinstance(record.args, tuple):
            record.args = tuple(self._clean(a) for a in record.args)
        for name in [n for n in vars(record) if n not in _RECORD]:
            setattr(record, name, self._clean(getattr(record, name)))
        if record.exc_info:
            written = "".join(traceback.format_exception(*record.exc_info)).rstrip("\n")
            if self._clean(written) != written:
                record.exc_info, record.exc_text = None, self._clean(written)
        for name in ("exc_text", "stack_info"):
            if getattr(record, name):
                setattr(record, name, self._clean(getattr(record, name)))
        message = record.getMessage()
        if self._clean(message) != message:        # the token was split between text and arguments
            record.msg, record.args = self._clean(message), ()

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            self._rewrite(record)
        except Exception:  # noqa: BLE001 — unread is not safe: the line keeps its place, not its text
            _blank(record)
        return True


def _blank(record: logging.LogRecord) -> None:
    record.msg, record.args = HTTP_CLIENT_LINE_UNREADABLE, ()
    record.exc_info = record.exc_text = record.stack_info = None
    for name in [n for n in vars(record) if n not in _RECORD]:
        delattr(record, name)


class _CompressedHeaders(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        _blank(record)
        return True


def install_token_redaction(secret: str, loggers: "Iterable[str]" = CLIENT_LOGGERS,
                            marker: str = MASK) -> None:
    """:class:`TokenRedaction` on every logger named, at most once per token: a transport may be built
    again in one process, and a stack of filters that grows with it is a slow leak. The loggers that
    write compressed headers are closed too."""
    for name in loggers:
        target = logging.getLogger(name)
        if not any(isinstance(f, TokenRedaction) and f.guards(secret) for f in target.filters):
            target.addFilter(TokenRedaction(secret, marker))
    for name in COMPRESSED_HEADER_LOGGERS:
        target = logging.getLogger(name)
        if not any(isinstance(f, _CompressedHeaders) for f in target.filters):
            target.addFilter(_CompressedHeaders())
