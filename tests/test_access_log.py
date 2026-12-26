"""No credential, no contact id, no name and no header value reaches a record another library wrote.

Every absence is measured against its PAIR: the same line, through the same logger, with the filter
taken off, carries the value. What is read is the RECORD (its message, its ``msg`` and its ``args``)
and not only the rendered line, because a JSON handler or an error path can read any of them. All
values are invented.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import logging
import pathlib
import sys
import threading
import time
import types
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from cogno_observability import access_log as AL
from cogno_observability.access_log import (ACCESS_LINE_UNREADABLE, ACCESS_LOGGER,
                                            HTTP_CLIENT_LINE_UNREADABLE,
                                            HTTP_CLIENT_LOGGERS, MEMORY_LIBRARY_LINE_UNREADABLE,
                                            MEMORY_LIBRARY_LOGGERS, RATE_LIMIT_LOGGER,
                                            SERVER_LOGGERS, WEBSOCKET_LOGGER, AccessLogRedaction,
                                            HttpClientRedaction, MemoryLibraryRedaction,
                                            SecretRoute, ensure_access_log_redaction,
                                            install_access_log_redaction,
                                            install_http_client_redaction,
                                            install_memory_library_redaction, redact_http_client,
                                            redact_memory_library)

TENANT = "t-0001"
PERSON = "contact-000042"
KEY = "SENTINELkey81723"
TOKEN = "SENTINELtoken55091"
CODE = "4/SENTINELcode-4471"
STATE = "SENTINELstate.c3lu"
VERIFY = "SENTINELverify-9"
LABEL = "Zorbina Quexada"

ROUTES = (
    SecretRoute("/preview/{token}", path=("token",)),
    SecretRoute("/hook/ops/{key}", path=("key",)),
    SecretRoute("/hook/{key}", path=("key",), query=("hub.verify_token",)),
    SecretRoute("/api/callback", query=("code", "state")),
    SecretRoute("/api/tenants/{tenant_id}/people/{person_id}", path=("person_id",)),
    SecretRoute("/api/tenants/{tenant_id}/sessions", query=("person_id",)),
)
ADMIN = f"/api/tenants/{TENANT}"


def digest(value: str) -> str:
    """The shape a host passes: short, stable, total."""
    return hashlib.sha256(value.encode()).hexdigest()[:12] if value else ""


@pytest.fixture
def bare(monkeypatch):
    """Every logger this module filters, with NO filter, and the root restored afterwards."""
    for name in (*SERVER_LOGGERS, RATE_LIMIT_LOGGER, *HTTP_CLIENT_LOGGERS, *MEMORY_LIBRARY_LOGGERS):
        monkeypatch.setattr(logging.getLogger(name), "filters", [])
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", list(root.handlers))
    monkeypatch.setattr(root, "level", root.level)


def _everything(record: logging.LogRecord) -> str:
    """All a handler can read off the record: the message, the parts it is made of, the rest."""
    return "\n".join([record.getMessage(), str(record.msg), repr(record.args),
                      repr({k: v for k, v in vars(record).items() if k not in ("msg", "args")})])


#: The formats uvicorn's WebSocket protocols write, on the logger they write them on.
WEBSOCKET_LINES = ('%s - "WebSocket %s" [accepted]', '%s - "WebSocket %s" 403')


def _websocket(caplog, fmt: str, target: str) -> logging.LogRecord:
    caplog.clear()
    caplog.set_level(logging.INFO, logger=WEBSOCKET_LOGGER)
    logging.getLogger(WEBSOCKET_LOGGER).info(fmt, "127.0.0.1:5000", target)
    (record,) = [r for r in caplog.records if r.name == WEBSOCKET_LOGGER]
    return record


def _access(caplog, method: str, target: str) -> logging.LogRecord:
    """The line uvicorn's protocol writes for a request: same format string, same five args."""
    caplog.clear()
    caplog.set_level(logging.INFO, logger=ACCESS_LOGGER)
    logging.getLogger(ACCESS_LOGGER).info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", method,
                                          target, "1.1", 200)
    (record,) = [r for r in caplog.records if r.name == ACCESS_LOGGER]
    return record


# ── the acceptance: nothing secret reaches a record ──────────────────────────────────────────

SECRET_LINES = [
    ("a_token_in_the_path", "GET", f"/preview/{TOKEN}", [TOKEN], "/preview/[token]"),
    ("a_key_in_the_path_under_a_longer_row", "POST", f"/hook/ops/{KEY}", [KEY],
     "/hook/[key]/[key]"),
    ("a_key_and_a_query_token", "GET",
     f"/hook/{KEY}?hub.mode=subscribe&hub.verify_token={VERIFY}&hub.challenge=c-1", [KEY, VERIFY],
     "/hook/[key]?hub.mode=subscribe&hub.verify_token=[hub.verify_token]&hub.challenge=c-1"),
    ("a_query_code_and_state", "GET", f"/api/callback?code={CODE}&state={STATE}&scope=email",
     [CODE, STATE], "/api/callback?code=[code]&state=[state]&scope=email"),
    ("a_contact_id_in_the_path", "GET", f"{ADMIN}/people/{PERSON}/graph?fresh=1", [PERSON],
     f"{ADMIN}/people/[person_id]/graph?fresh=1"),
    ("a_contact_id_in_the_query", "GET", f"{ADMIN}/sessions?limit=30&person_id={PERSON}", [PERSON],
     f"{ADMIN}/sessions?limit=30&person_id=[person_id]"),
]


@pytest.mark.parametrize("case", SECRET_LINES, ids=[c[0] for c in SECRET_LINES])
def test_no_secret_of_the_table_reaches_the_access_record(bare, caplog, case):
    _, method, target, secrets, expected = case
    leaked = _everything(_access(caplog, method, target))
    for secret in secrets:                          # the PAIR: without the filter the leak is real
        assert secret in leaked
    install_access_log_redaction(ROUTES, mask_query=False)      # what the ROWS mask, on their own
    record = _access(caplog, method, target)
    for secret in secrets:
        assert secret not in _everything(record), secret
    assert record.getMessage() == f'127.0.0.1:5000 - "{method} {expected} HTTP/1.1" 200'
    assert len(record.args) == 5                    # uvicorn's formatter unpacks five


# ── the default: no value of a query, on both lines of the server ────────────────────────────

