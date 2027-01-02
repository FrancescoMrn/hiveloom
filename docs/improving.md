# Improving a harness

A harness changes because its runs said something. Every way of improving one
follows the same steps:

1. **Locate** where the runs go wrong. Free: it is counting.
2. **Propose** one small change aimed at that place. One strong-model step.
3. **Check** the change against the rules in code, then apply it.
4. **Measure** whether the runs that follow got better. Free.

| You want to | Use | Who decides |
|---|---|---|
| Fix a harness by hand, one change at a time | [`signal`](#locate-hiveloom-signal), [`evolve`](#propose-hiveloom-evolve), [`assess`](#assess-did-it-help) | you |
| Queue changes and review them later | [`evolve --propose`](#the-review-queue) | you |
| Keep only changes an eval confirms | [`evolve --experiment`](#measure-on-an-eval-evolve---experiment) | the eval |
| Leave it running for an hour within a budget | [`evolve --research`](research.md) | an engine measures, you apply |
| Let real use improve it from now on | [autopilot](#autopilot) | the mode you choose |

What no change can ever touch is listed in
[What evolution can never change](task-confinement.md#what-evolution-can-never-change).

The [signal-lab](../tests/fixtures/harnesses/signal-lab) fixture walks the
manual loop offline, with no API key.

## Locate: `hiveloom signal`

```bash
hiveloom signal ./h            # table
hiveloom signal ./h --json     # the same map evolution receives
```

Each recorded run is indexed with yes/no **features**: what it did or met, never
how it ended.

| Family | Example |
|---|---|
| `tool`, `tool_error`, `spilled` | `tool_error:http_get` |
| `step`, `step_violation`, `playbook` | `step_violation:read` |
| `memory`, `notes` | `memory:iso-dates` |
| `model`, `input` | `input:long` (short < 400 characters, medium < 2,000) |
| `friction` | `friction:tool_error@http_get` |

For the current version of the harness, the map reports:

- **`signals`**: how often runs fail with and without each feature, with Fisher's
  exact p-value and a Benjamini-Hochberg q-value. `risk` is more common in
  failures, `protective` in successes. Each names its `levers` (the spec paths
  that could change it) and whether evolution may use them (`addressable`).
- **Mechanisms**: friction counted per category and component. A small sample can
  show a mechanism falling long before it can show a better success rate.
- **Loss classes**: each failed run is charged to `provider`, `guardrail`,
  `limits`, `process`, `tooling`, `content` or `other`. `content` means the run
  finished and was wrong, which no plumbing change reaches.
- **Quality**: the success rate with its 95% interval, and the smallest change
  this many runs could detect.

Read `verdict` first:

| `verdict` | Meaning | Do |
|---|---|---|
| `actionable` | a signal survives correction (q ≤ 0.1) | aim at it |
| `suggestive` | p ≤ 0.1, but it does not survive correction | aim at it, and expect to need more runs |
| `diffuse` | nothing separates the failures | look at content, not plumbing |
| `underpowered` | fewer than two failing or two passing runs | run more |
| `no_failures`, `no_runs` | as named | nothing to fix yet |

A run labelled `hiveloom outcome <run_id> failure` counts as a failure even when
its validators passed. Runs indexed before features existed are reported as
`unindexed_runs`; ingesting their traces again includes them.

## Propose: `hiveloom evolve`

```bash
hiveloom evolve ./h                    # propose, show, ask, apply
hiveloom evolve ./h --yes --json       # apply YAML changes; code still needs approval
hiveloom evolve ./h --propose --json   # queue it for review instead
hiveloom evolve ./h --note "Formatting passes; look at retrieval coverage"
```

- It reads only runs of the **current** version. After a change there is nothing
  to evolve until the harness has run again.
- Every proposal names its **target** and the direction it expects:

  ```json
  "target": {"signal": "tool_error:http_get", "expect": "decrease", "by": 0.4,
             "rationale": "in 7/9 failures vs 1/11 successes"}
  ```

  `signal` is a feature, a mechanism, `status:<status>`, `success_rate`, or
  `metric:<objective>`. That prediction is what `assess` checks.
- A malformed proposal gets feedback, up to three model calls in total.
- The proposer sees the last 12 attempts with their verdicts, so it does not
  suggest a refuted change again.
- An applied change bumps `# evolved: N` and gets its own version hash. Undo it
  by reverting the folder in git.
- `--note` adds what you noticed, even when every run passes. It cannot override
  a frozen field.

### Metric objectives

A scorer's numbers can steer evolution. You set them, and evolution can never
rewrite its own scorecard:

```bash
hiveloom set evolution.objectives '[
  {"metric":"recall_at_5","direction":"maximize","unit":"ratio"},
  {"metric":"hallucination_rate","direction":"minimize","ceiling":0}
]' --dir ./h --json
```

`source`, `scope` and `unit` narrow the series. A `floor` or `ceiling` is a hard
limit: a lower cost never makes up for breaking it. Missing values stay missing.

### Journal excerpts

The proposer normally sees summaries, not your data. To let it read a few events
around each incident:

```bash
hiveloom set evolution.trace_excerpts.enabled true --dir ./h --json
```

Defaults: 5 incidents, 2 events before and after, 2,048 bytes per event, 32,768
bytes and 8,192 tokens in all. `logging.redact` runs again before anything is cut
or counted. A missing journal falls back to its summary, and the queued proposal
keeps a digest, never the events.

## The review queue

```bash
hiveloom proposals list ./h --json
hiveloom proposals show ./h <id> --json       # rationale, diff, gate result
hiveloom proposals apply ./h <id> --yes --json
hiveloom proposals reject ./h <id> --reason "not worth it"
```

- `--yes` covers YAML only. Code needs `--approve-code PATH`, a playbook prompt
  needs `--approve-prose PATH`, and neither implies the other.
- `apply --json` without `--yes` exits `3` and leaves the proposal pending.
- The same failure state never pays for a second proposal: you get the pending
  one back.
- A proposal drafted against an older version is refused with *harness has
  changed — regenerate*. Adding a lesson to memory is the exception.
- `trigger` says who queued it: `manual` (`--propose`), `auto` (a failing run),
  `executor` (`propose_memory`), `reflect`, `fork` or `research`.

### Draft after a failing run

```yaml
evolution:
  auto_propose:
    enabled: true          # off by default
    min_failures: 5        # failures of this version since the last draft
    cooldown_hours: 24.0
    friction_trigger:      # optional: also draft after successful runs
      category: tool_error
      min_events: 5
```

The check runs at the end of `hiveloom run`, and a qualifying run pays for one
strong-model call. It only drafts: applying still takes `proposals apply`. To
keep that time out of your runs, leave it off and schedule
`hiveloom evolve <dir> --propose` instead.

## Assess: did it help?

```bash
hiveloom assess ./h --json      # --min-runs 5 by default
```

It compares the runs before and after each applied change on the target the
proposal named, with the success rate as a guard. Runs of the same eval cases are
compared pair by pair, which settles much more with fewer runs.

| Verdict | Meaning |
|---|---|
| `pending` | too few runs of the new version |
| `confirmed` | the target moved as predicted (p < 0.05) and success did not fall |
| `regressed` | the success rate fell significantly |
| `refuted` | the target moved the other way, or a stated `by` should have shown and did not |
| `inconclusive` | no significant change; it says how many runs would settle it |

`hiveloom stats ./h --json` gives success, cost and turns per version.

## Measure on an eval: `evolve --experiment`

```bash
hiveloom evolve ./h --experiment eval.yaml --yes --rounds 3 --json
```

Each round measures the current version, asks for one aimed change, applies it,
runs the same eval again, and compares case by case. A `confirmed` change stays.
Anything else is reverted byte for byte.

- `--yes` is required, because it applies and reverts on its own. Code changes
  are never applied here.
- `--keep-inconclusive` keeps what the eval could not decide.
  `--remeasure-baseline` runs the baseline again every round.
- A round costs up to three strong-model calls and one or two eval runs.
- Six cases that all improve are the smallest sample that can confirm anything
  (p = 0.03).

To run rounds unattended, with a budget and sealed cases, use
[`evolve --research`](research.md).

## Lessons in memory

A lesson that every future run needs belongs in [memory](spec.md#memory), not in
a longer prompt. Three sources queue one, and all three wait for
`proposals apply`:

| Source | How |
|---|---|
| Evolution | a change at the path `memory.entries.+` |
| The running model | the opt-in [`propose_memory`](spec.md#letting-the-executor-propose-a-lesson) tool |
| Reflection after a run | `evolution.reflect`, below |

`+` appends when the proposal is applied, so several lessons from one run all
apply, even after the harness moved on. Before you apply one, ask:

- Is it true of every future run, or only of these failures?
- Should a validator check it instead? Memory advises the model; it does not
  check its work.
- Is it worth its tokens on every call?

`hiveloom memory list|show|add|forget` curates what is stored.

### Reflection

```yaml
evolution:
  reflect: {enabled: true, on: failure, max_lessons: 1, cooldown_minutes: 30}
```

After a failed run, a strong model reads that run's redacted task, output,
feedback and friction, and drafts at most `max_lessons`. Eval runs never reflect.

## Autopilot

Autopilot runs the whole loop from real use: runs become test cases, a research
cycle looks for improvements in the background, and a tested change goes live or
waits for you.

### Bootstrap a self-improving harness

```bash
hiveloom bootstrap "Normalize messy invoice emails into canonical JSON" \
  -o ./invoice-normalizer \
  --example "INV #1042 from Acme Corp — total EUR 1.250,00 due 15/01/2027" \
  --mode auto_confirmed --budget 10.0 --cycle-budget 1.0 --json
```

A builder agent creates the harness, its validators, any
[confined Python helpers](#confined-python-helpers) it needs, and a first set of
test cases. Stubs (`TODO`, `NotImplementedError`) are refused. The SDK equivalent
is `hiveloom.bootstrap_harness(task, output_dir, autopilot_mode=...)`.

For a harness you already have, use `hiveloom set evolution.autopilot.…`.

### Choose a mode

| `mode` | A tested improvement |
|---|---|
| `manual` | waits in `hiveloom proposals list` |
| `auto_declarative` | goes live, unless it changes helper code |
| `auto_confirmed` | goes live, confined helpers included |

### What it learns from

Every run of the harness, except eval runs, research runs and fork replays, is
read once and kept under `.hiveloom/autopilot/`:

| File | Holds |
|---|---|
| `contract.yaml` | optional checks: `contains`, `not_contains`, `exact`, `regex`, `json_field`, `json_present` |
| `dataset/working.jsonl` | cases to improve on: failed runs, runs that recovered from an error or a rejected answer, `outcome failure` labels |
| `dataset/regression.jsonl` | **sealed** cases that only confirm: `outcome success` labels, the first four clean successes, and working cases that graduated after a promotion |
| `replay.jsonl` | redacted tool results, so a cycle repeats no side effect |

- **Say what the right answer was** and it becomes the case's expected value:
  `hiveloom outcome <run_id> failure --corrected-output '{…}'`, or
  [`POST …/outcomes`](http-api.md#outcomes-and-corrections).
- Everything stored passes through `logging.redact` and credential scrubbing.
- A working case too similar to a sealed one (similarity ≥ 0.8) is refused.
- A run that read uploaded files is not kept, because it cannot be replayed.
- [Replies in plain words](http-api.md#results-and-replies), tasks a harness handed
  back and runs that asked for a [missing field](http-api.md#words-become-fields) are
  not kept and count in no rate: nothing judged them.
- A request in words is kept as its fields, so a replay starts from the same input.

### When a cycle starts

Once per `cooldown_minutes` (15), with at least two working cases and budget left,
a cycle starts after `min_failures` (2) failures, `min_friction_events` (4)
friction events, or `min_runs` (8) runs with any failure or friction among them.
A cycle spends at most `max_usd_per_cycle` ($1), and all cycles together at most
`max_total_usd` ($10).

### Promotion and rollback

A change goes live only when all of these hold:

1. It was kept on the working cases.
2. No sealed case got worse, and the sealed success rate did not fall.
3. It touched no [frozen field](task-confinement.md#what-evolution-can-never-change),
   and not `verify.validators`.
4. A snapshot of the previous version was saved.

The next `rollback_window_runs` (8) live runs are then watched. If results fall
significantly, the snapshot is restored byte for byte and the rollback is
recorded in the Hive and in `.hiveloom/autopilot/ledger.jsonl`.

### Confined Python helpers

Parsing, normalizing and sums belong in code, not in a prompt. Helpers under
`tools/confined/` are the one kind of code autopilot may write:

```bash
hiveloom add tool --code tools/confined/parse.py:parse_amount \
  --confined --description "Parse localized currency strings." --dir ./h --json
```

They run in a separate process with no network, a scrubbed environment and no
access to `.hiveloom/`, and are never imported into hiveloom itself. Ordinary
tools, hooks and validators stay human-only.

### Control it

```bash
hiveloom autopilot status ./h --json      # free
hiveloom autopilot run ./h --sync --json  # one cycle now; --budget and --rounds bound it
hiveloom autopilot pause ./h --json       # and: resume
hiveloom autopilot rollback ./h --json    # back to the last snapshot
```

The workbench's **Improve** tab does the same.

### Read `autopilot status`

| Field | Act on it |
|---|---|
| `config.enabled`, `config.mode` | change only with `hiveloom set evolution.autopilot.…` |
| `trigger_ready`, `trigger_status` | whether a cycle would start now, and why; see below |
| `spent_usd`, `budget_remaining_usd` | at zero, nothing starts until a person raises the cap |
| `running`, `paused` | do not start a second cycle; `resume` only when asked |
| `dataset.working_cases`, `dataset.regression_cases` | below 2 working cases, run or label more |
| `active_promotion` | still inside its rollback window: do not stack manual edits on it |
| `last_outcome`, `ledger_tail` | quote these when you report |
| `rollbacks`, `snapshots` | what was reverted, and what can be restored |

`trigger_status` is `autopilot_disabled`, `autopilot_paused`,
`worker_already_running`, `budget_exhausted (…)`, `cooldown_active (…)`,
`insufficient_working_cases`, `below_thresholds`, or, when a cycle is due,
`failures_threshold (…)`, `friction_threshold (…)` or `runs_milestone (…)`.

Rules for an agent driving it:

1. Add evidence with `hiveloom run` and `hiveloom outcome`. Never write under
   `.hiveloom/autopilot/`.
2. Never open `regression.jsonl` or design a change from it. A change built
   against the sealed cases is no longer confirmed by them.
3. A queued improvement is not applied. Say so.
4. Report only rates the cycle measured, and say when it found nothing.

## What leaves your machine

`signal`, `assess` and `stats` send nothing. A proposal sends the strong model
the spec, counts and summaries. It includes task text, outputs or events only
with `trace_excerpts` or `reflect` on, redacted first.
