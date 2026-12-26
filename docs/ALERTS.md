# Alerts: a condition said out loud, once, to somebody who can act on it

`cogno_observability.alerts` carries what a process knows about its own trouble to a person: a provider
that refuses for money, a public address that stopped answering, a background loop that died. It writes
the alert down first and tries to deliver it second. It never raises into the code that called it, and it
holds that code for a bounded time.

Every text, name, id, address and switch is passed in. The package reads no environment variable, opens no
database and holds no default recipient.

| Piece | What it is |
| --- | --- |
| `Condition` | one declared condition: what happened, who acts, in which languages, where it is raised, the words of its evidence, and the remedy of each reason when it has several |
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
* **A token that was cut is covered too**: the bot's id with whatever is left after its colon, and any piece
  of the secret half of eight characters or more. A shorter piece, by itself, is left where it is.
* The token of another bot, on the same loggers, is found by its shape (`mask_tokens`): in a path at any
  length, and elsewhere from sixteen characters after the colon.
* A record that cannot be rewritten becomes a fixed line. The loggers that write compressed HTTP/2 headers
  become that line always: no search finds a path inside them.
* This package's own lines carry no URL and no text of an exception: of an error they have its class and its
  HTTP status. It never reads the body of an answer. What else a line has is in `LOGGING.md`.
* `repr`, `str`, `vars`, `pickle` and `copy` of the delivery show neither the token, the chat nor the
  address.
* No `Alert` holds anything shaped like a bot token in its kind or its evidence, whoever built it.

A client the host builds on another library logs under another name: call
`install_token_redaction(token, loggers=(…))` with it.

## What is told, and to whom

* **An alert is about one company, or about the deployment under the id the host reserved for it**
  (`deployment_id`, readable as `alerts.deployment_id`). An empty or blank id is refused, with a line: read
  as the deployment, it would reach people that company never named.
* An id is written as it was given, in the row and to the store. It is not a secret, and it is not masked
  even when it looks like a token: two companies must not become one.
* An alert about a company goes to the operator that company named, and to nobody when it named none.
* **Nobody to tell is said** (`ops_alert_no_operator`), and so is an alert raised with nothing wired behind it
  (`ops_alert_unheard`). Each is one line with the kind.
* **The kinds nobody declared are one message for a company**, once per `cooldown_s`: they all read the same.
  Each is still written in every sink under its own digest, and each one held is a line with the count
  (`ops_alert_operator_held`). As with the pager, one is held only by a message that was taken.
* An alert about the deployment goes to the platform's operator. `broadcast_deployment_alerts=True` sends
  it to every tenant's operator: each customer then learns of a state of the machine.
* A company's name is shown only to that company. An alert about a company whose name is unknown says "this
  company", never its id.
* **The pager's page stands for every company of its condition, and says so**: "ALERT · one or more companies",
  then what happened and who acts. It names none, and the company that raised it need not be the only one. The
  words are `AlertFrame.companies`: write them in every language of your frames.
* The evidence (`detail`) is never in the message a person reads.
* A delivery counts as accepted only when it answers `True`. Accepted means the carrier took it, not that
  somebody read it.

## A remedy for each reason

One condition may have several causes, and a remedy for each. Declare them in `Condition.by_reason`, and name
the reasons that fired in the evidence, as `error=<reason>` or `error=<reason>,<reason>`:

```python
Condition("export_stopped", detected_at=("worker:export",), words=("files",),
          what={"en": "The nightly export did not run."}, who_acts={"en": "Look at the export's settings."},
          by_reason={"disk_full": {"en": "Free some space on the disk."},
                     "key_expired": {"en": "Save a new key."}})
```

| The evidence | What the message says after what happened |
| --- | --- |
| `error=disk_full files=3` | → Free some space on the disk. |
| `error=key_expired,disk_full` | → Save a new key. → Free some space on the disk. (a line each) |
| `error=disk_full,disk_full` | → Free some space on the disk. (once) |
| `error=other`, `files=3`, or nothing | → Look at the export's settings. |
| `error=other,disk_full` | → Free some space on the disk. |

* The page, the message of the operator and the `ops_alert` line tell the same remedies. The texts are the
  host's, and nothing of the evidence is in them.
* A reason is a declared word, so it need not be repeated in `words`. One that is not written like a word, that
  has no text, or that is called `undeclared` is refused when the condition is built.
* **An alert with a reason that has no remedy still leaves**, and is one line that can be counted:
  `ops_alert_reason_unknown`, with `reason=undeclared`, or `reason=missing` when the evidence named none. It
  tells the remedies of its other reasons, and `who_acts` when none of them has one. One line per alert that
  `Alerts` raised, and none inside the wait.
