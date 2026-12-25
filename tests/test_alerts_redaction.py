"""A bot token reaches no log line, no exception, no ``repr`` and no returned field."""

from __future__ import annotations

import copy
import io
import logging
import pathlib
import pickle
import re
import urllib.parse
from unittest.mock import Mock

import httpx
import pytest

from cogno_observability.access_log import HTTP_CLIENT_LOGGERS
from cogno_observability.alerts import Alert, Alerts, TelegramAlertDelivery, install_token_redaction
from cogno_observability.alerts.redaction import (CLIENT_LOGGERS, COMPRESSED_HEADER_LOGGERS, MASK, Secret,
                                                  TokenRedaction, checked_token, clean_value,
                                                  declared_name, evidence, mask_tokens, one_line, redact,
                                                  token_forms)
from alerts_fixtures import BOX, CONDITIONS, HALF, KILN, TEXTS, TOKEN, Boom, Door

URL = f"https://api.example.test/bot{TOKEN}/sendMessage"
ONCE = urllib.parse.quote(TOKEN, safe="")
SPELLINGS = [TOKEN, ONCE, ONCE.replace("%3A", "%3a"), urllib.parse.quote(ONCE, safe=""),
             urllib.parse.quote(ONCE, safe="").replace("%253A", "%253a"), HALF]


@pytest.fixture
def written():
    """Everything a root handler prints, tracebacks included, with the loggers put back at the end."""
    names = [*CLIENT_LOGGERS, *COMPRESSED_HEADER_LOGGERS]
    before = {n: (list(logging.getLogger(n).filters), logging.getLogger(n).level) for n in names}
    out, root, level = io.StringIO(), logging.getLogger(), logging.getLogger().level
    handler = logging.StreamHandler(out)
    handler.setFormatter(logging.Formatter("%(name)s %(message)s"))
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    for name in names:
        logging.getLogger(name).setLevel(logging.DEBUG)
    yield out
    root.removeHandler(handler)
    root.setLevel(level)
    for name, (filters, was) in before.items():
        logging.getLogger(name).filters[:] = filters
        logging.getLogger(name).setLevel(was)


def clean(text: str) -> bool:
    return not any(spelling.lower() in text.lower() for spelling in SPELLINGS)


def through(record_filter, *args, **extra):
    record = logging.getLogger("t").makeRecord("httpx", 20, "f", 1, *args, **extra)
    assert record_filter.filter(record) is True
    return record


# ── the pure half ───────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("spelling", SPELLINGS, ids=["raw", "once", "once-lower", "twice",
                                                     "twice-lower", "half"])
def test_every_spelling_is_one_the_redactor_knows(spelling):
    assert spelling in token_forms(TOKEN)
    assert redact(f"POST /bot{spelling}/x", TOKEN) == f"POST /bot{MASK}/x"


def test_the_longest_spelling_goes_first_and_an_empty_secret_takes_nothing():
    forms = token_forms(TOKEN)
    assert list(map(len, forms)) == sorted(map(len, forms), reverse=True)
    assert token_forms("") == () and redact("a line", "") == "a line"
    assert token_forms("1:" + "a" * 15)[-1] != "a" * 15 and "a" * 16 in token_forms("1:" + "a" * 16)
    assert "?" in redact(TOKEN + "?", TOKEN, "")


@pytest.mark.parametrize("spelling", SPELLINGS[:5], ids=["raw", "once", "once-lower", "twice",
                                                         "twice-lower"])
def test_a_token_nobody_named_is_recognised_by_its_shape(spelling):
    for text in (f"POST https://h/bot{spelling}/send?x=1", f"said {spelling} and left"):
        assert clean(mask_tokens(text)) and MASK in mask_tokens(text)
    assert mask_tokens(f"/bot{spelling}/send") == f"/bot{MASK}/send"


def test_a_short_one_is_a_token_in_a_path_and_a_time_is_not_one():
    assert mask_tokens("/bot42:short/x") == f"/bot{MASK}/x"
    for text in ("at 12:30", "count=100200300:3", "/bottle/x", "/bot/x", "id 100200300"):
        assert mask_tokens(text) == text
    assert mask_tokens(None) == ""


