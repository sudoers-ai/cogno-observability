"""A bot token never leaves the object that sends with it.

A messenger's bot API takes the token in the URL PATH (``/bot<token>/sendMessage``); there is no
header form. A URL is the most copied string of an HTTP call: the client writes it in its own log line
**when the call SUCCEEDS**, puts it in the text of the exception when it fails, and keeps it on the
request a traceback can print. So the token is held at four doors:

* **the object**: :class:`Secret` answers a fixed text to ``repr``, ``str`` and ``format``, and
  refuses to be pickled or copied;
* **the HTTP client's log line**: :class:`TokenRedaction`, a filter on every logger an HTTP client is
  known to write a request to. It rewrites the message, its arguments, the extras, the traceback and
  the stack of a record, and a record it cannot rewrite becomes a fixed line. It knows its own token by
  value, so a piece of it is found too (a line that was cut, a URL written with an ellipsis), and
  anybody else's by its shape;
* **the exception**: this package never renders one. A line carries the CLASS and the HTTP status;
* **a value somebody hands in**: :func:`mask_tokens` takes out anything shaped like a token, whoever
  it belongs to, before it is stored, logged or sent.

**A shape catches a token and nothing else.** A password, a key of another service and a message a
person wrote look like any other text, so what an alert carries as evidence is not searched for them: it
is rebuilt by :func:`evidence` from the words somebody declared and from the whole numbers those words name,
and the rest becomes :data:`UNDECLARED`. A telephone number and a code are numbers too, so one that nothing
names is kept only when it is alone and short.
"""

from __future__ import annotations

import hashlib
import logging
import re
import traceback
import urllib.parse
from typing import AbstractSet, Any, Collection, FrozenSet, Iterable, List, Mapping, Tuple

from cogno_observability.access_log import HTTP_CLIENT_LINE_UNREADABLE, HTTP_CLIENT_LOGGERS

__all__ = ["CLIENT_LOGGERS", "COMPRESSED_HEADER_LOGGERS", "MASK", "Secret", "TokenRedaction",
           "UNDECLARED", "clean_value", "declared_name", "declared_words", "evidence", "flat",
           "install_token_redaction", "mask_tokens", "one_line", "one_word", "redact", "token_forms"]

#: What stands where a token was. A marker and not an empty string: a reader can tell a redaction from
#: a bug.
MASK = "[token]"

#: What stands where evidence held anything nobody declared.
UNDECLARED = "undeclared"

#: The loggers an HTTP client writes a request's target to. A logger's filters run only for the records
#: logged on it, so a child is named by itself.
CLIENT_LOGGERS: "Tuple[str, ...]" = (*HTTP_CLIENT_LOGGERS, "urllib3.connectionpool", "requests",
                                     "aiohttp.client", "urllib3.util.retry", "urllib3.poolmanager",
                                     "urllib3.connection", "urllib3.response")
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
#: The shortest piece of a token's secret half that is taken for one. Shorter ones are left, and what is
#: missing of a real token is then far more than anybody could try.
_MIN_PIECE = 8
#: The shortest id that is looked for by itself: "1:" is in every line that holds a time.
_MIN_ID = 5
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
#: Nine digits at most: a count fits, and a telephone number with its area does not.
_NUMBER = re.compile(r"-?[0-9]{1,9}")
#: What a number nobody named may be: a small count or a status, and no code.
_SMALL = re.compile(r"-?[0-9]{1,3}")
#: A part with no letter: a number nobody named, or the sign that stands for none.
_NAMELESS = re.compile(r"[^A-Za-z_]*")
#: A word, which is stepped over with the digits it ends in; or groups of digits with anything between them
#: but a letter and ``=``, which is how a telephone number, a card and a code in two halves are written.
_GROUPS = re.compile(r"[^\W\d][\w.-]*|(\d+(?:(?:[^\w=]|_)+\d+)+)")
_REPLACED = re.compile(UNDECLARED + r"(_[0-9a-f]{8})?")
_MAX_READ, _MAX_WRITTEN = 1000, 200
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