def test_with_nothing_configured_no_query_value_reaches_a_record(bare, caplog):
    target = f"/api/none/classified?token={TOKEN}&limit=30&token={KEY}x&{CODE}"
    shown = "/api/none/classified?token=[redacted]&limit=[redacted]&token=[redacted]&[redacted]"
    assert TOKEN in _everything(_access(caplog, "GET", target))
    assert all(TOKEN in _everything(_websocket(caplog, f, target)) for f in WEBSOCKET_LINES)
    install_access_log_redaction()
    record = _access(caplog, "GET", target)
    assert record.getMessage() == f'127.0.0.1:5000 - "GET {shown} HTTP/1.1" 200'
    records = [record]
    for fmt in WEBSOCKET_LINES:
        records.append(_websocket(caplog, fmt, target))
        assert records[-1].getMessage() == fmt % ("127.0.0.1:5000", shown)
    for r in records:
        assert not [s for s in (TOKEN, KEY, CODE, "30") if s in r.getMessage() + repr(r.args)]


@pytest.mark.parametrize("target,expected", [
    ("/a?limit=30&Offset=0&code=x", "/a?limit=30&Offset=0&code=[code]"),            # kept, by a row
    (f"/a?li%6Dit=30&limits={TOKEN}", "/a?li%6Dit=30&limits=[redacted]"),           # decoded, whole
    (f"/a?x={TOKEN}?limit=30&fresh", "/a?x=[redacted]&fresh"),                      # one query, not two
    (f"/a?token={TOKEN}#{KEY}", "/a?token=[redacted]"),
    (f"/a?q=it's{TOKEN}\"{KEY}", "/a?q=[redacted]"),                                # no quote ends it
    ("/a?&&token=", "/a?&&token=[redacted]"),
    ("/a?", "/a?"), ("/a", "/a"),
])
def test_what_is_kept_is_what_the_host_named(target, expected):
    keeping = AccessLogRedaction([SecretRoute("/a", query=("code",))],
                                 keep_query=("LIMIT", "offset", "fresh"))
    assert keeping.redact(f"GET {target} HTTP/1.1") == f"GET {expected} HTTP/1.1"


def test_a_row_wins_over_a_kept_name_and_a_path_segment_is_a_rows_to_mask():
    redaction = AccessLogRedaction(ROUTES, keep_query=("code",))
    assert redaction.redact(f"/api/callback?code={CODE}") == "/api/callback?code=[code]"
    assert redaction.redact("/api/other?code=7") == "/api/other?code=7"
    assert AccessLogRedaction().redact(f"/hook/{KEY}?a=1") == f"/hook/{KEY}?a=[redacted]"


@pytest.mark.parametrize("fmt,name", [("%(path)s %(n)d", "path"), ("event=x path=%(path)s", "path")])
def test_args_given_as_a_dict_are_rewritten_in_their_shape(fmt, name):
    record = _record(fmt, ({name: f"/hook/{KEY}?token={TOKEN}", "n": 7},))
    assert isinstance(record.args, dict)                        # what logging makes of one mapping
    assert KEY in record.getMessage()
    assert AccessLogRedaction(ROUTES).filter(record) is True
    assert record.args == {name: "/hook/[key]?token=[redacted]", "n": 7} and record.msg == fmt
    assert record.getMessage() == fmt % {name: "/hook/[key]?token=[redacted]", "n": 7}


def test_the_default_is_there_until_a_host_says_otherwise_in_either_order(bare):
    def of(name: str) -> "list[tuple]":
        return [(f.routes, f.keep_query, f.mask_query) for f in logging.getLogger(name).filters]
    safe, theirs = ((), frozenset(), True), (ROUTES, frozenset({"limit"}), True)
    ensure_access_log_redaction()
    ensure_access_log_redaction()
    assert [of(n) for n in SERVER_LOGGERS] == [[safe], [safe]]
    install_access_log_redaction(ROUTES, ACCESS_LOGGER, keep_query=("limit",))     # one name
    assert [of(n) for n in SERVER_LOGGERS] == [[theirs], [safe]]
    ensure_access_log_redaction()                                                  # and after it
    assert [of(n) for n in SERVER_LOGGERS] == [[theirs], [safe]]
    install_access_log_redaction(ROUTES, keep_query=("limit",))                    # both, by default
    assert [of(n) for n in SERVER_LOGGERS] == [[theirs], [theirs]]


def test_the_websocket_logger_is_the_one_the_server_writes_that_line_on():
    """Read off uvicorn's own source, where it is installed."""
    package = pathlib.Path(pytest.importorskip("uvicorn").__file__).parent
    protocols = [p.read_text(encoding="utf-8")
                 for p in (package / "protocols" / "websockets").glob("*_impl.py")]
    writing = [s for s in protocols if '"WebSocket %s"' in s]
    assert writing and all(f'getLogger("{WEBSOCKET_LOGGER}")' in s for s in writing)
    assert not [s for s in writing if ACCESS_LOGGER in s]
    assert all(any(f in s for s in writing) for f in WEBSOCKET_LINES)


_URL = f"https://files.example.org/v1/courses/{KEY}/students?pageToken={TOKEN}&pageSize=30"


def _get_through_httpx() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={}))
    with httpx.Client(transport=transport) as client:
        assert client.get(_URL).status_code == 200


@pytest.mark.parametrize("url", [
    f"https://files.example.org/v1/it's/{KEY}/x?pageToken={TOKEN}",                 # in the path
    f"https://files.example.org/v1/x?q=it's&pageToken={TOKEN}&key={KEY}",           # in the query
    f"https://o'user:{KEY}@files.example.org/v1/x?pageToken={TOKEN}",               # in the userinfo
    f"https://files.example.org/v1/x?q='{KEY}'&r=(b'{TOKEN}')]",
])
def test_a_quotation_mark_in_an_outbound_url_is_no_boundary(bare, caplog, url):
    """The client's real line, for a URL that holds a character its grammar allows."""
    def get() -> logging.LogRecord:
        caplog.clear()
        with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as client:
            client.get(url)
        (record,) = [r for r in caplog.records if r.name == "httpx"]
        return record
    caplog.set_level(logging.DEBUG, logger="httpx")
    said = _everything(get())
    assert KEY in said and TOKEN in said and "'" in url
    install_http_client_redaction()
    record = get()
    assert record.getMessage() == ('HTTP Request: GET https://files.example.org/[redacted] '
                                   '"HTTP/1.1 200 OK"')
    assert KEY not in _everything(record) and TOKEN not in _everything(record)


