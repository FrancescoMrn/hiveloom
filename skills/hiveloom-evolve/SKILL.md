---
name: hiveloom-evolve
description: >-
  Improve a failing hiveloom harness through the gated evolve flow instead of
  hand-editing it. Use when a harness keeps failing verification, hits
  guardrails repeatedly, or the user asks to improve/fix/tune an existing
  harness. Triggers: "this harness keeps failing", "improve the harness",
  "hiveloom evolve", "tune the prompt/tools of the harness".
---

# Evolving a hiveloom harness

When asked to improve a failing harness, **do not hand-edit it** — run the
evolve flow so the change is minimal, gated, versioned, and provable:

```bash
hiveloom evolve ./h              # needs configured-provider credentials when required
hiveloom evolve ./h --yes        # auto-apply YAML changes; code ALWAYS needs y/n
hiveloom evolve ./h --model provider/model-id   # choose the proposing model
```

The evolver reads the Hive's clustered failures (ingesting the folder's
in-folder traces on the fly), asks a strong model for a minimal mutation, and
gates it **in code**.

Locate before you change anything, and check after:

```bash
hiveloom signal ./h --json     # free: where failures concentrate, and how much the sample can show
hiveloom evolve ./h --json     # the proposal must name one of the signal map's targets
hiveloom assess ./h --json     # free: did each applied change move its target? confirmed/refuted/...
hiveloom evolve ./h --experiment eval.yaml --yes --rounds 3 --json  # measured keep-or-revert loop
```

Read `verdict` first: `actionable` means aim at the strong signal;
`underpowered` means count a mechanism or collect runs, not compare rates;
`diffuse` means the loss is content, not plumbing. See
`hiveloom guide 'improving#locate-hiveloom-signal'`.

Then diagnose the failed layer before proposing a change:

- Prompt: the evidence and controls are sufficient, but the executor
  misunderstood the task. Clarify the smallest prompt section.
- Grounding: selected references are absent from approved current-run tool
  evidence. Add or repair `grounded_references` when validators are mutable;
  do not only rewrite the prompt.
- Step policy: a required operation was skipped or a tool ran in the wrong
  phase. Use structured `sequential_steps` when `loop.steps` is mutable.
- Provider: effective identity, capabilities, routing, reasoning replay, or
  credentials are wrong. Model/provider fields are frozen, so report the
  operator action instead of disguising it as a prompt change.
- Instrumentation: objective metrics are missing or incomparable. Fix scorer
  coverage; missing observations are not zero.

A recurring lesson belongs in durable memory rather than in a longer prompt:
review it with `hiveloom memory list|show ./h`, curate with `memory
add|forget`, and expect queued rows with `trigger: executor` when the harness
declares the opt-in `propose_memory` tool — they are reviewed like any other
proposal, and only `proposals apply <dir> <id> --yes --json` writes the spec
(without `--yes` a `--json` apply exits 3 and leaves the row pending). Memory
proposals append at `memory.entries.+`, so several from one run all apply.

If a bounded Hive summary is not enough to explain a retry, opt in to
`evolution.trace_excerpts.enabled` through `hiveloom set`. The selector uses
indexed friction as an anchor, re-applies `logging.redact`, and enforces hard
event, byte, and token-estimate budgets before evidence reaches the proposing
model. Missing or retention-pruned journals fall back to indexed summaries.
Queued proposals keep the selection receipt and digest, not the event
payloads. Inspect that receipt with `proposals show --json`.

When the harness declares `evolution.objectives`, the report also contains
bounded metric aggregates grouped by unit/source/scope and behavior/model
cohort. Read sample and missing counts together. Paired comparisons exist only
for matching eval case and repetition keys. Treat a floor or ceiling violation
as hard; never trade it for lower cost. A metric-aware proposal must name the
configured objective it expects to improve and cite the baseline aggregate and
evidence runs. Metric metadata and raw traces do not enter this evidence path.

## Hard rules (enforced by the tool — don't fight them)

- The safety layer (`guardrails`, `model`, `confinement`, `egress`,
  `logging.redact`, `mcp_servers` and more) can **never** be changed by
  evolution. The full list:
  `confinement#what-evolution-can-never-change`. Don't weaken it by other
  means either; if a guardrail is genuinely wrong, change it deliberately via
  `hiveloom add guardrail` / `hiveloom set` and say so.
- `memory.entries` can change: one lesson appended or replaced per proposal.
- Changes must fall within the harness's `evolution.mutable` set.
- Regenerated code hooks always require explicit human approval — never
  auto-approve on the user's behalf.