def _without_pieces(text: str, half: str, marker: str) -> str:
    """``text`` without any run of at least :data:`_MIN_PIECE` characters of ``half``."""
    size = _MIN_PIECE
    pieces = {half[i:i + size] for i in range(len(half) - size + 1)}
    if not any(piece in text for piece in pieces):
        return text
    kept: "List[str]" = []
    at = 0
    while at < len(text):
        if text[at:at + size] not in pieces:
            kept.append(text[at])
            at += 1
            continue
        while text[at:at + size] in pieces:
            at += 1
        at += size - 1
        kept.append(marker)
    return "".join(kept)


def redact(text: str, secret: str, marker: str = MASK) -> str:
    """``text`` with every spelling of ``secret`` replaced, whole or cut: the id and its colon with
    whatever is left after them, and any piece of the secret half of eight characters or more. An empty
    secret replaces nothing: matched everywhere, it would turn the log into confetti."""
    for form in token_forms(secret):
        text = text.replace(form, marker)
    bot, _, half = secret.rpartition(":")
    if len(bot) >= _MIN_ID:
        text = re.sub(re.escape(bot) + _COLON + r"[A-Za-z0-9_-]*", lambda _found: marker, text)
    return _without_pieces(text, half, marker)


def mask_tokens(text: Any) -> str:
    """``text`` without anything shaped like a bot token, whoever it belongs to. Total."""
    try:
        out = "" if text is None else str(text)
    except Exception:  # noqa: BLE001 — an object that cannot be written is not written
        return ""
    return _BARE.sub(MASK, _IN_A_PATH.sub("/bot" + MASK, out))


def flat(text: str) -> str:
    """``text`` without a control character: a value cannot begin a line of its own in a log."""
    return _CONTROL.sub(" ", text)


def one_line(text: Any) -> str:
    """``text`` without a token, and :func:`flat`."""
    return flat(mask_tokens(text))


def clean_value(value: Any) -> str:
    """A value as it may be stored, logged and sent: no token, only the characters of counts, states
    and class names, at most 200 of them."""
    return _VALUE.sub("_", mask_tokens(value or "")).strip()[:200]


# ── evidence: declared words and whole numbers ───────────────────────────────────────────────
def declared_words(words: "Iterable[str]") -> "FrozenSet[str]":
    """The vocabulary of :func:`evidence`, checked: letters, digits, ``_``, ``.`` and ``-``, 64 at most,
    and no digit or sign first. One text instead of a collection is refused: it would declare its
    letters."""
    table = frozenset(() if isinstance(words, (str, bytes)) else words)
    if isinstance(words, (str, bytes)) or not all(
            isinstance(word, str) and _WORD.fullmatch(word) for word in table):
        raise ValueError("declared words: a collection of words of letters, digits, '_', '.' and '-', "
                         "each beginning with a letter or '_' (64 at most)")
    return table


def one_word(text: Any) -> str:
    """``text`` when it is written like a declared word can be, :data:`UNDECLARED` when it is not: for a field
    that names something (a class, a state, an axis), where a number would pass for the count of that name."""
    return text if isinstance(text, str) and _WORD.fullmatch(text) else UNDECLARED


def declared_name(name: str, table: "Collection[str]") -> str:
    """``name`` when ``table`` declares it. When it does not, ``undeclared_`` and eight hexadecimal digits
    of its SHA-256: two such names stay two, whoever wrote the code can tell which is which, and the text
    itself is nowhere. Total, and a name it already replaced stays as it is."""
    if not isinstance(name, str) or not name:
        return UNDECLARED
    if name in table or _REPLACED.fullmatch(name):
        return name
    return f"{UNDECLARED}_{hashlib.sha256(name.encode('utf-8', 'replace')).hexdigest()[:8]}"