def test_no_path_and_no_query_string_of_an_outbound_url_reaches_a_record(bare, caplog):
    caplog.set_level(logging.DEBUG, logger="httpx")
    _get_through_httpx()
    leaked = "\n".join(_everything(r) for r in caplog.records)
    assert KEY in leaked and TOKEN in leaked and "pageToken" in leaked
    caplog.clear()
    install_http_client_redaction()
    _get_through_httpx()
    (record,) = [r for r in caplog.records if r.name == "httpx"]
    assert record.getMessage() == ('HTTP Request: GET https://files.example.org/[redacted] '
                                   '"HTTP/1.1 200 OK"')
    said = _everything(record)
    for gone in (KEY, TOKEN, "pageToken", "pageSize", "students"):
        assert gone not in said, gone


class _Redirect(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 — the stdlib's name
        self.send_response(302)
        self.send_header("Location", f"https://files.example.org/{TOKEN}?alt=media")
        self.send_header("X-Session", STATE)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):  # the stdlib server's own stderr line
        pass


def test_no_header_value_reaches_a_record(bare, caplog):
    """The real httpcore over loopback: its DEBUG line prints the response headers."""
    for name in HTTP_CLIENT_LOGGERS:
        caplog.set_level(logging.DEBUG, logger=name)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Redirect)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def get() -> "list[logging.LogRecord]":
        caplog.clear()
        with httpx.Client(follow_redirects=False, trust_env=False) as client:
            url = f"http://127.0.0.1:{server.server_address[1]}/v3/{KEY}/events"
            assert client.get(url, headers={"Authorization": f"Bearer {CODE}"}).status_code == 302
        return [r for r in caplog.records if r.name in HTTP_CLIENT_LOGGERS]
    try:
        leaked = "\n".join(_everything(r) for r in get())
        assert TOKEN in leaked and STATE in leaked, "the PAIR: the headers are in httpcore's line"
        install_http_client_redaction()
        records = get()
    finally:
        server.shutdown()
        server.server_close()
    assert any("receive_response_headers" in r.getMessage() and "[headers]" in r.getMessage()
               for r in records)
    for record in records:
        for secret in (TOKEN, STATE, KEY, CODE):
            assert secret not in _everything(record), record.getMessage()


# ── a failure of the client: the event and the class, never the text ─────────────────────────

def test_a_header_the_client_refused_does_not_reach_a_record(bare, caplog):
    """The real httpcore over loopback: a value that cannot be written fails the request, and its
    ``.failed`` line quotes it."""
    for name in HTTP_CLIENT_LOGGERS:
        caplog.set_level(logging.DEBUG, logger=name)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Redirect)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def get() -> "list[logging.LogRecord]":
        caplog.clear()
        with httpx.Client(trust_env=False) as client, pytest.raises(httpx.LocalProtocolError):
            client.get(f"http://127.0.0.1:{server.server_address[1]}/",
                       headers={"Authorization": f"Bearer {KEY}\n"})
        return [r for r in caplog.records if r.name in HTTP_CLIENT_LOGGERS]
    try:
        assert KEY in "\n".join(_everything(r) for r in get())
        install_http_client_redaction()
        records = get()
    finally:
        server.shutdown()
        server.server_close()
    assert "send_request_headers.failed exception=LocalProtocolError" in [r.getMessage() for r in records]
    assert not [r for r in records if KEY in _everything(r)]


def test_the_credential_of_a_socks_proxy_does_not_reach_a_record(bare, caplog, monkeypatch):
    """The real ``httpcore`` proxy over loopback, up to the line it writes before the handshake."""
    for name in ("socksio", "socksio.socks5"):          # an optional package, not used before that line
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    proxies = pytest.importorskip("httpcore._sync.socks_proxy")
    caplog.set_level(logging.DEBUG, logger="httpcore.socks")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Redirect)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def get() -> "list[str]":
        caplog.clear()
        with proxies.SOCKSProxy(proxy_url=f"socks5://127.0.0.1:{server.server_address[1]}",
                                proxy_auth=("user", KEY)) as proxy, pytest.raises(AttributeError):
            proxy.request("GET", "http://files.example.invalid/")
        return [_everything(r) for r in caplog.records if "setup_socks5_connection.started" in r.getMessage()]
    try:
        assert KEY in "".join(get())
        install_http_client_redaction()
        (line,) = get()
    finally:
        server.shutdown()
        server.server_close()
    assert KEY not in line and "auth= [redacted]" in line and "host='files.example.invalid'" in line


