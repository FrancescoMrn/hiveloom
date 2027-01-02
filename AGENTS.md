# hiveloom for agents

hiveloom starts from **agent = model + harness**. It turns the harness for one
repeatable task into a self-contained folder (`harness.yaml` + code hooks) that
confines the task, tools, loop policy, context, budgets, guardrails, and
verification around a small executor model. A capable builder agent can declare
that boundary; the executor then runs inside it repeatedly. The CLI is
agent-native: every command has `--json`, every mutating command validates the
whole spec and rolls back on error, and the contract is machine-emittable
(`hiveloom schema --json`). This file is the entry point for an agent driving
the library; humans should start at [README.md](README.md).

A task can start as a loose problem and example requests. Build a first
harness, then use an eval or concepts-mode research to make acceptance criteria
explicit. The director explores candidates using accumulated run evidence; the
engine measures them, confirms on sealed cases, and queues a reviewable change.
New runs and real-world outcome labels inform later cycles. Improvement must
be measured; neither a passing shape check nor another iteration guarantees it.

## North star

hiveloom turns recurring, business-critical work into **bounded workers that
measurably improve from their own production evidence**. A strong model builds
and improves the harness, a small model runs it, and safety policy never
evolves. General agents explore; hiveloom operationalizes.

When a choice is open, take the option that keeps these true:

1. **Success is checkable.** Every harness has deterministic acceptance
   checks. If you cannot state one, say so before building: the task may be
   the wrong shape (`build#is-a-harness-the-right-shape`).
2. **Small at run time.** Put intelligence into the harness (steps, tools,
   skills, confined helpers), not into a larger executor. Do not swap in a
   bigger model to make a task pass unless the user asks for it.
3. **Evidence before change.** Improve from runs, `signal`, and outcome labels.
   Keep a change only when it was measured, and never report an improvement
   you did not measure.
4. **Safety stays frozen.** Ground rule 4 holds even when breaking it would
   make the task pass.
5. **Results are white-box.** Leave a diff, a proposal, or a journal a human
   can audit. No silent edits.
6. **Loose and recurring means self-improving.** For a task described in a
   sentence that will run many times, start with `bootstrap` and choose the
   promotion mode by how much review the user wants
   (`improving#choose-a-mode`).

## Ground rules

1. **Never hand-edit `harness.yaml`.** Construct via `init`/`add`/`set`/
   `remove`; improve via `evolve`; rename a legacy document field via
   `migrate`. These paths validate and roll back — hand edits bypass that.
2. **Always pass `--json`** and branch on the result and the exit code:
   `0` success · `1` verify failed · `2` guardrail halt · `3` spec/validation
   error · `4` runtime error · `130` `eval run`/`eval resume` interrupted (run
   `eval resume`).
3. **The catalog is the truth for builtin and extension-registered entries.**
   If `hiveloom catalog <kind>` doesn't list one, it doesn't exist. Check
   `hiveloom extensions` — installed packs may have widened the catalog. MCP
   tools are the named exception: servers expose them dynamically at run time,
   so inspect them with `hiveloom mcp list-tools`.
   `http_get` destinations are capabilities too: declare repeatable hosts in
   the tool's `hosts` parameter. An undeclared host needs an interactive
   operator decision and is denied in non-interactive/`--json` runs.
4. **Never weaken the safety layer**: `guardrails`, `model`, `logging.redact`,
   `input_schema`, `egress`, `confinement`, `extensions`, `hooks`, `mcp_servers`,
   `evolution.auto_propose`, `evolution.reflect`, `evolution.trace_excerpts`,
   `evolution.objectives`, `evolution.autopilot`, and the `memory` budgets are frozen from evolution;
   the cost guardrail defaults on; `shell` is allowlist-only; foreign harness
   folders are trust-gated before their code loads. Don't route around any of
   this on a user's behalf.
