"""cogno-observability — SRE/Ops monitoring for the Cogno stack.

The **operator-facing** half of observability (cross-tenant fleet health), separate from the
**tenant-facing** Radar Tokens in cogno-ui and from billing. The host stays prometheus-agnostic
and exposes two seams; this package fills them:

* :class:`PrometheusMetricsSink` — implements the host's ``MetricsSink`` (``record(TurnEvent)``),
  turning each turn into Prometheus time-series.
* :func:`attach` — the ``instrument(app)`` hook that mounts ``/metrics`` + HTTP RED metrics.
* :class:`OTelTraceSink` — the same ``record(TurnEvent)`` seam, emitted as OpenTelemetry spans in
  the GenAI semantic conventions (metadata only; optional extra ``[otel]``; importing this package
  never imports ``opentelemetry``). See :mod:`cogno_observability.tracing`.

    from cogno_observability import PrometheusMetricsSink, attach
    app = create_pg_app(dsn, auth=admin, metrics_sink=PrometheusMetricsSink(), instrument=attach)

Grafana dashboards + Prometheus alert/recording rules live under ``ops/``.

It also carries the pure helpers that decide WHAT an exception or a connection string may put in
a log line — never a byte of a message a model wrote or a database password:

* :mod:`cogno_observability.exc_log` — ``error_class``/``error_mark``/``http_status``/``walk``/
  ``inner_exceptions``/``mask_bot_token``: an exception's class, its closed mark, its HTTP status,
  and a Telegram bot token masked out of a URL.
* :func:`cogno_observability.redact_dsn` — a DSN with its password removed, the authority kept.

And the operator-facing machinery a host used to carry itself, with everything that belongs to a
product as a parameter:

* :mod:`cogno_observability.turn_graph` — a recorded turn checked against itself, in shadow. It is
  not imported here: nothing on a turn's path may bring it in.
* :mod:`cogno_observability.audit` — the audit trail's port, its event and an in-memory store.
* :mod:`cogno_observability.events` — :class:`TurnEvent` and the :class:`MetricsSink` seam itself,
  the sinks that need no backend, and :func:`configure_logging` with the request context.
* :mod:`cogno_observability.access_log` — the lines OTHER libraries write: the server's without the
  query values and the path segments a host calls secret, the HTTP client's without path or query, the
  memory library's without contact or name.
* :mod:`cogno_observability.prompt_capture` — one redacted section of the voice's prompt around a
  flagged turn, its expiry and the loop that enforces it. Not re-exported: a host imports it on
  purpose (``docs/PROMPT_CAPTURE.md`` says what stays in a captured section).
"""

from cogno_observability.access_log import SecretRoute, install_access_log_redaction
from cogno_observability.audit import AuditEvent, AuditStore, InMemoryAuditStore
from cogno_observability.events import (FanOutMetricsSink, LoggingMetricsSink, MetricsSink,
                                        NullMetricsSink, StageSample, ToolSample, TurnEvent,
                                        bind_request, configure_logging, configure_process_logging,
                                        turn_event_dict)
from cogno_observability.exc_log import (error_class, error_mark, http_status, inner_exceptions,
                                         mask_bot_token, walk)
from cogno_observability.instrument import attach
from cogno_observability.metrics import Metrics
from cogno_observability.redact import redact_dsn
from cogno_observability.sink import PrometheusMetricsSink, TurnEventLike
from cogno_observability.tracing import (ALLOWED_ATTRIBUTE_KEYS, SEMCONV_REF, SPAN_ATTRIBUTES,
                                         OTelTraceSink, PlannedSpan, plan_spans)

__all__ = ["PrometheusMetricsSink", "attach", "Metrics", "TurnEventLike",
           "OTelTraceSink", "plan_spans", "PlannedSpan", "SPAN_ATTRIBUTES",
           "ALLOWED_ATTRIBUTE_KEYS", "SEMCONV_REF",
           "error_class", "error_mark", "http_status", "inner_exceptions",
           "mask_bot_token", "walk", "redact_dsn",
           "AuditEvent", "AuditStore", "InMemoryAuditStore",
           "TurnEvent", "StageSample", "ToolSample", "turn_event_dict", "MetricsSink",
           "NullMetricsSink", "LoggingMetricsSink", "FanOutMetricsSink", "bind_request",
           "configure_logging", "configure_process_logging",
           "SecretRoute", "install_access_log_redaction"]
__version__ = "0.1.2"