@pytest.mark.parametrize("text,expected", [
    # httpcore's `.failed` line, whatever the class is called
    (f"x.failed exception=LocalProtocolError(LocalProtocolError(\"Illegal header value b'{KEY}'\"))",
     "x.failed exception=LocalProtocolError"),
    (f"x.failed exception=pkg.Odd('a {KEY}\n b {TOKEN}')", "x.failed exception=pkg.Odd"),
    # urllib3's, with a target that has no host
    (f"Retrying (Retry(total=2)) after connection broken by 'Odd('{KEY}')': /v1/{TOKEN}",
     "Retrying (Retry(total=2)) after connection broken by 'Odd"),
    (f"Max retries exceeded with url: /v1/{KEY}?a={TOKEN} (Caused by x)",
     "Max retries exceeded with url [redacted]"),
    # a class known by its name, as an argument list and as a message
    (f"gave up: ReadTimeout('{KEY}') {TOKEN}", "gave up: ReadTimeout"),
    (f"gave up: ConnectError: {KEY}\n{TOKEN}", "gave up: ConnectError"),
    (f"gave up: OddException: {KEY}", "gave up: OddException"),
    (f"gave up: ExceptionGroup('{KEY}', [])", "gave up: ExceptionGroup"),
    # the sentence of the refusal by itself
    (f"Illegal header value b'Bearer {KEY}\\n'", "Illegal header value [redacted]"),
    (f"illegal header line: bytearray(b'{KEY}')", "illegal header line [redacted]"),
    (f"Invalid leading whitespace or return character(s) in header value: '{KEY}\n{TOKEN}'",
     "Invalid leading whitespace or return character(s) in header value [redacted]"),
    (f"Invalid leading whitespace, reserved character(s), or return character(s) in header value: '{KEY}'",
     "Invalid leading whitespace, reserved character(s), or return character(s) in header value [redacted]"),
    (f"refused header 'X-Key: {KEY}'", "refused header [redacted]"),
    (f"invalid headers: {KEY}", "invalid headers [redacted]"),
    (f"Header part ({KEY!r}) from ('X-Key', {KEY!r}) must be of type str", "Header part [redacted]"),
    # a header list that names an error is still a header list
    (f"return_value=(302, [(b'X-A', b'{KEY} OddError: x'), (b'X-B', b'y')])",
     "return_value=(302, [headers])"),
    # the credential of a proxy, and a proxy with none
    (f"x.started port=1 auth=(b'user', b'{KEY}') timeout=5", "x.started port=1 auth= [redacted]"),
    ("x.started port=1 auth=None", "x.started port=1 auth=None"),
    # and what reads as before
    ("connect_tcp.failed exception=", "connect_tcp.failed exception="),
    ("Error 5, Timeout(5), an Exception", "Error 5, Timeout(5), an Exception"),
    ("invalid pool\nheader value x", "invalid pool\nheader value x"),                # two sentences
    ("an illegal header", "an illegal header"), ("valid header value b'x'", "valid header value b'x'"),
])
def test_what_a_failure_says_is_its_event_and_its_class(text, expected):
    assert redact_http_client(text) == expected
    assert redact_http_client(expected) == expected


class _Odd(Exception):
    """A class whose name says nothing."""


@pytest.mark.parametrize("msg,args,expected", [
    ("Retrying (%r) after connection broken by '%r': %s", ("Retry", _Odd(KEY), f"/v1/{TOKEN}"),
     "Retrying ('Retry') after connection broken by '_Odd"),
    ("Failed to parse headers (url=%s): %s", (_URL, _Odd(KEY)),
     "Failed to parse headers (url=https://files.example.org/[redacted] _Odd"),
    ("%(n)d failed: %(error)s", ({"n": 3, "error": _Odd(KEY)},), "3 failed: _Odd"),
    ("%.12s and %s", (_Odd(KEY), f"\n{TOKEN}"), ""),                           # a class cut short is no class
    (_Odd(KEY), None, "_Odd"),
    ("Illegal header value %r", (KEY,), "Illegal header value [redacted]"),     # the quote is the arg
    ("%s header %s", ("refused", KEY), "refused header [redacted]"),
])
def test_a_failure_among_the_args_is_its_class_too(msg, args, expected):
    record = _record(msg, args)
    assert KEY in _everything(record)
    assert HttpClientRedaction().filter(record) is True
    assert (record.getMessage(), record.args) == (expected, ())
    assert KEY not in _everything(record) and TOKEN not in _everything(record)


class _Group(Exception):
    """What an ``ExceptionGroup`` is to a reader (the builtin came with Python 3.11)."""

    exceptions = (_Odd(KEY), ValueError(TOKEN))


def test_a_group_among_the_args_is_its_class_and_the_classes_it_holds():
    record = _record("gave up: %s", (_Group(KEY),))
    assert HttpClientRedaction().filter(record) is True
    assert record.getMessage() == "gave up: _Group[_Odd,ValueError]" and KEY not in _everything(record)


def test_an_exception_no_placeholder_writes_is_its_class_in_the_args():
    record = _record("%(n)d failed", ({"n": 3, "error": _Odd(KEY)},))
    assert HttpClientRedaction().filter(record) and record.args == {"n": 3, "error": "_Odd"}


def test_the_traceback_of_a_client_line_is_the_class_of_its_exception():
    error = _Odd(f"Bearer {KEY}")
    record = _with(_record("%s gave up", ("pool",)), exc_info=(_Odd, error, None), exc_text=KEY)
    assert KEY in logging.Formatter().format(logging.makeLogRecord(dict(vars(record))))
    assert HttpClientRedaction().filter(record) is True
    assert logging.Formatter().format(record) == "pool gave up exception=_Odd"
    assert record.args == ("pool",) and KEY not in _everything(record)
    nothing = _with(_record("gave up", None), exc_info=(None, None, None))      # no exception was active
    assert HttpClientRedaction().filter(nothing) and logging.Formatter().format(nothing) == "gave up"


SCOPE = f"acme:{PERSON}"


def _memory_line(caplog, fmt: str, *args) -> logging.LogRecord:
    caplog.clear()
    caplog.set_level(logging.DEBUG, logger="cogno_engram.maintenance")
    logging.getLogger("cogno_engram.maintenance").warning(fmt, *args)
    (record,) = [r for r in caplog.records if r.name == "cogno_engram.maintenance"]
    return record


@pytest.mark.parametrize("with_digest", [True, False])
def test_no_contact_and_no_name_of_the_memory_library_reaches_a_record(bare, caplog, with_digest):
    fmt, args = "event=merged scope=%s label=%s rows=%d kind=%s", (SCOPE, LABEL, 3, "fact")
    assert PERSON in _everything(_memory_line(caplog, fmt, *args))
    install_memory_library_redaction(digest if with_digest else None)
    record = _memory_line(caplog, fmt, *args)
    said = _everything(record)
    assert PERSON not in said and LABEL not in said and "acme" not in said
    scope = f"scope_sha={digest(SCOPE)}" if with_digest else "scope=[redacted]"
    assert record.getMessage() == f"event=merged {scope} label=[redacted] rows=3 kind=fact"


# ── the access line: the rule's edges ────────────────────────────────────────────────────────

#: The rows on their own; what the default adds to them has its tests above.
REDACTION = AccessLogRedaction(ROUTES, mask_query=False)


@pytest.mark.parametrize("target", [
    "/health", "/api/plans?code=visible-1", f"{ADMIN}/people?limit=25&offset=0",
    f"{ADMIN}/sessions/people", "/api/callback", "/api/callback?promo_code=keep-1&codex=keep-2&code",
])
def test_a_line_with_nothing_of_the_table_is_byte_for_byte_the_servers(target):
    line = f'127.0.0.1:1 - "GET {target} HTTP/1.1" 200 OK'
    assert REDACTION.redact(line) == line


