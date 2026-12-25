"""Offline audits over the persisted turn history. Read-only by construction: nothing here writes to a
store, and nothing here opens a connection.

* :mod:`~cogno_observability.turn_audit.outcomes`: how each turn ended, and the contact-day indicators;
* :mod:`~cogno_observability.turn_audit.alerts`: what one day counts, and whether that is an alert
  against the days before it;
* :mod:`~cogno_observability.turn_audit.pairing`: is this trace really this turn's?
* :mod:`~cogno_observability.turn_audit.buckets`: an auditor's classes as four buckets;
* :mod:`~cogno_observability.turn_audit.outcomes_read` and :mod:`~cogno_observability.turn_audit.reader`:
  the reads, over the caller's store and the caller's read-only connection;
* :mod:`~cogno_observability.turn_audit.names`: every word the documents carry.

The package root does not import this one: nothing on a turn's path may bring it in. The documentation
is ``docs/TURN_AUDIT.md``.
"""

from cogno_observability.turn_audit.alerts import AlertRule, AlertThresholds
from cogno_observability.turn_audit.names import AlertNames, OutcomeNames
from cogno_observability.turn_audit.outcomes import (ChoiceSection, Outcomes, OutcomeTurn,
                                                     SatisfactionRule, SourceMarks, TraceMarks)
from cogno_observability.turn_audit.outcomes_read import collect, report
from cogno_observability.turn_audit.pairing import PairCheck
from cogno_observability.turn_audit.reader import stamps_reader

__all__ = ["AlertNames", "AlertRule", "AlertThresholds", "ChoiceSection", "OutcomeNames",
           "OutcomeTurn", "Outcomes", "PairCheck", "SatisfactionRule", "SourceMarks", "TraceMarks",
           "collect", "report", "stamps_reader"]