def _part(part: str, words: "AbstractSet[str]") -> str:
    """One value of an item: a word, a whole number, or a word and what it counts (``word:3``)."""
    first, *rest = part.split(":")
    if first in words or (not rest and (_NUMBER.fullmatch(first) or first in ("", "-"))):
        if all(atom in words or _NUMBER.fullmatch(atom) for atom in rest):
            return part
    return UNDECLARED


def _loose(item: str) -> "List[str]":
    """The numbers of an item that nothing names: neither ``name=3`` nor ``word:3``."""
    _, equals, values = item.rpartition("=")
    parts = values.split(",")
    return [] if equals and len(parts) == 1 else [part for part in parts if _NUMBER.fullmatch(part)]


def _item(item: str, words: "AbstractSet[str]", loose: bool) -> str:
    """``word``, ``name=value`` or ``name=value,value``. A name nobody declared takes its value with it, and
    without ``loose`` a number that nothing names goes too."""
    name, equals, values = item.partition("=")
    if equals and name not in words:
        return UNDECLARED
    parts = [_part(part, words) for part in (values if equals else item).split(",")]
    if not loose and not (equals and len(parts) == 1):
        parts = [UNDECLARED if _NAMELESS.fullmatch(part) else part for part in parts]
    kept = [part for i, part in enumerate(parts) if part != UNDECLARED or parts[i - 1:i] != [UNDECLARED]]
    return (name + equals if equals else "") + ",".join(kept)


def evidence(value: Any, words: "AbstractSet[str]" = frozenset()) -> str:
    """What an alert may say it saw: the ``words`` somebody declared, whole numbers, and the signs that
    join them (``name=3``, ``name=word``, ``a,b``, ``word:3``). Everything else is :data:`UNDECLARED`,
    once per run, so not even the length of a message is told. Total.

    **A number is kept because something names it**: ``name=3``, or a word it counts (``word:3``). One that
    nothing names is kept when it is the only one, has three digits at most, and nothing in the text is
    undeclared: "my code is 4821" is a text somebody wrote, and its number goes with it. Groups of digits
    beside each other (``11 98765 4321``, ``98765-4321``) are one number written in pieces, and go whole, with
    the name they came under kept."""
    if type(value) is int:
        return str(value) if -1000 < value < 1000 else UNDECLARED
    if value is None:
        return ""
    if not issubclass(type(value), str):           # its type, before anything the object itself answers
        return UNDECLARED
    value = str.__str__(value)                     # the text, whatever a subclass of it answers
    if len(value) > _MAX_READ:
        return UNDECLARED
    words = words - {UNDECLARED}                   # it names nothing, whoever wrote it
    said = _GROUPS.sub(lambda found: UNDECLARED if found[1] else found[0], value).split()
    items = [_item(item, words, True) for item in said]
    numbers = [number for item in items for number in _loose(item)]
    if (len(numbers) > 1 or not all(map(_SMALL.fullmatch, numbers))
            or any(UNDECLARED in item for item in items)):
        items = [_item(item, words, False) for item in said]
    kept: "List[str]" = []
    for item in items:
        if item == UNDECLARED and kept and kept[-1].endswith(UNDECLARED):
            continue
        if len(" ".join((*kept, item))) > _MAX_WRITTEN:
            break
        kept.append(item)
    return " ".join(kept)


class TokenRedaction(logging.Filter):
    """Take one token, and anything shaped like one, out of what an HTTP client logs. Never drops a
    record, and never lets one through that it could not read."""

    def __init__(self, secret: str, marker: str = MASK) -> None:
        super().__init__()
        self._secret = Secret(checked_token(secret))
        self._marker = marker

    def guards(self, secret: str) -> bool:
        """Is this the filter of ``secret``?"""
        return self._secret.reveal() == secret

    def _clean(self, value: Any) -> Any:
        """``value`` itself when its text carries no token, its redacted text when it does: this filter's
        own by value, whole or cut, and any other by its shape."""
        text = value if isinstance(value, str) else str(value)
        redacted = mask_tokens(redact(text, self._secret.reveal(), self._marker))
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
