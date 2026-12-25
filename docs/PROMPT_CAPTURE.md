# Prompt capture around a flagged turn

`cogno_observability.prompt_capture` keeps the `# Context` section of the voice's prompt, redacted,
when a turn carries a flag, together with the same section of the previous turn of that session. It
is for a defect that shows in one turn out of hundreds and never offline: what differs is what the
model read, and a flagged section with no healthy neighbour beside it explains nothing.

**Read this before you turn it on.** A captured section is personal data. Redaction removes the
identifiers the detector has a pattern for, and nothing else: the contact's words, their name, health
information written in prose, a date of birth and a street address stay. What bounds the exposure is
the five rules below, and four of them need the host.

| Rule | Who keeps it |
| --- | --- |
| Only around a flag: an ordinary turn returns `{}` | the module |
| Only for a retention (`CAPTURE_TTL`, seven days): the stamp is in `prompt_context_expires_at` | the module writes the stamp and runs the loop; **the host's statement removes the keys** |
| An erasure reaches it: `PromptKeep.forget_scope(scope)` for memory, the host's own path for the rows | **the host calls both** |
| Never in a log: no line carries the section, nor an exception's message | the module, and `tests/test_prompt_capture.py`; **`on_tick` hands the host the exception, so the host writes its class** |
| Under the contact it came from: `scope` is required, and an empty one keeps nothing | the module; **the host says who the contact is** |

## Wiring

```python
from cogno_anima.security.detector import default_detector
from cogno_anima.stages.superego import SuperegoStage
from cogno_observability.prompt_capture import CAPTURE_KEYS, PromptKeep, capture, sweep_forever

keep = PromptKeep()                       # one per process, bounded

extra = capture(ctx, keep=keep, session_id=session_id, turn_n=turn_n, scope=scope,
                voice_block=SuperegoStage.voice_prompt_block,
                detector=your_rules)      # a function returning objects with .pattern/.pii_type
trace["superego"].update(extra)

async def sweep(conn) -> int:             # your statement: drop CAPTURE_KEYS, never the row
    ...
asyncio.create_task(sweep_forever(open_conn, sweep))
```

- `detector` is called on every capture, so a pattern added to it masks the same day. One more rule
  is local: a Brazilian phone typed with an area code and no punctuation, applied after the
  detector's so its label never replaces a better one.
- `scope` identifies the contact and is a required argument. A session id alone does not identify one (a
  public chat may send its own), so a neighbour is returned only under the scope that wrote it. When
  the contact is not known, pass `""`: the turn gets no neighbour and the session is cleared.
- `open_conn()` returns an async context manager. A coroutine is refused with a `TypeError` before
  the first pass, because retrying a wiring error every hour would hide it.
- `on_tick`, when you pass one, may raise: the loop goes on and writes one line with the class of what
  it raised (`event=prompt_capture_tick_failed`).
- Put the sweep on a task of its own. A retention that only runs when an optional job is enabled is a
  promise that is quietly not kept.