CUT = ([TOKEN[:n] for n in range(11, len(TOKEN))] + [TOKEN[n:] for n in range(1, len(TOKEN) - 7)]
       + [f"{TOKEN[:15]}...{TOKEN[-9:]}", f"{ONCE[:20]}\u2026", HALF[3:12]])


def pieces_of_it(text: str) -> list:
    return [HALF[n:n + 8] for n in range(len(HALF) - 7) if HALF[n:n + 8] in text]


def test_a_token_that_was_cut_is_still_one():
    for piece in CUT:
        for text in (f"POST https://h/bot{piece}", f"see {piece} and go", f"'{piece}'", piece):
            for found in (redact(text, TOKEN), through(TokenRedaction(TOKEN), "%s", (text,), None).getMessage(),
                          through(TokenRedaction(TOKEN), text, (), None).getMessage()):
                assert pieces_of_it(found) == [] and MASK in found, text
                assert "100200300:S" not in found and "%3AS" not in found, text


def test_what_is_beside_a_piece_stays_and_a_short_one_is_not_one():
    assert redact(f"a {HALF[4:20]} b {HALF[:8]}{HALF[9:17]} c", TOKEN) == f"a {MASK} b {MASK}{MASK} c"
    assert redact(HALF[:7], TOKEN) == HALF[:7] and redact("at 11:30", "1:" + "a" * 20) == "at 11:30"
    assert redact("99999:x 9999:x", "99999:" + "a" * 20) == f"{MASK} 9999:x"
    assert redact("9999:x", "9999:" + "a" * 20) == "9999:x"
    assert redact("x" * 5000 + HALF, TOKEN) == "x" * 5000 + MASK


def test_the_token_of_another_bot_is_masked_in_the_clients_lines_too():
    other = "555666777:" + HALF[::-1]
    for text in (f"POST https://h/bot{other}/send", f"POST https://h/bot{other[:14]}", f"to {other}"):
        found = through(TokenRedaction(TOKEN, "<mine>"), text, (), None).getMessage()
        assert MASK in found and "<mine>" not in found and HALF[::-1][:4] not in found


@pytest.mark.parametrize("digits", [1, 2, 9, 10, 19, 20], ids=str)
def test_in_a_path_an_id_of_any_length_is_a_bots(digits):
    for rest in ("x", "xy", "x" * 40):
        assert mask_tokens(f"/bot{'7' * digits}:{rest}/send") == f"/bot{MASK}/send"


@pytest.mark.parametrize("digits, rest, is_one", [
    (5, 16, True), (20, 16, True), (10, 60, True), (4, 16, False), (5, 15, False), (21, 16, False)], ids=str)
def test_outside_a_path_a_token_has_an_id_and_a_long_half(digits, rest, is_one):
    text = f"to {'7' * digits}:{'x' * rest}"
    assert mask_tokens(text) == (f"to {MASK}" if is_one else text)


class Unwritable:
    def __str__(self):
        raise Boom()


def test_what_cannot_be_written_is_not_written():
    assert mask_tokens(Unwritable()) == ""


def test_a_value_stays_on_one_line_and_in_the_alphabet_of_counts():
    assert one_line(f"a\nb\r\x1b[31m\u2028{TOKEN}") == f"a b [31m {MASK}"
    assert clean_value(f"n=1 é/{TOKEN}") == "n=1 _token_"
    assert clean_value("x" * 300) == "x" * 200 and clean_value(None) == "" and clean_value(0) == ""


WORDS = frozenset({"queued", "state", "dead", "error", "Time.Out", "axes", "disk", "db"})


@pytest.mark.parametrize("value, kept", [
    ("queued=3 state=dead", "queued=3 state=dead"), ("dead", "dead"), ("dead 3", "dead 3"), ("3", "3"),
    (3, "3"), (0, "0"), (-4, "-4"), (None, ""), ("", ""), ("  ", ""), ("queued=-", "queued=-"),
    ("queued=", "queued="), ("axes=disk,db", "axes=disk,db"), ("error=Time.Out:2,dead:4",
                                                             "error=Time.Out:2,dead:4"),
    ("queued=3\nstate=dead", "queued=3 state=dead")], ids=repr)
