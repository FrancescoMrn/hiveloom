<img src="https://raw.githubusercontent.com/FrancescoMrn/hiveloom/main/docs/assets/logo.png" alt="" width="76">

# hiveloom

[![CI](https://github.com/FrancescoMrn/hiveloom/actions/workflows/ci.yml/badge.svg)](https://github.com/FrancescoMrn/hiveloom/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/FrancescoMrn/hiveloom?label=release&color=blue)](https://github.com/FrancescoMrn/hiveloom/releases/latest)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://github.com/FrancescoMrn/hiveloom/blob/main/pyproject.toml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](https://github.com/FrancescoMrn/hiveloom/blob/main/LICENSE)

**Deploy bounded AI workers that measurably improve from their own production
mistakes.** No prompt babysitting, no retraining.

hiveloom is for recurring work where a mistake costs money or time: reconciling
invoices, triaging tickets, extracting compliance fields, normalizing a
catalog, reading logs.

- **An agent is a model plus its harness.** hiveloom makes the harness a
  portable folder: instructions, tools, budgets, stopping rules, and the checks
  that decide whether an answer counts.
- **A strong model builds it; a small model runs it.** You pay for frontier
  intelligence at build and improvement time. Daily traffic runs on a cheap or
  local model inside the boundary.
- **It learns from real use, and only when the evidence says so.** Failed and
  struggling runs become test cases. A change is kept only if it wins on those
  cases and does not regress on a sealed set it never saw.
- **Safety does not evolve.** Budgets, redaction, confinement, and acceptance
  checks stay frozen. Every improvement is a diff you can read.

![Claude Haiku 5.5 on long statements. No check: 83% right, $8.03 per 1,000, 37 seconds. With hiveloom's check: 98%, $8.62, 39 seconds. With rules in code as well: 100%, $3.39, 16 seconds.](https://raw.githubusercontent.com/FrancescoMrn/hiveloom/main/docs/assets/05-rules-in-code.png)

Same model, same records. A check turns most wrong answers into a second try,
and rules moved into code no longer cost tokens. On short, easy documents the
model was right without help, so there the gain was only cost:
[what we measured](#measured-performance).

> **Release candidate:** `2.0.0` (package publication pending; `1.4.0` is the
> latest on PyPI). The spec, CLI, Python SDK, runtime, run journal and Hive
> memory, gated evolution, research programs, packaging, MCP tools, and HTTP
> serving are implemented. The backend API, projects and self-improving mode
> (`bootstrap` and autopilot) are new in this version.

## Who it is for

- **Operations teams:** messy, recurring work becomes a specialized worker
  with hard cost caps, deterministic verification, and automatic rollback.
- **AI and platform engineers:** small-model run cost, frontier-model
  optimization, and improvements you review as a git diff instead of a
  fine-tune.
- **General-purpose agents:** an agent that solved a problem once hands the
  repeat work to a specialist it can call over HTTP or from the CLI.

## Why the usual options break

Recurring business work tends to hit one of three walls:

- **A frontier agent on every run** handles the messy cases, but it is slow
  and costly at volume, and nothing bounds what it does.
- **A small model in a rigid workflow** is cheap on day one and brittle in
  week two. Each new format or edge case means someone edits prompts by hand.
- **Fine-tuning** needs ML infrastructure, produces weights you cannot diff or
  audit, and ties you to one model checkpoint.

hiveloom takes the fourth route: keep the model small, put the intelligence
in a harness you can read, and let measured evidence change it.

## How it works

1. **Describe the job.** One sentence and a few example inputs are enough.
   `hiveloom bootstrap` builds a first harness, its helper code, and a starting
   test set.
2. **Run it on real inputs.** Deterministic validators decide whether each
   answer counts, and every run is written to a tamper-evident journal.
3. **It collects its own lessons.** Failed runs, runs that struggled, and the
   outcomes you label later join a living dataset.
4. **It improves under a gate.** In the background a stronger model proposes a
   fix and the engine measures it. The change is promoted, queued for your
   review, or rolled back automatically if live results get worse.

```bash
export ANTHROPIC_API_KEY=sk-...        # the default provider

# 1. Build a self-improving harness from a loose task.
#    Autopilot spend is capped: --budget 10 --cycle-budget 1 (USD) by default.
hiveloom bootstrap "Normalize messy invoice notices into canonical JSON" \
  -o ./invoice-normalizer \
  --example "INV #401 total EUR 1.250,50 due 15/01/2027" --json

# 2. Run real inputs. Exit code 0 means the validators accepted the answer.
hiveloom run ./invoice-normalizer --input-text "INV #402 from Acme, EUR 980,00" --json

# 3. See what it learned, what it changed, and what it spent.
hiveloom autopilot status ./invoice-normalizer --json
```

Improvement is a measured outcome, never a promise that every iteration wins.

Other ways to start:

- **Step by step, by hand:** the [five-minute quickstart](#five-minute-quickstart).
- **A one-shot draft:** `hiveloom generate "<task>" -o ./dir --json`.
- **You already have an eval:** follow
  [`ranked-retrieval`](https://github.com/FrancescoMrn/hiveloom/tree/main/harnesses/ranked-retrieval)
  and [research programs](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/research.md).
- **Only a loose goal, no eval:**
  [concepts mode](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/research.md#concepts-mode-when-you-have-no-eval)
  drafts criteria and cases for your approval before experimenting. The offline
  [`research-lab`](https://github.com/FrancescoMrn/hiveloom/tree/main/tests/fixtures/harnesses/research-lab)
  shows it without credentials.

## Use cases

**Messy documents into clean records.** Invoices, claims, and notices arrive in
every format.

- You run `hiveloom bootstrap` with a few samples.
- You get a worker that returns validated JSON, and that adds a new vendor
  format to its own test set the first time it gets one wrong.

**A queue checked against the system of record.** A support queue must be
triaged every morning, with no ticket skipped and none invented.

- You run the [`ticket-triage`](https://github.com/FrancescoMrn/hiveloom/tree/main/harnesses/ticket-triage)
  demo: the harness reads tickets through an MCP server.
- You get a report that a code validator compares with the ticket system. A
  wrong report exits as a failure, never as a success.

**A checked answer inside your product.** Your application needs one narrow AI
step, and it must not return a wrong answer as if it were right.

- You run `hiveloom serve ./invoice-normalizer`.
- Your backend sends `POST /v1/runs` and gets the output, the validators'
  verdicts, and the cost. Your users never see hiveloom.
- With several harnesses, send plain words to `POST /v1/messages`: the project picks
  the harness, fills in its fields, and asks when one is missing.

[All three, with commands and what to check →](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/use-cases.md)

## Is it a fit?

Good fit:

- The task repeats, and you can say what a correct answer looks like.
- A small or local model should do the daily work.
- A wrong answer must be caught, not returned as a success.

Poor fit:

- One-off, open-ended exploration. Use a general agent, then hand the
  repeatable part to hiveloom.
- Success cannot be checked by code at all.
- A frontier model already meets the contract every time and cost is no
  concern. The harness then buys a compliance floor, not accuracy
  ([measured](#measured-performance)).

## Why hiveloom: task confinement

A general agent starts with broad capabilities and works out how to use them. A
hiveloom harness starts with one job and declares its operating boundary:

| The harness confines | How |
|---|---|
| **Purpose** | One task and one system prompt travel with the harness. |
| **Capabilities** | Only declared tools, skills, playbooks, and MCP servers enter the loop. |
| **Autonomy** | Turn, time, cost, context, and tool policies stop unbounded execution. |
| **Acceptance** | Deterministic validators — not the model — decide whether an answer counts as success. |
| **Change** | Evolution is limited to declared mutable fields; safety-critical fields stay frozen. |
| **Evidence** | Every run is tied to the exact harness version and written to a checkable journal. |

The result is more reliable than a prompt and narrower than a general-purpose
agent: a portable, versioned agent program for a task you can define and check.

- **Agent-native on both sides.** A builder agent reads the machine-readable
  schema and catalog, then creates or changes the harness through commands that
  all support `--json`. Once deployed, your backend calls the harness over HTTP
  and receives a structured, validator-checked result.
- **Edits are transactional.** CLI edits and model-generated plans use the same
  construction API, so an invalid change rolls back instead of leaving a
  half-valid harness.
- **What confinement is not.** It is not a claim that arbitrary hook code runs
  in a virtual machine. Builtin file access is rooted, shell commands are
  allowlisted, foreign harnesses are trust-gated, and containers can provide a
  stronger deployment boundary. Read
  [what a harness confines](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/task-confinement.md)
  for the exact boundary.
- **Prompt injection: confine the consequences.** The design does not claim to
  recognize every malicious instruction. Injected text cannot add capabilities,
  authorize spilled data, change frozen policy, or mark its own result
  successful, and every outbound boundary screens credentials and configured
  sensitive data.
- **Input is assumed untrusted.** Variable file-reading shell arguments run
  only behind an available OS sandbox, and a new HTTP destination needs an
  operator allow/deny decision. Repeated automation can pre-approve its hosts
  in the `http_get` declaration. These are runtime defaults, not a security
  profile an author has to assemble correctly.

The *hive* is the collective memory of runs. The *loom* turns task intent and
that evidence into an improvable harness.

## Measured performance

Two reports, and the full version of both is in
[Benchmarks](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/benchmarks.md).

### Current models

Claude Haiku 5.5, Sonnet 5.6 and Opus 5.6, December 2026. The task: reconcile a
supplier's statement of about 180 lines with the books.

**A check makes a small model dependable.** It refuses a wrong answer, says why,
and asks again:

![A grid of 270 runs of Claude Haiku 5.5. Without a check, 75 of 90 were right. With hiveloom's check, 88 of 90. With rules in code and the check, 90 of 90.](https://raw.githubusercontent.com/FrancescoMrn/hiveloom/main/docs/assets/06-every-run.png)

**Rules in code make it cheaper.** The model only reads the document. Lookups,
comparisons and sums become a function:

![Cost per 1,000 documents, rules in the prompt against rules in code. Long statements: Haiku $8.62 to $3.39, Sonnet $73.08 to $35.63, Opus $144.01 to $71.14. Short invoices: Haiku $0.74 to $0.35, Sonnet $9.91 to $4.69, Opus $19.04 to $9.42.](https://raw.githubusercontent.com/FrancescoMrn/hiveloom/main/docs/assets/07-cost-by-model.png)

- **On short documents** every model was already right. There the gain was only
  cost and time, both down by about half.
- **Both ideas work without hiveloom.** A loop we wrote ourselves, with the same
  check, scored the same and was slightly faster. hiveloom gives you that loop,
  plus budgets, a journal and tested changes, without writing it.

### Earlier models

Claude Haiku 4.5, Sonnet 5, Opus 5 and local models. The task: turn a live web
page into a strict record.

![Task success, raw and with hiveloom. Haiku 4.5: 3% to 65%. Qwen3 4B: 58% to 69%. Qwen3.6 35B: 75% to 84%. Gemma4 12B: 92% to 90%. Sonnet 5 raw: 100%.](https://raw.githubusercontent.com/FrancescoMrn/hiveloom/main/docs/assets/01-task-success.png)

| Question | What we found |
|---|---|
| [Can a harness rescue a weak model?](https://github.com/FrancescoMrn/hiveloom/blob/main/evals/article-extractor/RESULTS.md) | Haiku 4.5 went from 3% to 65% and cost 12× less per success. Three local models did not change significantly. Sonnet 5 alone beat them all, at 100%. |
| [Does it help a frontier model?](https://github.com/FrancescoMrn/hiveloom/blob/main/evals/article-digest/RESULTS.md) | Opus 5 and Sonnet 5 each went from 4 of 5 right to 5 of 5, at about the same cost per success. Too few runs to call it a rate. |
| [Are wrong answers visible?](https://github.com/FrancescoMrn/hiveloom/blob/main/evals/page-audit/RESULTS.md) | Alone, Opus 5 returned 5 wrong audits of 6 and Sonnet 5 returned 3 of 6, with no sign of it. In a harness, none. |

So measure it on your own task: a harness can be a rescue, a safety net, a
saving, or nothing at all.

## Install

```bash
uv add hiveloom
# or: uv pip install hiveloom
# or: pip install hiveloom
```

For development:

```bash
git clone https://github.com/FrancescoMrn/hiveloom.git
cd hiveloom
uv sync --extra dev
```

## Five-minute quickstart

```bash
# Explore the contract without an API call
hiveloom schema --json
hiveloom catalog tools --json
hiveloom catalog validators --json

# Construct a harness; every mutation validates and rolls back on error
hiveloom init ./summarizer --name summarizer \
  --task 'Summarize supplied text. Return only JSON with a nonempty "summary" string.' --json
mkdir -p ./summarizer/schemas
cat > ./summarizer/schemas/output.json <<'JSON'
{"type":"object","properties":{"summary":{"type":"string","minLength":1}},"required":["summary"],"additionalProperties":false}
JSON
hiveloom add validator --builtin output_schema \
  --schema-file schemas/output.json --dir ./summarizer --json
hiveloom set loop.require_verification true --dir ./summarizer --json
printf '%s\n' "The library added evening hours after residents requested them." \
  > ./summarizer/notes.txt
hiveloom validate ./summarizer --json

# Assemble the first call without contacting the model
hiveloom run ./summarizer --input-file ./summarizer/notes.txt --dry-run --json

# Run for real (the default provider uses Anthropic)
export ANTHROPIC_API_KEY=sk-...
hiveloom run ./summarizer --input-file ./summarizer/notes.txt --json

# Inspect evidence and draft a change for review
hiveloom stats ./summarizer --include-friction --friction-by-component --json
hiveloom signal ./summarizer --json
hiveloom evolve ./summarizer --propose --json
hiveloom proposals list ./summarizer --json
hiveloom assess ./summarizer --json
```

This schema checks the output's shape, not the summary's factual accuracy.
Add checks for the properties your task needs. For enforced tool phases, ranked
metrics, and measured evolution against an actual eval, follow
[`ranked-retrieval`](https://github.com/FrancescoMrn/hiveloom/tree/main/harnesses/ranked-retrieval). It includes `eval.yaml` and a
research charter; the summarizer above does not yet have either.

To choose another lab, inspect `hiveloom models --json` and set the provider
and model together with `hiveloom set model provider/model-id --dir ./summarizer
--json`. Local providers need a running server; hosted providers usually need
credentials.

Prefer model-driven construction?

```bash
hiveloom generate "Summarize a text file into JSON." -o ./summarizer --json
```

## The workbench

A local web app for the same work: talk to a copilot on the left, see the exact state
of your harness on the right.

```bash
npx hiveloom-workbench      # http://127.0.0.1:8770
```

![The hiveloom workbench: the copilot conversation on the left, the selected harness's workspace on the right](https://raw.githubusercontent.com/FrancescoMrn/hiveloom/main/docs/assets/workbench-chat.png)

- **Read a run**: every step, and the exact request sent at any point.
- **Steer it live**: stop it, send a message, change its model.
- **Fork a failure**: start again from the turn that went wrong, and compare.
- **Improve it**: see each proposed change as a diff. Only you apply it, unless you
  turn autopilot on.
- **Call it**: copy the two commands your backend needs.

[Take the tour](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/workbench.md).

## Demo harnesses

Three demos live in [`harnesses/`](https://github.com/FrancescoMrn/hiveloom/tree/main/harnesses), each solving a real task
end to end with a real model, with a README that states what it proves and the
evidence to look for. The [gallery](https://github.com/FrancescoMrn/hiveloom/tree/main/harnesses#by-capability) indexes them
by capability.

| harness | the job, and what it shows |
|---|---|
| [`ticket-triage`](https://github.com/FrancescoMrn/hiveloom/tree/main/harnesses/ticket-triage) | triages a 26-ticket support queue read from an MCP ticket system (FastMCP over stdio, tools joining the loop as `mcp__tickets__*`), reads fanned out in parallel, the report checked against the system of record — every open ticket once, no invented ids |
| [`ranked-retrieval`](https://github.com/FrancescoMrn/hiveloom/tree/main/harnesses/ranked-retrieval) | answers engineering questions from a knowledge base in the words people actually use: structured tool phases, a deterministic search-and-verify tool and grounded IDs, measured by a local eval (recall, nDCG, hallucination rate) and improved by a research program |
| [`log-forensics`](https://github.com/FrancescoMrn/hiveloom/tree/main/harnesses/log-forensics) | investigates a 77 KB production log through OS confinement around an allowlisted shell, the oversized result spilled and read back by handle, the three facts checked against the log itself, with `recall_runs` scoped to one harness version |

`devtools/ui/dev.sh --showcase` seeds copies of all three in the workbench with
real history — runs, a resumed fork, an eval, a measured evolution and a
research program — and further worked examples, most of them offline, live
with the test suite in [`tests/fixtures/harnesses/`](https://github.com/FrancescoMrn/hiveloom/tree/main/tests/fixtures/harnesses).

`hiveloom serve harnesses` answers for all three over HTTP, as one backend.

Each was built through the same `init`/`add`/`set` CLI path a user gets —
nothing hand-writes `harness.yaml` — and is committed as a plain folder: clone
the repo and run one, or copy one as a starting point.

## A harness is a folder

```text
my-harness/
├── harness.yaml          # declarative runtime contract
├── tools/                # optional code tools
├── validators/           # optional task-specific verification
├── schemas/
├── skills/
├── .hiveloom/
│   ├── traces/           # append-only run memory
│   └── forks/            # experiments on this harness (see below)
├── .env.example
└── pyproject.toml        # the runtime pin (hiveloom==<version>) + hook deps
```

Do not hand-edit `harness.yaml`; use `init`, `add`, `set`, `remove`, or the
gated `evolve` flow.

## The run journal

Every run writes one file you can check, read back, and start again from. It holds
the conversation, every decision, and the exact harness that ran.

```bash
hiveloom trace <run_id> --verify                    # was the record changed?
hiveloom trace <run_id> --materialize 42            # the exact request sent at event 42
```

**Fork a failure** to debug it from the turn that went wrong, with one thing changed:

```bash
hiveloom fork <run_id> --list                       # the points you can start from
hiveloom fork <run_id> --at <seq> --name probe      # -> <harness>/.hiveloom/forks/probe
hiveloom run <harness>/.hiveloom/forks/probe --resume
```

Add `--model claude-sonnet-5` to a fork to try another model on the same
conversation. [More on journals, forks and model swaps](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/journal.md).

## Core interfaces

Every CLI command supports `--json`. Exit codes are stable:
`0` success, `1` verification failed, `2` guardrail halt, `3` invalid spec or
request, and `4` runtime failure. `eval run` and `eval resume` also exit `130`
when Ctrl-C, `SIGTERM` or `SIGHUP` stops them; `eval resume` continues the batch.

```bash
# Explore and construct
hiveloom schema --json
hiveloom migrate ./legacy-harness --json
hiveloom explain context.compaction --json
hiveloom catalog validators --json
hiveloom set loop.max_turns 20 --dir ./my-harness --json
# `set`/`remove` paths may index an existing list item (read-modify-write,
# no append via `set`); a string field like `system_prompt` keeps the CLI
# text verbatim instead of parsing it as YAML.
hiveloom set guardrails.0.value 0.05 --dir ./my-harness --json
hiveloom add tool --builtin file_read --dir ./my-harness --json
hiveloom add mcp-server --name jira --url https://mcp.acme.example/mcp \
  --timeout-seconds 120 --dir ./my-harness --json

# Run and inspect
hiveloom run ./my-harness --input input.txt --stream
hiveloom trace <run-id> --json
hiveloom trace <run-id> --verify
hiveloom stats ./my-harness --json
hiveloom metrics schema --json
hiveloom metrics import ./my-harness metrics.ndjson --json
hiveloom metrics list ./my-harness --source matching_eval_v1 --json
hiveloom eval schema --json
hiveloom eval validate eval.yaml --json
hiveloom eval run eval.yaml --model qwen3.5-9b --repetitions 3 --json
hiveloom eval status <eval-run-id> --json
hiveloom eval resume <eval-run-id> --json
hiveloom eval report <eval-run-id> --format json
hiveloom eval compare <baseline-id> <candidate-id> --format markdown
hiveloom models probe ./my-harness --provider openrouter \
  --model qwen3.5-9b --identity exact --live --json
hiveloom traces prune ./my-harness --dry-run --json

# Debug a failure where it happened
hiveloom fork <run-id> --at <seq> --name probe
hiveloom run ./my-harness/.hiveloom/forks/probe --resume
hiveloom lineage <run-id> --json

# Improve with a human gate
hiveloom signal ./my-harness --json
hiveloom evolve ./my-harness --propose --json
hiveloom proposals list ./my-harness --json
hiveloom proposals apply ./my-harness <proposal-id> --yes --json
hiveloom assess ./my-harness --json

# Or measure each change on an eval and keep only what it confirms
hiveloom evolve ./my-harness --experiment eval.yaml --yes --rounds 3 --json

# Extend and ship
hiveloom extensions --json
hiveloom mcp list-tools --dir ./my-harness --json
hiveloom package ./my-harness --docker --json
hiveloom serve ./my-harness

# Ask a project in plain words, and see what none of its harnesses could do
hiveloom ask "What do we still owe Acme for May?" -d ./hiveloom --json
hiveloom requests -d ./hiveloom --json
```

`run --dry-run` makes no model call, but declared MCP servers are contacted
because their tools are discovered eagerly. `serve` is the
[HTTP API](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/http-api.md)
your backend calls: runs, conversations, files, reference data, and corrections.

### Python SDK

The root package exposes the small semver-stable embedding surface:

```python
from hiveloom import (
    EvalCase,
    Hive,
    RunMetric,
    ScorerOutput,
    dry_run,
    generate_harness,
    load_spec,
    run_harness,
    run_scorers,
    validate_harness,
)

info = dry_run("./my-harness", "input.txt")
result = run_harness(
    "./my-harness",
    "input.txt",
    on_event=lambda event: print(event.type),
)
spec = generate_harness("Reconcile invoices", "./invoice-reconciler")
```

`schema_version` names the harness document format. Legacy `version` files
still load; migrate them through the command or `migrate_harness()` SDK rather
than editing YAML. Migration is atomic and does not change the behavior hash.

Inject a `ModelProvider` into `run_harness` or a `StrongModel` into
`generate_harness` for custom embedding and deterministic tests. For
language-neutral integration, use `run --stream` (JSONL) or `serve` (HTTP).

## Safety, enforced in code

- Evolution can never change the guardrails, the model, the redaction rules, or
  [the rest of the safety layer](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/task-confinement.md#what-evolution-can-never-change).
- Every harness has a cost limit, `$1.00` a run unless you set another.
- The shell tool is off until you list the commands it may run.
- Secrets are removed before a journal is written and before a request is sent.
- Code in a harness from elsewhere does not load until you trust it.

## Documentation

**Use it**

- [Use cases](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/use-cases.md): three worked examples, with commands
- [The workbench](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/workbench.md): build and debug in a browser
- [Improving a harness](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/improving.md): find what fails, change it, prove it helped
- [Deploying a harness](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/deploying.md): Docker, HTTP, and keeping it improving
- [Benchmarks](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/benchmarks.md): what we measured, in charts

**Look it up**

- [Harness spec](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/spec.md) · [HTTP API](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/http-api.md) · [Models](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/models.md) · [Evals](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/evaluating.md) · [Journal](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/journal.md) · [Task confinement](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/task-confinement.md)
- [Every page](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/README.md), including research programs, extensions and the architecture

**For agents**

- Start at [AGENTS.md](https://github.com/FrancescoMrn/hiveloom/blob/main/AGENTS.md); the [skills](https://github.com/FrancescoMrn/hiveloom/blob/main/skills/README.md) cover each stage.
- The same pages ship in the package, and every heading can be opened on its own:

```bash
hiveloom guide --list                      # topics
hiveloom guide improving --toc             # sections of one topic
hiveloom guide 'improving#autopilot'       # one section
```

**Project**

- [Contributing and QA](https://github.com/FrancescoMrn/hiveloom/blob/main/.github/CONTRIBUTING.md)
- [Code of conduct](https://github.com/FrancescoMrn/hiveloom/blob/main/.github/CODE_OF_CONDUCT.md)
- [Security policy](https://github.com/FrancescoMrn/hiveloom/blob/main/.github/SECURITY.md)

Apache-2.0 licensed.