* The evidence has 200 characters at most, and a list of reasons that does not fit goes whole: the alert then
  reads as one that named none. Keep the names short. `AlertTexts.max_chars` cuts the end of a message, so
  leave room for as many remedies as may be told together.
* **The waits do not know the reason.** The same condition with another reason, for the same company and inside
  `cooldown_s`, is the same alert. The pager's page, which stands for every company, tells the remedy of the
  alert that was taken; one it held for another reason is in its line, in the sinks and in the message of its
  own operator. Where two reasons must never hold each other, declare two conditions.
* A condition without `by_reason` tells `who_acts`, whatever its evidence names.

## What an alert may say it saw

A password, a key and a message somebody wrote have no shape a filter could look for. So the evidence is
not searched: it is rebuilt from what was declared, and the rest is one fixed word, `undeclared`.

```python
Condition("queue_stuck", what=…, who_acts=…, detected_at=("worker:watch",),
          words=("queued", "state", "stalled"))
```

| The caller passes | What reaches the log, the audit row and the notice |
| --- | --- |
| `queued=12 state=stalled` | `queued=12 state=stalled` |
| `queued=12 state=<any other text>` | `queued=12 state=undeclared` |
| a sentence, a key, a password | `undeclared` |
| a telephone number, or a code of four digits and more, however it is spaced | `undeclared` |

* **What is kept**: a declared word, a whole number of at most nine digits **that a declared word names**
  (`name=3`, `word:3`), and `name=value` and `a,b` made of them.
* **A declared name is a promise** that what follows it is a count or a word of yours. Do not pass, under it, a
  field that somebody else fills: `error=<the text of an error>` may be `error=1234`. The readers of this
  package write an error and an axis only when it is one word.
* **A number that nothing names** is kept when it is the only one of the text, has three digits at most and
  nothing beside it was undeclared. Give a number its name: `queued=1200`, not `1200`.
* **Groups of digits beside each other are one number written in pieces**, whatever joins them (a space, a dot,
  a dash, a parenthesis, a comma), and go whole: `queued=12 34` is `queued=undeclared`.
* `Condition.words` declares the vocabulary of an alert, and `Target.words` what a reading adds to the
  words of the readers here (`READING_WORDS`). `CountedNotice(words=…)` declares the names of its errors.
* **A name nobody declared** (the kind of an alert, the subject of a reading, a target) is written as
  `undeclared_` and eight digits of its SHA-256. The alert still leaves, two of them stay two, and whoever
  wrote the code can tell which it is. Declare the subjects of a target in `Target.subjects`.
* **What is neither text nor a whole number is `undeclared`.** Its type is read first and nothing is asked of the
  object, so one that raises when it is compared or written costs its evidence, and not the alert.
* An `Alert` built by hand is reduced too: it takes the condition's `words`.

**`verbatim_detail=True` is dangerous.** It keeps the caller's text, whatever it holds, in the log and in the
audit trail; only a bot token and the line breaks are taken out. It is off, nothing but `True` itself turns
it on, and it is right only where every caller already passes a closed word.

## What a broken destination costs

`Alerts.raise_alert` is called from work that is already in trouble, so what hangs or breaks behind it is
never that work's problem.

* **Every destination has its own time and its own ending.** The sinks are written together, then the pager
  and the operator are told together. One that hangs is told to stop when its time is over and is named in a
  line with `TimeoutError`; one that raises is named with its class. The others have already been served.
* **`within_s` is the most the caller waits**, whatever hangs: half for the sinks, half for the two
  deliveries. It is 10 seconds unless the host says otherwise. A page the carrier would have taken later than
  that counts as not taken.
* **A caller that is cancelled loses its wait, and not the alert.** Its cancellation reaches it at once, and the
  alert goes on in a task of its own, within the same `within_s`: it is written, told, and counted by
  `on_undelivered` when nobody took it. Only the end of the event loop cuts it, and that is a line,
  `ops_alert_failed` with `CancelledError`. On the way down, wait for the work that raises alerts before you
  close what they are sent through.
* `TenantOperatorDelivery` tells several operators at the same time, each within its own `within_s`: a channel
  that hangs is that operator's `failed`, with its line and its row.
* **A page has `timeout_s` in all**, whatever budgets the HTTP client keeps, and the language of its reader a
  quarter of that. Keep it at half of the pager's share or less (a quarter of `within_s`): when the first page
  hangs, whoever waited for it then has time for a whole one. A page whose answer never came may have been
  taken, and the next is sent: read twice is better than not at all.
