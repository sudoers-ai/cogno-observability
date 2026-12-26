# Logging — convenção desta lib

Esta biblioteca **emite** logs; o **host configura** (handlers, formato, nível,
contexto de tenant). Regras:

1. Use `logging.getLogger("cogno_observability.<módulo>")` no topo do módulo. Nada de
   handlers, formatters, `basicConfig` ou um `get_logger` próprio.
2. Mensagem = só o fato, em `key=value`, sempre lazy:
   `logger.warning("event=metrics_record_failed error=%s", error_class(exc))`.
   De uma exceção entra só a CLASSE (`cogno_observability.error_class`), nunca a mensagem:
   ela pode citar o valor que a causou.
   NÃO coloque tenant_id / timestamp / channel na mensagem — o host injeta via
   contextvars + Filter no root logger.
3. Níveis:
   - **ERROR**  → nunca aqui; erro fatal vira exceção e propaga.
   - **WARNING**→ condição recuperada/tratada: `record()` falhou (best-effort,
     observabilidade nunca quebra o turno; só a classe da exceção), instrumentação HTTP pulada (extra
     `[http]` ausente), `PROMETHEUS_MULTIPROC_DIR` inexistente.
   - **INFO**   → marco raro: `event=metrics_mounted`, `event=http_instrumented`.
     NÃO por-turno (o `record()` é hot-path — silencioso).
   - **DEBUG**  → não usado.
4. Controle de nível é por pacote:
   `logging.getLogger("cogno_observability").setLevel(...)`.

O host anexa o handler (filtro de contexto + formatter) ao root logger real; esta
lib nunca o faz. Os **dados de métrica** vão para o Prometheus via `record()`, não
para o log — não duplicar (o log é para eventos de plumbing, não para telemetria).

## O que esta lib loga

| Logger | Evento | Nível |
|---|---|---|
| `cogno_observability.sink` | `metrics_record_failed` (record deu erro — engolido; só a classe do erro) | WARNING |
| `cogno_observability.tracing` | `trace_record_failed` (spans não emitidos — engolido; só a classe do erro) | WARNING |
| `cogno_observability.instrument` | `metrics_mounted` / `http_instrumented` | INFO |
| `cogno_observability.instrument` | `http_instrument_skipped` (sem o extra `[http]`) | WARNING |
| `cogno_observability.instrument` | `multiproc_dir_missing` | WARNING |

## The host's side: what `events`, `access_log` and `prompt_capture` write

The first two are the pieces a host uses to configure its own log, so they do what rules 1 and 3
forbid the rest of the package: `configure_logging` attaches a handler, and `LoggingMetricsSink`
writes one line per turn. `prompt_capture` runs a loop of its own, and nobody upstream would see it
fail, so it writes its own ERROR. All of it happens only when the host calls it.

| Logger | Event | Level |
|---|---|---|
| `cogno_observability.events` (or the logger the host passes) | `turn`: codes, counts, cost and times of one turn; the session as `session_sha=` | INFO |
| `cogno_observability.prompt_capture` | `prompt_capture_sweep_started`: the interval and the retention, once | INFO |
| `cogno_observability.prompt_capture` | `prompt_capture_swept`: rows changed, only when there were any | INFO |
| `cogno_observability.prompt_capture` | `prompt_capture_sweep_failed`: the error's CLASS and the consecutive count | WARNING, ERROR from the third in a row |
| `cogno_observability.prompt_capture` | `prompt_capture_tick_failed`: the host's `on_tick` raised; the error's CLASS | WARNING |

`access_log` writes no line of its own. It rewrites lines other libraries wrote (the server's lose
every query value the host did not name in `keep_query`, and the path segments its table names), and
one that cannot be rewritten, or that would not format, reads a fixed text with nothing of the original:
`access line [redacted]`, `HTTP client line [redacted]` or `memory library line [redacted]`. Count those
to know how often it happens. A line of the server's own five args keeps the status after the fixed text
(`access line [redacted] 502`), and through uvicorn's own access formatter it reads
`[redacted] - "[redacted] [redacted] HTTP/[redacted]"` and the status. A failure of the HTTP client keeps
the class of the exception and nothing of its text.

**No line these modules write carries text somebody else wrote.** Not a message, a prompt, a header or
an exception's message; an identifier goes as a digest. A rewritten line keeps what the host asked to
keep and a path segment no row names. `tests/test_access_log.py`,
`tests/test_events.py` and `tests/test_prompt_capture.py` measure it on the records themselves.

## What the turn audit writes

It reads, so it writes one line, and only when the host's read of the rows failed.

| Logger | Event | Level |
|---|---|---|
| `cogno_observability.turn_audit.pairing` | `pair_witness_unavailable`: the order the rows were written in could not be read; the error's CLASS | WARNING |

`tests/test_logging_catalogue.py` reads the tables of this file and the package's own source, and
compares them in both directions.

## What the alerts write

An alert that could not be delivered is a line, never an exception. A line carries a kind, an outcome, a
reason, the CLASS of an error, an HTTP status, a number, or a name of the host's own code (a source, a hook,
the class of a transport). A kind, a target or a subject nobody declared goes as a digest of its name.

