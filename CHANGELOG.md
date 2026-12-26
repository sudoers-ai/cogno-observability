# Changelog

## Unreleased

### Added

- **`cogno_observability.turn_graph`** — a recorded turn checked against itself, in shadow: the calls
  its decisions oblige against the calls its cost shows (`docs/TURN_GRAPH.md`). Not imported by the
  package, so nothing on a turn's path brings it in.
- **`cogno_observability.audit`** — the audit trail's event (`AuditEvent`), its store port
  (`AuditStore`), an in-memory store, and `detail_without` for a reader that must not repeat some
  fields. The verbs a product audits stay with it.
- **`cogno_observability.events`** — the `TurnEvent` the sinks read, with its `StageSample` and
  `ToolSample`; the `MetricsSink` protocol and the sinks that need no backend (`NullMetricsSink`,
  `LoggingMetricsSink`, `FanOutMetricsSink`); and `configure_logging`, `configure_process_logging`
  and `bind_request`: one stamped, timed line format. An identifier is bound and written only as the
  digest the caller passes. A fact that belongs to one product goes on a subclass of the event.
- **`cogno_observability.access_log`** — filters over the lines other libraries write.
  - The server's, for a request and for a WebSocket: every query value is masked unless the host
    names its parameter in `keep_query`, and a path segment is masked by a row of the host's table
    (`SecretRoute`). `mask_query=False` masks what the rows name only. `configure_logging` installs
    the default, and `install_access_log_redaction` puts the host's in its place.
  - The HTTP client's: the method, the host and the status, and no path, query or header.
  - The memory library's: a scope goes as its digest, a label not at all.
- **`cogno_observability.prompt_capture`** — one redacted section of the voice's prompt around a
  flagged turn, with the previous one of the same session and the same owner, its expiry, and the
  loop that enforces it (`docs/PROMPT_CAPTURE.md`). The owner is a required argument, and an empty one
  keeps nothing. No line of the module carries the section or an exception's message.
- **`cogno_observability.turn_audit`** — how a recorded turn ended, in ten classes, and whether a day is
  unlike the days before it (`docs/TURN_AUDIT.md`).
  - `Outcomes` reads one trace and names its end; `indicators` and `report` give the rates by contact and
    day, each with its denominator, and `None` below the floor.
  - `AlertRule` compares a day with its baseline by an exact test, with a reason whenever it declines. The
    work of the test is bounded, 5000 turns a day by default.
  - `PairCheck` admits a trace only when it is the turn's own; without the witness it admits none.
  - The words, the numbers and the tables are parameters. It opens no connection, and it does not read
    one that is not read-only.
- **`cogno_observability.alerts`** — a condition said out loud, once, to somebody who can act on it
  (`docs/ALERTS.md`).
  - `Alerts` writes an alert in every sink and offers it to a pager and to the operator a company named, at
    most once per condition, company and wait. It never raises, and it holds the caller for at most
    `within_s`: a destination that hangs or breaks neither delays nor silences another. A caller that is
    cancelled leaves at once, and the alert is still written and told.
  - The evidence of an alert is the words its condition declares and the whole numbers they name. Anything
    else, a telephone number and a code included, is one fixed word in the log, in the audit trail and in
    the notice, and so is a value that is neither text nor a number, whatever it raises when it is read.
    `verbatim_detail=True` keeps the caller's text, is dangerous, and is off.
  - `Condition.by_reason` declares a remedy for each reason of a condition that has several causes. The
    message, the page and the `ops_alert` line tell the ones of the reasons the evidence names
    (`error=<reason>,<reason>`), each once, and `who_acts` when none of them has one. A reason with no
    remedy, or none named, is a line to count: `ops_alert_reason_unknown`. The texts are the host's; a
    condition without it reads as before.
  - An alert is about one company, or about the deployment under the id the host reserved for it: an empty
    id is refused. One about the deployment goes to the platform's operator only, unless
    `broadcast_deployment_alerts=True`. When nobody is named, a line says so. The conditions nobody declared
    read the same, so an operator is told them once.
  - `TelegramAlertDelivery` carries an alert to a chat, one page per condition and wait, however many
    companies raise it at the same moment: while one is on its way the others wait, and when it was not
    taken the next is sent. The companies share a page, which reads "one or more companies"
    (`AlertFrame.companies`), and the deployment has its own. Each alert a page held is a line,
    `ops_alert_delivery_held`, with the count and the company as the host's `digest`. `on_undelivered` is
    called once, with how many, when none was, and never for one that was held. The HTTP clients' own lines
    lose the bot token, whole or cut, and a line that cannot be rewritten is replaced.
  - A hook that raises is a line, `ops_alert_hook_failed`. One declared `async def` would never run, so
    `Alerts` refuses it when it is built, and an `armed` that is one too (`TypeError`).
  - `AvailabilityMonitor` turns readings into incidents, each told once with its recovery, over rows the
    host stores: a restart adopts what is open. Every source, read and notice has its own time, and what a
    source that did not answer speaks for is `unmeasured`, never the last thing it said.
  - The texts, the recipients and the switches are parameters; it reads no environment variable, and it
    deletes no row: the retention is the host's.

