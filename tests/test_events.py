"""The host's log line and its per-turn event: the stamped context, the handler, the sinks.

An identifier is bound and written as a digest, never in clear; that half is measured on what a
handler wrote. All values are invented.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import re
from dataclasses import dataclass

import pytest

from cogno_observability import (FanOutMetricsSink, LoggingMetricsSink, MetricsSink,
                                 NullMetricsSink, StageSample, ToolSample, TurnEvent, bind_request,
                                 configure_logging, turn_event_dict)
from cogno_observability import events
from cogno_observability.access_log import (HTTP_CLIENT_LOGGERS, MEMORY_LIBRARY_LOGGERS,
                                            SERVER_LOGGERS, HttpClientRedaction,
                                            MemoryLibraryRedaction, install_access_log_redaction)
from cogno_observability.events import (DEPLOYMENT_PACKAGE_LEVELS, RequestContextFilter,
                                        channel_var, configure_process_logging, identity_var,
                                        parse_level, tenant_var)

PERSON = "contact-000042"
_INSTANT = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{4}"


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:12] if value else ""


@pytest.fixture(autouse=True)
def clean_logging(monkeypatch):
    """The root's handlers and level, and every filter and level these tests move, put back."""
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", list(root.handlers))
    monkeypatch.setattr(root, "level", root.level)
    for name in {*HTTP_CLIENT_LOGGERS, *MEMORY_LIBRARY_LOGGERS, *SERVER_LOGGERS,
                 *DEPLOYMENT_PACKAGE_LEVELS}:
        monkeypatch.setattr(logging.getLogger(name), "filters", [])
        monkeypatch.setattr(logging.getLogger(name), "level", logging.getLogger(name).level)
    logging.Logger.manager._clear_cache()                  # type: ignore[attr-defined]
    yield root
    logging.Logger.manager._clear_cache()                  # type: ignore[attr-defined]


# ── the request context ──────────────────────────────────────────────────────────────────────

def test_a_binding_stamps_the_digest_and_puts_everything_back():
    before = (tenant_var.get(), identity_var.get(), channel_var.get())
    assert before == ("SYSTEM", "offline", "cli")
    with bind_request(tenant="acme", identity=PERSON, channel="web", digest=digest):
        assert (tenant_var.get(), identity_var.get(), channel_var.get()) == (
            "acme", digest(PERSON), "web")
        with bind_request(tenant="globex", channel="mail", digest=digest):
            assert (tenant_var.get(), identity_var.get(), channel_var.get()) == (
                "globex", "guest", "mail")
        assert (tenant_var.get(), identity_var.get(), channel_var.get()) == (
            "acme", digest(PERSON), "web")
    assert (tenant_var.get(), identity_var.get(), channel_var.get()) == before


@pytest.mark.parametrize("given", [{}, {"tenant": "", "identity": "", "channel": ""}])
def test_an_empty_value_reads_a_name_and_never_a_blank(given):
    with bind_request(digest=digest, **given):
        assert (tenant_var.get(), identity_var.get(), channel_var.get()) == (
            "SYSTEM", "guest", "cli")


def test_there_is_no_way_to_bind_an_id_without_saying_how_it_is_digested():
    with pytest.raises(TypeError, match="digest"):
        bind_request(tenant="acme", identity=PERSON)       # type: ignore[call-arg]


def test_the_binding_is_put_back_when_the_turn_raises():
    with pytest.raises(RuntimeError):
        with bind_request(tenant="acme", digest=digest):
            raise RuntimeError("the turn died")
    assert tenant_var.get() == "SYSTEM"


async def test_two_turns_at_once_do_not_share_a_binding():
    async def turn(tenant: str) -> str:
        with bind_request(tenant=tenant, digest=digest):
            await asyncio.sleep(0)
            return tenant_var.get()
    assert await asyncio.gather(turn("acme"), turn("globex")) == ["acme", "globex"]


def test_the_filter_stamps_a_record_and_never_drops_it():
    record = logging.LogRecord("a.logger", logging.INFO, __file__, 1, "msg", None, None)
    with bind_request(tenant="acme", identity=PERSON, channel="web", digest=digest):
        assert RequestContextFilter().filter(record) is True
    assert (record.tenant, record.identity, record.channel) == (  # type: ignore[attr-defined]
        "acme", digest(PERSON), "web")


# ── configure_logging ────────────────────────────────────────────────────────────────────────

