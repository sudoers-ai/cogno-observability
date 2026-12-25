# Alerts: a condition said out loud, once, to somebody who can act on it

`cogno_observability.alerts` carries what a process knows about its own trouble to a person: a provider
that refuses for money, a public address that stopped answering, a background loop that died. It writes
the alert down first and tries to deliver it second. It never raises into the code that called it.

Every text, name, id, address and switch is passed in. The package reads no environment variable, opens no
database and holds no default recipient.

| Piece | What it is |
| --- | --- |
| `Condition` | one declared condition: what happened, who acts, in which languages, and where it is raised |
| `Alerts` | the one emission point: a latch per condition and company, the sinks, then the deliveries |
| `AlertTexts` | the message a person reads |
| `TelegramAlertDelivery` | one carrier: one bot, one chat |
| `TenantOperatorDelivery` | the person a tenant named, through a `send` the host gives |
| `ConditionDelivery` | an alert through the same delivery the availability notices use |
| `AvailabilityMonitor` | a process that watches itself: targets, readings, incidents, recoveries |

## A token never leaves the object that sends with it

A messenger's bot API takes its token in the URL path, and a URL is copied into log lines, exceptions and
tracebacks.

* The HTTP client's own lines, including the one it writes when a send **works**, are rewritten by a filter
  on each logger in `CLIENT_LOGGERS`: the message, its arguments, the extras, the traceback and the stack.
  The spellings covered are the raw one, percent-encoded once or twice, and the secret half by itself.
* A record that cannot be rewritten becomes a fixed line. The loggers that write compressed HTTP/2 headers
  become that line always: no search finds a path inside them.
* This package's own lines carry a class, a status, a kind and an outcome, nothing else. It never renders an
  exception and never reads the body of an answer.
* `repr`, `str`, `vars`, `pickle` and `copy` of the delivery show neither the token, the chat nor the
  address.
* No `Alert` holds anything shaped like a bot token, whoever built it (`mask_tokens`).

A client the host builds on another library logs under another name: call
`install_token_redaction(token, loggers=(…))` with it.

## What is told, and to whom

* An alert about a company goes to the operator that company named, and to nobody when it named none.
* An alert about the deployment goes to the platform's operator. `broadcast_deployment_alerts=True` sends
  it to every tenant's operator: each customer then learns of a state of the machine.
* A company's name is shown only to that company. An alert about a company whose name is unknown says "this
  company", never its id.
* `detail` is evidence, reduced to the characters of counts and class names, and is never in the message a
  person reads. `verbatim_detail=True` keeps the caller's text in the log and the audit row: only for a host
  whose every caller passes a closed word.
* A delivery counts as accepted only when it answers `True`. Accepted means the carrier took it, not that
  somebody read it.

## The locks

* The deployment's pager needs a transport AND `armed()` answering `True`. Either one alone sends nothing,
  and is said (`build_transport`, `ops_alert_delivery_disabled`).
* `api_base` is an `https` address. `allow_http=True` accepts one without TLS, and the token then crosses the
  network in the clear.
* Waits are finite and above zero. The carrier's own wait is per condition, whatever the company, and starts
  when a page was taken: one that never arrived silences nothing.

## A process that watches itself

A `Reading` is `ok`, `failing` or `insufficient`. An incident opens after `open_after` failing readings in a
row and closes after `close_after` ok ones; **`insufficient` moves nothing**. One incident is one `down`
notice and one `recovered` notice, and the second says how long it lasted.

The key of an incident comes from the stored rows (`Ledger`), so a restart adopts what is open and two
processes say it once. The delivery is the host's: `deliver_one(tenant, day, signal, render=…, facts=…)`
answers an outcome, and `delivering()` answering `True` means a notice may leave.

* When the delivery turns on, one snapshot says what is already wrong, in counts.
* A notice the door did not take is offered again every `retry_s` while it still matters.
* An empty `tenant()` reads nothing and sends nothing.
* A ledger that cannot be read leaves the incident open in memory, and it is written when the ledger
  answers.

The host being down is outside this: a dead process sends nothing. Watch it from another machine.

## Log lines

`LOGGING.md` lists every event. Identifiers appear as the `digest` the host passes, and as `-` without one.