5. **Free exploration is free.** `schema`, `catalog`, `explain`, `validate`,
   `extensions`, `guide`, `signal`, `assess`, and `run --dry-run` never call the
   model API. A harness with `mcp_servers` is the one exception to "free":
   its tools are discovered eagerly, so `run --dry-run` does perform real
   local/network I/O against those declared servers (see `docs/spec.md`).
   `run`, `generate`, and `evolve` need credentials for their configured
   provider when that provider requires them (for example,
   `ANTHROPIC_API_KEY` for the default provider).

## Choose a path

| The situation | Do this | Read |
|---|---|---|
| A loose, recurring task and a few example inputs | `bootstrap`: self-improving from the first run | `improving#bootstrap-a-self-improving-harness` |
| Precise requirements, built step by step | `init`/`add`/`set`, then `validate` and `run --dry-run` | `build#step-2--construct-incrementally` |
| Labelled cases exist, or quality must be a number | An eval, then `evolve --experiment` | `evaluating`, `improving#measure-on-an-eval-evolve---experiment` |
| A harness is failing in production | `signal`, then `evolve --propose`, review, `assess` | `improving#locate-hiveloom-signal`, `evolve#prove-the-mutation-helped` |
| Improve unattended, inside a budget | `evolve --research`, or autopilot | `research#commands`, `improving#read-autopilot-status` |
| A backend should call the result over HTTP | `init`/`bootstrap` into `hiveloom/harnesses/<slug>`, `trust`, then `serve ./hiveloom` | `ship#serve-over-http`, `http-api` |
| A person asks in plain words, or you do not know which harness it is for | `ask "<words>" -d ./hiveloom --json`; over HTTP `POST /v1/messages` | `http-api#the-project-address` |
| The files to read are in the user's S3 bucket | `buckets` in `project.yaml`, then `bucket://<name>/<path>` in `file_ids`; never ask for a key | `http-api#files-that-stay-in-your-bucket`, `http-api#access-to-the-bucket-without-keys` |
| You want to know which harness is missing | `requests -d ./hiveloom --json`, then `bootstrap` one after the user agrees | `http-api#requests-nobody-took` |
| The product learns what the right answer was | `POST …/outcomes` or `outcome --corrected-output` | `http-api#outcomes-and-corrections` |
| A run went wrong and the cause is unclear | `trace`, `fork`, `run --resume` | `journal#forking-a-run` |
| You need a worked example to imitate | The three use cases | `use-cases` |

The `Read` column holds *pointers*; the section after the skill map explains
them.

## Task → skill map

Focused skills live in [`skills/`](skills/README.md); the compact all-in-one
variant is the root [`SKILL.md`](SKILL.md). Both ship inside the package, so
without a checkout of this repository read them with `hiveloom guide --list`,
then `hiveloom guide <topic>` (`hiveloom guide` alone prints this file). The
reference documents below also ship as guide topics: for example,
`hiveloom guide confinement`, `hiveloom guide spec`, or
`hiveloom guide architecture`.

