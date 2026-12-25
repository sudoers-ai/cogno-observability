# Turn audit: how a turn ended, and whether today is unlike the days before

`cogno_observability.turn_audit` reads the traces a host already stores and answers three questions:

1. **how each turn ended** (`Outcomes`): one word out of ten, read from the trace alone;
2. **what that means over a window** (`Outcomes.indicators`, `report`): rates by contact and day, each
   with its denominator;
3. **whether a day is unlike its baseline** (`AlertRule`): an exact test, with a reason whenever it
   declines to judge.

It calls no model and writes nothing. The host passes the store and the connection; this package opens
neither.

## The ten classes

The rules are tried in this order and the first that matches wins.

| Class | What it means |
| --- | --- |
| `handoff` | the turn went to a person |
| `refused` | the scope guard or the PII guard stopped it |
| `exhausted` | the attempts or the budget ran out |
| `stall` | a net swapped the reply for "say that again" |
| `awaiting_confirmation` | a write waits for a yes |
| `asked` | the turn ended on a question |
| `resolved_write` / `resolved_read` / `resolved_reply` | it wrote, it read, or it answered |
| `undetermined` | none of the above could be read |

`undetermined` is where anything unreadable lands, a rule that raises included. It is never counted as
resolved. A turn is a **task** when its intent asks for something to be done or found out.

## The words are the deployment's

`OutcomeNames` and `AlertNames` hold every word that reaches a document; the defaults are English. A
deployment that already stores documents in its own words passes them, so old and new rows read alike.
Two facts can never share a word: the constructor refuses it.

`TraceMarks` holds what the trace of that deployment looks like: which nets swap a reply, which grounding
result is a stall, the valence of each sentiment, the sections that render a question with options, and
the two floors. `SatisfactionRule` holds how a day's satisfaction is decided and its source words.

## Rates and floors

The unit is the **contact-day**. A day with a turn whose trace recorded no outcome leaves the rate and
enters its bound: `upper_rate` is the best case, `floor_rate` the least the rate can be. Below
`min_contact_days` (or `min_turns`) there is no rate: the value is `None` and the status says
`insufficient`. Zero is a measurement and is never written in its place.

What a person said (a reaction, an answer) and what a model read are different sources, counted apart.

## The daily rule

`AlertRule.evaluate_day(today, baseline, closed=…)` compares a day's counters with the days before it.

| Rule | It fires when |
| --- | --- |
| `binomial_tail` | the chance of this many events, at the baseline's own rate, is under `alpha` |
| `never_seen` | the baseline has none, and today has at least `min_x` |
| `new_net` | a name the baseline never had appears once: a warning, not an alert |
| `cost_per_turn` | the cost of a turn is over `cost_factor` times the baseline's |
| `volume_spike` | the turns are over `spike_factor` times the busiest baseline day |

* the tail is computed in integers and fractions: two machines give the same answer;
* a baseline that is short or thin is `insufficient` with its reason, never `ok`;
* a value that was not measured is listed in `unmeasured`, never read as zero;
* `max_exact_turns` bounds the work of the exact tail, 5000 turns unless the host says otherwise. Above it a
  counter is `unmeasured`. The tail holds the thread that asks, and twice the turns take four times as long.
  `None` removes the bound: the time then grows with whatever number a stored document holds;
* `select_baseline` takes the latest days with turns (`traffic`), or the latest calendar days
  (`calendar`), inside the ceiling the thresholds give.

## Is this the turn's own trace?

A stored trace can be written again after a later turn (a resume, a repair), and it then describes
something other than what the contact read. `PairCheck` admits a pair only when the trace heard the same
message the turn stores AND the row was not rewritten. The witness of the second is the order in which
PostgreSQL wrote the rows (`STAMP_SQL`).

* Without the witness no pair is trusted: each is counted under `no_witness`.
* **`trust_text_alone=True` is dangerous.** It trusts the text alone: a trace written again over a turn with
  the same words ("yes", "ok") is then read as that turn's own, and nothing in the result shows it. It is
  off, nothing but `True` itself turns it on, and it is right only where nothing rewrites a trace.
* `stamps_reader(connect)` takes a function that opens the host's connection. The connection must
  answer that it is read-only, or nothing is read. `verify_read_only=False` skips the question, for a
  connection whose driver cannot answer it.

## Buckets

`bucket_for(classification, table)` files a class from another audit into kept, broken, out of scope or
uncertain, through the table the host passes. A class the table does not know is uncertain: doubt is
never counted as kept.

## What is kept, and for how long

It writes nothing and it deletes nothing. What it returns lasts as long as the caller keeps it.

* **The document of a day** (`day_counters`) and the `report` are counts and rates, with no contact, session
  or turn in them. They can outlive the conversations they were counted from.
* **A classified turn** (`OutcomeTurn`) and the list `PairCheck.refused` name a contact's scope and session,
  and a row of `bucket_rows` carries what was said in the turn. Keep none of them longer than the
  conversations themselves.
* A trace the host has deleted is a turn the audit cannot see: it is counted in `traces_missing`.

## What it does not decide

* which tenant a scope belongs to: `skip_scope(scope)` must answer `False` for a scope to be read;
* which day a turn fell on: `tz` is required, because the day is the contact's;
* what a number is worth: every threshold that judges is required and has no default (`max_exact_turns`,
  which only bounds the work, has one);
* the text of a report: `ceilings`, what each number cannot see, is passed in.