def _one_line(stream: io.StringIO) -> str:
    (line,) = stream.getvalue().strip().splitlines()
    return line


def test_one_text_line_answers_when_and_who_and_what():
    stream = io.StringIO()
    configure_logging(stream=stream, force=True)
    with bind_request(tenant="acme", identity=PERSON, channel="web", digest=digest):
        logging.getLogger("a.library").info("event=accepted message_id=m-1")
    line = _one_line(stream)
    assert re.fullmatch(rf"{_INSTANT} \[INFO \] \[acme:{digest(PERSON)}\] \[web\] \[a.library\] "
                        r"event=accepted message_id=m-1", line), line
    assert PERSON not in line


def test_a_json_line_carries_the_same_fields_and_the_same_instant_shape():
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="JSON", force=True)
    with bind_request(tenant="acme", identity=PERSON, channel="web", digest=digest):
        logging.getLogger("a.library").warning("event=degraded név=%s", "ű")
    row = json.loads(_one_line(stream))
    assert re.fullmatch(_INSTANT, row.pop("timestamp"))
    assert row == {"level": "WARNING", "logger": "a.library", "message": "event=degraded név=ű",
                   "tenant": "acme", "identity": digest(PERSON), "channel": "web"}
    assert "ű" in stream.getvalue()                        # readable as written, not escaped


def test_a_json_line_carries_the_traceback_only_when_the_caller_asked():
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json", force=True)
    try:
        raise KeyError("k")
    except KeyError:
        logging.getLogger("a.library").error("event=died", exc_info=True)
    assert "KeyError" in json.loads(_one_line(stream))["exc"]


def test_the_json_formatter_alone_works_on_an_unstamped_record():
    record = logging.LogRecord("a.logger", logging.INFO, __file__, 1, "n=%d", (3,), None)
    row = json.loads(events._JsonFormatter().format(record))
    assert set(row) == {"timestamp", "level", "logger", "message"} and row["message"] == "n=3"


def test_a_second_call_reuses_the_handler_and_still_moves_the_levels(clean_logging):
    first = configure_logging(force=True)
    count = len(clean_logging.handlers)
    again = configure_logging(level=logging.ERROR, package_levels={"cogno_synapse": logging.DEBUG})
    assert again is first and len(clean_logging.handlers) == count
    assert clean_logging.level == logging.ERROR
    assert logging.getLogger("cogno_synapse").level == logging.DEBUG
    forced = configure_logging(force=True)
    assert forced is not first and first not in clean_logging.handlers
    assert len(clean_logging.handlers) == count


def test_exclusive_leaves_one_handler_and_the_default_leaves_the_others(clean_logging):
    """A package that calls ``basicConfig`` at import leaves a second handler, and every line is
    written twice; a test runner's capture is a handler of the same kind, so the default keeps it."""
    foreign_stream = io.StringIO()
    foreign = logging.StreamHandler(foreign_stream)
    clean_logging.addHandler(foreign)
    configure_logging(stream=io.StringIO(), force=True)
    logging.getLogger("a.library").info("event=kept")
    assert foreign in clean_logging.handlers and "event=kept" in foreign_stream.getvalue()

    ours = io.StringIO()
    handler = configure_logging(stream=ours, force=True, exclusive=True)
    logging.getLogger("a.library").info("event=once")
    assert clean_logging.handlers == [handler]
    assert ours.getvalue().count("event=once") == 1 and "event=once" not in foreign_stream.getvalue()


@pytest.mark.parametrize("with_digest", [True, False])
def test_it_installs_the_redactions_that_hold_at_any_level(with_digest):
    stream = io.StringIO()
    configure_logging(level=logging.DEBUG, stream=stream, force=True,
                      digest=digest if with_digest else None)
    logging.getLogger("httpx").info("HTTP Request: %s", f"https://h.example/{PERSON}?t=1")
    logging.getLogger("cogno_engram").warning("event=x scope=%s", f"acme:{PERSON}")
    written = stream.getvalue()
    assert PERSON not in written and "https://h.example/[redacted]" in written
    assert (f"scope_sha={digest('acme:' + PERSON)}" if with_digest else "scope=[redacted]") in written
    assert all(isinstance(logging.getLogger(n).filters[0], HttpClientRedaction)
               for n in HTTP_CLIENT_LOGGERS)
    assert all(isinstance(logging.getLogger(n).filters[0], MemoryLibraryRedaction)
               for n in MEMORY_LIBRARY_LOGGERS)