| You are asked to… | Load | Core commands |
|---|---|---|
| Create a harness for a task | [`skills/hiveloom-build`](skills/hiveloom-build/SKILL.md) | `schema --annotated`, `catalog`, `init`, `add`, `set`, `validate`, `run --dry-run`, `generate`, `bootstrap` |
| Run one / debug a run / check stats | [`skills/hiveloom-run`](skills/hiveloom-run/SKILL.md) | `run [--json\|--stream\|--dry-run\|--resume]`, `ask`, `requests`, `trace [--materialize\|--verify]`, `stats`, `metrics` |
| Define, run, report, or compare an eval | [`skills/hiveloom-eval`](skills/hiveloom-eval/SKILL.md) | `eval schema`, `catalog datasets\|scorers`, `eval validate`, `eval run\|status\|resume`, `eval report\|compare`, `metrics` |
| Re-run a failure from where it broke | [`skills/hiveloom-run`](skills/hiveloom-run/SKILL.md) | `fork <run_id> [--list\|--at]`, `run <dir> --resume`, `lineage` |
| Improve a failing harness | [`skills/hiveloom-evolve`](skills/hiveloom-evolve/SKILL.md) | `signal`, `evolve [--yes\|--propose\|--experiment]`, `assess`, `proposals list\|show\|apply\|reject`, `memory list\|show\|add\|forget`, `stats` |
| Improve a harness autonomously (research or usage-driven autopilot) | [`skills/hiveloom-evolve`](skills/hiveloom-evolve/SKILL.md) | `evolve --research`, `autopilot status\|run\|pause\|resume\|rollback`, `research init\|step\|run\|status\|report\|stop`, `proposals apply` |
| Add capabilities / custom LLM provider | [`skills/hiveloom-extend`](skills/hiveloom-extend/SKILL.md) | `extensions`, `models probe`, `ExtensionAPI`, `~/.hiveloom/models.yaml` |
| Ship / receive / serve / deploy-and-evolve loop | [`skills/hiveloom-ship`](skills/hiveloom-ship/SKILL.md) | `package [--docker [--serve]]`, `trust`, `serve`, `outcome`, `cloud link\|push\|pull\|sync`, `stats` |

A harness with `evolution.auto_propose.enabled: true` may already have queued a
`trigger=auto` proposal after a failing `run` — check `proposals list` before
assuming you need to run `evolve --propose` yourself. It only ever drafts;
applying still needs an explicit `proposals apply`. A harness that declares the
opt-in `propose_memory` tool can also queue `trigger=executor` rows: durable
lessons the run itself offered, reviewed the same way and curated with
`hiveloom memory`.

## Point at one part of a document

Every heading of every guide topic is addressable. A pointer is
`<topic>#<anchor>`; the anchor is the heading's GitHub slug, so a pointer and a
link fragment (`docs/improving.md#autopilot`) are the same text.

```bash
hiveloom guide --list --json              # the topics
hiveloom guide improving --toc --json     # its sections: anchor, title, lines
hiveloom guide improving --section autopilot
hiveloom guide 'improving#autopilot' --json
```

- Read one section when you need one fact. Load a whole skill when you are
  doing that stage of the lifecycle.
- When you hand work to another agent or cite a rule to a user, give the
  pointer, not a paraphrase.
- An unknown anchor exits `3` and names the nearest ones.

Sections agents need most:

| Need | Pointer |
|---|---|
| What each exit code means and what to do next | `run#interpret-the-exit-code--always` |
| What a harness confines, and what it does not | `confinement#what-the-harness-confines`, `confinement#what-task-confinement-does-not-mean` |
| The stance on prompt injection | `confinement#prompt-injection-confine-the-consequences` |
| What evolution can never change | `confinement#what-evolution-can-never-change` |
| Proving that a change helped | `evolve#prove-the-mutation-helped` |
| Confined Python helpers | `improving#confined-python-helpers` |
| The living dataset and the sealed holdout | `improving#what-it-learns-from` |
| Promotion tiers and automatic rollback | `improving#choose-a-mode`, `improving#promotion-and-rollback` |
| Autopilot status fields and trigger reasons | `improving#read-autopilot-status` |
| Research budgets and stop conditions | `research#budget`, `research#stop-conditions` |
| Packaging, and trusting a received folder | `ship#package`, `ship#trust-receiving-a-harness` |
| Deployment topologies | `deploying#deployment-topologies` |
| Every HTTP route, and what each error means | `http-api#routes`, `http-api#errors` |
| Project folders and `project.yaml` | `http-api#projects-and-slugs` |
| One address for several harnesses, and what none could do | `http-api#the-project-address`, `http-api#requests-nobody-took` |
| Checked results and plain replies | `http-api#results-and-replies` |
| How words become typed input, and what `missing` means | `http-api#words-become-fields` |
| What a project is for, and what it refuses | `http-api#what-the-project-is-for` |
| Deploying a project, and conflicts | `ship#deploy-a-project-to-a-cloud-server` |

## Reference docs