@pytest.mark.parametrize("target,expected", [
    (f"/HOOK/{KEY}", "/HOOK/[key]"),                                    # another case
    (f"/hook/{KEY}/messages", "/hook/[key]/messages"),                  # a route under it
    (f"/edge/hook/{KEY}", "/edge/hook/[key]"),                          # a proxy's prefix
    (f"/api/callback?c%6Fde={CODE}", "/api/callback?c%6Fde=[code]"),    # an encoded name
    (f'/api/callback?a="&code={CODE}', '/api/callback?a="&code=[code]'),
    (f"/api/callback?code={CODE}&CODE={CODE}x", "/api/callback?code=[code]&CODE=[code]"),
    (f"/hook/{KEY}?next=/hook/{KEY}", "/hook/[key]?next=/hook/[key]"),  # nested in the query
    (f"/x?next=/api/callback?code={CODE}", "/x?next=/api/callback?code=[code]"),        # a query of its own
    (f"{ADMIN}/people/{PERSON}@host/toggle", f"{ADMIN}/people/[person_id]/toggle"),
    (f"/hook/a'{KEY}\"{KEY}/x", "/hook/[key]/x"),                       # a decoded path's quotes
])
def test_the_rules_edges(target, expected):
    assert REDACTION.redact(f"GET {target} HTTP/1.1") == f"GET {expected} HTTP/1.1"


def test_a_row_masks_only_the_parameters_it_names():
    both = AccessLogRedaction([SecretRoute("/t/{a}/p/{b}/q/{c}", path=("a", "c"))])
    assert both.redact("GET /t/1/p/2/q/3/r HTTP/1.1") == "GET /t/[a]/p/2/q/[c]/r HTTP/1.1"
    first = AccessLogRedaction([SecretRoute("/t/{a}/p/{b}", path=("a",))])
    assert first.redact("GET /t/1/p/2/q HTTP/1.1") == "GET /t/[a]/p/2/q HTTP/1.1"


def test_a_configuration_that_masks_nothing_is_refused_and_an_empty_table_is_not_one():
    """A filter that looks installed and masks nothing is worse than none."""
    assert AccessLogRedaction([]).redact("/a?b=c") == "/a?b=[redacted]"
    with pytest.raises(ValueError, match="nothing would be masked"):
        AccessLogRedaction([], mask_query=False)
    with pytest.raises(ValueError, match="keep_query"):
        AccessLogRedaction(ROUTES, keep_query=("limit",), mask_query=False)
    with pytest.raises(ValueError, match="token"):
        AccessLogRedaction([SecretRoute("/hook/{key}", path=("token",))])
    with pytest.raises(ValueError, match="no path and no query"):
        AccessLogRedaction([SecretRoute("/api/plans")])


def _record(msg, args) -> logging.LogRecord:
    return logging.LogRecord(ACCESS_LOGGER, logging.INFO, __file__, 1, msg, args, None)


def test_a_finished_message_is_rewritten_and_a_format_string_with_args_never_is():
    done = _record(f'"GET /preview/{TOKEN} HTTP/1.1"', None)
    assert REDACTION.filter(done) and done.getMessage() == '"GET /preview/[token] HTTP/1.1"'
    fmt = _record("/hook/%s %d", ("k", 7))
    assert REDACTION.filter(fmt) and fmt.msg == "/hook/%s %d" and fmt.getMessage() == "/hook/k 7"


def test_a_redaction_that_raises_keeps_nothing_of_the_line_and_costs_the_process_nothing(monkeypatch):
    """The filter ASKED for the rewrite, it raised, and the record is the fixed line; the next line is
    rewritten as if nothing had happened."""
    redaction, asked = AccessLogRedaction(ROUTES), []

    def raising(text):
        asked.append(text)
        raise ZeroDivisionError
    with monkeypatch.context() as broken:
        broken.setattr(redaction, "redact", raising)
        for record in (_record("%s %d", (KEY, 7)), _record(KEY, None), _record("%(a)s", ({"a": KEY},))):
            assert KEY in record.getMessage()
            assert redaction.filter(record) is True and asked.pop() == KEY and asked == []
            assert (record.getMessage(), record.args) == (ACCESS_LINE_UNREADABLE, ())
    after = _record("%s %d", (f"/hook/{KEY}", 7))
    assert redaction.filter(after) is True and after.args == ("/hook/[key]", 7)


class _Rendered:
    """A value that is not text and writes a secret when a line is formatted."""

    def __init__(self, text: str) -> None:
        self._text = text

    def __str__(self) -> str:
        return self._text


class _Lazy:
    """A lazy object of a web framework, outside the request it belongs to."""

    @property
    def __class__(self):
        raise RuntimeError("no request here")


def _with(record: logging.LogRecord, **attributes) -> logging.LogRecord:
    vars(record).update(attributes)
    return record


@pytest.mark.parametrize("record", [
    _with(_record("%s", None), args=[f"/hook/{KEY}"]),                  # neither a tuple nor a mapping
    _with(_record("%s", None), args=f"/hook/{KEY}"),
    _record(f"/hook/{KEY} %s %s", ("one",)),                            # too few
    _record(f"/hook/{KEY}", ("one", "two")),                            # too many
    _record(f"/hook/{KEY} %d", ("word",)),                              # not a number
    _record(f"/hook/{KEY} %s 100%", ("one",)),                         # a format cut short
    _record(f"/hook/{KEY} %(gone)s", ({"path": "/a"},)),                # a name nobody passed
], ids=["a_list", "a_text", "too_few", "too_many", "not_a_number", "cut_short", "no_such_name"])
@pytest.mark.parametrize("redaction,line", [
    (AccessLogRedaction(ROUTES), ACCESS_LINE_UNREADABLE),
    (HttpClientRedaction(), HTTP_CLIENT_LINE_UNREADABLE)], ids=["server", "client"])
def test_a_line_that_does_not_format_is_the_fixed_one_on_every_output(capsys, redaction, line, record):
    record = logging.makeLogRecord(dict(vars(record)))
    assert KEY in f"{record.msg} {record.args}"
    stream = io.StringIO()
    assert redaction.filter(record) is True
    logging.StreamHandler(stream).handle(record)
    assert stream.getvalue() == line + "\n" and capsys.readouterr().err == ""
    assert (record.args, KEY in _everything(record)) == ((), False)


