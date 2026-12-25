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
two of them may read a fixed text when they cannot be rewritten: `HTTP client line [redacted]` and
`memory library line [redacted]`.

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