def test_the_servers_lines_carry_no_query_value_unless_the_host_says_so():
    """A host that only configures its log has the safe default; what it says itself wins, and turning
    the whole thing off is an argument."""
    def written(name: str) -> str:
        stream = io.StringIO()
        logger = logging.getLogger(name)
        handler = logging.StreamHandler(stream)
        logger.addHandler(handler)
        try:
            logger.warning("%s", f"/a?limit=30&id={PERSON}")
        finally:
            logger.removeHandler(handler)
        return _one_line(stream)
    configure_logging(force=True, access_log=False)
    assert [written(n) for n in SERVER_LOGGERS] == [f"/a?limit=30&id={PERSON}"] * 2
    configure_process_logging(access_log=False)
    assert [logging.getLogger(n).filters for n in SERVER_LOGGERS] == [[], []]
    configure_process_logging()
    assert [written(n) for n in SERVER_LOGGERS] == ["/a?limit=[redacted]&id=[redacted]"] * 2
    install_access_log_redaction(keep_query=("limit",))
    configure_logging()
    assert [written(n) for n in SERVER_LOGGERS] == ["/a?limit=30&id=[redacted]"] * 2


@pytest.mark.parametrize("raw,level", [
    ("INFO", 20), ("debug", 10), (" Warning ", 30), ("10", 10), ("25", 25), ("", 20), ("loud", 20)])
def test_a_level_as_an_operator_writes_it(raw, level):
    assert parse_level(raw) == level


def test_a_process_owns_its_stderr_and_starts_with_the_ceilings(clean_logging):
    clean_logging.addHandler(logging.NullHandler())
    handler = configure_process_logging(level="debug", fmt="json", digest=digest)
    assert clean_logging.handlers == [handler] and clean_logging.level == logging.DEBUG
    assert isinstance(handler.formatter, events._JsonFormatter)
    for name, level in DEPLOYMENT_PACKAGE_LEVELS.items():
        assert logging.getLogger(name).level == level == logging.WARNING
    (redaction,) = logging.getLogger("cogno_engram").filters
    assert redaction.digest is digest                      # type: ignore[attr-defined]
    text = configure_process_logging(package_levels={"httpx": logging.ERROR})
    assert logging.getLogger("httpx").level == logging.ERROR and clean_logging.level == logging.INFO
    assert text is handler, "the process already had its handler"


def test_the_ceilings_name_the_packages_that_write_per_request():
    assert set(DEPLOYMENT_PACKAGE_LEVELS) == {"cogno_synapse", "cogno_anima", "mcp", "httpx"}


# ── the sinks ────────────────────────────────────────────────────────────────────────────────

def _event(**kw) -> TurnEvent:
    return TurnEvent(tenant_id="acme", session_id=f"web:{PERSON}", identity_id=PERSON, **kw)


def _line(event: TurnEvent) -> str:
    logger = logging.getLogger("test.events.sink")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    logger.addHandler(handler)
    try:
        LoggingMetricsSink(logger, digest=digest).record(event)
    finally:
        logger.removeHandler(handler)
    return _one_line(stream)


def test_the_turns_line_is_exactly_this_and_carries_no_id_in_clear():
    line = _line(_event(route="EGO", stop_reason="completed", total_tokens=42, cost_usd=0.0123,
                        elapsed_ms=12.34, tool_calls=2, tool_failures=1, drift_action="none"))
    assert line == (
        f"event=turn tenant=acme session_sha={digest('web:' + PERSON)} route=EGO "
        "stop_reason=completed ok=True tokens=42 cost_usd=0.0123 elapsed_ms=12.3 cache_hit=False "
        "blocked=False tool_calls=2 tool_failures=1 drift_action=none handoff=False")
    assert PERSON not in line


def test_a_field_that_does_not_apply_is_absent_and_one_that_does_is_there():
    line = _line(_event(ok=False, error="ToolDispatchError", judge_approved=False, judge_attempts=2,
                        exhaustion_outcome="fallback", exhaustion_reason="rejected",
                        source_cited="added", persona_transfer=True, target_persona="p-1",
                        committed=True, unapproved_write=True))
    assert line.endswith(
        "handoff=False judge_approved=False judge_attempts=2 exhaustion_outcome=fallback "
        "exhaustion_reason=rejected source_cited=added persona_transfer=1 target_persona=p-1 "
        "committed=1 unapproved_write=1 error=ToolDispatchError")