* **When no page of a condition was taken, `on_undelivered(alert, how_many)` is called once**, with how many
  alerts of it were out at that moment. One taken page says it for all of them, and nothing is called. One the
  pager held, because a page had said it before, is not a failure: `deliver` answers `HELD` for it.
* A switch (`armed`) that raises is read as off, and a hook that raises is a line. Neither keeps the operator
  from being told. Both are called and never awaited, so one declared `async def` is a `TypeError` when `Alerts`
  is built. A `lambda` that calls an `async` function cannot be seen there: start its task yourself.

A destination that blocks the event loop itself (a synchronous call that waits) is outside this: nothing that
runs on the loop can end it.

## The locks

* The deployment's pager needs a transport AND `armed()` answering `True`. Either one alone sends nothing,
  and is said (`build_transport`, `ops_alert_delivery_disabled`).
* `api_base` is an `https` address. `allow_http=True` accepts one without TLS, and the token then crosses the
  network in the clear.
* Waits are finite and above zero. The carrier's own wait is per condition, whatever the company, and counts
  from when the carrier took a page. The kinds no table declares are one condition.
* **Fifty companies that lose one provider at the same moment are one page, and it is one that was TAKEN.**
  While a page is on its way the others of its condition wait to learn how it ended: taken, and they are held;
  refused, failed or cut short, and the next of them is sent, until one is taken or each has tried.
* **What a page holds is a line, never a silence**: `ops_alert_delivery_held`, one for each alert, with the kind,
  the company as `digest` answers it and how many were held since the start. The key of the wait has no company
  on purpose. Two companies that fail all day are one page per wait, always raised by the first of them, and the
  second is in the lines, in the sinks and in the messages of its own operator.
* **The companies are one group and the deployment is another.** One page of a company and one of the
  deployment's own are two, for the same condition and at the same moment: they are two facts.

## A process that watches itself

A `Reading` is `ok`, `failing` or `insufficient`. An incident opens after `open_after` failing readings in a
row and closes after `close_after` ok ones; **`insufficient` moves nothing**. One incident is one `down`
notice and one `recovered` notice, and the second says how long it lasted.

The key of an incident comes from the stored rows (`Ledger`), so a restart adopts what is open and two
processes say it once. The delivery is the host's: `deliver_one(tenant, day, signal, render=…, facts=…)`
answers an outcome, and `delivering()` answering `True` means a notice may leave.

* **Nothing it asks can stop it.** Each source, each read of the rows, each language and each notice has
  `timeout_s`, 3 seconds unless the host says otherwise; a pass takes at most the sum of them, and the loop
  goes on. A source that hangs or raises is one line, `availability_source_failed`, with the class of its error.
* **What such a source speaks for is `unmeasured` until it answers again**, in `reading_state`, in `summary` and
  in the `unmeasured` list of `snapshot_facts`: never the last thing it said, which may have been `ok`. It opens
  nothing and closes nothing, like `insufficient`, which is a source that answered that it has no data. A health
  route that shows a target reads both words as "not known".
* A notice cut short is `unrecorded`, and is offered again under the same key. Give `timeout_s` more than the
  delivery's own steps need, and let the delivery's claim on that key answer for a notice that had left.
* When the delivery turns on, one snapshot says what is already wrong, in counts.
* A notice the door did not take is offered again every `retry_s` while it still matters.
* An empty `tenant()` reads nothing and sends nothing.
* A ledger that cannot be read leaves the incident open in memory, and it is written when the ledger
  answers.

The host being down is outside this: a dead process sends nothing. Watch it from another machine.

## What is kept, and for how long

This package deletes nothing, so nothing it hands over expires by itself. The retention is the host's.

* **The audit rows** (`AuditAlertSink`, and the `audit` of `TenantOperatorDelivery`) name a company and, for a
  message that was sent, its operator, who is a person. Decide how long they stay, and delete them there.
* **The rows of the notices** are the ledger of the incidents. The monitor reads back `lookback_days`, so keep
  them at least that long. A process that starts when the row of an open incident is gone, or is older than
  that, does not know of it: what is still failing is told again as a new incident, and what has recovered is
  never said to have ended.
* **In memory** an alert leaves its kind and its company in the latch until the first alert raised after
  `cooldown_s`, and the pager keeps one moment per condition. Neither is written anywhere.
* **With `verbatim_detail=True`** the text of the caller lasts as long as the log and the audit trail do.

## Log lines

`LOGGING.md` lists every event. Identifiers appear as the `digest` the host passes, and as `-` without one.