One page per subject, all listed in [docs/README.md](docs/README.md) and by
`hiveloom guide --list`:

| Topic | Holds |
|---|---|
| `spec` | every section of `harness.yaml`, builtins, stored results, notes, memory, playbooks, MCP servers |
| `confinement` | what is limited and how, the frozen list, outgoing data, what is not promised |
| `improving` | `signal`, `evolve`, the review queue, `assess`, `--experiment`, lessons, autopilot |
| `research` | charters, tool modes, budgets, stop conditions, concepts mode |
| `http-api` | the routes, sessions, files, outcomes and errors of `hiveloom serve` |
| `evaluating` | eval documents, datasets, scorers, resume, reports |
| `journal` | the run record, verification, forks, model swaps, metrics |
| `models` | providers, prices, caching, reasoning, `models.yaml` |
| `extending` | packs, providers, hooks, trust, SDK embedding |
| `deploying`, `sync-protocol` | where a harness can run; the contract of a server it links to |
| `workbench`, `use-cases` | the UI; three worked examples |
| `architecture` | the package map and the rules for changing hiveloom itself |

[harnesses/](harnesses/README.md) has three demos that each solve a real task with a
real model: `ticket-triage`, `ranked-retrieval` and `log-forensics`. Offline labs for
playbooks, memory, signals and research are in
[tests/fixtures/harnesses/](tests/fixtures/harnesses/). Change any of them through the
CLI, not by editing `harness.yaml`.

## Vocabulary

- **Harness** — the folder (`harness.yaml` plus code hooks) that confines one
  task.
- **Project** — a `hiveloom/` folder with `project.yaml` and one folder per
  harness, served and deployed together. A harness's folder name is its slug.
- **Router** — the part of `hiveloom serve` and `hiveloom ask` that picks a harness
  for a request to the project address and follows a task that is handed back.
- **Session** — a conversation `hiveloom serve` keeps for the caller.
- **Builder** — the capable agent (you) or human who declares the boundary.
  **Executor** — the small model that works inside it. **Director** — the model
  that designs experiments in research and autopilot. The engine, never the
  director, measures them.
- **Journal** — the tamper-evident record of one run. **Hive** — the local
  store of runs, friction, outcomes, and memory across runs.
- **Living dataset** — cases harvested from real use: a `working` split that
  experiments may read, and a sealed `regression` split used only to confirm.
- **Autopilot** — the usage-driven loop: harvest, milestone cycle, tiered
  promotion, live rollback.
- **Workbench** — the local development UI (`hiveloom ui`).
- **Linked mode** — `hiveloom cloud …` pairs a project or harness folder with a server that
  implements the link protocol (`sync-protocol`). Use it only with a server URL
  and token the user supplies; do not assume a hosted account exists.

## Working on hiveloom itself

Dev setup, test, and lint workflow: [CONTRIBUTING.md](.github/CONTRIBUTING.md)
(`uv sync --extra dev`, `uv run pytest`, `uv run ruff check .`). Tests must not
need credentials or network — use the fake provider and `$HIVELOOM_HOME`
isolation as the existing tests do. `architecture#the-pieces` maps the package;
a module that moves keeps its old import path through `src/hiveloom/_compat.py`.

Documentation has two audiences; write for one at a time:

- **For people** (`README.md`, `docs/use-cases.md`): short, in points, one
  runnable example per idea, a use case before a concept, no internals.
- **For agents** (this file, `skills/`, the reference docs): exact commands,
  JSON fields, exit codes, and decision rules. Give each fact its own heading
  so it has a pointer.
- A command, default, or number in a doc is one you ran or read in the code.
- A flow is a `mermaid` block: GitHub and the docs site draw it. Look at the drawing
  before you keep it; `loop`, `call` and `end` cannot be names in it, and `<x>` in a
  label disappears. A folder tree stays text.
- Renaming a heading changes its anchor. `tests/repo/test_guide_sections.py` fails
  until every pointer and link to it is updated.
