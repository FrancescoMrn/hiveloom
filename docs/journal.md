# The run journal, forks, and model swaps

Every run writes one append-only JSONL file into the harness's
`.hiveloom/traces/`. You can check it, read it back turn by turn, and start again
from any model call in it.

```bash
hiveloom trace <run_id>                    # summary and ordered events
hiveloom trace <run_id> --verify           # is the record intact?
hiveloom trace <run_id> --materialize 42   # the exact request sent at event 42
hiveloom fork <run_id> --list              # the model calls you may re-enter
hiveloom fork <run_id> --at 42 --name probe
hiveloom run <harness>/.hiveloom/forks/probe --resume
hiveloom lineage <run_id>                  # parent and forks
```

## What it records

The conversation is written once, message by message. A `model_call` refers to it
instead of copying it, so the file grows with the turns, not with their square.

| Event | Records |
|---|---|
| `run_started` | the full spec, a `path -> sha256` list of every behavior file, which sandbox was used, and `file_sources`: the version of each file that came from [a bucket](http-api.md#files-that-stay-in-your-bucket) |
| `input_filled`, `input_missing` | the fields read from a request in words and who read them (`by`: `model` or `code`); or which were `missing` and the `question` asked |
| `context_append` | one message added to the conversation |
| `context_compaction` | the history was rewritten, with the result |
| `context_system`, `context_tools` | the system prompt or tools, only when they change |
| `model_call` | `{turn, phase, context_head, system_hash, tools_hash, messages_hash}` |
| `tool_call`, `tool_result`, `tool_spilled` | the call, its full result, and what the model did not see |
| `verification_result`, `guardrail_triggered`, `playbook_switch`, `model_swap` | what the runtime decided |
| `provider_egress_redacted`, `provider_egress_blocked`, `tool_egress_blocked`, `network_access_decision` | what was kept from leaving, and who allowed a host |
| `note_written`, `note_deleted`, `memory_proposed` | what the model wrote down or suggested |
| `run_finished` | `output`, `verdicts`, `artifacts`, `model_path`, and the `execution` summary the SDK and CLI return |

From Python, the same code that serves `trace`, `fork` and the workbench:

```python
from hiveloom.logging.journal import read_events, state_at_model_call

events = read_events(".hiveloom/traces/run_abc123.jsonl")
request = state_at_model_call(events, 42).as_request()   # what the provider was sent
```

Fields that are easy to misread:

- `run_finished.kind` is `reply` when a run that was allowed to answer in plain
  words did; no validator judged it. `status: "handed_back"` with `hand_back` means
  the harness gave the task back to the project's router. `missing` names the fields a
  request in words left out; the run ended with a question. None of these counts in a
  rate.
- A `model_call` with `phase: "intake"` [read a request into fields](http-api.md#words-become-fields)
  before the run began. It is paid for like any other and is no turn, and a run cannot
  be forked from it.
- `turns` counts the calls that act, and `loop.max_turns` limits those.
  `compaction_calls` counts summaries made on the side.
- `tool_call.arguments_error` is `invalid_json` or `not_object` when the provider
  sent arguments that could not be read. A valid empty object has no error.
- `context_budget_default` means the harness still uses the default input budget
  while the model has a larger window. Set `context.max_input_tokens` on purpose.

## Checking that it is intact

Each line carries the sha256 of the line before it. `--verify` gives one of three
answers and exits `4` on a break:

- **intact**: every line follows from the one before.
- **BROKEN at line N**: a line was edited, moved or removed.
- **unchained**: written before 1.0, so nobody can tell. That is not the same as
  broken.

Cutting lines off the end is not a break: the start of the log is still valid.

## Levels

| `logging.level` | Records | Can be forked |
|---|---|---|
| `journal` (default) | everything | yes |
| `summary` | events and tool calls, no message bodies | no |

`logging.snapshot_files: true` also stores the text of the behavior files, up to
256 KiB. The old names `full` and `tool_calls_only` still load.

## Redaction and retention

```yaml
logging:
  redact:
    keys: [email, phone, api_key]            # any depth, any case
    paths: ["result.candidates[*].cv_text"]  # relative to the event's payload
    patterns: ["secret-[a-z0-9]+"]
  retention:                                 # off unless you set it
    days: 30
    max_runs: 5000
    max_bytes: 1073741824
```

- Redaction runs before anything is written, streamed or stored in the Hive. A
  plain list of regexes still works.
- With retention set, older journals are deleted after a run. The current one is
  always kept. Do it by hand with `hiveloom traces prune ./h --dry-run --json`,
  then `--yes`.
- Deleting a journal keeps the run's row, verdicts and labels. Trace and fork then
  report it as pruned.
- Age is the file's modification time, so copying a journal restarts its clock.
- Journals are not encrypted at rest.

## Forking a run

A fork starts again from one model call of a finished run, with the same
conversation up to that point and a changed harness. You debug the failure you had
instead of hoping to reproduce it.

```bash
hiveloom fork run_abc123 --list
hiveloom fork run_abc123 --at 42 --name probe
# change the fork with `hiveloom set … --dir ./my-harness/.hiveloom/forks/probe`
hiveloom run ./my-harness/.hiveloom/forks/probe --resume
```

- `--at` must be a model call. Anything else moves back to the previous one, and
  the command says so.
- The fork is the harness **as it ran**: the spec from the journal, and files
  checked against its hashes. `fork.yaml` records the parent, the event and its
  hash.
- `--resume` takes no input, because the conversation is the input.
- A fork lives inside its harness, under `.hiveloom/forks/`. Forking a fork puts
  the new one beside it.
- Stored tool results and notes the conversation still uses come along.

### When a fork is refused

| Situation | Result |
|---|---|
| A behavior file changed since the run | refused, unless you pass `--allow-drift` |
| The hash chain is broken, or the run predates 1.0 | refused |
| The conversation contains `[REDACTED]` | allowed, with a warning: the fork sends the marker, not the value |

A fork built from a trusted folder is trusted. One built from file texts inside a
journal is not, because a journal is a file someone can hand you.

## Changing the model

**Compare two models on the same conversation** by forking twice:

```bash
hiveloom fork run_abc123 --name on-haiku  --model claude-haiku-4-5-20251001
hiveloom fork run_abc123 --name on-sonnet --model claude-sonnet-5
hiveloom lineage run_abc123
```

**Change it during a run** in one of two ways:

- a [playbook](spec.md#playbooks) declares its own `model:`;
- an operator calls `RunControl.switch_model(...)` or
  [`POST …/runs/{run_id}/model`](http-api.md#routes). It takes effect at the next
  turn. From Python, `run_harness(providers={...})` says what it may switch to.

The previous model's private reasoning is dropped at the switch, since only that
model can read it. If the new provider is unknown, the run stays on the model it
had and records `model_swap_failed`.

A run whose model changed did not run the harness as declared. `hiveloom stats`
leaves it out of the version's success rate and reports it under `swapped_runs`.

## Reading runs from the Hive

The Hive is a SQLite index over the journals, at `~/.hiveloom/hive.db`
(`HIVELOOM_DB` moves it).

```python
from hiveloom import Hive

with Hive() as hive:
    hive.search_runs("invoice reconciliation")
    hive.compare_versions("my-harness", "9f2c1a", "c05e8d")
    hive.lineage("run_abc123")
```

`compare_versions` reports `underpowered` when either side has fewer than five
runs.

### Friction is not final failure

A run can succeed after a retry, a tool error or an operator's correction. Those
moments are indexed as friction, with a bounded summary and no message text:

```bash
hiveloom friction list ./h --category output_validation --recovered true --json
hiveloom stats ./h --include-friction --friction-by-component --json
```

### Numeric evaluator signals

An outcome label answers yes or no. A score, such as recall or latency, is a metric
attached to the run:

```bash
hiveloom metrics record ./h --run-id run_abc123 \
  --name recall_at_5 --value 0.4 --direction maximize \
  --unit ratio --source matching_eval_v1 --scope case --json
hiveloom metrics import ./h metrics.ndjson --json
hiveloom metrics list ./h --name recall_at_5 --json
hiveloom metrics schema --json
```

- A metric cannot be changed. Sending the same one again does nothing; reusing its
  `idempotency_key` with other content rejects the whole batch.
- An import checks every row before it writes any.
- Totals never mix names, sources, scopes, units or directions, and always report
  how many values are missing.
