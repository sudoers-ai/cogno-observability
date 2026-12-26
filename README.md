# cogno-observability

**SRE/Ops monitoring for the [Cogno](https://github.com/sudoers-ai/cogno-anima) stack** — a Prometheus metrics sink + `/metrics` wiring + Grafana dashboards/alerts, plus a one-login deploy stack for metrics **and** live logs.

Where [`cogno-anima`](https://github.com/sudoers-ai/cogno-anima) is the *mind* and [`cogno-homeo`](https://github.com/sudoers-ai/cogno-homeo) keeps the calls *alive*, `cogno-observability` is the **operator's eyes** on the running fleet — how many turns, how fast, how much they cost, where they fail. It attaches to the host from *outside* its cognition, so the host never imports `prometheus_client`.

> Status: **alpha** — metrics sink + `/metrics` wiring + deploy stack + optional OpenTelemetry trace sink + unit/contract suite in place.

SRE/Ops monitoring is the *operator-facing* pillar — cross-tenant fleet health — and is
deliberately **separate** from two other consumers of the same turn data:

| Surface | Audience | This repo? |
|---|---|---|
| **Fleet monitoring** (Prometheus/Grafana, cross-tenant) | operator / SRE | ✅ **yes** |
| **Radar Tokens** (per-tenant usage, from the `token_ledger`) | the tenant/customer | ❌ cogno-ui |
| **Billing / BudgetGuard** (quota, spend) | the platform | ❌ cogno-host + cogno-meter |

## Why a separate repo

The house rule is **libs emit, host configures** — and the host stays **prometheus-agnostic**. It
emits one `TurnEvent` per turn to an injected `MetricsSink` and exposes an `instrument(app)` hook;
it never imports `prometheus_client`. This package fills both seams, so the Prometheus dependency,
the metric catalog, and the dashboards live here — swappable, versioned independently, and absent
from a deployment that doesn't want them.

## Logs ≠ metrics

Two different pipelines. **Logs** (host `configure_logging` → stdout → Loki/ELK) answer *"what
happened in this turn?"* and may carry high-cardinality `tenant`/`identity`/`session`. **Metrics**
(this repo) answer *"how is the fleet doing?"* — aggregate series with **low-cardinality labels
only**. `session_id`/`identity_id` are **never** Prometheus labels (they'd blow up the TSDB); use
logs for per-turn tracing. `tenant` is opt-in and capped (`PrometheusMetricsSink(tenant_label=True)`).

## Install

```bash
pip install cogno-observability            # core (prometheus-client)
pip install "cogno-observability[http]"    # + per-route HTTP RED metrics (fastapi instrumentator)
pip install "cogno-observability[otel]"    # + the OpenTelemetry trace sink (API + SDK; exporter is yours)
```

## Wire it into the host

```python
from cogno_host.api.pg_app import create_pg_app
from cogno_observability import PrometheusMetricsSink, attach

app = create_pg_app(
    dsn, auth=admin,
    metrics_sink=PrometheusMetricsSink(),   # per-turn TurnEvent → Prometheus series
    instrument=attach,                      # mounts /metrics + HTTP instrumentation
)
```

With neither argument the host runs exactly as before (no-op sink, no `/metrics`).

## Metrics

| Metric | Type | Labels | Meaning |
|---|---|---|---|
| `cogno_turns_total` | counter | route, stop_reason, ok, blocked, cache_hit | turn outcomes |
| `cogno_turn_errors_total` | counter | error | unhandled exceptions (by class) |
| `cogno_turn_duration_seconds` | histogram | route | end-to-end latency |
| `cogno_stage_duration_seconds` | histogram | stage | per cognitive-stage latency |
| `cogno_stage_tokens_total` | counter | stage, model, direction | tokens (in/out/embedding) |
| `cogno_cost_usd_total` | counter | — | provider spend (0 for local) |
| `cogno_drift_score` | histogram | — | cumulative drift distribution |
| `cogno_drift_actions_total` | counter | action | drift-triggered actions |
| `cogno_tool_calls_total` / `_failures_total` | counter | — | EGO tool calls / failures |
| `cogno_self_corrections_total`, `cogno_handoffs_total` | counter | — | reliability |
| `cogno_blocked_total` | counter | stop_reason | safety/quota/PII blocks |

Plus HTTP RED metrics (`http_request_*`) from the instrumentator.

## Traces — OpenTelemetry, GenAI conventions (optional)

`OTelTraceSink` takes the same `record(TurnEvent)` and emits one `invoke_agent` span per turn, with
one `chat`/`embeddings` span per **row of the host's token ledger** (so the spans carry the ledger's
tokens, by construction) and one `execute_tool` span per tool call beneath it. Names and attributes
follow the [OpenTelemetry GenAI semantic conventions](https://github.com/open-telemetry/semantic-conventions-genai)
at the commit named in `SEMCONV_REF` (no tagged release exists yet; status *Development*), so
Langfuse, Phoenix, Grafana Tempo or any OTLP backend can read them.

- **Metadata only.** Models, tokens, cost, times and outcome codes. The sink never reads the
  message, the prompt, the reply, tool arguments or results, error text, `identity_id` or
  `session_id`. `SPAN_ATTRIBUTES` is at once the allowlist and the emitter, and every string value
  must be a token (no spaces, no `@`, no run of ten digits) or it becomes `_OTHER`.
- **Off by default, free when off.** The library reads no environment and knows no endpoint.
  The host passes its own `TracerProvider`. Importing this package never imports `opentelemetry`.
- **Times are never invented.** `cogno.timing` = `observed` / `anchored` / `unmeasured`.

The attribute table, the fields the host carries today and the ones its wiring adds, and the
limits are in [`docs/HOST_INTEGRATION.md`](docs/HOST_INTEGRATION.md#traces-oteltracesink-opentelemetry-genai-conventions).

## What else the library owns

The sinks above read a turn from outside. These pieces are the operator-facing machinery a host used
to carry itself. Each one is free of the host: what belongs to a product (its routes, its phrases,
its database, how it hashes an id) is a parameter.

| Module | What it is |
|---|---|
| `turn_graph` | a recorded turn checked against itself: the calls its decisions oblige against the calls its cost shows ([`docs/TURN_GRAPH.md`](docs/TURN_GRAPH.md)) |
| `turn_audit` | how each recorded turn ended, the rates by contact and day, and an exact rule for a day unlike the ones before it ([`docs/TURN_AUDIT.md`](docs/TURN_AUDIT.md)) |
| `alerts` | a condition said out loud, once, to somebody who can act on it: the latch, the remedy of the reason that fired, a carrier whose token never reaches a log, the operator each company named, and a monitor of the process itself, in which nothing that hangs can stop the watch ([`docs/ALERTS.md`](docs/ALERTS.md)) |
| `audit` | the audit trail: the event, the store port (`AuditStore`), an in-memory store, and `detail_without` for a reader that must not repeat some fields. The verbs a product audits stay with it |
| `events` | the `TurnEvent` the sinks read, the `MetricsSink` seam with the sinks that need no backend (null, one log line, fan-out), and `configure_logging`: one stamped, timed line format for every process |
| `access_log` | the lines OTHER libraries write (the server's access and WebSocket lines, the HTTP client's, the memory library's): no query value the host did not ask to keep, no outbound path or header, no contact id of the memory library. The table of secret path segments is the host's |
| `prompt_capture` | one redacted section of the voice's prompt around a FLAGGED turn, with its neighbour, its expiry and the loop that enforces it. Never in a log. Read [`docs/PROMPT_CAPTURE.md`](docs/PROMPT_CAPTURE.md) before turning it on |

Wiring `events` and `access_log` is in [`docs/HOST_INTEGRATION.md`](docs/HOST_INTEGRATION.md#the-log-events-and-access_log),
and so is wiring [`turn_audit`](docs/HOST_INTEGRATION.md#the-turn-audit) and [`alerts`](docs/HOST_INTEGRATION.md#alerts).

An alert, said once and about somebody:

```python
import asyncio
from cogno_observability.alerts import Alerts, Condition, LoggingAlertSink

CONDITIONS = {"queue_stuck": Condition(
    "queue_stuck", what={"en": "The queue stopped moving."}, who_acts={"en": "Restart the worker."},
    detected_at=("worker:watch",), words=("waiting",))}
alerts = Alerts(CONDITIONS, deployment_id="platform", cooldown_s=1800,
                sinks=[LoggingAlertSink(CONDITIONS)])

async def main():
    assert await alerts.raise_alert("queue_stuck", tenant_id="platform", detail="waiting=12") is True
    assert await alerts.raise_alert("queue_stuck", tenant_id="platform") is False   # said already
    assert await alerts.raise_alert("queue_stuck", tenant_id="") is False           # about nobody

asyncio.run(main())
```

How a recorded turn ended:

```python
from cogno_observability.turn_audit import Outcomes, SatisfactionRule, TraceMarks

def by_day(*, reactions, answers, valences):
    return ("reaction", reactions[-1]) if reactions else ("", None)

outcomes = Outcomes(
    TraceMarks(stall_nets=("loop_cap",), stall_grounding=(), net_sources=(), valence={"NEGATIVE": -0.8},
               negative_at_most=-0.7, min_contact_days=10, min_turns=30),
    SatisfactionRule(by_day, "reaction", "question", "model"))

assert outcomes.turn_outcome({"guards": {"committed": True}}) == "resolved_write"
assert outcomes.turn_outcome(None) == "undetermined"
```

## Multi-worker

Each uvicorn/gunicorn worker has its own registry. Set `PROMETHEUS_MULTIPROC_DIR` to a shared
(empty at boot) dir and `attach` will reconcile across workers via `MultiProcessCollector` at scrape
time. Without it, single-process mode is used.

## Ops assets (`ops/`)

- `alerts/cogno_rules.yml` — Prometheus recording + alerting rules.
- `dashboards/cogno_overview.json` — Grafana dashboard (import, pick your Prometheus datasource).
- `dashboards/cogno_logs.json` — Grafana dashboard for live logs (Loki).
- `prometheus-scrape.example.yml` — scrape config / ServiceMonitor example.
- `SLOs.md` — starting SLOs + a metric→runbook map.

## Deploy — one Grafana login for metrics + logs

`deploy/` is a docker-compose stack (Prometheus + Loki + Promtail + Grafana) that watches an
existing host and gives you **one Grafana login** to follow it live — metrics and near-real-time
logs on the same pane. See [`deploy/README.md`](deploy/README.md).

## Host integration

The host exposes two seams (`metrics_sink=` + `instrument(app)`) and stays prometheus-agnostic;
this library fills them. See [`docs/HOST_INTEGRATION.md`](docs/HOST_INTEGRATION.md).

## The Cogno ecosystem

`cogno-observability` is one organ of **[Cogno](https://github.com/sudoers-ai)** — a family of
small, composable, Apache-2.0 libraries that together form a complete conversational-agent
platform. Each library owns a single concern and stays infra-agnostic; a **host** assembles them
into a running agent:

![The Cogno ecosystem](docs/assets/cogno-ecosystem.svg)

The open-source libraries are the organs; the **host is the body** that joins them. Our reference
host — `cogno-host`, with its `cogno-ui` dashboard — is the private product layer, but it holds no
special powers: everything it does rides on the public seams documented in each library's
`docs/HOST_INTEGRATION.md`.