def test_evidence_keeps_declared_words_and_whole_numbers(value, kept):
    assert evidence(value, WORDS) == kept == evidence(kept, WORDS)


@pytest.mark.parametrize("value, kept", [
    ("hunter2", "undeclared"), ("Dead", "undeclared"), ("state=hunter2", "state=undeclared"),
    ("secret=3", "undeclared"), ("=3", "undeclared"), ("queued=3 call me", "queued=3 undeclared"),
    ("error=it broke", "error=undeclared"),
    ("my code is 4821", "undeclared"), ("my code is 48,21 -", "undeclared"),
    ("the state is dead 4821", "undeclared state undeclared dead undeclared"),
    ("axes=disk,hunter2,x,db", "axes=disk,undeclared,db"), ("error=Time.Out:x", "error=undeclared"),
    ("error=x:2", "error=undeclared"), ("48:21", "undeclared"), ("queued=48:21", "queued=undeclared"),
    ("queued=1234567890", "queued=undeclared"), (10 ** 9, "undeclared"), (10 ** 5000, "undeclared"),
    (-10 ** 9, "undeclared"), ("queued=3.5", "queued=undeclared"), (3.5, "undeclared"), (True, "undeclared"),
    (["dead"], "undeclared"), ("queued=\u0663", "queued=undeclared"), ("state=dead=dead", "state=undeclared"),
    ("dead " * 201, "undeclared")], ids=lambda v: repr(v)[:30] if type(v) is not int else f"{v % 97}")
def test_evidence_replaces_the_rest_by_one_word(value, kept):
    assert evidence(value, WORDS) == kept
    assert evidence("queued=3 state=dead") == "undeclared"               # nobody declared a word


#: Invented numbers, in the ways people write them.
TELEPHONES = ("0073918402", "739184026", "73918-4026", "73918 4026", "00 73918 4026", "00 73918-4026",
              "(00) 73918-4026", "(00)73918-4026", "+00 00 73918-4026", "+00(00)739184026", "+000073918402",
              "00.73918.4026", "00-73918-4026", "00 7 3918 4026", "73918\u00a04026", "73918\u20134026",
              "73918/4026", "7391 - 8402", "+00 73918\t4026", "00_73918_4026", "73918 _ 4026")
CODES = ("739184", "7391", "739 184", "739-184", "739.184", "73 91 84", "7 3 9 1 8 4", "73,91,84", "739:184",
         "739, 184", "00739184", "739\u200b184", "-7391")
#: Where they are found. The digit 3 of a context is a count somebody declared.
AROUND = ("{}", "my number is {}", "word,{}", "word {}", "word:{}", "word={}", "word, {}", "{} word", "{},word",
          "dead {}", "dead,{}", "dead, {}", "{} dead", "{},dead", "dead {} dead", "queued=3 {}", "{} queued=3",
          "queued=3 state=dead {}", "queued=3,{}", "state=dead,{}", "axes=disk,{},db", "error=Time.Out:3 {}",
          "3 {}", "{} 3", "({})", '"{}"', "{}.", "{};", "a\n{}", "- {}", "{} -", "undeclared {}", "undeclared:{}",
          "undeclared={}", "undeclared,{}", "state=undeclared {}", "queued=3 word {}")
#: Where one group of digits is what the declared word names, and several are not.
NAMED = ("queued={}", "dead:{}", "queued={} state=dead", "error=Time.Out:{}", "state=dead queued={} word")


@pytest.mark.parametrize("written", [*TELEPHONES, *CODES], ids=ascii)
def test_no_telephone_and_no_code_survives_wherever_it_is(written):
    pieces = re.findall(r"\d+", written)
    for around in (*AROUND, *(NAMED if len(pieces) > 1 else ())):
        for text in (around.format(written), clean_value(around.format(written))):       # an alert, a reading
            found = evidence(text, WORDS)
            assert re.sub(r"\D", "", found) in ("", "3"), (text, found)
            assert evidence(found, WORDS) == found