def test_a_memory_line_that_does_not_format_is_the_fixed_one():
    record = _record(f"{LABEL} %d", ("word",))
    assert MemoryLibraryRedaction(digest).filter(record) is True
    assert (record.getMessage(), record.args) == (MEMORY_LIBRARY_LINE_UNREADABLE, ())


def test_a_value_that_is_not_text_is_masked_as_the_line_would_write_it():
    record = _record("%s %s %d", (_Rendered(f"/hook/{KEY}"), f"/hook/{KEY}".encode(), 7))
    assert REDACTION.filter(record) and record.args == ("/hook/[key]", "b'/hook/[key]", 7)
    record = _record(_Rendered(f"GET /hook/{KEY}?a=1"), None)
    assert REDACTION.filter(record) and record.msg == "GET /hook/[key]?a=1"
    kept = _Rendered("/health")
    record = _record("%s", (kept,))
    assert REDACTION.filter(record) and record.args == (kept,)


@pytest.mark.parametrize("redaction,line", [
    (AccessLogRedaction(ROUTES), ACCESS_LINE_UNREADABLE),
    (HttpClientRedaction(), HTTP_CLIENT_LINE_UNREADABLE),
    (MemoryLibraryRedaction(digest), MEMORY_LIBRARY_LINE_UNREADABLE)], ids=["server", "client", "memory"])
def test_the_fixed_line_has_no_exception_no_stack_and_no_extra_of_the_original(redaction, line):
    error = ValueError(KEY)
    record = _with(_record("scope=%s %s", (KEY,)), exc_info=(ValueError, error, None), exc_text=KEY,
                   stack_info=KEY, color_message=f"{KEY} %s", path=f"/hook/{KEY}", held=7,
                   phone=4155550100.0, flag=True, lazy=_Lazy())
    assert redaction.filter(record) is True and KEY not in _everything(record)
    # the names stay: the format of a handler may ask for them
    said = logging.Formatter("%(message)s|%(color_message)s|%(held)d|%(phone)d|%(flag)d|%(lazy)s").format(record)
    assert said == f"{line}|[redacted]|0|0|0|[redacted]"


@pytest.mark.parametrize("status,shown", [(404, "404 Not Found"), (4155550100, "0 "), (_Rendered(KEY), "0 "),
                                          (True, "0 "), (99, "0 "), (100, "100 Continue"), (599, "599 "),
                                          (600, "0 "), (HTTPStatus.BAD_GATEWAY, "502 Bad Gateway"),
                                          pytest.param(_Lazy(), "0 ", id="lazy")])
