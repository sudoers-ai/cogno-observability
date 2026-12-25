# The turn graph, in shadow

`cogno_observability.turn_graph` checks a recorded turn against itself. A trace keeps the same run
twice, by two writers: the **decisions** (`guards`, `judge.ledger`, `id`) and the **cost** (one
`stages` entry per model call). From the decisions alone the package walks the pipeline's graph and
says which calls the turn had to make; then it reads the cost and says which calls it made. Where
the two disagree, one of the two records is wrong, or the graph is.

```python
from collections import Counter
from cogno_observability.turn_graph import compare_trace

tokens, unreadable = Counter(), Counter()
for trace in traces:                      # your rows: plain mappings, read by you
    result = compare_trace(trace)
    if result.unreadable:
        unreadable[result.unreadable] += 1
    else:
        tokens.update(result.tokens)
```

It is pure: no store, no network, no clock. It never runs on a live turn, and no module of this
package imports it. A shadow is an independent check only while it is not the path it checks.

## What it reads

| Key | Used for |
| --- | --- |
| `noumeno`, `ner`, `id` | their presence (the turn was perceived); `id.blocked`, `id.route` |
| `superego.blocked` | the scope guard's block, unless the ID had already blocked |
| `ego.held` | a confirmation gate held a call: an EGO attempt with no judge |
| `guards.judge_approved`, `.judge_attempts`, `.committed` | how the correction loop ended |
| `judge.ledger[]` (`attempt`, `approved`) | one EGO and one judge per entry |
| `stages[]` (`stage`, `seq`, `attempt`, `model`) | the observed side, and nothing else is read there |

`graph.py` never names the cost record; a test reads its source to hold that. If one fact came from
there, the two sides would agree by construction.

## What it answers

- **Tokens**, from a closed alphabet: `missing:<node>`, `extra:<node>`, `attempt:<node>`,
  `terminal:<predicted>-><observed>`. Nodes and terminals are the tuples `NODES` and `TERMINALS`, so
  a report never carries a word of what a row said.
- **Undecidable steps**, counted apart. Whether a scope guard is configured is the persona's
  setting and is not in the trace, so a scope guard that did not block is neither a hit nor a miss.
- **`unreadable`**, a reason from `UNREADABLE_REASONS`, when the row cannot be compared: `no_guards`,
  `no_perception`, `no_call_order` (an entry without `seq`) and `multi_run` (the turn was stepped
  twice and the two runs cannot be separated).

Report the unreadable counts beside any agreement rate. A class of turns that only appears among
them has no comparable row, and the rate says nothing about it.

**A shadow that always agrees may be copying.** Before trusting a rate, put a known difference in
the cost record (drop a judge call, repeat an EGO, swap an attempt) and check that it comes out.
`tests/test_turn_graph.py` does that on invented traces.
