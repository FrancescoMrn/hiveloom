# Research programs

`evolve --research` improves a harness unattended. A **director** model reads the
runs, forms hypotheses and designs changes on copies of the harness. An **engine**
in code runs the experiments, decides what worked, keeps to the budget, and stops.
You come back to one measured proposal. Your harness is not touched until you apply
it.

```bash
hiveloom evolve ./h --research --json                 # uses research.yaml, or builds one from the harness
hiveloom evolve ./h --research --model openrouter/openai/gpt-5-mini --budget 2 --rounds 6 \
    --tool http_get=replay --json
hiveloom evolve ./h --research --program NAME --json  # resume an interrupted program
hiveloom evolve ./h --research --yes --json           # also apply it, if confirmed or supported
```

```mermaid
flowchart TD
    accTitle: A research program, step by step
    charter["Charter (you)"] --> baseline["Baseline (engine)"]
    baseline --> survey["Survey (engine)"]
    survey --> hypothesize["Hypothesize (director)"]
    hypothesize --> experiment["Experiment (engine)"]
    experiment --> interpret["Interpret (director)"]
    interpret -- "next round" --> survey
    survey -- "a stop condition" --> confirm["Sealed cases, once, if a change was kept (engine)"]
    confirm --> report["Report and proposal"]
```

It may also reject every idea, or stop because no allowed change can fix what
fails. In our [planted-defect test](../evals/research-bakeoff/RESULTS.md) it fixed
19 and 21 of 24 defects against 17 and 20 for `evolve --experiment`, with no false
promotion.

- The [research-lab](../tests/fixtures/harnesses/research-lab) fixture runs the
  whole loop offline, with no API key.
