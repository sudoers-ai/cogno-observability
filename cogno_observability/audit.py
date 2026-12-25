"""The audit trail: an append-only record of administrative and security actions.

An audit entry is immutable: who did what, to which target, when. The trail is a Protocol port plus
a zero-infrastructure in-memory default; a host injects its own adapter over its own database.
Entries are keyed and queried by ``tenant_id``, newest first.

**What is a host's and not here:** the ACTIONS. Which verbs a product audits, which of them carry a
text somebody wrote, and what a purge leaves in its place are the product's decisions. This module
takes the ``action`` as a string and reads nothing into it.

**What a reader may show is a parameter too.** ``detail`` is free-form and may hold a JSON object
with a field that carries somebody's words. A reader that must not repeat them (one that feeds a
model, for example) passes the names to :func:`detail_without`.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field, replace
from typing import Collection, Protocol, runtime_checkable

__all__ = ["AuditEvent", "AuditStore", "InMemoryAuditStore", "detail_without"]


@dataclass(frozen=True)
class AuditEvent:
    """One immutable audit record.

    ``action`` is the verb (``identity.create``, ``channel.update``, ``skill.enable``); ``actor`` is
    who performed it (an identity or user id), ``target`` what was acted on, and ``detail`` free-form
    context. ``created_at`` is epoch seconds. ``id`` is the sequence the store assigns (0 until
    persisted), so a list can use it as the row key.
    """

    tenant_id: str
    action: str
    actor: str = ""
    target: str = ""
    detail: str = ""
    created_at: float = field(default_factory=time.time)
    id: int = 0


@runtime_checkable
class AuditStore(Protocol):
    """An append-only audit trail per tenant. Async because real adapters do I/O. A reader paginates
    (``limit``/``offset``) and shows a running total, hence ``count``/``count_all``."""

    async def record(self, event: AuditEvent) -> None: ...

    async def recent(self, tenant_id: str, *, limit: int = 100,
                     offset: int = 0) -> list[AuditEvent]:
        """Most-recent-first entries of one tenant (a ``limit``/``offset`` page)."""
        ...

    async def recent_all(self, *, limit: int = 100, offset: int = 0) -> list[AuditEvent]:
        """Most-recent-first entries across ALL tenants (a platform-wide view)."""
        ...

    async def count(self, tenant_id: str) -> int: ...        # total entries of one tenant
    async def count_all(self) -> int: ...                    # total entries, platform-wide


class InMemoryAuditStore:
    """A process-local audit trail, for development and tests. Production injects an adapter."""

    def __init__(self) -> None:
        self._events: list[AuditEvent] = []
        self._seq = 0

    async def record(self, event: AuditEvent) -> None:
        self._seq += 1
        self._events.append(replace(event, id=self._seq))

    async def recent(self, tenant_id: str, *, limit: int = 100,
                     offset: int = 0) -> list[AuditEvent]:
        rows = [e for e in self._events if e.tenant_id == tenant_id]
        rows.sort(key=lambda e: (e.created_at, e.id), reverse=True)
        return rows[offset:offset + limit]

    async def recent_all(self, *, limit: int = 100, offset: int = 0) -> list[AuditEvent]:
        rows = sorted(self._events, key=lambda e: (e.created_at, e.id), reverse=True)
        return rows[offset:offset + limit]

    async def count(self, tenant_id: str) -> int:
        return sum(1 for e in self._events if e.tenant_id == tenant_id)

    async def count_all(self) -> int:
        return len(self._events)


def detail_without(detail: str, hidden: Collection[str]) -> str:
    """``detail`` as a reader that must not repeat some fields may show it: a JSON object minus the
    keys in ``hidden``.

    Anything that is not a JSON object (a bare string, a Python repr) comes back untouched: it cannot
    carry the fields, and rewriting it would be the reader inventing a record. A JSON object with
    none of the fields also comes back byte for byte."""
    try:
        parsed = json.loads(detail)
    except (ValueError, TypeError):
        return detail
    if not isinstance(parsed, dict) or not any(k in parsed for k in hidden):
        return detail
    return json.dumps({k: v for k, v in parsed.items() if k not in hidden}, ensure_ascii=False)
