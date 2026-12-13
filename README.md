<img src="https://raw.githubusercontent.com/FrancescoMrn/hiveloom/main/docs/assets/logo.png" alt="" width="76">

# hiveloom

[![CI](https://github.com/FrancescoMrn/hiveloom/actions/workflows/ci.yml/badge.svg)](https://github.com/FrancescoMrn/hiveloom/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/FrancescoMrn/hiveloom?label=release&color=blue)](https://github.com/FrancescoMrn/hiveloom/releases/latest)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://github.com/FrancescoMrn/hiveloom/blob/main/pyproject.toml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](https://github.com/FrancescoMrn/hiveloom/blob/main/LICENSE)

**Turn a loose problem into an agent that improves from evidence.**

**An agent is a model plus its harness.** hiveloom makes that harness a portable
folder: instructions, tools, context, budgets, stopping rules, and acceptance
checks. Start with a problem and examples of what matters, explore a solution,
and run it against data. Each iteration leaves evidence for the next: results,
validator feedback, costs, and failure patterns.

A builder agent or human defines the operating boundary. An executor model
works inside it; a research director can investigate the evidence and propose
changes. The engine measures those changes, keeps safety policy frozen, and
returns a proposal for review. Improvement is a measured outcome, never a
promise that every iteration will win.

![Task success by model, raw versus the same model inside a hiveloom harness](https://raw.githubusercontent.com/FrancescoMrn/hiveloom/main/docs/assets/01-task-success.png)

Same model, same prompt, same tool — the only difference is the harness. Claude
Haiku goes from 3% to 65%; the three local models move by amounts that are noise
at this sample size, and one is slightly worse. Which is the point:
[the evidence is measured per task and model](#measured-performance), not
assumed.

> **Status:** `1.4.0`. The spec, CLI, Python SDK, runtime, journal/Hive
> memory, generation, gated evolution, packaging, MCP integration, and HTTP
> serving surfaces are implemented, along with playbooks, structured artifacts,
> run control, delegation between harnesses, run-scoped notes and durable
> memory that is selected per task and learned through reviewed reflection,
> signal-driven evolution that locates where failures concentrate and checks
> every change against its own prediction, research programs in which a
> director model improves a harness through experiments a deterministic engine
> measures, and a tamper-evident run journal you
> can fork from, replay, and read in [the workbench](#the-workbench).

## From a problem to a measured solution

You do not need a finished workflow to begin. Describe the job, supply a few
representative requests, and identify what a good result should satisfy.
Construct a first harness through the CLI or use `hiveloom generate` to draft
one. With an eval, research can immediately compare candidates. Without one,
[concepts mode](docs/research.md#11-concepts-mode-no-eval-only-what-you-care-about)
drafts criteria and cases for your approval before experimenting.

1. **Frame the problem.** Define acceptance checks, permitted tools, mutable
   fields, and a budget. A loose goal becomes an explicit evaluation contract.
2. **Explore and measure.** Run cases, inspect the journal and `signal`, then
   test hypotheses against the current harness on the same working cases.
3. **Learn across iterations.** Use observed failures and case comparisons to
   design the next candidate. Stop on the goal, limits, lack of progress, or
   evidence that the allowed changes have reached a ceiling.
4. **Review and repeat.** Confirm a candidate on sealed cases, review its
   proposal, deploy it, and collect new runs and real-world outcomes to inform
   another improvement cycle.

[`ranked-retrieval`](harnesses/ranked-retrieval) walks through an existing eval
and a vocabulary-gap research program. The offline
[`research-lab`](tests/fixtures/harnesses/research-lab) demonstrates both eval
and concepts modes without credentials. See [research programs](docs/research.md)
for the complete loop, contract approval, budgets, and evidence limits.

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
| **Help** | Optional delegation: a harness hands the task to a peer with better measured odds, verifies the answer itself, and charges the peer's cost to its own budget — or names the harness that fits. |

The result is more reliable than a prompt and narrower than a general-purpose
agent: a portable, versioned agent program for a task you can define and check.
CLI edits and model-generated plans use the same transactional construction API,
so invalid changes roll back instead of leaving a half-valid harness.

The interface is agent-native on both sides. A builder agent can inspect the
machine-readable schema and catalog, then create or change the harness through
commands that all support `--json`. Once deployed, another agent can call that
harness as an MCP tool and receive a structured, validator-checked result. The
harness turns broad intelligence at build time into bounded, economical
execution at run time.

This is **task confinement**, not a claim that arbitrary hook code runs in a
virtual machine. Builtin file access is rooted, shell commands are allowlisted,
foreign harnesses are trust-gated, and containers can provide a stronger
deployment boundary. Read [what a harness confines](docs/task-confinement.md)
for the exact boundary.

For prompt injection, the design confines consequences rather than claiming to
recognize every malicious instruction: injected text cannot add capabilities,
authorize spilled data, change frozen policy, or mark its own result successful,
and every outbound boundary screens credentials and configured sensitive data.
The runtime assumes input is untrusted: variable file-reading shell arguments
run only behind an available OS sandbox, while a new HTTP destination needs an
operator allow/deny decision. Repeated automation can pre-approve its hosts in
the `http_get` declaration. These are runtime defaults, not another security
profile a harness author has to assemble correctly.

The *hive* is the collective memory of runs. The *loom* turns task intent and
that evidence into an improvable harness.

## Measured performance

Three checked-in evaluations live in [`evals/`](https://github.com/FrancescoMrn/hiveloom/blob/main/evals/README.md), each with its
harnesses, scoring code, and committed results. They answer three different
questions, and the answers are not the same.

### 1. Does a harness rescue a weak model? (article-extractor)

The [article-extractor benchmark](https://github.com/FrancescoMrn/hiveloom/blob/main/evals/article-extractor/RESULTS.md) evaluates 32
live URLs over three epochs (96 runs per arm). Raw and harness arms use the same
prompt and fetch tool; the difference is the harness scaffolding.

| Model / arm | Task success | Hallucination | Cost per success | p50 latency |
|---|---:|---:|---:|---:|
| Claude Haiku 4.5, raw | 3% | 96% | $0.2212 | 5.8s |
| Claude Haiku 4.5 + hiveloom | **65%** | **11%** | **$0.0186** | 10.3s |
| Claude Sonnet 5, raw baseline | 100% | 0% | $0.0073 | 6.4s |
| Qwen 3 4B, raw / harness | 58% / **69%** | 19% / 16% | local | 3.9s / 6.3s |
| Qwen 3.6 35B, raw / harness | 75% / **84%** | 16% / **0%** | local | 13.5s / 16.4s |
| Gemma 4 12B, raw / harness | **92%** / 90% | 1% / **0%** | local | 26.2s / 9.3s |

The Haiku harness gained 61.5 percentage points over raw Haiku and cut cost per
successful result by 12×. Read the rest of the table before generalising from
that: **Haiku's is the only delta that survives a paired test over the 32 URLs**
(p < 0.0001); the three local models move by 10 points or less, which is noise
at this sample size, and Gemma is slightly worse harnessed. Scaffolding rescues
a model that cannot hold the output contract. It does not improve one that
already can — and it did not beat raw Sonnet, which wins outright on both
success and cost.

Hallucination is the more robust signal, because the effect sizes are large
relative to the sample. Every output is checked verbatim against a re-fetch of
the live page:

![Hallucination rate, raw versus harnessed](https://raw.githubusercontent.com/FrancescoMrn/hiveloom/main/docs/assets/02-hallucination.png)

![Cost per successful extraction](https://raw.githubusercontent.com/FrancescoMrn/hiveloom/main/docs/assets/03-cost-per-success.png)

### 2. Does it still earn its place on frontier models? (article-digest)

[article-digest](https://github.com/FrancescoMrn/hiveloom/blob/main/evals/article-digest/RESULTS.md) runs an output-heavy task —
a 120-200 word original summary plus five verbatim quotes and a verbatim
outline — on Claude Opus 5 and Sonnet 5. Both arms go through hiveloom with the
same prompt, tool, guardrails, and loop policy; the raw arms only drop the
validators and `loop.require_verification`, so the measured delta is
**validators plus retry-with-feedback, and nothing else**.

| Arm | Success | Hallucinated quotes | Cost per success |
|---|---:|---:|---:|
| Opus 5 + hiveloom | **100%** | 0% | $0.0383 |
| Opus 5, raw | 80% | 0% | $0.0320 |
| Sonnet 5 + hiveloom | **100%** | 0% | $0.0142 |
| Sonnet 5, raw | 80% | 0% | $0.0141 |

Neither model fabricated anything. What the raw arms lost was the *contract*:
one run emitted invalid JSON, another a quote outside the required length. The
harness is not buying accuracy from a frontier model — it is buying the tail
of contract compliance, at roughly unchanged cost per success.

### 3. What do frontier models still get wrong? (page-audit)

[page-audit](https://github.com/FrancescoMrn/hiveloom/blob/main/evals/page-audit/RESULTS.md) targets what remains: exhaustiveness
past a truncated tool view, aggregation, and date arithmetic. The fetch tool
clips its digest, and half the pages have more headings than the digest shows,
so no complete answer is reachable from the tool alone. The metric that matters
is not success but whether a wrong answer arrives **labelled**.

| Arm | Silently wrong | Flagged (`verify_failed`) |
|---|---:|---:|
| Opus 5 + hiveloom | **0/6** | 1/6 |
| Opus 5, raw | 5/6 | 0/6 |
| Sonnet 5 + hiveloom | **0/6** | 1/6 |
| Sonnet 5, raw | 3/6 | 0/6 |

Raw arms confidently returned truncated heading lists and off-by-one day
counts. The harnessed arms either recovered on retry or exited `verify_failed`
— they never returned a wrong audit as a success. That is the property a
downstream automation can actually build on.

Prompt caching (on by default for the `claude` provider) compounds this: in a
live measurement on a 7k-token harness prompt (Haiku 4.5, two-turn run), the
first run wrote the prefix to cache and every later run inside the cache TTL
read it back at a tenth of the input price — **$0.0019 per warm run vs $0.0100
cold, an 81% reduction**. A harness runs the same prompt shape every time,
which is exactly the workload prompt caching rewards.

![Prompt caching, cold versus warm run cost](https://raw.githubusercontent.com/FrancescoMrn/hiveloom/main/docs/assets/04-prompt-caching.png)

That is the point of versioned evals: harness value is measured per task and
model, not assumed — it can be a rescue, a compliance floor, or nothing at all.
Sample sizes, scoring code, and caveats are in
[`evals/README.md`](https://github.com/FrancescoMrn/hiveloom/blob/main/evals/README.md).

## Install

An embedding host application can install the Python SDK with
`pip install hiveloom`. The base install includes the standard-library
`HarnessServer` and leaves out CLI, MCP and web dependencies.

For the quickstart and scripts that call `hiveloom`, change the previous
bare requirement to the CLI extra and refresh your environment and lockfile.

```bash
uv add "hiveloom[cli]"
# or: pip install "hiveloom[cli]"
```

| Requirement | What it adds |
|---|---|
| `hiveloom[cli]` | CLI commands, including the simple HTTP server (`hiveloom serve`) |
| `hiveloom[server]` | CLI, control plane, keys, MCP client and server (including harnesses with `mcp_servers`) |
| `hiveloom[ui]` | CLI and the Python web dependencies for `hiveloom ui` |
| `hiveloom[server,ui]` | All runtime features for existing deployments |

The workbench frontend stays on npm. For MCP harnesses in the workbench,
install both `server` and `ui`.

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
[`ranked-retrieval`](harnesses/ranked-retrieval). It includes `eval.yaml` and a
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

Prefer not to type any of that? The workbench is a chat-first UI for building,
running, debugging, and improving harnesses without first learning the CLI or
the spec language — and it is the best way to *read* what a harness actually
did.

```bash
uv add "hiveloom[ui]"
npx hiveloom-workbench      # workbench http://127.0.0.1:8770
```

![The hiveloom workbench: the copilot conversation on the left, the selected harness's workspace on the right](docs/assets/workbench-chat.png)

[Open the complete workbench tour](docs/workbench.md).

You talk to a bundled copilot that holds constrained tools for creating,
validating, dry-running, executing, diagnosing, measuring, and proposing
improvements to a *target* harness. But chat is never the only route to a fact:
selecting a harness opens its workspace beside the conversation, with the exact
framework state in seven tabs — **Use** (its generated interface), **Overview**,
**Runs**, **Trace**, **Versions**, **Spec**, and **Improve**.

- **Read a run properly.** The Trace tab shows the whole journal: filters,
  integrity result, event payloads, the folded context at any model call, timing,
  and fork controls. This is the shape a terminal is worst at.
- **Steer a live run.** Stop it, queue and *edit* steering messages before the
  loop drains them, switch its playbook, or hot-swap its model — all at the next
  turn boundary, through the same `RunControl` the SDK exposes.
- **Fork a failure and compare.** Re-enter a failed run at the turn it went
  wrong, change one thing, resume, then put the two versions side by side with
  their deltas and changed failure signatures.
- **Hand it to someone.** `create_interface` writes a dependency-free page into
  `<harness>/interfaces/default/index.html` and previews it in a sandbox, so a
  harness stops being a CLI invocation.

Applying an improvement is always a distinct human action, and the frozen safety
fields stay frozen: the UI goes through the same `construct` API as everything
else. It ships separately on purpose — `hiveloom` is what runs a harness in
production and stays small for it, so nobody deploying one carries a UI they
will never open. One `npx` command fetches the interface, its Python API, and
the launcher that wires them together; it runs against whatever interpreter
has the workbench dependencies.

Full tour: [docs/workbench.md](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/workbench.md).

## Demo harnesses

Three demos live in [`harnesses/`](https://github.com/FrancescoMrn/hiveloom/tree/main/harnesses), each solving a real task
end to end with a real model, with a README that states what it proves and the
evidence to look for. The [gallery](https://github.com/FrancescoMrn/hiveloom/tree/main/harnesses#by-capability) indexes them
by capability.

| harness | the job, and what it shows |
|---|---|
| [`ticket-triage`](https://github.com/FrancescoMrn/hiveloom/tree/main/harnesses/ticket-triage) | triages a 26-ticket support queue read from an MCP ticket system (FastMCP over stdio, tools joining the loop as `mcp__tickets__*`), reads fanned out in parallel, the report checked against the system of record — every open ticket once, no invented ids |
| [`ranked-retrieval`](https://github.com/FrancescoMrn/hiveloom/tree/main/harnesses/ranked-retrieval) | answers engineering questions from a knowledge base in the words people actually use: structured tool phases, a deterministic search-and-verify tool and grounded IDs, measured by a local eval (recall, nDCG, hallucination rate) and improved by a research program |
| [`log-forensics`](https://github.com/FrancescoMrn/hiveloom/tree/main/harnesses/log-forensics) | investigates a 77 KB production log through OS confinement around an allowlisted shell, the oversized result spilled and read back by handle, with `recall_runs` scoped to one harness version |

`devtools/ui/dev.sh --showcase` seeds copies of all three in the workbench with
real history — runs, a resumed fork, an eval, a measured evolution and a
research program — and further worked examples, most of them offline, live
with the test suite in [`tests/fixtures/harnesses/`](https://github.com/FrancescoMrn/hiveloom/tree/main/tests/fixtures/harnesses).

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

Every run writes an append-only JSONL journal that is progressive,
self-describing, and tamper-evident. The conversation is recorded **once**,
message by message, so a `model_call` references the folded context instead of
re-snapshotting it — on a 12-call run that cut the trace from 676 KiB to 184 KiB.
Each line commits to the sha256 of the line before it, and `run_started` carries
the spec plus a `path -> sha256` manifest of every behavioural file, so the
harness that ran is *in* the record.

```bash
hiveloom trace <run_id> --verify         # intact: 61 events, chain unbroken
hiveloom trace <run_id> --materialize 42 # the exact request sent at seq 42
```

A broken chain names the line it broke at; a pre-1.0 trace is reported as
`unchained` rather than broken, because "we cannot tell" is a different answer
from "it was tampered with". [Full reference](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/journal.md).

## Forking a run

A fork re-enters a finished run at one of its model calls and replays the
identical prefix against a changed harness — the same failure from the turn
where it went wrong, rather than a fresh run that may not reproduce it.

```bash
hiveloom fork <run_id> --list                       # the model calls you may re-enter
hiveloom fork <run_id> --at <seq> --name probe      # -> <harness>/.hiveloom/forks/probe
hiveloom run <harness>/.hiveloom/forks/probe --resume
hiveloom lineage <run_id>                           # parent and forks, on their shared prefix
```

Forks live **inside the harness they came from**, under `.hiveloom/forks/`. A
fork is an experiment *on* a harness rather than a harness of its own, so
archiving the harness takes its experiments with it, a directory of harnesses
stays a directory of harnesses, and the parent's file tools — rooted at the
harness folder, which they do not descend into `.hiveloom` from — cannot reach
the experiment. Forking a fork puts the new one beside it under the same
original harness rather than nesting deeper; `fork.yaml` is what records who
came from whom. The workbench shows forks nested under the harness that
contains them.

`--model` makes the commonest edit at fork time in one step — replay this exact
prefix on a different model, so both arms keep their own fitness bucket:

```bash
hiveloom fork <run_id> --name on-sonnet --model claude-sonnet-5
```

A run's model can also move *mid-flight* — declaratively, because a playbook may
declare its own `model:` (profile cheaply, decide expensively, in one
conversation), or imperatively through `RunControl.switch_model`. Both fields are
frozen from evolution, and a run whose model moved is held out of its version's
fitness bucket and reported separately: it did not execute the harness as
declared.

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
hiveloom mcp serve ./my-harness ./other-harness
```

`run --dry-run` makes no model call, but declared MCP servers are contacted
because their tools are discovered eagerly. `serve` provides `/healthz` and
`/runs`; the separately documented `control-plane` is a scoped,
bearer-authorized, non-production operational API.

`mcp serve` is the agent-facing front door: it exposes each harness as an MCP
tool (`run_<name>`) plus a `list_harnesses` tool that carries each harness's
measured success rate and cost, so any MCP-capable agent can pick a harness on
evidence and delegate a task to it — getting back a structured,
validator-checked result instead of improvising the task itself. Input is
always treated as literal text, and untrusted directories fail at startup
(approve them with `hiveloom trust`; startup errors go to stderr, never to the
protocol channel). Register harnesses once with `hiveloom registry add <dir>`
and serve them all with `--registered`; add `--http` (with `HIVELOOM_API_KEY`)
to serve over streamable HTTP instead of stdio. `--concurrency N` bounds
parallel runs; `--max-depth N` (default 3) bounds delegation chains. A run that
could not start at all comes back as `status: "error"` with the reason — data,
not a protocol failure.

The calling agent can be another harness: give it an `mcp_servers` entry
pointing at a peer's `hiveloom mcp serve` and its `run_<name>` tools join the
loop. Forward the credential explicitly
(`env_from_host_env: {ANTHROPIC_API_KEY: ANTHROPIC_API_KEY}` for stdio,
`header_env: {X-API-Key: HIVELOOM_API_KEY}` for HTTP — a stdio child is spawned
with a minimal environment, and only `HIVELOOM_HOME`/`HIVELOOM_DB` are passed
through so the peer shares this machine's Hive), and set `timeout_seconds` to
cover the peer's whole run. The peer's run is recorded as a child of the
caller's, and a chain that grows too deep or loops back is refused. See
[docs/spec.md](docs/spec.md#harness--harness).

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

## Safety invariants

- Evolution cannot change `id`, `guardrails`, `model`, `logging.redact`,
  `extensions`, `hooks`, `mcp_servers`, `confinement`, `egress`,
  `evolution.auto_propose`, `evolution.reflect`, `evolution.trace_excerpts`, `evolution.objectives`,
  or the `memory` budgets. Opt-in excerpts are
  re-redacted and bounded
  before they reach the proposing model.
- The cost guardrail defaults on at `$1.00`.
- The shell tool is disabled unless explicitly configured and remains
  allowlist-only.
- Redaction runs before trace persistence.
- Provider egress screens the final request after request hooks.
- Foreign harness code is trust-gated before loading.
- A delegated peer run is depth- and cycle-bounded, capped at a share of the
  parent's remaining budget, and counted into the parent's cost.

## Documentation

- [Task confinement: the product boundary](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/task-confinement.md)
- [Agent entry point](https://github.com/FrancescoMrn/hiveloom/blob/main/AGENTS.md) and [lifecycle skills](https://github.com/FrancescoMrn/hiveloom/blob/main/skills/README.md)
- [Evaluations](https://github.com/FrancescoMrn/hiveloom/blob/main/evals/README.md)
- [Local eval SDK and spec](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/evaluating.md)
- [Harness spec](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/spec.md)
- [Architecture](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/architecture.md)
- [The workbench](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/workbench.md)
- [Evolving autonomously (research programs)](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/research.md)
- [Journal, forks, and model swaps](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/journal.md)
- [Delegation between harnesses](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/delegation.md)
- [Models and providers](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/models.md)
- [Extensions](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/extending.md)
- [Deployment and evolution](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/deploying-and-evolving.md)
- [Control plane](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/control-plane.md)
- [Link/sync protocol](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/sync-protocol.md)
- [Contributing and QA](https://github.com/FrancescoMrn/hiveloom/blob/main/CONTRIBUTING.md)
- [Code of conduct](https://github.com/FrancescoMrn/hiveloom/blob/main/CODE_OF_CONDUCT.md)
- [Security policy](https://github.com/FrancescoMrn/hiveloom/blob/main/SECURITY.md)

Agent guidance ships in the wheel: `hiveloom guide --list`.

Apache-2.0 licensed.