- The workbench's **Research** tab does everything the commands do.
- No eval yet? Start with [concepts mode](#concepts-mode-when-you-have-no-eval).

## The charter: `research.yaml`

You write it. The engine checks it and never changes it.

```yaml
goal: Every quote is what billing will invoice.   # prose, for the director and the report
eval: eval.yaml            # an eval in the harness folder that runs it ('harness: .')
holdout: 0.25              # share of cases sealed for the one confirmation (0..0.8)
levers:                    # the only spec paths the director may change
  - system_prompt
  - loop.max_turns
guard:
  success_rate: no_regression
  cost_per_run_increase: 0.2      # optional: +20% mean cost per run at most
budget:
  usd: 1.0                 # the whole program: director, executor runs, confirmation
  wall_clock_minutes: 240
  rounds: 6
  split: {exploration: 0.25, experiments: 0.60, confirmation: 0.15}
stop:
  goal: {success_rate: 0.95}      # or metric:<name>: <mean>
  no_progress_rounds: 3
  ceiling_content_share: 0.7
execution:
  tools: {rate_quote: allow}      # allow | sandbox | replay | deny
  mcp: {}                         # server: mode, or server: {tool: mode}
  max_cost_per_run: 0.05          # an extra max_cost_usd on every executor run
models:
  director: openrouter/openai/gpt-5-mini   # any provider/model hiveloom can run
experiments_per_round: 2
```

`init` refuses a charter, listing every problem, when a lever is frozen or not in
`evolution.mutable`, the eval does not run this harness, fewer than two working
cases are left after the holdout, or a tool with effects has no mode.

## Commands

All take `--json`. Exit code `3` means the charter was refused.

| Command | Does |
|---|---|
| `hiveloom research init <dir> --name N --charter research.yaml [--approve]` | check, split the cases, copy the harness; spends nothing |
| `hiveloom research run <dir> --name N [--until done\|round\|unit]` | run it; resumes where it stopped |
| `hiveloom research step <dir> --name N` | exactly one unit |
| `hiveloom research status <dir> [--name N]` | round, budget, experiments, stop reason; without `--name`, every program |
| `hiveloom research report <dir> --name N` | the finished report |
| `hiveloom research stop <dir> --name N` | confirm what was kept, then report |
| `hiveloom research contract\|approve <dir> --name N` | concepts mode: read, then approve, the contract |
| `hiveloom research questions <dir> --name N` | concepts mode: what it is asking you |
| `hiveloom research answer <question_id> <answer> --dir <dir> --name N` | `pass`/`fail` for a label, words otherwise |

Every step is saved before it returns, so an interrupted program continues without
paying twice for an eval. One process advances a program at a time; a second gets
`ProgramBusy` (exit 4). `stop` works from anywhere.

Files are in `<harness>/.hiveloom/research/<name>/`: `ledger.jsonl` (a hash-chained
record of every event), `candidates/` (one harness copy per version tried),
`director/` (its journals) and `report.md`. Its runs never mix with your harness's
own statistics.

## What a tool may do during research

A program runs the harness many times on inputs nobody sent for real, so every tool
gets a mode:

| Mode | Behavior |
|---|---|
| `allow` | runs as declared |
| `sandbox` | effects stay in the copy: `file_write`, `notes`, `propose_memory`, and `shell` with `confinement.network: false` |
| `replay` | returns results recorded from real runs; an unknown input is a tool error, never a live call |
| `deny` | removed |

Read-only builtins default to `allow` and file writes to `sandbox`. Network, shell,
code and MCP tools have no default: you choose, or the program does not start. A
candidate can never add an unclassified tool, or widen what one does.

## How a round works

1. **Survey.** The engine checks the stop conditions.
2. **Hypothesize.** The director reads the evidence and registers a claim with a
   target and what would disprove it. A refuted idea is refused unless there is new
   evidence.
3. **Experiment.** Each change runs on the working cases, compared pair by pair with
   the current best. Clear harm or futility stops it early. A benefit counts only at
   full size.
4. **Interpret.** The engine keeps the best eligible change, and the director
   decides to continue, pivot or stop.

| Verdict | Meaning | Kept |
|---|---|---|
| `confirmed` | the target moved as predicted and nothing got worse | yes |
| `improved` | success rose significantly, but not through the predicted target | yes, ranked lower |
| `refuted`, `inconclusive` | no effect worth keeping | no |
| `futile` | stopped early: it could no longer succeed | no |
| `shifted` | the failures only moved, for example to a turn limit | no |
| `regressed` | something got worse | no |

## Budget

Every cost comes out of one of three pools: **exploration** (the director),
**experiments** (the runs), and **confirmation** (reserved for the sealed cases and
never moved). From the baseline's cost, the engine works out what one experiment
costs, the smallest change it can detect, and how many the pool still buys.

## Stop conditions

Checked before every round. The first that holds wins:

| Condition | When |
|---|---|
| `goal` | every `stop.goal` threshold holds |
| `rounds`, `time`, `budget` | used up |
| `no_progress` | `no_progress_rounds` rounds without a kept change |
| `ceiling` | most of what still fails is wrong content, and no allowed lever reaches it |
| `director`, `user` | asked to stop |

A `ceiling` stop comes with advice: a stronger executor (your decision), wider
levers, or a narrower task. More budget will not help.

## Confirmation, report, promotion

If a change was kept, the engine reads the sealed cases **once**:

| Strength | Meaning |
|---|---|
| `confirmed` | significantly better on the sealed cases |
| `supported` | the right direction, too few pairs to be sure |
| `provisional` | not better, or the budget could not pay for the check |
| `contradicted` | significantly worse |

The result is queued as one `trigger=research` proposal, merged with any edit you
made in the meantime. If both changed the same text, it is queued as `rejected` and
names the path. Apply it like any other:

```bash
hiveloom proposals show ./h <id> --json
hiveloom proposals apply ./h <id> --yes --json
```

## Concepts mode: when you have no eval

Give the charter `concepts` instead of `eval`, and `seeds` if you have example
requests. The program then builds its own evaluation:

```yaml
goal: Every quote has a price, in the JSON billing parses.
concepts: concepts.md
seeds: seeds.jsonl                   # optional
budget:
  usd: 1.0
  split: {data: 0.2, exploration: 0.25, experiments: 0.4, confirmation: 0.15}
models:
  director: openrouter/openai/gpt-5-mini
  examiner: openrouter/google/gemma-4-31b-it      # must differ from the director
  judges: [openrouter/openai/gpt-5-mini, openrouter/google/gemma-4-31b-it]
human: {questions: 12, batch: 4}     # how much of your attention it may ask for
trust: {kappa: 0.6, agreement: 0.85, min_anchors: 8}
```

1. **Frame.** The director drafts a **contract**: a short list of criteria, each
   checked by code (`json_field`, `json_present`, `contains`, `not_contains`,
   `exact`, `regex`) or, where code cannot see it, by a judge with a rubric.
2. **Approve.** You read it with sample cases and approve or edit it. Nothing is
   spent on changes before that.
3. **Examine.** A different model writes the sealed cases, without seeing the working
   ones. Near copies are dropped.
4. **Label.** A judged criterion counts only while the judges, who must be unanimous,
   agree with your labels. The engine asks you for those, disagreements first.
   **Never answer a label for the user.**
5. **Confirm.** The report shows the gap between working and sealed results, which is
   how a director that games its own cases is caught.

## Propose, probe, compose (experimental)

`strategy: ppc` replaces the default search with two independent proposals (one on
procedure, one on the domain) and one combined change built from what both showed.
`strategy: ppc_select` picks between the two without combining them.

- It needs a fixed eval, a holdout above zero and `experiments_per_round: 2`.
- Levers are limited to `system_prompt`, `loop.max_turns` and `loop.on_tool_error`.
- It is inspired by [Harness²](https://github.com/google-research/harness2). We have
  not shown that it beats the default. The [pilot](../evals/research-ppc/README.md)
  describes how to compare them.