def test_one_number_that_nothing_names_is_kept_alone_and_short():
    for kept in ("999", "-999", "dead 503", "queued=739184 dead 3", "axes=disk,3", "dead -", 999, -999):
        assert evidence(kept, WORDS) == str(kept)
    for value, found in (("1000", "undeclared"), (1000, "undeclared"), (-1000, "undeclared"),
                         ("dead 3 dead 4", "dead undeclared dead undeclared"), ("dead,3,4", "dead,undeclared"),
                         ("axes=3,disk 4", "axes=undeclared,disk undeclared"), ("3 x", "undeclared"),
                         ("word,3 queued=4", "undeclared queued=4"), ("dead 3 state=x", "dead undeclared state=undeclared")):
        assert evidence(value, WORDS) == found
    assert evidence("undeclared=3 undeclared:3", WORDS | {"undeclared"}) == "undeclared"


@pytest.mark.parametrize("value", ["queued=739184026 state=dead", "error=Time.Out:739184,dead:4", "dead:3",
                                   "queued=0 state=-", "queued=-12 axes=disk,db"])
def test_a_number_its_word_names_is_as_it_was_written(value):
    assert evidence(value, WORDS) == value


def broken(*_given):
    raise RuntimeError("somebody else's words")


class Odd:
    """Whatever is asked of it, it raises."""
    __eq__ = __ne__ = __len__ = __str__ = __repr__ = __bool__ = __hash__ = broken
    __class__ = property(broken)


class OddText(str):
    """A text by its type, and by nothing else it answers."""
    __eq__ = __ne__ = __len__ = __str__ = __repr__ = __bool__ = split = broken
    __hash__ = str.__hash__


@pytest.mark.parametrize("value, kept", [
    (Odd(), "undeclared"), (OddText("gas n=3"), "gas n=3"), (OddText("hunter2"), "undeclared"), (OddText(""), ""),
    (Mock(spec=str), "undeclared")], ids=["object", "text", "free-text", "empty-text", "one-that-says-it-is-text"])
async def test_a_value_that_raises_when_it_is_looked_at_does_not_cost_the_alert(value, kept, caplog):
    assert evidence(value, KILN) == kept
    sink = Door()
    one = Alerts(CONDITIONS, deployment_id=BOX, cooldown_s=60, sinks=[sink])
    assert await one.raise_alert("kiln_cold", tenant_id="t1", detail=value) is True
    assert [alert.detail for (alert,) in sink.given] == [kept] and caplog.records == []


def test_evidence_is_cut_between_items():
    assert evidence("queued=12345 " * 30, WORDS) == " ".join(["queued=12345"] * 15)
    assert len(evidence("dead " * 200, WORDS)) == 199


def test_a_name_nobody_declared_is_a_digest():
    names = {declared_name(name, WORDS) for name in ("hunter2", "hunter3", "dead")}
    assert "dead" in names and len(names) == 3 and all(len(n) in (4, 19) for n in names)
    assert declared_name("hunter2", WORDS) == "undeclared_f52fbd32"
    for same in ("undeclared_f52fbd32", "undeclared"):
        assert declared_name(same, WORDS) == same
    assert [declared_name(n, WORDS) for n in (None, "", [])] == ["undeclared"] * 3
    assert declared_name("undeclared_hunter2", WORDS) != "undeclared_hunter2"


@pytest.mark.parametrize("token", ["", None, 7, "a" * 15, "a" * 257, "1:aaaaaaaaaaaaaaa/../x",
                                   TOKEN + "\n", TOKEN + " "], ids=repr)
def test_what_cannot_be_a_token_is_refused_and_never_quoted(token):
    with pytest.raises(ValueError) as told:
        checked_token(token)
    assert not token or str(token).strip() not in str(told.value)
    with pytest.raises(ValueError):
        TokenRedaction(token)


@pytest.mark.parametrize("length", [16, 256])
def test_a_token_at_either_length_is_one(length):
    assert checked_token("a" * length) == "a" * length


