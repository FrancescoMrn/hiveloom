# Local evaluations

Hiveloom eval documents keep dataset and scoring policy outside
`harness.yaml`. A scorer runs only after normal harness verification and sees
the public `RunResult`; its numeric outputs use the same `RunMetric` validation
and Hive ingestion as `hiveloom metrics import`.

## Version one document

```yaml
schema_version: 1
harness: ../matching-harness
extensions:
  - eval_extension.py
dataset:
  loader: matching_cases
  params:
    split: test
  include_expected_in_input: false
scorers:
  - recall_at_k
  - name: ndcg
    params:
      k: 5
repetitions: 3
model_identity: exact
# model_aliases: [canonical-model-id]   # bare model ids, not provider/model
```

Inspect the schema without loading extensions, then validate the complete
local contract:

```bash
hiveloom eval schema --json
hiveloom catalog datasets --json
hiveloom catalog scorers --json
hiveloom eval validate eval.yaml --json
```

Validation resolves the harness, runs the dataset loader, constructs each
scorer, and returns only aggregate receipts: case count and content digests.
It does not print cases or expected values. Dataset loaders and scorers are
code, so eval-local extensions use the same trust gate as harness extensions.

`include_expected_in_input` defaults to false. In that mode the executor sees
only `EvalCase.input`; `expected` remains available to post-verification
scorers. Turning the flag on is an explicit request to add a delimited JSON
copy of expected data to the model input.

## Dataset and scorer extensions

An installed pack or trusted local extension can register both components:

```python
from hiveloom import EvalCase, RunMetric, ScorerOutput


class Cases:
    def load(self):
        return [
            EvalCase(id="case-1", input="Rank the records.", expected={"ids": ["r2"]})
        ]


class RecallAtOne:
    def score(self, context):
        matched = context.expected["ids"][0] in context.run_result.output
        return ScorerOutput(
            metrics=[
                RunMetric(
                    run_id=context.run_result.run_id,
                    name="recall_at_1",
                    value=float(matched),
                    direction="maximize",
                    unit="ratio",
                    source="retrieval_eval_v1",
                    scope="case",
                )
            ]
        )


def hiveloom_extension(hive):
    hive.register_dataset(
        "matching_cases",
        lambda params, ctx: Cases(),
        description="Load local synthetic or private matching cases.",
    )
    hive.register_scorer(
        "recall_at_k",
        lambda params, ctx: RecallAtOne(),
        description="Measure retrieved expected identifiers.",
    )
```

A loader returns `EvalCase` objects or matching dictionaries with unique IDs.
A scorer receives `ScorerContext`: case ID and input, held-out expected data,
case metadata, the public run result, optional verification context, and public
artifacts. It returns `ScorerOutput`, one `RunMetric`, or a list of metrics.

Scorer exceptions do not rewrite the model result. `ScoringResult.run_status`
keeps the harness outcome while each scorer gets its own success/error receipt.
Valid metrics from other scorers can still be ingested. A cell whose run ended
as `error` also records the run's `failure_kind` (`provider_unreachable`,
`provider_error`, `context_overflow`, `policy`, `tool_abort` or `unknown`), so
a report can separate an unreachable server from a run the agent itself failed.

## Run and resume a batch

The native runner executes the case and repetition matrix through the normal
harness runtime, writes each trace below a durable Hiveloom-managed directory,
and checkpoints one atomic manifest:

```bash
hiveloom eval run eval.yaml --model qwen3.5-9b --repetitions 3 \
  --concurrency 2 --json
hiveloom eval status eval_0123456789abcdef --json
hiveloom eval resume eval_0123456789abcdef --json
```

Before the first case, `eval run` probes the provider with up to two real calls, which
may cost money. A wrong model or a missing capability stops the batch there.

### Which model answered

| `model_identity` | Accepts |
|---|---|
| `exact` (default) | only the model id the harness asked for |
| `alias` | also the ids in `model_aliases` |
| `warn` | anything, and records the difference |

Some providers answer an alias with a dated id. Asking Anthropic for
`claude-haiku-4-5` returns `claude-haiku-4-5-20251001`, which `exact` rejects. Name
the id that is served, without the provider in front:

