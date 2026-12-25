"""The library's own ``TurnEvent`` is what its sinks read, end to end.

``TurnEventLike`` sits in a PARAMETER position, so every member it names is a requirement on the
event a host emits, while the sink reads each field through ``getattr(..., default)``. A field that
exists on one side only breaks nothing at runtime: it leaves a series that can only report its
default, and a flat zero READS as "none happened". Now that the event and its sinks live in the same
package, the check needs nothing else installed.
"""

from __future__ import annotations

from prometheus_client import CollectorRegistry

from cogno_observability import (MetricsSink, PrometheusMetricsSink, StageSample, ToolSample,
                                 TurnEvent, plan_spans)
from cogno_observability.sink import TurnEventLike
from cogno_observability.tracing import INPUT_FIELDS

#: What the trace sink reads with a default and the DTO does not carry: a host that knows them adds
#: them on a subclass.
_OPTIONAL_FOR_TRACES = {
    "turn": set(),
    "stage": {"provider", "served_model", "attempt", "started_at"},
    "tool": {"elapsed_ms", "started_at"},
}


def test_the_event_carries_every_field_the_prometheus_sink_requires():
    event = TurnEvent(tenant_id="acme", session_id="s1")
    assert [n for n in TurnEventLike.__annotations__ if not hasattr(event, n)] == []
    assert isinstance(event, TurnEventLike)
    assert isinstance(PrometheusMetricsSink(registry=CollectorRegistry()), MetricsSink)


def test_the_event_carries_every_field_the_trace_sink_reads_but_the_optional_ones():
    for source, cls in (("turn", TurnEvent), ("stage", StageSample), ("tool", ToolSample)):
        missing = set(INPUT_FIELDS[source]) - set(cls.__dataclass_fields__)
        assert missing == _OPTIONAL_FOR_TRACES[source], source


def test_a_real_event_drives_the_series_end_to_end():
    registry = CollectorRegistry()
    PrometheusMetricsSink(registry=registry).record(TurnEvent(
        tenant_id="acme", session_id="s1", route="EGO", stop_reason="completed", total_tokens=15,
        elapsed_ms=1200.0, cost_usd=0.002, drift_cumulative=0.3, drift_action="warn", tool_calls=1,
        stages=[StageSample(stage="ner", model="m", tokens_in=10, tokens_out=5,
                            elapsed_ms=200.0)]))
    assert registry.get_sample_value("cogno_turns_total", {
        "route": "EGO", "stop_reason": "completed", "ok": "true",
        "blocked": "false", "cache_hit": "false"}) == 1.0
    assert registry.get_sample_value("cogno_stage_tokens_total", {
        "stage": "ner", "model": "m", "direction": "in"}) == 10.0
    assert registry.get_sample_value("cogno_drift_actions_total", {"action": "warn"}) == 1.0
    assert registry.get_sample_value("cogno_turn_duration_seconds_count", {"route": "EGO"}) == 1.0


def test_a_real_event_drives_the_spans_and_no_id_of_the_contact_is_in_them():
    spans = list(plan_spans(TurnEvent(
        tenant_id="acme", session_id="web:contact-000042", identity_id="contact-000042",
        started_at=1000.0, elapsed_ms=50.0, stages=[StageSample("ner", "m", tokens_in=1,
                                                                elapsed_ms=5.0, cost_usd=0.01)],
        tools=[ToolSample("a_tool", in_catalog=True)]), now_ns=10**18))
    assert [s.kind for s in spans] == ["turn", "chat", "tool"]
    assert "contact-000042" not in repr(spans)