def test_the_fixed_line_still_goes_through_the_servers_own_formatter(monkeypatch, status, shown):
    redaction = AccessLogRedaction(ROUTES)
    monkeypatch.setattr(redaction, "redact", lambda text: 1 / 0)
    record = _record('%s - "%s %s HTTP/%s" %s', ("127.0.0.1:1", "GET", f"/hook/{KEY}", "1.1", status))
    assert redaction.filter(record) is True and KEY not in _everything(record)
    assert record.getMessage() == f"{ACCESS_LINE_UNREADABLE} {shown.split()[0]}" and len(record.args) == 5
    assert type(record.args[4]) is int
    formatter = pytest.importorskip("uvicorn.logging").AccessFormatter(
        '%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False)
    assert formatter.format(record) == f'[redacted] - "[redacted] [redacted] HTTP/[redacted]" {shown}'


@pytest.mark.parametrize("args", [("a", "GET", f"/hook/{KEY}", "1.1", 200, "six"),
                                  ["a", "GET", f"/hook/{KEY}", "1.1", 200],
                                  dict.fromkeys(("a", "b", "c", "d", "e"), KEY)], ids=["six", "a_list", "a_mapping"])
def test_only_the_servers_own_five_args_have_a_status_to_keep(args):
    record = _with(_record(f"/hook/{KEY} %d", None), args=args)
    assert AccessLogRedaction(ROUTES).filter(record) is True and KEY not in _everything(record)
    assert (record.getMessage(), record.args) == (ACCESS_LINE_UNREADABLE, ())


def test_the_fixed_line_keeps_nothing_a_record_factory_or_an_earlier_handler_put_there(monkeypatch):
    """The factory is there BEFORE the module is read, as in a host that sets its log up first."""
    before = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = before(*args, **kwargs)
        record.request_path = f"/hook/{KEY}"
        return record
    monkeypatch.setattr(logging, "_logRecordFactory", factory)
    fresh = importlib.util.module_from_spec(importlib.util.find_spec(AL.__name__))
    monkeypatch.setitem(sys.modules, AL.__name__, fresh)
    fresh.__spec__.loader.exec_module(fresh)
    record = factory(ACCESS_LOGGER, logging.INFO, __file__, 1, "%s %s", ("one",), None)
    record.message = f"/hook/{KEY}"
    assert fresh.AccessLogRedaction().filter(record) is True
    assert record.request_path == "[redacted]" and KEY not in _everything(record)


def _growth(rewrite, piece: str, head: str = "") -> float:
    """How many times the work of 4 KiB the work of 64 KiB is, both made of ``piece``: about 16 for one pass
    over the text, about 256 for one pass from each of its repetitions. A ratio of the CPU time of this
    thread, so neither a slow machine nor a busy one changes the answer."""
    def work(size: int, tries: int) -> float:
        text, best = head + piece * (size // len(piece)), float("inf")
        for _ in range(tries):
            start = time.thread_time()
            rewrite(text)
            best = min(best, time.thread_time() - start)
        return best
    return work(64 * 1024, 2) / work(4 * 1024, 20)


@pytest.mark.parametrize("piece,head", [
    ("/hook/x", ""), ("/hook/x", "/?"), ("/hook/x?", ""), ("/hook/", ""), ("/", ""), ("?", "/hook/x"),
    ("a", "/hook/"), ("&code=x", "/hook/x?")])
def test_a_target_somebody_else_chose_is_rewritten_in_one_pass(piece, head):
    """Whoever sends the request chooses the target, and its line is rewritten on the loop that serves."""
    redaction = AccessLogRedaction([SecretRoute("/hook/{key}", path=("key",), query=("code",))])
    assert redaction.redact(f"/hook/{KEY}/hook/{KEY}?code={CODE}") == "/hook/[key]/hook/[key]?code=[code]"
    assert _growth(redaction.redact, piece, head) < 64


def test_a_header_list_with_no_end_is_cut_in_one_pass():
    assert redact_http_client(f"x [(b'a', b'{KEY}") == "x [headers]"
    assert _growth(redact_http_client, "[(b'") < 64


def test_a_target_with_no_host_before_it_is_cut_from_the_lines_of_urllib3(monkeypatch):
    urllib3 = pytest.importorskip("urllib3")
    names = ("urllib3.connectionpool", "urllib3.util.retry", "urllib3.poolmanager", "urllib3.connection",
             "urllib3.response")
    said: "list[str]" = []
    keep = logging.Handler()
    keep.emit = lambda record: said.append(_everything(record))         # type: ignore[method-assign]
    monkeypatch.setattr(logging.getLogger("urllib3"), "handlers", [keep])
    monkeypatch.setattr(logging.getLogger("urllib3"), "propagate", False)
    for name in names:
        monkeypatch.setattr(logging.getLogger(name), "filters", [])
        monkeypatch.setattr(logging.getLogger(name), "level", logging.DEBUG)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Redirect)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def get() -> str:
        said.clear()
        pool = urllib3.HTTPConnectionPool("127.0.0.1", server.server_address[1])
        pool.request("GET", f"/v1/{KEY}?t={CODE}", redirect=False)
        with pytest.raises(urllib3.exceptions.MaxRetryError):
            urllib3.HTTPConnectionPool("127.0.0.1", 1).request("GET", f"/v1/{KEY}", retries=1)
        return "\n".join(said)
    try:
        assert KEY in get() and len(said) > 5
        install_http_client_redaction(names)
        after = get()
    finally:
        server.shutdown()
        server.server_close()
    assert KEY not in after and CODE not in after and '"GET /[redacted] HTTP/1.1" 302' in after


def test_it_is_installed_once_per_table_and_two_tables_both_mask(bare):
    logger = logging.getLogger(RATE_LIMIT_LOGGER)
    install_access_log_redaction(ROUTES, RATE_LIMIT_LOGGER, mask_query=False)
    install_access_log_redaction(list(ROUTES), [RATE_LIMIT_LOGGER], mask_query=False)
    assert len(logger.filters) == 1 and logging.getLogger(ACCESS_LOGGER).filters == []
    other = [SecretRoute("/other/{id}", path=("id",))]
    install_access_log_redaction(other, RATE_LIMIT_LOGGER, mask_query=False)
    assert len(logger.filters) == 2
    record = _record("event=rate_limited path=%s", (f"/hook/{KEY}?next=/other/{TOKEN}",))
    assert logger.filter(record)
    assert record.getMessage() == "event=rate_limited path=/hook/[key]?next=/other/[id]"


def test_the_servers_own_formatter_reads_the_rewritten_record():
    """Through uvicorn's ``AccessFormatter``, where uvicorn is installed."""
    formatter = pytest.importorskip("uvicorn.logging").AccessFormatter(
        '%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False)
    record = _record('%s - "%s %s HTTP/%s" %d', ("127.0.0.1:1", "GET", f"/hook/{KEY}", "1.1", 200))
    assert REDACTION.filter(record)
    assert formatter.format(record) == '127.0.0.1:1 - "GET /hook/[key] HTTP/1.1" 200 OK'


# ── the HTTP client's line ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ("GET https://h.example/a/b?c=1 x", "GET https://h.example/[redacted] x"),
    ("https://user:pw@example.org:8443/p", "https://example.org:8443/[redacted]"),
    ("wss://h.example?t=1", "wss://h.example/[redacted]"),
    ("https://h.example", "https://h.example"),                         # nothing to cut
    ("connect_tcp.started host='h.example' port=443", "connect_tcp.started host='h.example' "
                                                      "port=443"),
    ("return_value=(b'HTTP/1.1', 302, b'Found', [(b'Location', b'/x')])",
     "return_value=(b'HTTP/1.1', 302, b'Found', [headers])"),
    (f"return_value=(302, [(b'X-Session', b'{KEY}'), (b'Location', b'https://h.example/x')])",
     "return_value=(302, [headers])"),                                  # a URL ends the list
    (f"return_value=(302, [(b'X-A', b'a)] {KEY}'), (b'X-B', b'y')])",
     "return_value=(302, [headers])"),                                  # a value that looks like its end
    ("https://h.example'x/secret", "https://h.example'x/[redacted]"),
    ("https://a@b:pw@example.org/x", "https://example.org/[redacted]"),
    ("'https://h.example'", "'https://h.example'"),
    ("no url here, 200 OK", "no url here, 200 OK"),
    ("/v1/x?t=1", "/[redacted]"), ('"GET /v1/x HTTP/1.1" 200', '"GET /[redacted] HTTP/1.1" 200'),
    ("(url='/v1/x'): y", "(url='/[redacted] y"),                        # a target with no host before it
    ("GET / HTTP/1.1", "GET / HTTP/1.1"), ("3/4 of //", "3/4 of //"),
])
def test_only_what_follows_the_authority_and_the_headers_are_cut(text, expected):
    assert redact_http_client(text) == expected


def test_a_number_stays_a_number_and_an_unchanged_arg_stays_itself():
    keep = object()
    record = _record('%s %s "%s %d" %s', ("GET", httpx.URL(_URL), "HTTP/1.1", 200, keep))
    assert HttpClientRedaction().filter(record) is True
    assert record.args == ("GET", "https://files.example.org/[redacted]", "HTTP/1.1", 200, keep)


def test_client_args_given_as_a_dict_are_rewritten_too():
    record = _record("%(method)s %(url)s %(n)d", ({"method": "GET", "url": httpx.URL(_URL), "n": 1},))
    assert HttpClientRedaction().filter(record) is True
    assert record.args == {"method": "GET", "url": "https://files.example.org/[redacted]", "n": 1}


def test_a_url_in_the_format_string_itself_is_cut():
    record = _record(f"retrying {_URL}", None)
    assert HttpClientRedaction().filter(record) and record.getMessage() == (
        "retrying https://files.example.org/[redacted]")