```yaml
model_identity: alias
model_aliases: [claude-haiku-4-5-20251001]
```

### Interrupt and resume

- **Ctrl-C** (or `SIGTERM`, `SIGHUP`) stops the batch with exit `130` and prints the
  `eval resume` command. Cells in flight go back to `pending`, and the interruption
  does not count as a retry. For a long batch, `nohup hiveloom eval run …` outlives
  the terminal.
- **Resume** never runs or scores a finished cell again. It refuses to continue if the
  eval, dataset, scorer, harness, provider adapter or model changed.
- An interrupt before the manifest exists, during the probe or the trust question,
  leaves nothing to resume and says so.

### Retries

`--infrastructure-retries` covers only cells that got no result from the model, such as
an outage. A failed check or a guardrail halt is a result, and is never retried. The
number is a total per cell, from 0 to 20, on top of the first attempt. After fixing an
outage you can raise it, never lower it:

```bash
hiveloom eval resume eval_0123456789abcdef --infrastructure-retries 3 --json
```

### Running cells yourself

`run_eval(..., execute_cell=callback)` takes a complete `RunResult` from your code, for
example from a disposable container. `resume_eval` takes the same callback.

- Each result is saved before it is scored, under
  `~/.hiveloom/evals/<eval_run_id>/results/`, readable only by you and redacted like a
  journal. Resume scores a saved result without running the cell again, so scorers must
  accept redacted values.
- Your callback keeps the files that artifacts point to.
- A saved result that cannot be read is reported as `InvalidCheckpoint`. Restore it
  before resuming that cell.
- Keep the eval folder together with its traces when you move or back up a run.

The manifest holds digests, run ids and states, never case ids or expected values.

## Report and compare

Eval manifests are indexed into the Hive as they change. Reports therefore use
indexed cell receipts and metrics and do not reopen raw traces:

```bash
hiveloom eval report EVAL_RUN_ID --format json
hiveloom eval compare BASELINE_ID CANDIDATE_ID --format markdown
```

JSON is the canonical format. Markdown renders the same calculations. Every
aggregate includes its sample and missing-value counts. Costs are grouped by
`billed`, `estimated`, or `mixed`; a comparison never treats billed and
estimated values as a paired cost delta.

A report also says which model served every cell:

| Field | Holds |
|---|---|
| `effective_models` | every model any cell reported |
| `cell_identities` | per cell: `effective_model`, `call_effective_models` (one per call), `call_count` |
| `cell_identity_missing` | cells that cannot say, with a `reason`: `no_model_calls`, `call_without_effective_model` or `no_effective_model` |
| `cells.identity_missing_count`, `cells.identity_mixed_count` | how many cannot say, and how many used more than one model |

`call_effective_models` and `call_count` are `null` when the executor did not report
them. Do not accept an eval with `identity_missing_count > 0`, or with a model you did
not expect.

Comparisons pair the hashed case identity and repetition before calculating
deltas. Baseline-only and candidate-only cells remain listed instead of being
silently dropped. With multiple repetitions, each numeric metric can also
report mean within-case population standard deviation. Stability is omitted
when no case has at least two observations. Domain-specific stability metrics,
such as Jaccard agreement, remain ordinary scorer outputs.

## Identity and privacy

Every validated eval has four receipts:

- `spec_digest` covers the canonical eval document;
- `dataset_digest` covers the loader implementation and validated cases;
- `scorer_digest` covers scorer references and implementations;
- `eval_id` combines the three.

Only digests and counts are returned by validation. The raw case set and
expected values stay in the evaluator process. Scorers should put aggregates,
bounded diagnostics, and non-sensitive identifiers in their outputs, never CV
text, application rows, or full model/tool payloads.

The checked-in [`ranked-retrieval`](../harnesses/ranked-retrieval/) example is
an offline reference for the complete local contract: synthetic cases,
structured retrieval and answer phases, grounded IDs, Recall@3, nDCG@3, and a
hard hallucination objective. `hiveloom eval validate eval.yaml --approve
--json` validates it without model credentials or network access.