`ops_alert` carries two things more: the remedy, which is the host's own text (`who_acts`, or the one of each
reason the evidence names, `by_reason`), and the evidence,
which is declared words and the numbers they name. **With `verbatim_detail=True` the evidence is whatever the caller
wrote**: that option is dangerous, and off.

A company and an operator go as what the host's `digest` answers, and as `-` without one: a `digest` that
answers the id writes the id. No line of this package carries the message a person received, the text of an
exception, a chat, an address or a token.

| Logger | Event | Level |
|---|---|---|
| `cogno_observability.alerts.conditions` (or the logger the host passes) | `ops_alert`: the kind, the evidence and the remedy | WARNING |
| `cogno_observability.alerts.conditions` | `ops_alert_undeclared`: no table declares the kind; it was raised all the same | WARNING |
| `cogno_observability.alerts.conditions` | `ops_alert_reason_unknown`: the condition has a remedy for each reason, and this alert named none (`reason=missing`) or one that has no remedy (`reason=undeclared`); one per alert raised | WARNING |
| `cogno_observability.alerts.conditions` | `ops_alert_unheard`: raised with no sink and no delivery wired | WARNING |
| `cogno_observability.alerts.conditions` | `ops_alert_refused`: the alert named no company and not the deployment; nothing was written or sent | WARNING |
| `cogno_observability.alerts.conditions` | `ops_alert_sink_failed` / `ops_alert_failed` / `ops_alert_seam_failed`: a sink raised or did not answer in its time, the emission point raised or the event loop ended before the alert was told (`CancelledError`), or the caller's alerter raised | WARNING |
| `cogno_observability.alerts.conditions` | `ops_alert_delivery_disabled` / `ops_alert_switch_unreadable`: a pager is wired and its switch is off, or raised and was read as off | WARNING |
| `cogno_observability.alerts.conditions` | `ops_alert_delivery_failed` / `ops_alert_operator_delivery_failed`: a delivery raised, or did not answer in its time (`TimeoutError`) | WARNING |
| `cogno_observability.alerts.conditions` | `ops_alert_operator_held`: a kind no table declares, whose message had just been taken for the same company; how many were held since the start | WARNING |
| `cogno_observability.alerts.conditions` | `ops_alert_hook_failed`: the host's `on_undelivered` raised | WARNING |
| `cogno_observability.alerts.conditions` | `ops_alert_outward_armed`: at the start, a pager can reach a person | INFO |
| `cogno_observability.alerts.conditions` | `ops_alert_outward_wired_but_disabled` / `ops_alert_outward_enabled_but_unconfigured` / `ops_alert_transport_build_failed`: at the start, it cannot | WARNING |
| `cogno_observability.alerts.telegram` | `ops_alert_delivery_refused` / `ops_notice_refused`: the carrier's HTTP status | WARNING |
| `cogno_observability.alerts.telegram` | `ops_alert_delivery_held`: another page had said this condition; the kind, the company as a digest, and how many were held since the start | WARNING |
| `cogno_observability.alerts.telegram` | `ops_alert_delivery_failed` / `ops_notice_failed`: the class and the status | WARNING |
| `cogno_observability.alerts.telegram` | `ops_alert_transport_half_configured`: which of the two settings is missing | WARNING |
| `cogno_observability.alerts.operator` | `ops_alert_delivered`: one per operator, with the outcome | INFO when delivered, WARNING otherwise |
| `cogno_observability.alerts.operator` | `ops_alert_no_operator`: nobody is named for the company, or for the deployment, and no one was told | WARNING |
| `cogno_observability.alerts.operator` | `ops_alert_refused`: a delivery was handed an alert about nobody, and told no one | WARNING |
| `cogno_observability.alerts.operator` | `ops_alert_operator_delivery_failed` / `ops_alert_operator_unresolved` / `ops_alert_delivered_audit_failed`: the delivery, the store or the audit row failed | WARNING |
| `cogno_observability.alerts.operator` | `ops_condition_fallback` / `ops_condition_operator_unread`: the platform has no operator, or it could not be read | WARNING |
| `cogno_observability.alerts.availability` | `availability_started`: the interval, and whether notices leave | INFO |
| `cogno_observability.alerts.availability` | `availability_source_failed` / `availability_undeclared`: a source raised or did not answer in its time (`TimeoutError`), or read something no target declares | WARNING |
| `cogno_observability.alerts.availability` | `availability_ledger_unreadable` / `availability_unrecorded`: the rows could not be read, or a notice could not be written, or neither answered in its time | WARNING |
| `cogno_observability.alerts.availability` | `availability_tick_failed` / `availability_snapshot_failed` / `availability_hook_failed`: a pass, the snapshot or a hook of the host raised | WARNING |
| `cogno_observability.alerts.availability` | `availability_read_failed` / `availability_bad_interval` / `counted_notice_failed`: a live read, a setting or a counted notice | WARNING |
| `cogno_observability.alerts.availability` | `counted_notice_refused`: a count for no company | WARNING |

`alerts.redaction` writes no line. It rewrites those of the HTTP clients in `CLIENT_LOGGERS`, and one it
cannot rewrite reads `HTTP client line [redacted]`. Of a token that was cut, a piece shorter than eight
characters of its secret half is left where it is.

`tests/test_alerts_marker.py` plants one invented word and one invented number in every free field of every
alert, with the options at their defaults, and finds neither in a line, a row or a message.
