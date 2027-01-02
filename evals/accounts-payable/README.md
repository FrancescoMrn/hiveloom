# accounts-payable

**Question:** when a small model already gets a task right, is there still a
reason to put rules in code and guardrails around it?

Two everyday tasks, on synthetic data in six languages:

- **invoices**: turn one supplier invoice into one checked record, and approve
  it or put it on hold for one of seven reasons.
- **statements**: reconcile a supplier's statement, about 180 lines, with the
  books, and list every difference.

Each task is built twice, with the same records and the same final check:

| | The model does | Code does |
|---|---|---|
| **Rules in the prompt** | reading, lookups, comparing, sums, deciding | the final check |
| **Rules in code** | reading the document | lookups, comparing, sums, deciding, the final check |

Both versions run in two loops: a plain loop on the Anthropic SDK, about 60
lines in [`run.py`](run.py), and hiveloom. So the effect of moving rules into
code is measured apart from the effect of hiveloom.

Results: [RESULTS.md](RESULTS.md), and [in charts](../../docs/benchmarks.md#current-models).

## What keeps it fair

- Both loops send the same requests: same prompt, tools, effort, limits, output
  schema and cache breakpoints.
- Every run gets its own reference line, so no run reads another run's prompt
  cache for the same document. Without it, whichever loop ran second looked
  cheaper.
- Right answers come from the generator, never from a model. The rules in code
  and the scorer are separate programs.
- The check never sees the right answer. `setup.py` proves that it passes every
  right answer and refuses broken ones.
- Practice runs used the `dev` cases. No prompt changed after the first run on
  the `test` cases.
- An API or connection failure goes to `results/runs/errors.jsonl` and is never
  scored as an answer.

## Run it

```bash
cd evals/accounts-payable
export ANTHROPIC_API_KEY=...
../../.venv/bin/python setup.py      # data, harnesses, self-check; no model calls
../../.venv/bin/python run.py --task invoices --split test --models haiku --reps 3 \
    --arms own,base,own-code,code --cap 5
../../.venv/bin/python run.py --task statements --split long-test --models haiku --reps 3 \
    --limit 30 --arms own,base,own-code,code --cap 5
../../.venv/bin/python score.py --write
```

`--cap` stops the run at that many dollars, counting everything already in
`results/`. A repeated command continues where it stopped.
