"""One carrier: an alert to one chat, over a messenger's bot API.

:meth:`TelegramAlertDelivery.deliver` answers whether the CARRIER took the message, never whether a
person read it. It never raises: every caller is a failure handler.

**The credentials are the deployment's, passed in.** Not a tenant's channel: a customer that rotates
its token would turn off the box's alerting without knowing, and an alert that a channel failed must not
travel over that channel.

**The token is in the URL.** See :mod:`~cogno_observability.alerts.redaction` for the four doors it is
held at. A line of this module carries the class of an exception and an HTTP status, nothing else, and
the BODY of an answer is never read: a provider's free text lives there.

**The throttle is per CONDITION, and it holds nothing before a page was TAKEN.** Ten tenants that lose
one provider in one minute are ten audit rows and one page. While a page is on its way the others of its
condition wait to learn how it ended; when it was not taken, for whatever reason, the next of them is sent
(:mod:`~cogno_observability.alerts.grouped`). The companies are one group and the deployment another: the
page of a company does not hold the deployment's own. That page reads "one or more companies", because the
company that raised it need not be the only one, and each alert it held is a line. The kinds no table
declares are one: their message is the same one.

**A page has ``timeout_s`` and no more**, whatever the client does. One whose answer never came may have
been taken all the same, and the next is sent: read twice is better than not at all.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urlsplit

from cogno_observability.access_log import Digest
from cogno_observability.alerts.bounded import attempt, within
from cogno_observability.alerts.conditions import Alert, AlertTexts, positive_seconds, shown
from cogno_observability.alerts.grouped import HELD, OneOfMany
from cogno_observability.alerts.redaction import (MASK, Secret, checked_token, install_token_redaction,
                                                  mask_tokens, redact)
from cogno_observability.exc_log import error_class, http_status

__all__ = ["DEFAULT_API_BASE", "TelegramAlertDelivery", "configured_transport"]

log = logging.getLogger(__name__)

DEFAULT_API_BASE = "https://api.telegram.org"
#: How long an alert waits for the pages before its own, in lengths of one page.
_PATIENCE = 3


def _checked_base(api_base: str, allow_http: bool) -> str:
    try:
        parts = urlsplit(api_base)
        fine = (parts.scheme == "https" or (parts.scheme == "http" and allow_http is True)) and bool(
            parts.hostname) and not (parts.query or parts.fragment or "@" in parts.netloc)
    except ValueError:
        fine = False
    if not fine:
        raise ValueError("api_base: an https address, with no user, query or fragment (http only with "
                         "allow_http=True)")
    return api_base.rstrip("/")


class TelegramAlertDelivery:
    """An :class:`~cogno_observability.alerts.conditions.AlertDelivery` over one bot and one chat, at
    most once per condition per ``cooldown_s``.

    * ``client_factory(timeout=…)`` answers an async context manager over a client with
      ``request(method, url, json=…)``: the deployment's own client, with its own budgets;
    * ``language_of()`` answers the language of whoever reads this chat; without it, or when it fails,
      the texts' default. A page never fails for want of a language, so the answer has a quarter of
      ``timeout_s``;
    * ``digest(id)`` is how a line about an alert that was held shows its company, ``-`` without one;
    * ``allow_http=True`` accepts an address without TLS, and the token then crosses the network in the
      clear: for a bot API server on the same machine."""

    def __init__(self, texts: AlertTexts, *, token: str, chat_id: str,
                 client_factory: "Callable[..., Any]", cooldown_s: float, timeout_s: float,
                 api_base: str = DEFAULT_API_BASE, allow_http: bool = False,
                 language_of: "Optional[Callable[[], Awaitable[str]]]" = None,
                 now: "Optional[Callable[[], float]]" = None, marker: str = MASK,
                 digest: "Optional[Digest]" = None) -> None:
        if not str(chat_id or "").strip():
            raise ValueError("a transport with no chat would fail on its first alert, at the worst "
                             "moment")
        self._token = Secret(checked_token(token))
        self._chat = Secret(str(chat_id))
        self._api = Secret(_checked_base(api_base, allow_http))
        self._texts = texts
        self._client_factory = client_factory
        self._timeout = positive_seconds("timeout_s", timeout_s)
        self._language_of, self._digest = language_of, digest
        self._pages = OneOfMany(positive_seconds("cooldown_s", cooldown_s), _PATIENCE * self._timeout, now)
        install_token_redaction(token, marker=marker)

    def __repr__(self) -> str:
        return f"<{type(self).__name__}>"

    @property
    def suppressed(self) -> int:
        """How many alerts the throttle held: another page had said it."""
        return self._pages.held

    async def _language(self) -> str:
        if self._language_of is None:
            return ""
        found, _ = await attempt(self._language_of, self._timeout / 4)
        try:
            return str(found or "")
        except Exception:  # noqa: BLE001 — see the class docstring
            return ""

    async def deliver(self, alert: Alert) -> int:
        """Was it accepted by the carrier? ``False`` is a page the carrier refused, or a call that failed.
        :data:`~cogno_observability.alerts.grouped.HELD`, which is false too, is one that another page had
        said: it is not lost, there is nothing to send again, and it is a line with how many there were."""
        try:
            answer = await self._pages.send(self._texts.group_of(alert), lambda: self._page(alert))
            if answer is HELD:
                log.warning("event=ops_alert_delivery_held kind=%s tenant=%s held=%s — another page had said it",
                            self._texts.kind_of(alert), shown(self._digest, alert.tenant_id), self._pages.held)
            return answer
        except Exception as exc:  # noqa: BLE001 — an alert is never a second outage
            log.warning("event=ops_alert_delivery_failed kind=%s error=%s status=%s",
                        self._texts.kind_of(alert), error_class(exc), http_status(exc))
            return False

    async def _page(self, alert: Alert) -> bool:
        async def said() -> "tuple[bool, int]":
            return await self._post(self._texts.render(alert, await self._language(), shared=True))
        accepted, status = await within(said, self._timeout)
        if not accepted:
            log.warning("event=ops_alert_delivery_refused kind=%s status=%s", self._texts.kind_of(alert),
                        status)
        return bool(accepted)

    async def send_notice(self, text: str) -> bool:
        """Carry ONE notice the caller composed, not throttled: each is another fact. The caller answers
        for what the text says; this bot's token, whole or cut, and anything shaped like one are taken
        out of it."""
        try:
            clean = redact(mask_tokens(text), self._token.reveal())
            accepted, status = await within(lambda: self._post(clean[:self._texts.max_chars]),
                                            self._timeout)
            if not accepted:
                log.warning("event=ops_notice_refused status=%s", status)
            return bool(accepted)
        except Exception as exc:  # noqa: BLE001 — a notice is never a second outage
            log.warning("event=ops_notice_failed error=%s status=%s", error_class(exc),
                        http_status(exc))
            return False

    async def _post(self, text: str) -> "tuple[bool, int]":
        """``(accepted, status)``. Accepted is a 2xx, and a status that is not a number is none."""
        async with self._client_factory(timeout=self._timeout) as client:
            answer = await client.request(
                "POST", f"{self._api.reveal()}/bot{self._token.reveal()}/sendMessage",
                json={"chat_id": self._chat.reveal(), "text": text})
        status = getattr(answer, "status_code", 0)
        if isinstance(status, bool) or not isinstance(status, int):
            status = 0
        return 200 <= status < 300, int(status)


def configured_transport(texts: AlertTexts, *, token: Any, chat_id: Any,
                         **settings: Any) -> "Optional[TelegramAlertDelivery]":
    """The transport for two settings a deployment may not have, or ``None``. Neither set is a box that
    alerts inward, and is silent. One of the two is somebody who believes they configured a pager, and
    is said, without either value."""
    token, chat_id = str(token or "").strip(), str(chat_id or "").strip()
    if not token and not chat_id:
        return None
    if not token or not chat_id:
        log.warning("event=ops_alert_transport_half_configured missing=%s — the outward alert is NOT "
                    "wired: it needs both", "token" if not token else "chat")
        return None
    return TelegramAlertDelivery(texts, token=token, chat_id=chat_id, **settings)
