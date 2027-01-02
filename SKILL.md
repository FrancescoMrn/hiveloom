---
name: hiveloom
description: >-
  Generate, run, and evolve agent harnesses so a small, cheap model reliably
  performs a repetitive, verifiable task. Use when the user has a task worth
  turning into a durable, versioned harness (invoice reconciliation, log
  triage, structured extraction, file summarization) instead of doing it inline
  — or when an existing harness keeps failing and should be improved via the
  evolve flow. Triggers: "make a harness", "hiveloom", "cheap model for X",
  "this keeps failing, improve it".
---

# hiveloom

hiveloom starts from **agent = model + harness**. It turns the harness for one
repeatable task into a self-contained folder (`harness.yaml` + code hooks) that
declares tools, loop policy, context, budgets, guardrails, and verification
around a small executor model (default `claude-haiku-4-5`). A capable builder
agent can construct that boundary through the machine-readable CLI; the small
model then executes inside it repeatedly. The harness — not the conversation —
is the durable, versionable, improvable artifact. Run traces are memory (the
*Hive*), and an evolve loop improves the harness after failures.

Read `hiveloom guide confinement` when the task requires the precise product
boundary, including what task confinement does and does not guarantee.

This is the compact all-in-one skill. Focused per-stage skills (build / run /
evolve / extend / ship) live in [`skills/`](skills/README.md), and
[`AGENTS.md`](AGENTS.md) is the agent entry point for the whole repo.

A problem need not arrive with a finished workflow. Build an initial harness
from the goal and sample requests, then make acceptance criteria explicit with
an eval or a concepts-mode research contract. The director explores candidates
using each round's evidence; the engine measures, confirms, and queues a
proposal. Concepts contracts require approval before experiments. Improvement
is measured, and a program may reject every change or stop at a ceiling.

## When to use it

- **Repetitive + verifiable task** → generate a harness instead of doing the
  task inline. Good fits have a checkable notion of "done" (a JSON shape, a
  regex, a passing command/test).
- **An existing harness keeps failing** → run `hiveloom evolve <dir>` rather
  than hand-editing it, so the change is gated and recorded.
- **One-off, unverifiable, or creative** work → do it inline; don't build a
  harness.

## How to create a harness (explore → construct)

Never hand-edit `harness.yaml`. Drive the CLI and check each `--json` result.

1. **Learn the contract** (read-only):
   ```bash
   hiveloom schema --annotated        # a valid, commented template
   hiveloom catalog tools             # tools|guardrails|validators|policies|compaction|hooks
   hiveloom explain context.compaction
   hiveloom extensions                # loaded packs/providers (catalog may be extended)
   ```
2. **Construct incrementally** — each step is validated and rolled back on error:
   ```bash
   hiveloom init ./h --name my-harness --task "One-line task."
   hiveloom set system_prompt --file prompt.txt --dir ./h
   hiveloom set loop.max_turns 15 --dir ./h
   hiveloom add tool --builtin file_read --dir ./h
   # builtin parameters go on the same command; the value is parsed as YAML:
   hiveloom add tool --builtin shell --param 'commands=["wc -l app.log"]' --dir ./h
   hiveloom add validator --builtin output_schema --schema-file ./schemas/output.json --dir ./h
   # For selected IDs, also require evidence from an allowed current-run tool:
   hiveloom add validator --builtin grounded_references --output-path '$.selected[*].id' --evidence-path 'file_read=$.items[*].id' --dir ./h --json
   hiveloom add guardrail --builtin max_cost_usd --value 0.50 --dir ./h
   # `set`/`remove` paths may index into an existing list item, e.g. the
   # cost guardrail `init` seeds at guardrails.0 (no append via `set`):
   hiveloom set guardrails.0.value 0.05 --dir ./h
   # add mcp-server: --timeout-seconds (default 30, 0 < t <= 600) covers
   # connect/initialize + each tool call; raise it for a slow server:
   hiveloom add mcp-server --name jira --url https://mcp.acme.example/mcp --timeout-seconds 120 --dir ./h
   ```
   A `set` value parses as YAML, except a plain string field (e.g.
   `system_prompt`) keeps the CLI text verbatim so `": "` isn't misread as a
   mapping; use `--file` when that heuristic can't resolve the field.
   For task-specific logic use a code hook — `add tool --code tools/x.py:fn
   --description "..."` scaffolds a correctly-signed stub for you to fill in.
   Also available: `add hook --on <event> --code hooks/x.py:fn` (lifecycle
   middleware: block/patch tool calls, transform context) and
   `add skill <name> --description "..."` (progressive-disclosure SKILL.md the
   executor reads on demand — pair with the `file_read` tool).
   For enforced phases, set structured `loop.steps` objects before selecting
   `sequential_steps`; each object can declare `tools`, `require_tool_calls`,
   `max_model_calls`, and `max_tool_calls`. Inspect the effective plan with
   `run --dry-run --json`.
   Combine multiple upstream calls into one deterministic tool only when they
   form one domain operation with an invariant between them, such as search
   followed by eligibility checks before results are exposed. Keep calls
   separate when they need different permissions, can run independently, or
   must remain separately auditable.