### Changed

- `metrics_record_failed` writes the class of the error (`error_class`), like every other line of the
  package.

### Security

- **A line `access_log` cannot rewrite is no longer emitted.** The server's went on as it was, with the
  secret in it, when the rewrite raised or its args were neither a tuple nor a mapping, and a line that did
  not format was printed whole to stderr by `logging`. It is now a fixed text, `access line [redacted]`
  (`ACCESS_LINE_UNREADABLE`), and so are such lines of the HTTP client and of the memory library, under their
  own fixed texts. A fixed line has nothing of the original: no argument, exception, stack or value
  of an extra (a number reads 0). An access line keeps its status, after the fixed text. An argument that is
  not text is masked as the line would write it.
- **A failure of the HTTP client is written as the class of its exception.** The text of one quotes the
  header or the URL it is about, and an `Authorization` that could not be written reached the log whole. The
  message, the traceback and the quoted header are gone from the lines of its loggers, and from
  `redact_http_client`; the event and the class stay. A line that only speaks of a refused header is cut
  there too, such as a response whose reason is `Invalid Header`.
- **The user and the password of a SOCKS proxy are not written.** `httpcore` prints them at DEBUG before the
  handshake. The target of a request with no host before it, as `urllib3` writes it, reads `/[redacted]`.
- **A line is rewritten in one pass.** A row with a `query` tried the whole target again from each repetition
  of its own route, so one request with a long path held the server while its line was written.

## 0.1.2 — 2026-12-10

### Added

- **Pure log-safety helpers**, moved in from the host so other installs share them and the host
  keeps one definition:
  - `cogno_observability.exc_log` — `error_class`, `error_mark`, `http_status`, `walk`,
    `inner_exceptions` and `mask_bot_token`. They decide what an exception may put in a LOG LINE
    (its class, and its closed mark when the mark is a member of the stage's table), open an
    `ExceptionGroup` down to its leaves, read an `httpx` response's status, and mask a Telegram
    bot token's path segment (`/bot[token]`) out of a URL or a verbatim platform error. Never a
    byte of a message. Every helper is total — it never raises, because a log field must not be
    the reason a request dies. `error_mark` reads the anima's closed table through an OPTIONAL
    import (`cogno_anima.repairs`); with no anima present it knows no mark and returns `"-"`.
  - `cogno_observability.redact_dsn` — a database DSN with its password removed and the authority
    kept, parsed (not pattern-matched) so a password containing `@` or `:` cannot leak its tail.
    Both DSN spellings are handled (URL and libpq keyword/value).

## 0.1.1 — 2026-11-06 — release to PyPI of the changes below

Publishes every «Unreleased» entry below, merged since 0.1.0. No change of its own.

## Unreleased

### Added

- **`OTelTraceSink`**, an optional OpenTelemetry trace sink on the same `record(TurnEvent)` seam:
  one `invoke_agent` span per turn, one `chat`/`embeddings` span per row of the host's token ledger
  and one `execute_tool` span per tool call, in the GenAI semantic conventions
  (`open-telemetry/semantic-conventions-genai@8ffdf568e1`, 2026-09-22, status Development; see
  `SEMCONV_REF`). It sends metadata only: the fields that could carry content or identify the
  contact are never read (`tests/test_tracing_reads.py`, from the AST). `SPAN_ATTRIBUTES` is the
  allowlist and the emitter, and every string value is a token or `_OTHER`. A tool's name, the one
  value the model produces, is sent only when the host marks the call `in_catalog=True`. Times are never
  invented (`cogno.timing`). Also `plan_spans`, a pure description of the same spans with no
  OpenTelemetry import.
- Extra **`[otel]`** (`opentelemetry-api`, `opentelemetry-sdk`). Nothing imports `opentelemetry`
  until a sink is built, and the library reads no environment.

### Known limits

- A turn that dies before the host reaches its sink emits no spans (the failed-turn record is the
  host's).
- One span per ledger row: the EGO's agent loop is one row, and one span, per attempt.
- Until the host wiring adds them, there are no tool spans and no per-row cost, and the children
  are `anchored` at the turn's start (see `_AWAITING_HOST_WIRING` in `tests/test_contract.py`).

## 0.1.0 — 2026-07-25

First public release on PyPI.

SRE/Ops monitoring for the Cogno stack — Prometheus metrics sink + /metrics wiring + Grafana dashboards/alerts. Cross-tenant fleet health (NOT the tenant-facing Radar Tokens; NOT billing).