## Prerequisites

Evolve needs failure or metric signal. If `hiveloom stats ./h` shows no useful
runs and the configured objectives have no recorded observations, run the
harness on representative inputs first. Then attach metrics or copy back
traces from where it actually ran (see `hiveloom-ship`). Both `stats` and
`evolve` ingest `./h/.hiveloom/traces/` idempotently by `run_id`.

## Evolving a fork

Analysis is scoped to the version on disk, so a fresh `hiveloom fork` — which
exists *because* its parent failed, but has no runs of its own — reports
`nothing to evolve`. Point it at the run it came from instead:

```bash
# The fork lands inside the harness it came from, at .hiveloom/forks/<name>.
hiveloom fork <run_id> --at <seq> --name probe        # re-enter the failing run
PROBE=./h/.hiveloom/forks/probe
hiveloom evolve $PROBE --from-parent --propose --json
hiveloom run $PROBE --resume                          # replay the prefix, changed harness
```

`--from-parent` reads the parent version out of the fork's `fork.yaml` and
drafts against those failures, applying the result to the fork's own spec. The
proposal is recorded with `trigger: fork`. Every gate above still applies — it
changes which failures are analysed, nothing about what may be mutated. It
errors if the directory is not a fork; once the fork has runs of its own,
evolve it normally.

## Prove the mutation helped

Every applied change bumps an `# evolved: N` counter in `harness.yaml` and
lands in the Hive under a **new version hash**. After redeploying/re-running:

```bash
hiveloom stats ./h --json    # success rate / cost / turns per version hash
```

Compare the new hash's bucket against the old. Rollback is reverting the
folder (one `git revert` if the harness is in git); the version hashes keep
before/after comparable.

## Evolve autonomously: `evolve --research`

`evolve` is the deliberate step. When the user wants the harness improved
without being there for every round, run the same step autonomously. A director
model investigates, forms hypotheses and designs changes; the engine measures
each change, keeps only what it confirms, and queues one proposal:

```bash
hiveloom evolve ./h --research --json          # research.yaml, else a charter from the harness
hiveloom evolve ./h --research --model openrouter/openai/gpt-5-mini --budget 2 \
    --tool http_get=replay --json               # classify each tool with effects
hiveloom evolve ./h --research --program NAME --json   # resume after an interruption
hiveloom proposals apply ./h <proposal_id> --yes --json
```

Exit code 3 with `--tool NAME=allow|replay|deny` in the message means a tool
with effects needs classifying. The live harness is untouched unless you pass
`--yes`, and even then only when the evidence is confirmed or supported. A
`ceiling` stop means no lever reaches what still fails: read its
recommendation instead of raising the budget. `hiveloom research
status|report|stop` gives the full view. Reference: `hiveloom guide research`.

No eval yet? Give the charter `concepts` (and optional `seeds`) instead of
`eval`, plus `models.examiner` and `models.judges`. The program drafts an
evaluation contract and **waits for the user's approval**
(`research contract`, then `research approve`). Its judged criteria count only
once the user's labels back them (`research questions`, `research answer <id>
pass|fail`). Relay those questions to the user: never answer a label on their
behalf.

## Continuous usage-driven autopilot

A harness bootstrapped with `hiveloom bootstrap` (or configured with
`evolution.autopilot.enabled: true`) continuously harvests real `run` failures,
high-friction recoveries, `outcome` labels, and redacted tool-call recordings
into `.hiveloom/autopilot/`, then runs detached background optimization cycles
when milestones cross:

```bash
hiveloom autopilot status ./h --json
hiveloom autopilot run ./h --sync --json
hiveloom autopilot pause ./h --json
hiveloom autopilot resume ./h --json
hiveloom autopilot rollback ./h --json
```

In `auto_confirmed` mode, improvements confirmed on `working.jsonl` and
non-regressing on sealed `regression.jsonl` (including `tools/confined/*.py`
helpers, skills, playbooks, and `loop.steps`) auto-promote after saving a
snapshot, and automatically roll back if post-promotion live runs regress.
Reference: `hiveloom guide 'improving#autopilot'`.

## When evolve is the wrong tool

- The harness was **misconstructed** (wrong tool set, missing validator):
  fix it with the construct commands (`hiveloom-build` skill).
- The failures are **environmental** (missing env var, network, bad input
  data): fix the environment; evolving the spec won't help.
- There's **no verifiable definition of done**: add a validator first —
  validators are the reward signal evolution optimizes against.

Everything in one place: `hiveloom guide improving`.
