"""Alerts that leave the machine: a condition said out loud, once, to somebody who can act on it.

* :mod:`~cogno_observability.alerts.conditions`: the declared conditions, the latch, the one emission
  point, and the message a person reads;
* :mod:`~cogno_observability.alerts.telegram`: a carrier over a messenger's bot API;
* :mod:`~cogno_observability.alerts.operator`: the person a tenant named, over the tenant's channel;
* :mod:`~cogno_observability.alerts.availability`: a process that watches itself, with
  :mod:`~cogno_observability.alerts.targets` and :mod:`~cogno_observability.alerts.ledger`;
* :mod:`~cogno_observability.alerts.grouped`: many alerts that say one thing are one message, and it is one
  that was taken;
* :mod:`~cogno_observability.alerts.redaction`: how a bot token stays out of all of it.

No text, no name, no id and no switch is decided here: each is passed in. See ``docs/ALERTS.md``."""

from cogno_observability.alerts.availability import (AvailabilityMonitor, CountedNotice, NoticeFrame,
                                                     NoticeTexts, run_forever)
from cogno_observability.alerts.conditions import (Alert, AlertDelivery, AlertFrame, Alerts, AlertSink,
                                                   AlertTexts, AuditAlertSink, Condition,
                                                   LoggingAlertSink, build_transport, raise_if_wired)
from cogno_observability.alerts.grouped import HELD
from cogno_observability.alerts.ledger import Ledger
from cogno_observability.alerts.operator import (ConditionDelivery, TenantDirectory,
                                                 TenantOperatorDelivery)
from cogno_observability.alerts.redaction import install_token_redaction, mask_tokens
from cogno_observability.alerts.targets import Reading, Target, declare
from cogno_observability.alerts.telegram import TelegramAlertDelivery, configured_transport

__all__ = ["Alert", "AlertDelivery", "AlertFrame", "AlertSink", "AlertTexts", "Alerts",
           "AuditAlertSink", "AvailabilityMonitor", "Condition", "ConditionDelivery", "CountedNotice",
           "HELD", "Ledger", "LoggingAlertSink", "NoticeFrame", "NoticeTexts", "Reading", "Target",
           "TelegramAlertDelivery", "TenantDirectory", "TenantOperatorDelivery", "build_transport",
           "configured_transport", "declare", "install_token_redaction", "mask_tokens",
           "raise_if_wired", "run_forever"]
