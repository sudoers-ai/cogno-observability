"""The audit trail: the in-memory store's behaviour, and what a reader may show of a ``detail``."""

from __future__ import annotations

import dataclasses
import json

import pytest

from cogno_observability import AuditEvent, AuditStore, InMemoryAuditStore
from cogno_observability.audit import detail_without


async def _store(*events: AuditEvent) -> InMemoryAuditStore:
    store = InMemoryAuditStore()
    for event in events:
        await store.record(event)
    return store


def test_event_defaults_and_timestamp():
    e = AuditEvent(tenant_id="acme", action="identity.create")
    assert (e.actor, e.target, e.detail, e.id) == ("", "", "", 0)
    assert e.created_at > 0                                # stamped at creation


def test_an_event_is_immutable():
    with pytest.raises(dataclasses.FrozenInstanceError):
        AuditEvent("acme", "a").action = "b"               # type: ignore[misc]


def test_the_in_memory_store_satisfies_the_protocol():
    assert isinstance(InMemoryAuditStore(), AuditStore)
    assert not isinstance(object(), AuditStore)


async def test_record_and_recent_newest_first_with_the_id_the_store_gave():
    store = await _store(AuditEvent("acme", "identity.create", created_at=1.0),
                         AuditEvent("acme", "channel.update", created_at=3.0),
                         AuditEvent("acme", "skill.enable", created_at=2.0))
    assert [(r.action, r.id) for r in await store.recent("acme")] == [
        ("channel.update", 2), ("skill.enable", 3), ("identity.create", 1)]


async def test_two_entries_of_the_same_instant_keep_the_order_of_writing():
    store = await _store(AuditEvent("acme", "first", created_at=5.0),
                         AuditEvent("acme", "second", created_at=5.0))
    assert [r.action for r in await store.recent("acme")] == ["second", "first"]
    assert [r.action for r in await store.recent_all()] == ["second", "first"]


async def test_recent_is_isolated_by_tenant():
    store = await _store(AuditEvent("acme", "a"), AuditEvent("globex", "b"))
    assert [r.tenant_id for r in await store.recent("acme")] == ["acme"]
    assert await store.recent("nobody") == []


async def test_the_page_is_limit_and_offset_in_both_readers():
    store = await _store(*(AuditEvent("acme", f"act{i}", created_at=float(i)) for i in range(10)))
    for read in (lambda **kw: store.recent("acme", **kw), store.recent_all):
        assert [r.action for r in await read(limit=3)] == ["act9", "act8", "act7"]
        assert [r.action for r in await read(limit=2, offset=3)] == ["act6", "act5"]


async def test_a_page_nobody_sized_is_the_newest_hundred():
    store = await _store(*(AuditEvent("acme", f"act{i}", created_at=float(i)) for i in range(103)))
    for rows in (await store.recent("acme"), await store.recent_all()):
        assert (len(rows), rows[0].action, rows[-1].action) == (100, "act102", "act3")


async def test_recent_all_spans_tenants_and_the_counts_do_not_mix_them():
    store = await _store(AuditEvent("acme", "a", created_at=1.0),
                         AuditEvent("globex", "b", created_at=3.0),
                         AuditEvent("acme", "c", created_at=2.0))
    assert [(e.tenant_id, e.action) for e in await store.recent_all()] == [
        ("globex", "b"), ("acme", "c"), ("acme", "a")]
    assert (await store.count("acme"), await store.count("nobody"),
            await store.count_all()) == (2, 0, 3)


HIDDEN = ("words", "words_source")


def test_a_hidden_field_leaves_and_the_rest_stays_in_order():
    detail = json.dumps({"outcome": "sent", "words": "see you on Monday", "to": "José",
                         "words_source": "x"}, ensure_ascii=False)
    shown = detail_without(detail, HIDDEN)
    assert shown == '{"outcome": "sent", "to": "José"}'
    assert "Monday" not in shown


@pytest.mark.parametrize("detail", [
    "", "a bare string", "{'a': 'python repr'}", "[1, 2]", '"words"', "3", '["words"]',
    '{"outcome":"sent",  "n":1}',                     # an object with none of the fields
])
def test_anything_else_comes_back_byte_for_byte(detail):
    assert detail_without(detail, HIDDEN) == detail


def test_nothing_hidden_changes_nothing():
    detail = '{"words":  "kept"}'
    assert detail_without(detail, ()) == detail


def test_a_detail_that_is_not_text_is_returned_as_it_is():
    assert detail_without(None, HIDDEN) is None           # type: ignore[arg-type]