def test_a_url_that_holds_a_placeholder_is_not_left_with_an_arg_too_many():
    record = _record("retrying https://files.example.org/v1/%s", (KEY,))
    assert HttpClientRedaction().filter(record) is True
    assert (record.getMessage(), record.args) == (HTTP_CLIENT_LINE_UNREADABLE, ())


class _Unprintable:
    """An arg whose ``str()`` raises, and whose ``repr()`` carries the URL: that is what
    ``logging``'s ``handleError`` prints to stderr when a record fails to format."""

    def __str__(self) -> str:
        raise RuntimeError("no str for you")

    def __repr__(self) -> str:
        return f"<Unprintable {_URL}>"


def test_a_client_line_it_cannot_rewrite_fails_closed_on_every_output(capsys):
    logger = logging.getLogger("httpx.fail-closed")
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    logger.addHandler(handler)
    logger.addFilter(HttpClientRedaction())
    try:
        logger.info('HTTP Request: %s %s %s', "GET", _URL, _Unprintable())
    finally:
        logger.removeHandler(handler)
        logger.filters.clear()
    assert stream.getvalue().strip() == HTTP_CLIENT_LINE_UNREADABLE       # kept, never dropped
    assert KEY not in capsys.readouterr().err


def test_the_client_filter_is_installed_once_on_every_logger_named(bare):
    install_http_client_redaction()
    install_http_client_redaction()
    assert [len(logging.getLogger(n).filters) for n in HTTP_CLIENT_LOGGERS] == [1] * len(
        HTTP_CLIENT_LOGGERS)
    install_http_client_redaction(["another.client"])
    (only,) = logging.getLogger("another.client").filters
    assert isinstance(only, HttpClientRedaction)
    logging.getLogger("another.client").filters.clear()


# ── the memory library's line ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("msg,args,expected", [
    ("event=x n=%d at 100%%", (3,), "event=x n=3 at 100%"),             # nothing of the kind
    ("event=x scope=%s", (SCOPE,), f"event=x scope_sha={digest(SCOPE)}"),
    (f"event=x scope={SCOPE} removed=2", (), f"event=x scope_sha={digest(SCOPE)} removed=2"),
    (f"event=x label={LABEL} matches=2", (), "event=x label=[redacted] matches=2"),
    (f"event=x label={LABEL}", (), "event=x label=[redacted]"),
    ("event=x tel_scope=%s", ("kept",), "event=x tel_scope=kept"),      # a longer key is another
])
def test_the_two_fields_and_nothing_else_move(msg, args, expected):
    text, kept = redact_memory_library(msg, args, digest)
    assert (text % kept if kept else text) == expected


@pytest.mark.parametrize("fmt,args", [
    ("event=x scope=%s n=%d", (SCOPE,)),                                # too few
    ("event=x scope=%s", (SCOPE, SCOPE)),                               # too many
    ("event=x scope=%(scope)s", ({"scope": SCOPE},)),                   # a mapping
])
def test_a_memory_line_it_cannot_rewrite_is_a_fixed_one(fmt, args):
    record = logging.LogRecord("cogno_engram", logging.INFO, "f", 1, fmt, args, None)
    assert MemoryLibraryRedaction(digest).filter(record) is True
    assert (record.getMessage(), record.args) == (MEMORY_LIBRARY_LINE_UNREADABLE, ())


def test_a_digest_that_raises_fails_closed_too():
    record = logging.LogRecord("cogno_engram", logging.INFO, "f", 1, "scope=%s", (SCOPE,), None)
    assert MemoryLibraryRedaction(lambda value: 1 / 0).filter(record) is True   # type: ignore
    assert record.getMessage() == MEMORY_LIBRARY_LINE_UNREADABLE


def test_the_memory_filter_is_installed_once_and_a_later_digest_reaches_it(bare):
    def of(name: str) -> MemoryLibraryRedaction:
        (only,) = logging.getLogger(name).filters
        assert isinstance(only, MemoryLibraryRedaction)
        return only
    install_memory_library_redaction()
    assert {of(n).digest for n in MEMORY_LIBRARY_LOGGERS} == {None}
    install_memory_library_redaction(digest)
    assert {of(n).digest for n in MEMORY_LIBRARY_LOGGERS} == {digest}
    install_memory_library_redaction()                      # a call without one weakens nothing
    assert {of(n).digest for n in MEMORY_LIBRARY_LOGGERS} == {digest}


def test_a_line_of_another_logger_is_untouched(bare, caplog):
    install_memory_library_redaction(digest)
    caplog.set_level(logging.INFO, logger="somebody.else")
    logging.getLogger("somebody.else").info("event=x scope=%s", SCOPE)
    (record,) = [r for r in caplog.records if r.name == "somebody.else"]
    assert record.args == (SCOPE,)


def test_the_loggers_are_the_ones_the_libraries_write_on():
    """A filter holds only on the logger it is installed on, so a wrong name here is a leak and not a
    typo. The HTTP client's are read off the installed library too."""
    assert (ACCESS_LOGGER, RATE_LIMIT_LOGGER) == ("uvicorn.access", "cogno_sync.asgi")
    assert SERVER_LOGGERS == (ACCESS_LOGGER, WEBSOCKET_LOGGER) == ("uvicorn.access", "uvicorn.error")
    assert HTTP_CLIENT_LOGGERS == (
        "httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy",
        "httpcore.socks")
    pytest.importorskip("httpcore")
    written_on = {n for n in logging.Logger.manager.loggerDict if n.startswith("httpcore.")}
    assert "httpcore.connection" in written_on and written_on <= set(HTTP_CLIENT_LOGGERS)
    assert MEMORY_LIBRARY_LOGGERS == (
        "cogno_engram", "cogno_engram.hypnos", "cogno_engram.ingest", "cogno_engram.maintenance",
        "cogno_engram.postgres", "cogno_engram.reranker", "cogno_engram.write_loss")


def test_the_fixed_lines_say_which_library_and_nothing_else():
    assert ACCESS_LINE_UNREADABLE == "access line [redacted]"
    assert HTTP_CLIENT_LINE_UNREADABLE == "HTTP client line [redacted]"
    assert MEMORY_LIBRARY_LINE_UNREADABLE == "memory library line [redacted]"


def test_every_name_the_module_offers_exists():
    assert [n for n in AL.__all__ if not hasattr(AL, n)] == []