def test_the_sink_needs_a_digest_and_has_a_logger_of_its_own(caplog):
    with pytest.raises(TypeError, match="digest"):
        LoggingMetricsSink()                               # type: ignore[call-arg]
    with caplog.at_level(logging.INFO, logger="cogno_observability.events"):
        LoggingMetricsSink(digest=digest).record(_event())
    assert [r.name for r in caplog.records] == ["cogno_observability.events"]


def test_every_sink_satisfies_the_protocol_and_the_default_does_nothing():
    for sink in (NullMetricsSink(), LoggingMetricsSink(digest=digest), FanOutMetricsSink()):
        assert isinstance(sink, MetricsSink)
    assert NullMetricsSink().record(_event()) is None


class _Recording:
    def __init__(self) -> None:
        self.events: "list[TurnEvent]" = []

    def record(self, event: TurnEvent) -> None:
        self.events.append(event)


class _Dead:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def record(self, event: TurnEvent) -> None:
        raise self.exc


def test_a_fan_out_reaches_every_sink_and_then_raises_the_first_failure():
    first, last, event = _Recording(), _Recording(), _event()
    boom = RuntimeError("push failed")
    fan = FanOutMetricsSink(first, _Dead(boom), None, _Dead(ValueError("second")), last)
    assert len(fan.sinks) == 4
    with pytest.raises(RuntimeError) as raised:
        fan.record(event)
    assert raised.value is boom
    assert first.events == last.events == [event]
    FanOutMetricsSink(first).record(event)                 # a healthy fan-out is silent


# ── the event ────────────────────────────────────────────────────────────────────────────────

def test_the_dict_of_an_event_is_the_whole_event():
    event = _event(stages=[StageSample(stage="ner", model="m", tokens_in=5)],
                   tools=[ToolSample("a_tool", ok=False)], nets={"n": 1})
    row = turn_event_dict(event)
    assert row["stages"][0]["tokens_in"] == 5 and row["tools"] == [
        {"tool": "a_tool", "ok": False, "in_catalog": False}]
    assert set(row) == set(TurnEvent.__dataclass_fields__)
    assert json.loads(json.dumps(row)) == row


def test_a_hosts_own_fact_rides_on_a_subclass_through_every_sink():
    """The event names no fact of any product; the mechanism for one is a subclass."""
    @dataclass
    class Event(TurnEvent):
        own_fact: str = ""

    event = Event("acme", "s", route="EGO", own_fact="a-code")
    assert turn_event_dict(event)["own_fact"] == "a-code"
    kept = _Recording()
    FanOutMetricsSink(kept, NullMetricsSink()).record(event)
    assert kept.events == [event]
    assert _line(event) == _line(TurnEvent("acme", "s", route="EGO")), "the line names its own fields"


def test_what_an_early_exit_leaves_unsaid():
    """The defaults are the event of a turn that said nothing else: all of them, by name. A default
    that moves changes what every early exit reports."""
    row = turn_event_dict(TurnEvent("acme", "s"))
    unsaid = {k: v for k, v in row.items() if v not in ("", 0, [], {})}      # 0 == 0.0 == False
    assert unsaid == {"tenant_id": "acme", "session_id": "s", "ok": True, "model_source": "unknown",
                      "judge_approved": None}
    assert {k: v for k, v in vars(StageSample("ner")).items() if v not in ("", 0)} == {
        "stage": "ner", "cost_usd": None, "embedding_cost_usd": None}


def test_two_events_share_no_mutable_default():
    one, other = _event(), _event()
    for name in ("nets", "nets_suppressed", "degraded", "model_escalated", "stages", "tools",
                 "tool_ledger_rows"):
        assert getattr(one, name) is not getattr(other, name), name


def test_an_unmeasured_value_is_not_a_measured_zero():
    event = _event()
    assert event.judge_approved is None and event.model_source == "unknown"
    assert StageSample("ner").cost_usd is None and StageSample("ner").embedding_cost_usd is None


def test_a_tool_sample_has_no_field_that_could_carry_what_anybody_said():
    assert set(ToolSample.__dataclass_fields__) == {"tool", "ok", "in_catalog"}
    assert ToolSample("a_tool").in_catalog is False


def test_every_name_the_module_offers_exists():
    assert [n for n in events.__all__ if not hasattr(events, n)] == []