def test_a_secret_is_read_by_name_only():
    secret = Secret(TOKEN)
    assert secret.reveal() == TOKEN
    for text in (repr(secret), str(secret), f"{secret}", f"{secret:>40}", "%s" % secret, repr([secret])):
        assert clean(text)
    for take in (pickle.dumps, copy.copy, copy.deepcopy):
        with pytest.raises(TypeError):
            take(secret)
    assert not hasattr(secret, "__dict__")


# ── the filter ──────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("msg, args", [
    (f"GET {URL}", ()), ("GET %s", (httpx.URL(URL),)), ("GET %(u)s %(n)d", ({"u": URL, "n": 3},)),
    ("head %r", ([(b":path", f"/bot{TOKEN}/x".encode())],)), (httpx.URL(URL), ()),
    ("%s:%s", tuple(TOKEN.split(":"))), ("%s" + HALF[8:], ("100200300:" + HALF[:8],))],
    ids=["text", "argument", "mapping", "bytes", "not-text", "in-two-arguments", "across-the-seam"])
def test_a_record_loses_the_token_wherever_it_is(msg, args):
    record = through(TokenRedaction(TOKEN), msg, args, None)
    assert clean(record.getMessage()) and clean(repr(vars(record))) and MASK in record.getMessage()


def test_a_record_without_it_is_the_same_record():
    args = (3, 2.5, "text", None)
    record = through(TokenRedaction(TOKEN), "%d %s %s %s", args, None)
    assert record.args == args and record.getMessage() == "3 2.5 text None"


def failed():
    try:
        raise RuntimeError(f"for url {URL}")
    except RuntimeError as exc:
        return type(exc), exc, exc.__traceback__


def test_the_traceback_the_stack_and_the_extras_lose_it_too():
    record = through(TokenRedaction(TOKEN), "failed", (), failed(), sinfo=f"stack {URL}",
                     extra={"url": URL, "n": 4})
    assert clean(logging.Formatter("%(message)s %(url)s").format(record)) and record.n == 4
    assert record.exc_info is None and "RuntimeError" in record.exc_text
    kept = through(TokenRedaction(TOKEN), "failed", (), (ValueError, ValueError("x"), None))
    assert kept.exc_info is not None
    cached = logging.makeLogRecord({"msg": "m", "exc_text": URL})
    TokenRedaction(TOKEN).filter(cached)
    assert clean(cached.exc_text)


@pytest.mark.parametrize("msg, args", [("%s %s", (Unwritable(), URL)), (URL + " %d", ("x",)),
                                       ("%s", (URL, URL))], ids=["unwritable", "wrong-type", "too-many"])
def test_a_record_that_cannot_be_read_becomes_a_fixed_line(msg, args):
    record = through(TokenRedaction(TOKEN), msg, args, failed(), sinfo=URL, extra={"url": URL})
    assert record.getMessage() == "HTTP client line [redacted]"
    assert clean(repr(vars(record))) and record.args == () and not hasattr(record, "url")
    assert (record.exc_info, record.exc_text, record.stack_info) == (None, None, None)


def test_the_loggers_are_every_one_the_clients_write_on():
    """A filter holds only on the logger it is installed on, so a name left out is a leak. The names are
    also read off the installed library, when it is there."""
    assert CLIENT_LOGGERS == (
        "httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy",
        "httpcore.socks", "urllib3.connectionpool", "requests", "aiohttp.client", "urllib3.util.retry",
        "urllib3.poolmanager", "urllib3.connection", "urllib3.response")
    assert COMPRESSED_HEADER_LOGGERS == ("hpack.hpack", "hpack.table")
    home = pathlib.Path(pytest.importorskip("urllib3").__file__).parent
    writes = {".".join(("urllib3", *path.relative_to(home).with_suffix("").parts))
              for path in home.rglob("*.py") if "contrib" not in path.parts
              and re.search(r"^\s+log\.(debug|info|warning|error|exception)\(", path.read_text("utf-8"), re.M)}
    assert "urllib3.util.retry" in writes and writes <= set(CLIENT_LOGGERS)