3. **Finish**: `hiveloom validate ./h` then `hiveloom run ./h --input FILE --dry-run`
   (assembles the first model call without calling the model API; declared MCP
   servers are still contacted for eager tool discovery).

Or let a strong model do all of the above in one shot:
`hiveloom generate "task description" -o ./h` (it drives the same construct
commands under the hood).

## How to run one

```bash
hiveloom run ./h --input notes.txt --json
```
Interpret the **exit code**: `0` success, `1` verify failed, `2` guardrail halt,
`3` spec/validation error, `4` runtime error (`130`: an `eval run`/`eval resume`
stopped by a signal; run `eval resume`). Traces land in
`./h/.hiveloom/traces/<run_id>.jsonl`; inspect with `hiveloom trace <run_id>` and
aggregate with `hiveloom stats ./h` (success rate / cost / turns **per version
hash**). Use `hiveloom stats ./h --include-friction --json` or `hiveloom
friction list ./h --recovered true --json` to distinguish clean runs from
successful runs that recovered after retries or validation failures. Running
needs credentials for the configured provider when required
(for example, `ANTHROPIC_API_KEY` for the default provider, loaded from the
harness `.env`).

External evaluators can attach finite numeric signals with `hiveloom metrics
record`, import validated NDJSON batches with `hiveloom metrics import`, and
query scope-safe aggregates with `hiveloom metrics list --json`. Inspect the
machine-readable ingestion contract first with `hiveloom metrics schema
--json`; aggregate sample and missing-value counts must be read together.
Configure `evolution.objectives` through `hiveloom set` when those metrics
should guide proposals. Objective history stays split by unit, source, scope,
and behavior/model cohort; hard floors and ceilings cannot be traded for cost.

For held-out datasets and post-verification scorers, inspect `hiveloom eval
schema --json`, then `hiveloom catalog datasets` and `catalog scorers`. Validate
the versioned document with `hiveloom eval validate eval.yaml --json`. Expected
data stays out of model input unless the eval explicitly opts in; local eval
extensions are trust-gated like harness code.

Run the validated matrix with `hiveloom eval run eval.yaml --json`. This starts
with a live, possibly billed identity/capability probe, writes durable traces
and an atomic manifest, and uses exact model identity by default. Inspect or
continue it with `eval status <eval_run_id> --json` and `eval resume
<eval_run_id> --json`. Resume revalidates content and execution identities and
never reruns completed cells.

Regenerate aggregate receipts without raw traces through `hiveloom eval report
<eval_run_id> --format json`. Compare only paired case/repetition cells with
`eval compare BASELINE CANDIDATE --format json`; inspect the unmatched counts,
sample counts, and missing counts before interpreting deltas. Billed and
estimated costs remain separate.

Before a model batch, run `hiveloom models probe ./h --provider PROVIDER
--model MODEL --json` for free declared capabilities. Add `--live --identity
exact` only when up to two possibly billed calls are intended. The result keeps
requested and effective identity separate; use explicit aliases rather than
relabelling a served model.

Structured sequential runs return `steps` receipts in JSON and emit indexed
step events. A hidden tool never reaches dispatch; missing required calls are
retried within the step; exhausted step limits return exit 4.

## Improving a harness — use evolve, not the editor

When asked to improve a failing harness, **do not** hand-edit it — and never
touch `guardrails`, `model`, `logging.redact`, `extensions`, `hooks`,
`mcp_servers`, `confinement`, `egress`, `evolution.auto_propose`,
`evolution.reflect`, `evolution.trace_excerpts`, `evolution.objectives`, or the `memory` budgets
through evolution. Run:
```bash
hiveloom evolve ./h            # analyze Hive failures → propose a gated mutation
```
The evolver enforces that always-frozen set in code, requires changes to stay
within the harness's `mutable` set, and requires explicit y/n approval for any
regenerated code hook. To evolve a fresh `hiveloom fork` — which has no runs of
its own yet — add `--from-parent`, which analyses the parent run's version
instead. Applied changes bump an `# evolved: N` counter and are
recorded in the Hive so `hiveloom stats` can prove the mutation helped.

## Shipping

`hiveloom package ./h [--docker]` produces a portable `<name>-<hash>.zip`
(secrets and local traces excluded) plus, with `--docker`, a runnable Dockerfile.
`hiveloom.lock` records any extension packs the spec uses — install them with
the runtime at the destination. A harness folder that arrives from elsewhere is
trust-gated: `hiveloom trust <dir>` (or `run --approve`, or
`HIVELOOM_TRUST=always` in CI) before its code hooks may load. To embed a run
in another program, use `hiveloom run --stream` (JSONL trace events on stdout)
or the Python SDK (`from hiveloom import run_harness`). For a long-lived HTTP
deployment, `hiveloom serve ./h` (or a project folder with several harnesses)
is the API a backend calls: `POST /v1/runs`, sessions, files, data and
`POST /v1/outcomes`, gated by `HIVELOOM_API_KEY` (`hiveloom guide http-api`).
With several harnesses, `POST /v1/messages` picks one by its `description` and
reads plain words into its `input_schema`; `hiveloom ask "<words>" -d <project>`
does the same without a server, and `hiveloom requests` lists what no harness could do.
`package --docker --serve` builds a container that serves it on `:8080`.