def test_a_retry_of_the_client_writes_the_path_and_not_the_token(written):
    retry = pytest.importorskip("urllib3.util.retry")
    install_token_redaction(TOKEN)
    retry.Retry(3).increment("POST", f"/bot{TOKEN}/sendMessage", error=OSError("no route"))
    assert "/bot[token]/sendMessage" in written.getvalue() and clean(written.getvalue())


def test_it_is_on_every_logger_once_per_token(written):
    assert set(HTTP_CLIENT_LOGGERS) < set(CLIENT_LOGGERS)
    other = "9" + TOKEN
    logging.getLogger("httpx").addFilter(logging.Filter())             # somebody else's stays
    for token in (TOKEN, TOKEN, other):
        install_token_redaction(token)
    for name in CLIENT_LOGGERS:
        mine = [f for f in logging.getLogger(name).filters if isinstance(f, TokenRedaction)]
        assert [f.guards(TOKEN) for f in mine] == [True, False]
        assert clean(repr([vars(f) for f in mine]))
        logging.getLogger(name).debug("to %s", URL)
    for name in COMPRESSED_HEADER_LOGGERS:
        assert len(logging.getLogger(name).filters) == 1
        logging.getLogger(name).debug("Encoding %s", "huffman bytes of the path")
    assert clean(written.getvalue()) and "huffman" not in written.getvalue()
    assert written.getvalue().count("HTTP client line [redacted]") == 2


# ── the real client, on a transport that answers ────────────────────────────────────────────
def pager(handler, **more):
    def client(timeout):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout)
    return TelegramAlertDelivery(TEXTS, token=TOKEN, chat_id="chat-7", client_factory=client,
                                 cooldown_s=60, timeout_s=1, **more)


async def test_the_clients_own_line_on_a_send_that_WORKED(written):
    seen = []
    accepted = await pager(lambda r: seen.append(str(r.url)) or httpx.Response(200)).deliver(
        Alert("kiln_cold"))
    assert accepted is True and seen == [f"https://api.telegram.org/bot{TOKEN}/sendMessage"]
    assert "httpx HTTP Request: POST https://api.telegram.org/bot[token]/sendMessage" in written.getvalue()
    assert clean(written.getvalue())


def quoting(request):
    httpx.Response(401, request=request).raise_for_status()


def unreachable(request):
    raise httpx.ConnectError(f"no route to {request.url}", request=request)


def strange(request):
    raise httpx.InvalidURL(f"bad {request.url}")


@pytest.mark.parametrize("handler, error, status", [
    (quoting, "HTTPStatusError", "401"), (unreachable, "ConnectError", "-"),
    (strange, "InvalidURL", "-")], ids=["status", "network", "url"])
async def test_an_error_that_quotes_the_url_is_a_class_and_a_status(written, handler, error, status):
    delivery = pager(handler)
    assert await delivery.deliver(Alert("kiln_cold")) is False
    assert await delivery.send_notice("hello") is False
    lines = [line.split(" ", 1)[1] for line in written.getvalue().splitlines()
             if line.startswith("cogno_observability")]
    assert lines == [f"event=ops_alert_delivery_failed kind=kiln_cold error={error} status={status}",
                     f"event=ops_notice_failed error={error} status={status}"]
    assert clean(written.getvalue())


async def test_the_object_shows_neither_its_token_nor_its_chat(written):
    delivery = pager(lambda r: httpx.Response(200), api_base="https://bots.example.test/")
    for text in (repr(delivery), str(delivery), repr(vars(delivery)), f"{delivery}"):
        assert clean(text) and "chat-7" not in text and "bots.example" not in text
    for take in (pickle.dumps, copy.deepcopy):
        with pytest.raises(Exception) as told:
            take(delivery)
        assert clean(str(told.value))


def test_an_alert_never_holds_one():
    for verbatim in (False, True):
        alert = Alert("kiln_cold", f"for url {URL}\nnext", "t1", verbatim_detail=verbatim)
        assert clean(repr(alert)) and "\n" not in alert.detail
    assert clean(Alert(f"/bot{TOKEN}/x").kind)
