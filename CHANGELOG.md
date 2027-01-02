# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.0.0] - 2027-01-02

The backend release: a harness is an HTTP API your application calls, a project
holds several of them, and a harness can improve itself inside a budget.

This is a major version because commands, settings and Python modules that
overlapped with the HTTP API are gone. Upgrading from 1.4: read [Removed](#removed)
first. A `harness.yaml` written for 1.4 still loads. Workbench 0.2.0 does not start
with this version: use `npx hiveloom-workbench@latest`.

### Added

- **`hiveloom bootstrap`** starts a self-improving harness from one sentence and a
  few example inputs (`hiveloom generate --self-improving` does the same).
- **Autopilot** (`evolution.autopilot`, off unless you bootstrap or enable it). It
  collects cases from real runs and outcomes, tests changes on them, confirms them
  on cases it never read, and restores the previous version when live results fall.
  It stops at `max_usd_per_cycle` and `max_total_usd`. `hiveloom autopilot
  status|run|pause|resume|rollback` controls it; `mode: manual` keeps every change
  waiting for your review. See [Improving a harness](docs/improving.md#autopilot).
- **Confined tools.** `hiveloom add tool --code … --confined` runs a Python tool in a
  separate process with no network, a clean environment and no access to
  `.hiveloom/`.
- `hiveloom guide <topic> --toc` lists the sections of a document, and `--section`
  (or `<topic>#<anchor>`) prints one.
- **`hiveloom serve` is now the backend API of a harness.** Under
  `/v1/harnesses/{slug}/` (and `/v1/` for a single harness): typed runs,
  sessions with their history and files, `sync`, `stream` (NDJSON or
  server-sent events) and `async` modes, steering or queueing a message while a
  session is busy, signed callbacks with retries, file uploads, data
  collections a confined tool can query and a caller can page through, outcomes, idempotency keys, and an
  OpenAPI document per harness. Reference: `hiveloom guide http-api`.
- **Projects.** A `hiveloom/` folder with `project.yaml` holds several harnesses
  that are served, packaged and deployed together. `init`, `bootstrap` and
  `generate` create it for a path written as `hiveloom/harnesses/<slug>`;
  `hiveloom init <folder> --project <name>` creates an empty one.
  `hiveloom package <project> --docker --serve` builds one image for all of it,
  and `hiveloom ui <folder>` opens the workbench on it.
- **One address for a project.** `POST /v1/messages` on a server with several harnesses
  picks the harness from what each one says it does. A harness can hand a task back as
  not its own or too big, and it goes to another one. `GET /v1/requests?status=unrouted`
  lists what no harness could do. `router.model` in `project.yaml` sets the model that
  picks. See [The project address](docs/http-api.md#the-project-address).
- **Plain words work for a harness with an `input_schema`.** A short model call reads
  the fields from the message, code checks them, and the run goes on as with typed
  input. When a needed field is missing, the answer is one question and `missing` names
  the field. See [Words become fields](docs/http-api.md#words-become-fields).
- **`description` in `project.yaml`** says what a project is for. A request that is for
  something else ends as `out_of_scope` instead of filling the list of missing harnesses.
- **Files and data for a whole project**: `/v1/files` and `/v1/data`. Every harness can
  read them, and `POST /v1/messages` takes their `file_ids`.
- **Files can stay in your own AWS S3 bucket.** Connect a folder under `buckets` in
  `project.yaml` and name a file as `bucket://<name>/<path>` in `file_ids`. It is copied
  for that run only. The server signs in with the AWS role or workload identity of its
  machine, so no key is needed, and no link to the file is made. Needs `pip install 'hiveloom[s3]'`. See
  [Files that stay in your bucket](docs/http-api.md#files-that-stay-in-your-bucket).
- **`hiveloom ask "<words>"`** asks a project without a server, with `--file` and
  `--session`, and **`hiveloom requests`** lists what no harness could do.
- **A harness with an `output_schema` can also answer in plain words.** A message
  gets a checked `result` or a `reply`, and `kind` says which. Runs, the CLI and evals
  still accept a checked result only; `expect: "any"` (`--expect any`) opens them, and
  `expect: "result"` makes a message strict. Replies count in no success rate.
- **`corrected_output` on outcomes**, over HTTP and as `hiveloom outcome
  --corrected-output`. In an autopilot harness the correction becomes a graded
  case, so later versions are measured against it.
- **`input_schema`** in `harness.yaml`: `run` and `serve` refuse input that does
  not match before any model call. Existing harnesses keep their version hash.
- **`hiveloom cloud login` and `deploy`, and `cloud link --project`** with `push`,
  `pull` and `sync` for a whole project. All of it is optional and has no default
  server: hiveloom runs on its own, and a token only goes to an address you give. A harness that changed on both sides is reported, never overwritten
  without `--force`.
- `usage` (total tokens) in every run result.
- [Benchmarks](docs/benchmarks.md): what we measured on current and earlier
  models, in charts. A new suite, `evals/accounts-payable`, measures what a check
  and rules in code add on Claude Haiku 5.5, Sonnet 5.6 and Opus 5.6.
- Claude Opus 5.6, Sonnet 5.6, Haiku 5.5, Fable 5.2 and Mythos 5.2 are in the
  builtin catalog, with their prices. The defaults have not changed.
- **The workbench shows autopilot, its test cases, and served conversations.**
  Improve sets the promotion mode, starts, pauses or rolls back autopilot, and
  lists the open cases (sealed ones are only counted). Use lists the conversations
  a backend holds through `hiveloom serve`. This is `hiveloom-workbench` 0.3.0, which
  needs hiveloom 2.0.0 or later.

### Security

- **Evolution can no longer remove or loosen a playbook's own `validators`.** Where
  `playbooks` was mutable, as in a bootstrapped harness, a proposal could rewrite the
  list without them, and autopilot could apply it. List `verify.validators` under
  `evolution.mutable` if your checks are meant to evolve.

### Changed

- **The documentation is shorter, with one page per subject** and an index in
  [docs/README.md](docs/README.md). [Improving a harness](docs/improving.md)
  replaces the pages on signal-driven evolution and autopilot,
  [Deploying a harness](docs/deploying.md) replaces deploying and evolving, and
  everything about limits is in [Task confinement](docs/task-confinement.md).
  `hiveloom guide signal` opens the new page.
- **The three demos run as one backend**: `hiveloom serve harnesses`. `log-forensics`
  now checks its three facts against the log. Before, it checked only the shape of the
  answer, so a wrong error count could end as `success`.
- `hiveloom serve` runs up to four requests at once by default, with one-shot
  runs of the same harness still one at a time. It was one in total.
  `--concurrency 1` restores that.
- The workbench's start page offers example tasks that fill the composer, and
  suggests only what fits the harness or run you selected. The composer names the
  harness, the Git branch and the run a message is about, and switches harness
  from there.
- **The Python package is grouped by subject.** The modules that sat loose at the
  top of `hiveloom` now live in the folder that owns them, `runtime` holds
  `loop`, `context`, `guardrails` and `safety`, `evolve` holds `research` and
  `autopilot`, and `harness` holds `generate` and `bootstrap`. The CLI is one
  module per command group. Every old module path still imports the same module
  (`hiveloom.construct` is `hiveloom.harness.construct`). Private helpers of `hiveloom.cli`,
  `hiveloom.cloud` and `hiveloom.evals` moved with their code and are no longer
  attributes of those names.
- A served harness that no longer loads answers `500 harness_error`, not `422`: the caller sent nothing wrong.
- Without `HIVELOOM_API_KEY`, `serve` refuses requests that come from a web page.
- An image built with `--docker --serve` keeps its state in `/state`, and
  installs the dependencies in the harness's `pyproject.toml`.

### Fixed

- **A validator that returns the pair `(False, "why")` fails the run.** It counted
  as passed, because a tuple with something in it is true. If one of your
  validators returns a pair, runs that used to report success can now be retried
  with its feedback, or fail.
- A confined tool can open a SQLite database on macOS. The sandbox hid the
  folders above the working directory, which SQLite has to see.
- A confined tool works when the harness folder is under a temporary directory
  and the run has its own working directory.
- `hiveloom serve --json` prints its startup line at once when the output is a
  pipe.
- A harness that sets `model.temperature`, `top_p` or `top_k` works again with
  version 2 of the `anthropic` package, on the Claude models that accept them.
  Every call failed with a 400.
- On Claude Haiku 5.5, which refuses `model.temperature`, the setting is left
  out instead of failing the run.
- A run on Sonnet 5.6, Opus 5.6 or Fable 5.2 no longer fails when hiveloom changes the
  conversation after the model has reasoned, for example by compacting it.
- Cache reads on Opus and Sonnet 5.5 and 5.6, and on Fable and Mythos 5.1, are
  priced at their real rate. They were counted at two to four times the cost, so
  `max_cost_usd` could stop a run early.

### Removed

hiveloom now has one way in for an application: the HTTP API of `hiveloom
serve`. Each entry says what to use instead.

- **`hiveloom mcp serve` and `hiveloom registry`.** A harness is no longer
  exposed as an MCP tool. Run `hiveloom serve <dir>` and call `POST /v1/runs`.
  Harnesses still *use* MCP servers: `mcp_servers`, `hiveloom add mcp-server`
  and `hiveloom mcp list-tools` are unchanged.
- **`hiveloom control-plane` and `hiveloom keys`.** Use `hiveloom serve` with
  `HIVELOOM_API_KEY` for runs, and the CLI for everything that edits or evolves
  a harness. `~/.hiveloom/authorized_keys.json` is no longer read; you can
  delete it.
- **Delegation between harnesses (`delegation`).** Call the second harness from
  your backend, or declare its work as a tool. A `harness.yaml` that still has
  the block, or names `delegation` under `evolution.mutable` or
  `evolution.frozen`, keeps loading: the leftovers are ignored, `validate` and
  `run --dry-run` warn when the block was enabled, and `hiveloom migrate`
  removes them. The harness keeps its version hash, so its run history stays
  with it. Two cases change the hash: a block that was not the default, and
  `migrate` on a custom `mutable` or `frozen` list that named `delegation`.
  Journals and Hive databases written by 1.2 to 1.4 still read, and `hiveloom
  lineage` still lists old delegated runs. Run results no longer carry
  `delegations`, `referrals` and `delegated_cost_usd`.
- **The generated Mini-App page** (`hiveloom.serve.miniapp`, and the
  workbench's `create_interface`). Build the page in your own frontend and let
  your backend call the API. Pages already written under
  `<harness>/interfaces/` are left alone. In the workbench, **Use** is now a
  form that runs the harness and shows the commands a backend would use.
- `starlette`, `uvicorn`, `pyjwt` and `cryptography` are no longer direct
  dependencies. The `mcp` package still installs them.
- From the Python API: `hiveloom.delegation`, `hiveloom.registry`,
  `hiveloom.serve.app`, `.auth`, `.keys`, `.runslots`, `.mcp` and `.miniapp`,
  `DelegationConfig`, `construct.matching_roots`, `MaxCostGuardrail.limit`, and
  the `AuthenticationError`, `AuthorizationError` and `NotFoundError`
  exceptions.

## [1.4.0] - 2026-12-06

The evidence-driven iteration release: start from a problem, make acceptance
criteria explicit, and explore candidate solutions through bounded experiments.
Reasoning controls, clearer tool failures, durable eval checkpoints, and
reviewed playbook prose edits make those iterations easier to run and inspect.
Historical benchmark results are not fresh measurements of this release.

### Added

- Evolution can now rewrite Markdown files already declared as playbook
  prompts through a separate `prose_changes` channel with its own approval:
  `proposals apply --approve-prose` (and `approve_prose` over HTTP and in the
  Workbench), distinct from `--approve-code` for validator/hook source.
  Undeclared files are rejected by the gate, and queued prompt edits stored in
  `code_changes` are reclassified there, so a prose approver can never apply
  executable code (and a code approver never applies prose).
- The `run` and HTTP `/run` result payloads now carry a top-level `cost_source`
  (`billed` / `estimated` / `mixed` / `none`), so a user can tell at a glance
  whether a run's `cost_usd` was charged by a real provider or only estimated
  (e.g. local models). The value is read from the run's execution envelope, with
  `none` as the default for a result that predates the envelope. Eval reports
  already grouped costs by source, so no eval change was needed.
- `hiveloom stats` gains an opt-in `--friction-by-component` flag that surfaces
  per-`(category, component)` friction (e.g. `tool_error` on `http_get`), as a
  JSON key `friction_by_component` and a console sub-table, complementing the
  existing per-category `--include-friction` view.
- Opt-in `ppc` research strategy: independent procedure/domain proposals,
  working-case probe comparisons, and one evidence-cited composition before
  selection. `ppc_select` provides the no-composer ablation. Existing budget,
  mutation gates, sealed confirmation and review-queue promotion still apply.
  Includes a synthetic saved-page extraction pilot; real-model benefit has
  not been measured.
- Optional `evolution.auto_propose.friction_trigger` (`category`, `component`,
  `min_events`, `cooldown_hours`): auto-draft a proposal when matching friction
  of the current version crosses a threshold, even after a successful or
  recovered run. It shares the `trigger=auto` cooldown with the failure gate,
  and the top-level `cooldown_hours` is its floor. Disabled when absent.
- Per-call model identity in eval reports. `RunExecutionEnvelope.call_models`
  (and the `run_finished` event's `execution`) lists every provider call's
  requested and effective model, in order and not deduplicated; eval cells
  persist it as `call_models`. `eval report` adds `cells.identity_missing_count`,
  `cells.identity_mixed_count`, `cell_identity_missing` (each flagged cell with a
  `reason` of `no_model_calls`, `call_without_effective_model`, or
  `no_effective_model`) and `cell_identities`, and the Markdown report warns
  when a cell ran without a model identity. A cell that served no model is
  flagged instead of being silently dropped from `effective_models`, which is
  unchanged. Pending and infrastructure-error cells are not flagged. A manifest
  whose cells reported `call_models` cannot be resumed by an older release.
- **`model.reasoning`: one setting for how much the model thinks.** `none`,
  `minimal`, `low`, `medium` or `high` is mapped to the field each host reads
  (OpenAI `reasoning_effort`, OpenRouter's `reasoning` object, vLLM-style
  `reasoning_effort` plus `chat_template_kwargs.enable_thinking`, Claude's
  adaptive thinking and effort). Providers declare a `reasoning_style` in
  `models.yaml` or `register_provider`; a host with no control rejects a level
  instead of ignoring it, and an explicit `model.params` key still wins. The
  default, `default`, sends nothing, so existing harnesses run unchanged.
- **Reasoning is visible in the run record.** `usage.reasoning_tokens` (already
  part of `output_tokens`, cost unchanged), and per provider call `stop_reason`,
  `output_empty` and `reasoning_sent`.
- **An empty turn cut off at `model.max_tokens` is named.** The run ends
  `truncated` with a reason that says the budget was spent with no answer, and
  how many reasoning tokens it went on.
- **`validate` and `run --dry-run` warn** when a model known to reason
  (`reasoning: true` in the model registry) runs with `model.reasoning` left at
  `default` and `model.max_tokens` under 2048. `validate --json` and the dry-run
  output gain a `warnings` list.
- `RunResult.failure_kind` names why a run ended as `error`
  (`provider_unreachable`, `provider_error`, `context_overflow`, `policy`,
  `tool_abort`, `unknown`), set from the exception's type rather than its
  message; a delegated run adopts the peer's kind with its status. It rides the
  `run_finished` journal event, the `--json` run output,
  the MCP run result and the eval cell record, so a runner can separate
  infrastructure failures from the agent's own outcome. Provider failures are
  now typed
  (`ProviderError`, `ProviderUnreachable`), both `RuntimeError` subclasses.

### Changed

- Routine CI runs once per PR update, cancels superseded runs, and selects
  expensive jobs from changed paths. The supported Python matrix remains;
  coverage is collected once, and installed-wheel QA subsumes the duplicate
  harness-validation job. Manual and merge-queue checks run the full set.
- Compaction's summarization calls no longer spend `loop.max_turns`: `turns`
  counts act turns only, and `RunResult.compaction_calls` (also on the
  `run_finished` event and the CLI JSON) reports the compaction calls. A run
  can no longer end with `turns` above `max_turns`.
- A compaction that applies a summary (the `summarize` method, or a
  `before_compaction` hook supplying one) appends a `# Files touched` index (the paths read or
  written through `file_read`/`file_write`, with their spill handles) to the
  summary, so the model does not re-read the same files after every compaction.
- A run whose `context.max_input_tokens` is still the schema default while the
  model declares a larger `context_window` emits a `context_budget_default`
  event and a warning on `RunResult.warnings` and the CLI.

- The `shell` tool's description carries the allowlist, a refusal names the
  allowed forms of the command the model tried (and that pipes are never
  interpreted), a rule naming a program the machine cannot start is
  logged when the tool is built, a rule the tool would never run (an
  interpreter, or `find` with `-exec`/`-delete`) now fails validation instead
  of being advertised, and a result with stderr puts it before stdout
  under `[stderr]`/`[stdout]` labels so a spilled test run keeps its summary in
  the preview tail. The spill marker also names `transform_result` when
  transforms are on.

- The OpenAI-compatible provider streams completions. `timeout_seconds` now
  bounds the wait for the first token and the idle gap between tokens instead
  of the whole generation, so a local model writing a long file at a few
  tokens a second no longer times out at 120 s and gets the same reply
  generated up to four times. A stall or a cut after the first token is
  reported, never retried; an error the server reports mid-stream is
  classified like an error body. A gateway that rejects `stream_options` is
  asked again without it. The chunks are reassembled and read by the same
  normalizer as a one-shot reply; `stream: false` on the models.yaml entry
  keeps the one-shot request for a gateway that cannot stream.

### Fixed

- Cloud link redirects cannot send a link token outside the configured origin.
- An empty `HIVELOOM_HOME` uses the default home; relative overrides resolve
  absolutely, keeping settings and trust files out of the working directory.
- macOS confinement hides shared temporary files and permits only the current
  workspace and invocation scratch there, matching the documented boundary.
- Memory-bound regression tests account for macOS reporting peak RSS in bytes.
- Demo project dependencies now target 1.4.0; the README quickstart creates its
  schema and input explicitly and checks the actual JSON contract.

- The OpenAI-compatible provider retries an HTTP 200 whose body is JSON cut
  off before its end, empty, or bytes that are not UTF-8 the way it retries a
  dropped connection, instead of ending the run with a bare `JSONDecodeError`. A body
  that is not JSON at all (a login page behind a wrong `base_url`) or JSON that
  is not an object fails at once with a readable reason naming the start of
  the body, instead of four attempts or an `AttributeError`.
- A reply carrying tool calls whose reported completion count reached
  `model.max_tokens` is normalized to `stop_reason: max_tokens` whatever the
  server's `finish_reason`. vLLM reports `tool_calls` for a call it parsed even
  when generation stopped at the cap, so the loop used to execute a
  `file_write` whose `content` never arrived; it now refuses the call as
  truncated.
- `list_dir`, `glob` and `grep` builtin tools: read-only discovery inside the
  harness working directory under the same private-path rules as `file_read`,
  with dependency and build trees pruned and every result bounded. An executor
  no longer needs an exact allowlisted shell argv to find a file.
- `cloud` pull (linked mode) refuses to write a `.env*` (except the shipped
  `.env.example`/`.env.template` templates) or `.hiveloom/**` path from the
  packaged zip, reusing the same `is_sensitive_path` predicate packaging uses,
  instead of trusting the server excluded them, so a buggy or malicious linked
  server can no longer overwrite the local link config or secrets.

- Eval resume accepts an explicit higher infrastructure retry ceiling after an
  outage exhausts the previous budget. The SDK and CLI retain attempt history,
  completed cells and result checkpoints; repeated requests for the same ceiling
  do not grant additional attempts.
- OpenAI-compatible tool calls retain a fixed diagnostic when malformed arguments
  are normalized to an empty object. Dispatched calls expose it in the journal,
  so evaluators can distinguish invalid JSON from a valid empty argument object
  without storing the malformed payload or changing dispatch behavior.
- Eval resume now preserves complete returned results, including artifacts added
  by an SDK `execute_cell` callback after the trace was written. Atomic, redacted
  result checkpoints let scoring resume without executing the agent again, even
  when tracing is disabled; existing trace-only evals still resume.

- Ctrl-C, `SIGTERM` or `SIGHUP` during `eval run` or `eval resume` no longer
  spends an infrastructure attempt on the cell in flight or lets queued cells
  start: the cell returns to `pending` with `error_phase: interrupted`, the
  command prints the `eval resume` command and exits with status 130 at once.

- Tool calls are checked against the tool's input schema before they run: a
  missing required argument is a tool error, and so is an undeclared argument
  when the schema closes the object (`additionalProperties: false`, now set on
  every builtin and on code tools without `**kwargs`). A `file_write` cut off
  at the output ceiling no longer writes an empty file and reports success,
  and `offset`/`limit` passed to `file_read` are refused instead of silently
  ignored. Remote MCP schemas keep their own policy.
- `loop.on_tool_error: retry_once` repeats only a `ToolError` raised, or a
  `ToolResult` returned, with `retryable=True` (`http_get` network errors, MCP
  transport failures); `ToolResult.retryable` now defaults to False. Allowlist
  refusals, missing files, bad arguments, unknown and inactive tools, errors a
  tool or an MCP server reports and uncaught exceptions in a tool are surfaced
  to the model at once instead of being retried.
- `file_read` names a broken symlink and, on a directory, lists its first 20
  entries instead of raising `IsADirectoryError`.
- Spilling byte-identical content from the same tool twice in one run reuses
  the existing handle.
- `confinement.max_memory_mb` limits writable memory (RLIMIT_DATA) and no
  longer address space (RLIMIT_AS): under the 2 GiB default, V8 could not
  reserve the virtual range it needs for WebAssembly and vitest died with
  "Cannot allocate Wasm memory". The number keeps its default but now bounds a
  different quantity, so a harness that raised it for a runtime's virtual
  reservations can go back to the default (memory committed up front, such as
  a JVM's initial heap, still counts); shared memory is not counted, and macOS
  enforces neither limit. On Linux, a `shell` result whose command failed with
  an allocation error on stderr now names the setting and its value.

## [1.3.0] - 2026-10-04

The research and real-demos release. Research programs let a director model
improve a harness through experiments a deterministic engine measures, and now
work on harnesses that declare metric objectives. The examples became three
demos that solve real tasks on a real model — support-queue triage over MCP,
knowledge-base retrieval in people's own words, production-log forensics — with
the offline labs kept as test fixtures. The workbench gained provider and key
management, a current model catalog, fork resume, and diffs for every proposal.
Workbench 0.2.0 ships alongside and needs hiveloom 1.3.0.

### Added

- **`hiveloom evolve --research`: evolution's autonomous mode.** The step
  `evolve` takes deliberately, run unattended by a director model, round after
  round, until a stop condition, ending in one proposal to review. It uses a
  charter built from the harness when none is given (`--model`, `--budget`,
  `--rounds`, `--tool NAME=MODE`), resumes with `--program`, and applies with
  `--yes` only when the evidence is confirmed or supported. The workbench's
  Improve tab offers **Evolve autonomously**.
- **Research programs (`hiveloom research`).** A director model improves a
  harness through experiments it cannot grade itself. A deterministic engine
  owns the program: it runs every eval, measures each candidate pair by pair
  against the incumbent in staged looks (harm and futility may stop an
  experiment early, a benefit is read only at the planned size), keeps only
  `confirmed` or `improved` candidates that pass the guard, debits every cost
  to exploration, experiments and a reserved confirmation pool, reads a sealed
  split once, and queues the kept changes as a `trigger=research` proposal on
  the live harness, which it never touches. The director is a packaged,
  confined harness whose typed tools refuse levers outside the charter,
  targets the signal map does not know, ideas already refuted, and harnesses
  already tested. Programs stop on goal, rounds, time, budget, no progress,
  the director, the user, or a **ceiling** (remaining failures are content
  errors no lever in the charter reaches), with a recommendation.
  `init|step|run|status|report|stop`, all `--json`, resumable from the
  program's hash-chained ledger and state. See `docs/research.md`.
- **Research-safe execution.** Every research run can only be tightened:
  each tool is `allow`, `sandbox`, `replay` (recorded results from the base
  harness's real runs) or `deny`; read-only builtins default to allow and file
  writes to sandbox, and an unclassified code, network, shell or MCP tool
  stops a program before anything runs. `run_harness(tool_policy=...)` is the
  hook.
- **Concepts mode for research programs.** A charter can bring `concepts`
  (and optional `seeds`) instead of an eval.
  - The director drafts an evaluation contract, with deterministic checks or
    judge rubrics per criterion, and writes working cases for it.
  - You approve the contract with sample cases before anything is spent on
    changes.
  - A separate examiner model writes sealed cases the director never sees.
    Near-copies are dropped from the working set.
  - Runs are scored per criterion. A run passes only on criteria that are
    measured: deterministic ones, or judged ones whose unanimous judges agree
    with your labels (κ, agreement, a minimum number of labels).
  - The engine asks for those labels (disagreements first) and audits the
    incumbent every round, within a question budget.
  - Evidence strength accounts for unmeasured criteria. The report shows how
    each criterion was measured, and flags a working-vs-sealed gap as
    possible overfitting.
  - CLI: `research contract|approve|questions|answer`.
- **Research in the workbench, end to end.**
  - A charter form built from the harness, with a director picker from Settings
    and one choice per tool with effects.
  - A live progress bar for the eval in flight.
  - Programs the workbench was running are resumed when its server restarts.
  - Each experiment's cases, base against candidate, open in Trace.
  - A rail badge when a program needs you.
  - Copilot tools to start, follow and relay programs (contracts and questions)
    in conversation.
- **Research tab in the workbench.**
  - Start, step, run and stop programs.
  - Approve the contract and answer label questions as cards.
  - Read budgets, experiments, trust, findings, the report and the ledger.
  - Hand the queued proposal to Improve.
- **`research-lab` demo** (offline): a shipping desk with a defect a prompt
  can fix and one only a contract lookup could; the scripted director finds
  the first from the runs behind the signal and the program stops at the
  ceiling for the second.
- **`run_eval(case_ids=...)`** runs an eval over a subset of its cases with
  the eval's identity unchanged, so working and sealed splits stay comparable.
- **`evals/research-bakeoff`**: planted-defect harnesses and a runner that
  compares a research program against `evolve --experiment` with the same
  model.

### Changed

- **Three demos that solve real tasks.** `harnesses/` now holds
  `ticket-triage`, `ranked-retrieval` and `log-forensics`, each run end to end
  on a real model. ticket-triage triages a 26-ticket queue and its report is
  checked against the system of record by a code validator (every open ticket
  once, no unknown or closed ids, legal labels) instead of a bare regex;
  ranked-retrieval answers questions from a 25-record knowledge base in the
  words people actually use, with a ten-case eval and a research charter. The
  other examples — the offline labs, `quickstart`, `example-summarizer`,
  `article-extractor` — moved to `tests/fixtures/harnesses/`, where they keep
  backing the tests and CI without an API key.
- **The workbench showcase runs the three demos on a real model**
  (`devtools/ui/dev.sh --showcase`, OpenRouter): triage runs and a resumed
  fork, an eval, a measured evolution round and a research program. A reset
  keeps the showcase's keys and providers.
- **Workbench providers.** Settings is about the workbench, not a harness:
  add Anthropic, OpenAI, Mistral, OpenRouter or any OpenAI-compatible endpoint
  with its key (stored in `~/.hiveloom/.env`, owner-only; custom providers in
  the new machine-written `~/.hiveloom/providers.yaml`), choose the models the
  composer offers, and a default model. A harness whose provider has no key
  runs on the default for that run only; its spec is never changed. A harness's
  own run model moved to a Settings tab in its workspace.
- **Current model catalog.** Claude Opus 5.5, Sonnet 5.5, Fable 5.1 and
  OpenAI's GPT-6 lineup are listed; superseded models are kept valid and priced
  but marked `legacy`, Mythos models `restricted`, and pickers offer neither
  unless one is in use. The generator and evolver default to Claude Opus 5.5
  and stream with a real output budget.

### Fixed

- **Research programs on a harness with metric objectives designed nothing.**
  Every experiment was refused by the gate for naming no objective; the engine
  now derives objective expectations (the hypothesis's target, else the
  charter's goal metrics, else all objectives, directions from the objectives).
- **Forking.** A resumed fork recorded its parent's run id as the task, so a
  validator reading the task failed the very answer the parent passed with; a
  fork now also carries the files the harness's code reads (`data/`), not just
  the code; the workbench can resume a fork again (the dialog and a fork
  banner), lists a harness's forks and their runs, and refreshes after a resume.
- **Lineage after a construction change.** `set`/`add`/`remove` record the
  version they started from and produced, so the version graph draws a model
  change as a configured step instead of an orphaned hand edit; a research
  promotion reports its proposal's live status instead of "pending" forever.
- **Improve shows what an applied proposal changed:** the evolution it
  produced and the spec diff recorded at apply time.
- The workbench copilot's model saw only a one-line summary of each tool result
  (the data went to the interface), so it could not act on ids and names it had
  just read. It now also reads a compact copy of the data. Choosing a non-Claude
  copilot model no longer requires an Anthropic key.
- A code tool written under `from __future__ import annotations` could not
  declare a `TypedDict` item type: its module was not registered before it
  ran, so the input schema failed to build.
- `evolve --experiment` rounds now include the proposing model's billed cost.

## [1.2.0] - 2026-09-24

The signal, memory and collaboration release. Evolution now finds where a
harness's evidence points before any model is asked — contrasting failing and
successful runs feature by feature, counting mechanisms, and saying how much the
sample can show — makes every proposal a prediction about that place, checks the
prediction against the runs that follow, and can run a measured keep-or-revert
loop on an eval. Memory scales and learns: a run sees the lessons that match its
task, finished runs are reflected into reviewed lessons, and compaction keeps
what earlier summaries established. A harness can hand its task to a fitter
peer — locally or over MCP — and still verify the answer itself. It keeps
working notes outside the conversation and narrows large stored results in
place. The runtime recovers truncated turns and transient provider failures
within declared budgets.

### Added

- **Signal location (`hiveloom signal`, free).** Every ingested run is indexed
  with features — tools called or erroring, spills, steps violated, playbooks,
  memory entries shown, notes, lessons proposed, delegations, the executor
  model, task size, friction per component — never how it ended. The signal map
  contrasts failing and successful runs of one version feature by feature
  (Fisher exact, Benjamini-Hochberg across features), collapses features that
  mark the same runs, maps each to the spec levers that could change it and
  whether evolution may pull them, lists what failures share when nothing
  succeeded, counts friction mechanisms per component, attributes each failure
  to a loss class, and states the success-rate interval and the smallest change
  the sample could detect. An external failure label counts as a failure. The
  evolution report carries the map and one or two passing runs (their task and
  output only under the `trace_excerpts` opt-in).
- **Aimed proposals.** The proposing prompt receives the signal map as its own
  section, and the contract gains "Locate, then aim". A proposal carries a
  `target` — one of the map's targets or `metric:<objective>`, the direction it
  will move, optionally by how much — which is stored with the evolution.
- **Assessment (`hiveloom assess`, free).** Every applied evolution is checked
  against its own prediction on the runs of the new version, with the success
  rate as a guard: pair by pair when both versions ran the same eval cases
  (McNemar exact, sign test), unpaired otherwise (Fisher, Welch). Verdicts are
  `confirmed`, `refuted`, `regressed`, `inconclusive` (with the runs that would
  settle it) and `pending`. Evolution records keep the proposal id, prediction,
  changed paths and a bounded diff.
- **Measured evolution (`evolve --experiment eval.yaml --yes`).** Each round
  measures the current version on the eval, applies one aimed YAML change, runs
  the eval on the new version, assesses it pair by pair, and keeps a confirmed
  change or reverts it byte for byte (`--rounds`, `--keep-inconclusive`,
  `--remeasure-baseline`). Decisions are stored and reach the next round's
  history. Code changes are never applied in this mode.
- **Relevance-selected memory (`memory.selection: relevant`).** A run is shown
  its pinned entries plus the entries that best match its task, up to
  `memory.max_selected`, chosen deterministically once per run; the read-only
  `search_memory` tool finds the rest. The selection is journalled as
  `memory_selected` and indexed, so the signal map shows whether a lesson helps.
  `selection` and `max_selected` are frozen from evolution; entries gain
  `pinned`.
- **Post-run reflection (`evolution.reflect`, off by default).** After a failed
  run (or any, with `on: any`) a strong model drafts at most `max_lessons`
  durable lessons from the run, preferring none to a speculative one; they are
  queued with `trigger: reflect` through the `propose_memory` path and applied
  only by a human. Eval runs never reflect, and a cooldown bounds spend. Frozen
  from evolution.
- `harnesses/signal-lab`: an offline worked example of signal-driven
  evolution. Its scripted clerk fails on lowercase invoice ids; `signal`
  locates the failing tool, reflection drafts a lesson for review, and
  `evolve --experiment` reverts a refuted retry idea before keeping the
  uppercase rule the eval confirms (8 improved pairs, none worse). The learned
  rule is then shown only to the runs it matches.
- `harnesses/delegation-lab`: an offline worked example of delegation. A front
  desk with no ledger refers a `ledger-desk` peer (`below_fitness`) until the
  peer has earned a measured record, then hands the invoice question to it on
  start, re-verifies the answer with its own validator, and records the child
  in `hiveloom lineage`; a general question is routed to no one (`none_fit`).
- **Every demo harness now states what it proves**: each README opens with a
  one-line claim and a capabilities list, and ends with the evidence to look
  for and what to try; `harnesses/README.md` is a gallery indexed by
  capability. The demos gained, through the CLI: `regex_output_filter`,
  `max_turns_hard_cap` and `logging.redact` plus a "Ship it" section
  (quickstart); a house-style skill loaded with `load_skill`
  (example-summarizer); `plan_then_act` and an aimed evolution walkthrough
  (routing-lab); `file_exists` and `command_succeeds` on the exported artifact
  (memory-lab); parallel tool execution (ticket-triage); auto-propose with
  trace excerpts (signal-lab). `scripts/package_e2e.py` drives every offline
  demo end to end against the installed wheel.
- `hiveloom guide signal`: the signal-driven evolution reference
  (`docs/signal-driven-evolution.md`).

- **Delegation between harnesses (`delegation`, off by default).** A run can
  hand its task to a peer harness from the local registry that is more specific
  or has better measured Hive fitness, and verify the answer with its own
  validators. Three runtime-enforced modes (`on_start`, `on_verify_fail`,
  `model_choice`, the last one registering a deferred `delegate__<peer>` tool
  per eligible peer plus an active `list_peers`), fitness floors, depth and
  cycle refusals, and a child cost cap carved out of the parent's remaining
  budget. Peers that do not qualify come back as `referrals`. The model stays
  frozen; `delegation` is tunable by evolution. See `docs/delegation.md`.
- `RunResult`/`run --json` gain `delegations`, `referrals` and
  `delegated_cost_usd`; `runs.lineage_kind` distinguishes a delegated child
  from a fork, and `Hive.children(run_id)` lists both.
- **Harness-to-harness delegation over MCP.** `hiveloom mcp serve` accepts a
  caller's lineage in the request `_meta`, links the peer run to its parent in
  the Hive, and refuses a chain deeper than `--max-depth` (default 3) or one
  that revisits a harness — as `status: "error"` data, before any spend.
- `hiveloom mcp serve --concurrency N` bounds concurrent runs per server
  process (default unlimited); waiting is bounded by the caller's timeout.
- A peer run's artifacts now cross the wire in the `_hiveloom` envelope and
  land on the calling run's `RunResult.artifacts`.
- `hiveloom add mcp-server` gained `--timeout-seconds` (default 30s, `0 <
  t <= 600`) to raise the connect/tool-call timeout for a slower peer
  harness or tool.
- **Durable harness memory.** A `memory` spec section whose entries render as a
  `# Memory` system-prompt section every run, managed with
  `hiveloom memory list|show|add|forget`. The executor never writes it; entries
  reach `harness.yaml` only through that CLI or an applied evolution proposal,
  which may append or replace one entry at a time. `memory.enabled` and the
  entry/character/prompt budgets are frozen from evolution and hard-capped, and
  an over-budget entry is a validation error rather than a silent eviction.
- The opt-in `propose_memory` builtin lets the executor offer a durable lesson
  from inside a run. It writes nothing: the lesson is redacted, checked against
  the harness's memory budgets, journaled as `memory_proposed`, and queued as a
  gated `MutationProposal` with `trigger: executor` that `proposals
  list|show|apply|reject` handle unchanged. Identity and Hive path come from the
  run context, proposals dedup on the lesson's content, `max_per_run` bounds one
  run, and runs launched by `hiveloom eval` record the lesson without queueing.
- **Run-scoped notes.** The opt-in `notes` builtin lets the executor write, read
  and delete named notes that live outside the conversation and so survive
  compaction. Only their index (name, size, first line) enters the system
  prompt. Notes are private to the run, redacted before the write, journaled as
  `note_written`/`note_deleted`, bounded by `max_notes`/`max_note_bytes`, and
  carried into a fork only through a hash-bound manifest replayed from the
  parent's verified journal.
- **`transform_result`** reshapes a stored tool result in place — `lines`, `head`,
  `tail`, `grep`, `json_path`, `count`, `sort`, `unique` and `concat` — so a
  large object can be narrowed without paging it through context. Output that
  still exceeds the inline budget becomes a derived object with its own handle.
  Every op is bounded in bytes scanned and emitted, and a pattern that repeats
  an unbounded quantifier is refused.
  `grep` also takes `raw: true`: the bare matching lines, with no header and
  no numbers, up to 10 000 of them, refused rather than truncated. Its derived
  handle is therefore data, and can be passed to `file_write` `content` so an
  export never passes through the model.
- Handle-typed tool parameters: a tool may declare which string parameters
  accept a stored-result handle (`@tool(..., handles=["content"])`, or
  `handle_params` on a `Tool`; `file_write` declares `content`). The runtime
  expands the handle under the run's authority at dispatch, capped at 4 MiB,
  while the journal and the provider keep the handle. An unresolvable handle is
  a tool error, never a silent literal.
- `context.compaction.max_tokens` caps the output of the summarize call alone.
  It used to run with `model.max_tokens`, and a reasoning model given a 32k
  budget spent 545 s on one summary.
- `harnesses/memory-lab`: an offline worked example that puts the three memory
  layers on one task — a spilled log narrowed in place, findings kept in notes
  across compaction and a fork, a derived object handed to `file_write` by
  handle, a lesson the executor proposes, and a memory entry that reaches the
  spec only through `proposals apply`. Its scripted provider parses every value
  it reports out of a real tool result.
- Evolution attempt memory: recent applied/rejected proposals inform subsequent
  proposals, and SDK callers can supply measured `AttemptRecord` histories.
  Review decisions and inconclusive experiments are not treated as proof of
  quality changes.
- Operator findings through `evolve --note` (repeatable) and
  `analyze(analyst_notes=...)`, including opportunities without failed runs.
- Model capability metadata `max_output_tokens`, checked against
  `model.max_tokens`, and configurable OpenAI-compatible `timeout_seconds`.
- Frozen `model.params` for provider request fields, forwarded by the Claude and
  OpenAI-compatible providers and preserved by runtime model overrides.
- Experimental `best_of_n` loop policy (with `loop.attempts`, default 3):
  samples several independent attempts, rewinding the conversation between
  them, and submits the plurality answer. Attempts share `loop.max_turns`, tool
  state and the cost guardrail. Its open limitations (journal replay of the
  rewind, answer equivalence, verification ownership) are listed in
  `docs/spec.md`.

### Changed

- A proposal from `evolve`, `evolve --propose`, auto-propose or the HTTP control
  plane must name a `target` from the signal map (or state
  `objective_expectations`); one without is sent back for repair within the
  existing three-call budget. A model or script that emitted the pre-1.2.0
  proposal shape needs the field.
- Evolution's default attempt history is measured: each applied evolution with
  its assessment verdict or experiment decision, plus rejected proposals,
  instead of the unmeasured applied/rejected queue ledger.
- Summarize-compaction carries the previous summary forward in
  `<previous-summary>` with an instruction to keep what is still true, and
  anchors the summary to the agent's newest statement, instead of
  re-summarizing the earlier summary as transcript.

- Truncated model turns receive continuation feedback within the declared
  token budget. Three consecutive truncations or exhausted turns return
  `truncated` (CLI exit 4), retaining partial output; passing verification can
  still establish success. Truncation is indexed as evolution evidence.
- `context.tool_results.transforms` (default on) offers `transform_result`
  beside `read_tool_result`/`search_tool_result` once a result has spilled, so
  an existing harness that spills now sees a third retrieval tool. Set it to
  `false` for the pre-1.2 retrieval surface, e.g. as an eval's control arm.
- Provider factories read a harness's `.env` instead of `load_dotenv`-ing it
  into the process, so one process serving several harnesses can no longer
  hand harness B the credentials it found in harness A. Only the provider's
  key variable is read from `.env`; other variables in that file are no
  longer adopted into the process environment.

### Fixed

- **A blocked output is no longer handed back.** When `regex_output_filter`
  (or any output guardrail) blocked an answer and the model never produced a
  compliant one before `loop.max_turns`, the run returned the blocked text as
  its `output`; a blocked delegated answer was returned with `guardrail_halt`
  the same way. An output is now recorded as the run's answer only after the
  output guardrails pass; a turn-exhausted run returns no output and says
  `last output blocked: …` in its reason, and a blocked delegated answer is
  dropped. Found by the quickstart demo, where a generated AWS-style key id
  was blocked twice and still returned.
- Auto-propose no longer drafts from runs inside an eval batch. A batch is a
  measurement in progress, and each failing cell past `min_failures` could
  spend a strong-model call on partial evidence; `propose_memory` and
  reflection already skipped eval runs.
- Runs routed through their own playbooks (a playbook with its own model) are
  no longer held out of their version's fitness bucket as "swapped": only a
  model swap from outside the spec is.
- Compaction no longer discards the newest tool results. Summarize-compaction
  kept only the last message, which for a tool turn is results whose calls had
  just been summarized away. The orphan repair then dropped them too, so the
  output the model had just asked for was neither summarized nor kept, and
  runs re-issued the same calls after every compaction. The newest exchange
  (the calls and their results) is now kept whole. It is folded into the
  summary only when it alone exceeds half the budget. `truncate_oldest` keeps
  it the same way.
- Evolution could add a dangerous tool (`shell`) by appending one entry
  (`tools.+`, `tools.<n>`) or by renaming one (`tools.<n>.builtin`); only
  whole-list replacement was checked. Every path under `tools` is now gated.
- `propose_memory` was refused on every harness that declares
  `evolution.objectives` ("proposal must name at least one configured metric
  objective"). A lesson predicts no metric, so the gate exempts a proposal
  that only appends to `memory.entries`. The evolver's own proposals are still
  held to their objectives.
- Two queued lessons with the same title got the same entry id, so the second
  could never be applied. On apply, a memory append now takes a free id, and
  one whose content is already in memory is refused instead of added twice.
- A memory entry's title is collapsed to one line when rendered, so a title
  cannot open a new heading in the system prompt.
- Fork carries each note as it was at the fork point, from the journaled
  content, rather than re-reading the parent's current file. Notes the parent
  rewrote or deleted later are no longer lost. A fork of a fork keeps what it
  inherited (`notes_inherited` now journals the granted notes). Deleting an
  inherited note no longer deletes the fork's only copy. Two parallel writes
  of one note name can no longer leave it unreadable, and a resume that is
  granted fewer notes than its manifest lists records the `missing` names.
- `transform_result`:
  - Line splitting is linear (it was quadratic: 88 s to `count` 35 MB).
  - A line over 1 MiB is kept in pieces rather than cut short.
  - A scan that stops at the 32 MB ceiling says so rather than reporting
    partial counts as whole.
  - `sort` and `unique` split lines on `\n` like every other op.
  - `grep` says it stopped only when more lines actually match.
  - With `transforms: false`, an oversized handle argument no longer points
    at a tool the run does not have.
- Memory-layer bookkeeping holds when a turn's tool calls run in parallel.
  `notes` could hold more than `max_notes` and `propose_memory` could queue
  more than `max_per_run`, because each read its limit before claiming the slot
  it was about to fill; the check and the reservation are now one step under
  one lock, and a note is staged and moved into place rather than unlinked and
  recreated. `transform_result` no longer answers an oversized single-element
  result — a `json_path` selection, a `concat` — with the truncation marker and
  no data at all: the element is cut at the output ceiling, so the result still
  becomes a derived object that can be narrowed again. `concat` reads under one
  running byte budget across the objects it joins rather than up to the scan
  ceiling for each.
- Queued proposals survive review. `proposals apply` now leaves a proposal
  `pending` when it applied nothing (YAML declined, no code change approved)
  instead of marking it `applied` and refusing the retry as "already
  applied"; `proposals apply --json` without `--yes` is a usage error (exit 3)
  rather than a no-op that resolved the row. Memory proposals append with the
  reserved path segment `memory.entries.+`, resolved when the proposal is
  applied, so a queued lesson can no longer silently replace an entry added
  since — and an append-only proposal may apply after the harness version
  moved, so several lessons from one run all reach the spec. A negative list
  index is refused with a clear message.
- Evolution repairs malformed proposals and correctable objective omissions
  within three total model calls. Inconsistent metric evidence fails before
  any call. Prompt evidence, history, notes, and the current spec are redacted;
  evidence sections have size limits. Updated findings/history invalidate stale
  proposal deduplication keys.
- OpenAI-compatible calls retry interrupted HTTP reads and transient error
  bodies returned with HTTP 200. Embedded context overflow remains recoverable.
  Blank visible content no longer discards reasoning, and oversized reasoning
  and provenance payloads are bounded without discarding useful answers.
- Provider parameters cannot replace harness-controlled identity, transcript,
  tools, output limits, streaming, or response count, and must be bounded JSON.
- Code-hook validation no longer mistakes `**kwargs` for positional arguments.
- `hiveloom set`/`remove` can now address an existing list item by numeric
  path segment (e.g. `guardrails.0.value`, `mcp_servers.0.timeout_seconds`)
  instead of the dotted-path walker silently clobbering the list into a dict.
  An out-of-range index is a clear `SpecError` naming the list's length.
- `hiveloom set` no longer YAML-parses a value going into a plain `str`
  schema field (e.g. `system_prompt`); it keeps the CLI text verbatim, so
  `": "` and similar can't be misread as a YAML mapping. A validation
  failure that still occurs now hints at `--file`.
- `hiveloom mcp serve`'s `run_*` tools return every failure as data
  (`status: "error"` with the reason); the traceback goes to stderr via
  `logging`, not to a caller that cannot read it.
- `hiveloom mcp serve` startup errors go to stderr with the proper exit code
  instead of writing JSON into stdout — the MCP protocol channel — which
  reached the caller as nothing but "Connection closed".
- A stdio MCP child now inherits `HIVELOOM_HOME`/`HIVELOOM_DB` (locations, not
  secrets), so a spawned `hiveloom mcp serve` shares the parent's Hive and
  trust store instead of writing to a different one.

### Removed

- **The workbench's first-generation direct-run chat.** The copilot-first
  design replaced it and nothing reached it from the app entry any more: the
  `Chat` thread, `Composer`, `NewRun`, `NewHarness`, `HarnessList`,
  `BranchDialog`, the `useRun` workspace hook, `taskGuide` and `harnesses`
  grouping, and their tests are gone. `MessageBody` and `DelegationTrail` —
  the only live exports of that thread — moved to
  `devtools/ui/src/components/messages.tsx`.
- The API routes that only that UI reached: `POST /api/harnesses` (harness
  creation now goes through the copilot's `create_harness` tool and
  `hiveloom.construct`), `POST /api/harnesses/{id}/trust`, and
  `GET /api/runs/live`. The live-run control surface (`stop`, `messages`,
  `model`, `playbook`, `fork`, `export`, `resume`) is unchanged.

## [1.1.0] - 2026-09-09

The containment and evidence release. Large tool results stay retrievable
instead of being truncated away, a harness can read its own run history while
it works, and provider egress and subprocess capabilities have inspectable
boundaries. Alongside that, runs return a complete execution envelope,
evaluation gains a resumable native runner with reports and paired
comparisons, and evolution reasons over recorded friction and metric
objectives rather than raw failure counts.

### Added


- **Opt-in model retrieval of prior runs.** A new `recall_runs` builtin tool
  lets the executor look up this harness's own earlier runs while it works:
  successes as worked examples, failures with the verifier feedback and
  guardrail triggers that rejected them, optionally filtered by a query over
  past tasks and outputs. The evolver already read that history between runs;
  this makes it available during one. The harness key comes from the run
  context rather than tool input, so no call can reach another harness's
  evidence, and recall returns only what the journal already kept after
  `logging.redact`. Runs per call and characters per field are capped
  (`limit`, `include_output`, `scope: harness|version`). The Hive now stores
  each run's final output (capped) alongside its task, and the run context
  gained `harness_id`, `harness_name`, `harness_version_hash`, and `hive_path`.

- **OS-level confinement for spawned processes.** The `shell` tool and the
  `command_succeeds` validator no longer run with the full permissions,
  environment, and lifetime of the hiveloom process. Every spawn now gets a
  portable baseline — scrubbed environment (the runtime's API keys are not
  inherited), closed stdin, its own session so a timeout kills the whole
  process tree, POSIX resource limits, and output captured under a cap — plus
  kernel-enforced filesystem and network isolation where the platform has a
  sandbox (`bwrap` on Linux, `sandbox-exec` on macOS), which also masks the
  user's home directory — SSH keys, cloud credentials, the Hive — and gives the
  command a private `/tmp` and a scratch `HOME`. Configured by a new frozen
  `confinement` spec section (`mode: auto|off|require`, `network`,
  `writable`, `hide_home`, `env_passthrough`, `timeout_seconds`, `max_output_bytes`,
  `max_memory_mb`, `max_processes`); `hiveloom confinement` reports what a
  machine can actually enforce, and `run_started` records the backend that ran.
  The harness's own `.hiveloom` and trace directory are masked from every spawn,
  so a harness that allowlists `grep` cannot read back the journal or another
  run's spilled results; the `shell` tool refuses arguments naming those paths
  on every platform, and `max_output_bytes` is enforced while the command runs
  rather than after it exits. `command_succeeds` also gained a `timeout`
  (default 600s) — a validator that never returned used to hang the run with no
  verdict at all.

- **Retrievable tool-output spilling.** A tool result above
  `context.tool_results.max_inline_bytes` (16 KB by default) is written whole
  to run-private storage beside the journal and replaced in context by a
  head/tail preview, an omitted-byte count, and an opaque handle. Two tools,
  `read_tool_result` and `search_tool_result`, are added automatically and stay
  inactive until the first spill, so a harness that never spills pays nothing
  for them. Previously an oversized result was cut to its leading characters
  and the model was pointed at the trace, which its file tools cannot read —
  the omitted part, including the tail where totals and error messages live,
  was unrecoverable for the rest of the run. Spilling runs after tool-result
  hooks and guardrails (what is stored is the accepted result), applies
  `logging.redact` before the write, keeps the full result in the journal, and
  falls back to the unchanged result if storage fails. Handles resolve only in
  the run that minted them; `hiveloom fork` carries the objects a fork's
  context still quotes, so a resumed fork can read them too. Objects are stored
  0600 in a 0700 directory, masked from spawned processes by confinement, and
  searched in overlapping windows rather than loaded into memory.

- **The product and reference documentation now ships as an agent-native guide
  surface.** `hiveloom guide confinement` explains `agent = model + harness`,
  the builder-agent and small-executor roles, the enforced task boundary, and
  its security limits. `guide --list --json` also discovers the spec,
  architecture, models, extension, journal, workbench, deployment,
  control-plane, and sync references, all readable from an installed wheel
  without a repository checkout.

- **A single effective definition of runtime-private state, enforced
  everywhere.** A per-run `RunBoundary`, resolved after SDK/CLI path overrides,
  names `.hiveloom`, the actual trace and spill directories, the actual Hive
  and its WAL sidecars, the trust store, `$HIVELOOM_HOME` and `.env` files; the
  file tools, shell, validators, trace writer, spill store, sandbox and
  diagnostics all use it instead of parallel interpretations of the spec.
  Spawned processes get directories masked with empty mounts and files with
  inaccessible ones, applied to resolved targets so a symlink into private
  state leads to the mask rather than around it.
- **A spill handle is no longer a capability.** Each run writes to its own
  `spill/<run_id>/` directory (0700, objects created exclusively at 0600) and
  resolves handles through a per-run authorization map. Quoting a handle in the
  conversation no longer grants access to it — a resumed fork inherits a
  size/hash-bound manifest written from the parent's verified chain, not from
  the transcript. Unchained historical journals can still be forked as context
  but grant no spill bytes, and objects are re-verified when read.
- **Outbound safeguards.** A new frozen `egress` section screens the exact
  post-hook request before it leaves for the model provider:
  `logging.redact` keys, paths and patterns apply on the way out as well as to
  the journal (including dictionary keys), well-known
  credential shapes are detected by default, and matches are redacted
  (`mode: redact`) or the request is refused (`mode: block`). Findings are
  journalled as pattern names and counts as `provider_egress_redacted` /
  `provider_egress_blocked` — never the matched text. HTTP/MCP tool arguments
  pass through the same screen and block on a match. `http_get` destinations
  are pre-approved with `hosts` or receive an interactive run-scoped operator
  decision; non-interactive runs deny undeclared hosts, and redirects cannot
  escape the approved set.
- **An opinionated portable shell boundary.** OS isolation remains optional,
  but its absence is not permission for model-controlled filesystem traversal:
  variable arguments for file-reading commands run only behind a sandbox.
  Without one, harmless `echo`/`printf` arguments and exact author-declared
  argv remain available, except recursive walks across runtime-private state.
  Subprocess deadlines now cover descendants that keep output pipes open after
  their direct parent exits.
- **`hiveloom confinement --json`** reports outcomes rather than intentions:
  `filesystem_isolated`, `runtime_state_hidden`, `network_isolated`,
  `home_hidden`, truthful egress activity, and an inspectable prompt-injection
  blast-radius summary. The same resolved facts go into
  `run_started`, with no absolute paths — a journal is shareable, and the
  layout of the machine that produced it is not part of the run.

- Provider responses can report the served model, provider request ID, billed
  amount and currency, a USD conversion, opaque reasoning replay data, and
  bounded JSON metadata. Each call exposes whether Hiveloom used a billed or
  estimated USD cost, and the public run result keeps a receipt for every
  provider call.
- `normalize_openai_response`, `to_openai_messages`, and `to_openai_tool` are
  supported public codecs for OpenAI-compatible extensions. The old private
  names remain aliases for compatibility.
- `hiveloom run` now separates literal and file input with `--input-text` and
  `--input-file`, accepts run-only `--model` and `--provider` overrides, lets
  batch callers allocate `--run-id`, and writes durable evidence under a
  caller-selected `--trace-dir`. Runtime model selection is validated and
  versioned without changing `harness.yaml`; JSON results expose requested and
  resolved runtime config.
- Completed runs now return one typed execution envelope with runtime and
  harness identity, requested/resolved/provider-reported models, timestamps,
  aggregate usage, billed-versus-estimated cost, verification recovery state,
  a reproducible fingerprint, and the durable trace path. The same envelope
  closes the run journal.
- Harness documents now call their format field `schema_version`; legacy
  `version` documents continue to load. `hiveloom migrate HARNESS --json`
  performs a fully validated atomic rewrite with rollback. The spelling change
  is behavior-hash neutral, so existing Hive buckets and journals remain
  comparable.
- The Hive now indexes recovered validation failures, tool errors and retries,
  context recovery, operator steering, guardrail stops, provider failures, and
  loop limits as bounded friction records. `hiveloom friction list` filters
  them by category, component, recovery state, model, and time; `hiveloom
  stats --include-friction` reports aggregate counts without reading traces.
- Numeric evaluator signals can now be attached to indexed runs through the
  public `RunMetric` SDK or `hiveloom metrics record|import`. Writes are
  immutable and idempotent, NDJSON imports validate before one transaction,
  and `hiveloom metrics list` filters by run provenance while reporting
  scope-safe aggregates with sample and missing-value counts.
- Versioned `eval.yaml` documents now select extension-registered dataset
  loaders and post-verification scorers. The public scorer SDK keeps held-out
  expected data out of model input by default, validates metrics before Hive
  ingestion, reports scorer failures separately from run failures, and hashes
  the spec, dataset, and scorer implementations into one eval identity.
- `hiveloom models probe HARNESS` reports declared model capabilities without
  provider I/O; `--live` explicitly runs a bounded, possibly billed tool and
  reasoning-replay probe. Results retain requested/effective model identity,
  distinguish declared from observed facts, enforce exact or alias policies,
  and cache against provider, model, and adapter implementation.
- `hiveloom eval run|status|resume` executes a deterministic case and
  repetition matrix through the normal harness path. A live model probe gates
  the batch, atomic manifests retain per-cell run, trace, scorer, and metric
  state, and resume rejects changed content or execution identity while
  skipping every completed cell.
- `hiveloom eval report|compare` regenerates canonical JSON from Hive-indexed
  cells and metrics without raw traces. Reports expose clean, recovered, and
  final outcomes, latency, source-separated cost, custom metric aggregates,
  and repetition stability; comparisons pair case and repetition identities
  and keep unmatched cells visible.
- Trace redaction can target dictionary keys, structured payload paths, and
  regex patterns before persistence or streaming. Optional age, run-count,
  and byte retention limits prune validated journal files under a marked trace
  root while keeping Hive run evidence and clearing stale raw-trace paths.
- `hiveloom traces prune` previews or applies the configured retention policy
  with stable JSON receipts. Applying from the CLI requires `--yes`; harnesses
  without an explicit policy never delete traces automatically.
- Evolution can opt in to bounded incident packets selected from indexed
  friction and failed runs. Structured redaction runs before deterministic
  byte and token budgeting, missing or pruned journals fall back to indexed
  summaries, and proposals retain an evidence receipt without copying event
  payloads.
- `evolution.objectives` supplies bounded numeric metric history to proposals.
  Series stay separated by unit, source, scope, behavior, and model; matching
  eval cases receive paired comparisons; sample and missing counts, execution
  fingerprints, and evidence run IDs remain visible. Hard floors and ceilings
  cannot be traded against another objective, and metric metadata never enters
  the proposing request.
- `sequential_steps` now accepts structured phases with stable IDs, effective
  tool subsets, required successful tool calls, and per-step model/tool call
  limits. Hidden tools are blocked before dispatch; step events reach traces,
  `RunResult.steps`, CLI/HTTP JSON, and Hive run records. Legacy string steps
  retain their instruction-only behavior.
- Validators may request a typed `VerificationContext` with bounded, redacted
  tool evidence, step receipts, and artifacts from the current run. The new
  `grounded_references` builtin rejects selected scalar IDs absent from approved
  successful tool results, even when the output otherwise passes its JSON
  schema.
- Generation now teaches structured tool phases, grounded-reference checks,
  metric instrumentation, and when a deterministic composite tool is the right
  boundary. It reads validator parameters from the live catalog instead of a
  fixed parameter list. Evolution guidance diagnoses prompt, grounding,
  step-policy, provider, and instrumentation failures before choosing a
  mutation.
- The offline `ranked-retrieval` harness demonstrates a search-and-verify tool,
  enforced retrieval and answer phases, grounded synthetic IDs, and a local
  eval with Recall@3, nDCG@3, and hallucination-rate objectives.

- **A seventh demo harness, `harnesses/log-forensics`,** covers the release:
  an allowlisted `shell` under an explicit `confinement` section, a 77 KB
  `cat` spilled to a handle and read back with `search_tool_result` /
  `read_tool_result` (the answer to one of its three questions is in the tail
  the old truncation discarded), `recall_runs` scoped to one harness version,
  and `egress` screening the request that carries it all. Verified end to end:
  exit 0, first-pass verification, ~7 turns.

- **`hiveloom add tool --param name=value`** (and `params` on the SDK's
  `add_tool` / the served `POST /add/tool`) declares a builtin's catalog
  parameters when the tool is added, validated and rolled back like every
  other construction step. Before this, `shell`'s `commands` allowlist had no
  supported spelling at all: `add tool` accepted only `--host`, and
  `set 'tools[0].commands'` cannot address a list element — `set` splits on
  `.` alone, so it wrote a top-level key named `tools[0]` and failed with
  `tools[0]: Extra inputs are not permitted`. Declaring the allowlist meant
  hand-editing `harness.yaml`, against the first rule in `AGENTS.md`.


### Changed

- **OS isolation is optional.** The default `auto` uses a sandbox when one is
  available and otherwise continues with portable controls; only an explicit
  `confinement.mode: require` refuses to run without a backend. This keeps the
  prompt-safety layer cross-platform without misreporting a scrubbed environment
  or argument checks as filesystem isolation. Shell remains an explicit escape
  hatch: use `require` when untrusted input and runtime-state confidentiality
  meet in the same harness.
- **Subprocess output is streamed through bounded collectors** instead of
  captured to temporary files: a command that writes a gigabyte now costs
  neither memory nor disk, keeps a bounded head *and* tail, and reports how
  many bytes were dropped. `search_tool_result` likewise scans a spilled object
  in overlapping windows rather than loading it.
- **Spawned processes no longer inherit the runtime's environment, network, or
  home directory.** This is a behavior change for existing harnesses that use
  `shell` or `command_succeeds`, and each part has a knob:
  a command needing credentials or `PYTHONPATH` lists them in
  `confinement.env_passthrough`; one that installs dependencies or calls a
  service needs `confinement.network: true`; one that uses a toolchain cache
  under `$HOME` (cargo, npm, pip, pyenv) needs `confinement.hide_home: false`;
  and `confinement.mode: off` skips the OS sandbox. Environment scrubbing,
  bounded output, resource limits and timeout always apply. Only the network
  and filesystem parts are kernel-enforced, and only where a sandbox backend
  exists — `hiveloom confinement` says which apply on a given machine.
- `command_succeeds` now runs under a timeout (default 600s, configurable with
  `timeout`) and through the platform's shell rather than a hardcoded
  `/bin/sh`, so it works on Windows.
- The journal directory and its files, and the spill store beside them, are
  created 0700/0600 rather than world-readable.
- Spawned processes can no longer reach the harness's `.hiveloom` or trace
  directory. This also applies to `command_succeeds`: a validator that read the
  journal (rare, and better served by a code validator, which runs in-process)
  needs `confinement.mode: off`.
- The distribution version is derived from `hiveloom.__version__` instead of
  being repeated in `pyproject.toml`, so a wheel cannot be published under a
  version the module does not report.

### Fixed

- **Any harness setting `model.temperature` died at turn 0.** `anthropic` 1.0
  removed `temperature` from `messages.create()`, so the provider's call raised
  `TypeError: Messages.create() got an unexpected keyword argument
  'temperature'` before the first request left the process — four of the seven
  demo harnesses, `quickstart` and the README's own first run included. The
  setting now travels in `extra_body`, which is the SDK's escape hatch for a
  wire field it no longer names; which model ids accept it is unchanged. The
  regression was invisible to the test suite because the faked SDK accepted
  `**kwargs`; its `create` now has the real 1.x signature.
- Legacy `--input` no longer raises `ENAMETOOLONG` when a large literal is
  checked as a possible filename. It remains available for one deprecation
  cycle; scripts should move to the explicit flags.
- Managed trace roots publish their marker atomically, so concurrent eval cells
  cannot observe a valid marker between file creation and its content write.
- **Shell allowlist rules are validated with the rest of the spec.** A rule
  such as `{argv: [cat], allow_extra_args: true}` — `allow_extra_args` on a
  command outside the small safe set — passed `hiveloom validate` ("harness is
  valid") and was reported by `hiveloom confinement` as an available dynamic
  reader, then failed at run time with exit 4 when the tool was constructed.
  `hiveloom.catalog` now owns the rule parser and the safe-binary set that the
  runtime uses, so validation refuses exactly what the runtime would, before a
  run is paid for. The refusal also names the commands `allow_extra_args` is
  limited to.
- **An eval identity mismatch says which policy rejected it and how to accept
  it.** `model_identity` defaults to `exact`, which no provider that resolves
  an alias to a dated snapshot can satisfy — asking for `claude-haiku-4-5`
  returns `claude-haiku-4-5-20251001` — so a first `eval run` stopped on
  `provider served claude-haiku-4-5-20251001 for requested model
  claude-haiku-4-5`, a sentence written as a `warn`-mode note and reused as a
  hard error. It now names the policy, points at `model_aliases`/`warn`, and
  says aliases are bare model ids.
- **Compaction could orphan a `tool_result` and kill the run with a provider
  400.** Both builtin methods reclaim space by removing whole messages, and
  the boundary can fall between an assistant's `tool_use` and the
  `tool_result` answering it — `summarize` keeps the newest message
  unconditionally, and `truncate_oldest` deletes from the front. The provider
  then rejects the transcript (`unexpected tool_use_id found in tool_result
  blocks`) and the run ends in `error` instead of continuing shorter. Any
  conversation that crosses the compaction threshold mid-tool-cycle hit this,
  which is exactly what a harness reading large tool results does. Orphaned
  results are now repaired once in `_compact_now`, so hook summaries and
  extension-registered methods are covered too.
- **A `sequential_steps` step could not name the spill readers.** Listing
  `read_tool_result` or `search_tool_result` in a step's `tools` failed
  validation as an unknown tool, because they are auto-added at the first
  spill rather than declared. The playbook subset validator already allowed
  them for the same reason; the step validator now matches, so
  `context.tool_results` spilling and `sequential_steps` can be used together.
- **`docs/evaluating.md` documented `model_aliases` as
  `[provider/canonical-model]`.** Aliases match the bare model id the provider
  reports, so the documented form never matched and `model_identity: alias`
  failed the same way `exact` did.
- **The demo harnesses pin this release.** All seven moved from
  `hiveloom==1.0.0` to `hiveloom==1.1.0`, and
  `harnesses/ranked-retrieval/eval.yaml` no longer ships `model_identity: exact`
  — the shipped demo eval could not get past its own provider probe, so the
  `hiveloom eval run eval.yaml` in its README failed for everyone who tried it.
- **The `ranked-retrieval` demo eval scored 0.0 for a second reason.** With the
  identity probe passing, all six cells then ended in `max_turns`: the harness
  emits strict JSON but never declared the `strip_json_fence` hook the other
  JSON demos use, so a fenced answer failed `output_schema` and
  `grounded_references`, burned both retries and the three-turn budget, and
  reported nothing. With the hook it is 6/6 first-pass valid — Recall@3 1.0,
  nDCG@3 0.95, hallucination rate 0.0 — which is what its README describes.
- **The version gates still read `pyproject.toml`'s `project.version`.**
  Deriving the distribution version from `hiveloom.__version__` removed that
  key, so both steps that read it raise `KeyError`: CI's consistency check and
  — the one that matters — the release workflow's tag check, which means
  `v1.1.0` could not have been verified at all. Both read `__version__`
  directly now, CI additionally asserts the built artifacts carry it, and the
  sdist scope gate compares what it ships under `docs/` against the files the
  wheel force-includes as `hiveloom guide` topics instead of rejecting the
  prefix outright.

## [1.0.0] - 2026-08-28

The observability release. A run now leaves behind a progressive,
tamper-evident **journal** you can read back, verify, and **fork** from any
model call in it — replaying the exact prefix against an edited harness, or
against a different model. The **workbench** (`devtools/ui`) is the graphical
front end for all of it. A run is now the only execution identity: sessions are
gone.

### Changed

- **Forks live inside the harness they came from.** `hiveloom fork` now writes
  to `<harness>/.hiveloom/forks/<name>` by default, where the workbench has
  always put them; the two no longer disagree. `--name` picks the folder
  (slug-checked — a name, not a path); `--dir` still opts a one-off out of
  containment for a developer's own shell, but the workbench has no such
  escape hatch. A fork is an experiment *on* a harness rather than a harness of
  its own, so archiving or packaging the folder takes its experiments with it,
  a directory of harnesses stays a directory of harnesses, and the parent's
  file tools cannot reach a running experiment. Forking a fork now produces a
  sibling under the same original harness instead of nesting a level deeper:
  depth would record generation, and `fork.yaml` already does.
  `fork.fork_target()` is the one resolver the CLI, workbench and MCP share.
- **The workbench nests forks under the harness that contains them.** Catalog
  rows carry `root_path`, `is_fork` and `parent_id`, and the rail groups by
  containment rather than by harness name — so a renamed fork stays with its
  harness, and two unrelated harnesses that share a name stay two harnesses.
- **The demo harnesses were rebuilt from zero, and there are now five of
  them.** Each was constructed through the same validated `init`/`add`/`set`
  path the CLI exposes — nothing hand-writes `harness.yaml` — and committed
  as a plain folder. The set is curated to one harness per layer: `quickstart`
  (no tools), `example-summarizer` (builtin tools + schema and code
  verification), `article-extractor` (a custom `@tool`, an output hook, a
  validator that re-fetches the page), `ticket-triage` (an MCP server, FastMCP
  over stdio, as the harness's only data source), and `routing-lab` (playbooks
  that move the model *and*
  the tool set mid-run, on an offline provider, and shipping a real fork under
  `.hiveloom/forks/`). `hello`, `hn-extractor` and `company-analyst` were
  folded into those four and removed, along with two stray fork folders that
  had been sitting beside their harness rather than inside it.

- **A harness declares its dependencies in `pyproject.toml`.** `hiveloom init`
  now scaffolds a PEP 621 `[project]` table pinning the runtime that built it
  (`hiveloom==1.0.0`) instead of a `requirements.txt` no resolver treats as
  authoritative — `uv sync` inside the folder installs it. The folder is still
  not a package: `[tool.uv] package = false` says so, nothing is built, and
  `.venv/` is ignored by the scaffolded `.gitignore` and excluded from
  `hiveloom package` output the way `.hiveloom/` and `.env` already were. The
  four demo harnesses carry the new file.

### Removed

- **Sessions.** A run is now the only execution identity across the CLI, API,
  Hive, journal, and workbench. `session_id`, grouped trace directories,
  `Hive.sessions()` / `session_runs()`, and `/api/sessions` were removed rather
  than retained as aliases. The workbench hierarchy is harness → version →
  run, and branching always creates a derived run.

### Added

- **The workbench ships on npm as `hiveloom-workbench`.** It is fetched on
  purpose and never by default: the `hiveloom` wheel stays what runs a harness
  in production, and nobody deploying one carries a web interface they will
  never open.

  ```sh
  uv add hiveloom          # the framework
  npx hiveloom-workbench   # the inspector, when you want it
  ```

  - **One package, three parts**: the compiled interface, the Python API
    (`server.py` and the bundled copilot harness), and a Node launcher. Because
    they ship as a single artifact, a UI that disagrees with its API about any
    of the 45 routes is impossible by construction.
  - The launcher finds the interpreter that already has hiveloom — an explicit
    `--python`, `$VIRTUAL_ENV`, your project's `uv` environment, or one `uv`
    creates on demand — starts the API on a private loopback port, and serves
    the interface in front of it, proxying `/api`. One origin, so no CORS and no
    base URL to configure, and the API is unreachable from anywhere else.
    Streaming is piped rather than buffered, so a live run's turns still arrive
    as they happen.
  - `hiveloom ui` is a wrapper around the same `npx` command, and says what to
    install when Node is missing rather than failing as a crash.
  - An installed workbench keeps its state under `~/.hiveloom/workbench/` —
    conversations, memory, and a writable copy of the bundled copilot, which
    journals its runs and so cannot live inside `node_modules`. An upgrade
    refreshes what shipped and leaves the journals and `.env` alone. A checkout
    still keeps everything in `devtools/ui/.hiveloom/`, so development never
    writes into the directory an install uses.
  - New `GET /api/health` reports service, version, and whether a bundle is
    present, which is what the launcher hand-shakes against before opening a
    browser.

- **The run journal** — every run's JSONL record is now progressive,
  self-describing, and tamper-evident.
  - The conversation is recorded **once**, message by message, as
    `context_append` events; the system prompt and tool payload are recorded
    only when they change (`context_system`, `context_tools`). A `model_call`
    now references the folded context (`context_head`, `system_hash`,
    `tools_hash`, `messages_hash`) instead of re-snapshotting the whole
    request every turn. On a 12-call run this cut the trace from 676 KiB to
    184 KiB, and `model_call` from 85% of the file to 2.5%.
  - `hiveloom.logging.journal` is the fold that reads it back — `state_at`,
    `state_at_model_call`, `fold_events` — shared by every reader.
    `hiveloom trace --materialize <seq>` prints the exact `(system, messages,
    tools)` triple a call was built from, and warns when a `context_assemble`
    hook patched the request without persisting it.
  - Events are **chained**: each carries `prev`, the sha256 of the preceding
    written line. `hiveloom trace --verify` reports an edited or removed line
    with the position it broke at, and exits `4`. Truncating the tail is not a
    break — a prefix of an append-only log is always valid. Pre-1.0 traces are
    reported as `unchained` rather than broken.
  - `run_started` carries a **harness snapshot**: the dumped spec plus a
    `path -> sha256` manifest of every local behavioural file (the same set the
    version hash fingerprints). `logging.snapshot_files: true` inlines the
    bodies too, bounded at 256 KiB, reporting what it skipped.
  - `run_finished` now carries the run's `output`, `verdicts`, and `artifacts`.
- **Fork a run** — `hiveloom fork <run_id> --at <seq>` re-enters a finished run
  at one of its model calls, so a failure can be replayed from the turn it went
  wrong on instead of re-run from scratch.
  - Fork points are model calls, because the folded state immediately before
    one is by construction a valid provider request; an arbitrary seq can land
    mid-turn with a dangling `tool_use` and no result. `--list` shows them, and
    a seq that names something else snaps back to the previous call and says so.
  - The fork directory holds the harness that *actually ran* — spec rebuilt
    from the journal snapshot, files verified against its `sha256` manifest —
    plus `fork.yaml` (lineage, pinned to the sha256 of the exact journal line)
    and the folded conversation. A file that changed since the parent run
    refuses the fork; `--allow-drift` overrides and warns.
  - `hiveloom run <dir> --resume` replays that prefix verbatim against the
    fork's (edited) harness. `runner.run_harness(resume_messages=..., lineage=...)`
    is the library seam.
  - Forking is refused outright when the parent's hash chain is broken, or when
    the parent predates 1.0 and carries no harness snapshot. A prefix
    containing `[REDACTED]` spans warns: redaction happens before persistence,
    so the fork sends the marker where the parent sent a value.
- **Mid-run model hot-swap** — the executing model can change while a run is in
  flight, through two surfaces and no others.
  - **Declarative**: a playbook may declare `model:` (and `model_provider:`).
    Profile on a cheap model, decide on an expensive one, in one harness and
    one conversation. Leaving the mode restores the harness default, so a mode
    is a configuration and not a one-way door. Both fields are **frozen from
    evolution**, joining top-level `model` — evolution must not move a harness
    onto a pricier model, or a different lab, on its own initiative.
  - **Imperative**: `RunControl.switch_model(...)` and
    `POST /runs/{run_id}/model`, consumed at the loop's next turn boundary
    alongside stop and steer, where no model call or tool is in flight.
  - `hiveloom.models.router.ModelRouter` owns which model is current and which
    provider instance serves it, building cross-provider instances lazily so an
    unused provider's absent credentials are not a startup failure.
    `run_harness(providers={...})` pre-registers instances for a caller that
    wants to control what a swap talks to.
  - Prior turns are stripped of model-internal content at the boundary
    (`thinking`, `redacted_thinking`, anything carrying a `signature`), because
    those blocks are only valid for the model that produced them. An assistant
    turn stripped to nothing is dropped whole rather than left to break role
    alternation.
  - Swaps are journalled as `model_swap`; a swap to an unknown provider is
    `model_swap_failed` and the run continues on the model it had.
- **Evidence integrity for swapped runs** — `run_finished` carries `model_path`
  and `models_used`, `runs` gains a `model_path` column, and
  `Hive.version_stats` **excludes** runs that changed models from the
  per-version fitness bucket, reporting the count held out as `swapped_runs`.
  A run whose model moved did not execute the harness as declared, and
  averaging it into "this version scores N%" would silently turn that number
  into a distribution over model paths. `hiveloom stats` says so in words and
  breaks the held-out runs out into a per-model-path table;
  `version_stats(include_swapped=True)` returns the raw population. An empty
  `model_path` (every pre-1.0 run) means "not recorded", never "swapped".
- **Run tasks are indexed.** `runs` gains `task` (the opening statement, capped
  at 2000 chars — a title and search target, not a shadow copy of the journal),
  and `search_runs()` finds runs by what was asked.
- **`Hive.compare_versions(name, left, right)`** puts two harness versions side
  by side with deltas (right minus left), plus which failure signatures stopped
  appearing and which started. It reports `underpowered` when either side has
  fewer than five runs, because a confident delta over a sample of two is worse
  than no delta.
- **Workbench evolution, comparison, and resume** (`devtools/ui`):
  `GET /api/harnesses/{id}/compare`, the proposal queue
  (`evolve/propose`, `proposals`, `proposals/{id}/apply`, `proposals/{id}/reject`),
  and `POST /api/harnesses/{id}/resume` to re-run a fork from the journal point
  it was created at. Apply treats an unlisted code change as pending: silence
  is a refusal, not consent.
- **Operator control for a live run**, the runtime half of a debugger UI.
  - `RunControl` steering messages are now **addressable**: `send_message`
    returns an id, and `pending_messages` / `edit_message` / `remove_message`
    let an operator see and correct the queue before the loop drains it. An
    edit rewrites in place rather than re-queueing, so it cannot silently
    reorder what the agent is told. The loop still receives plain strings.
  - `RunControl.switch_playbook(name, reason=...)` moves a running harness into
    another mode at its next turn boundary. The mode's own `on_enter`/`on_exit`
    gates still run and may refuse — an operator switch goes through the same
    door the model uses, not around it — and the model is told, since a mode
    change it cannot see is one it will misread. Traced as `playbook_switch`
    with `source: "operator"`, or `playbook_switch_failed`.
  - `runner.new_run_id()` is public: pre-allocating the id is how a caller
    addresses a run while it is still going.
- **Context meter** — `model_call` carries `input_tokens` and
  `max_input_tokens`. Both were already known at that point (the first is
  counted for the cost guardrail), so a reader can show how close a call ran to
  its budget without re-tokenizing the conversation.
- **`file_write` declares what it produced** — an `Artifact(kind="file")` with
  the path, `created`/`modified`, size, sha256, and the previous size and
  sha256 when it overwrote something. A write is both a deliverable and a
  mutation, and neither was recoverable from the result string. Hashes rather
  than contents: the new content is already in the call's input, and the
  before-hash is the one thing the journal genuinely could not otherwise say.
- **Workbench run control** (`devtools/ui`) — the run stream
  now opens with `run_accepted` carrying a pre-allocated id, and
  `POST /api/runs/{id}/` `stop` · `messages` (with `GET`, `PATCH`, `DELETE`) ·
  `model` · `playbook` address a run while it is still going. Plus
  `POST /api/runs/{id}/fork`, `GET /api/runs/{id}/export` (the journal bytes
  verbatim — a re-serialization would not verify against the hash chain), and
  `GET /api/runs/live`. A fork's target name is slug-checked and resolved
  beside the parent harness: a fork writes files, and a browser must never
  choose where.
- **Fork x swap: the controlled A/B** — `hiveloom fork <run_id> --at <seq>
  --model <id> [--provider <name>]` replays one exact prefix on a different
  model. The override rewrites the fork's *spec* (through `construct.set_model`,
  so it is validated and rolled back like any other edit) rather than swapping
  mid-run, which means each arm is a clean sample of its own harness version
  and neither is held out of a fitness bucket as swapped. `hiveloom lineage`
  shows both arms with their version hash and the model each executed on.
  A rejected model removes the half-built fork rather than leaving one behind
  that claims a model it does not have.
- **Fork trust inheritance** — a fork whose files came from an already-trusted
  source folder, verified against the journal's manifest, inherits that trust:
  it is the same code at a new path. A fork built from a journal's inlined
  `contents` never does — a journal is a file someone can hand you, and its
  hash chain proves internal consistency, not provenance — and says so.
- **Lineage** — `runs` gains `parent_run_id` and `forked_at_seq` (migrated in
  place on existing Hives), and `hiveloom lineage <run_id>` shows the fork tree
  with each fork's divergence point, so a fork and its parent are compared on
  the prefix they share rather than as two unrelated runs.

### Fixed

- Fork snapshots now include playbook prompt files, boundary hooks, and
  playbook-local validators in the behavioral manifest. Forks with playbooks
  therefore validate and resume instead of losing the prompt files they need.
- `hiveloom evolve --model provider/model` loads the harness spec before
  resolving the proposing model, so providers declared by that harness's own
  extensions work for evolution as well as execution.
- Byte-identical local extensions copied into a harness fork are idempotent in
  a long-lived workbench process; the parent and fork can coexist without
  colliding with their own provider/tool registrations. Different extension
  bodies still collide loudly.
- The workbench now calls the fork-resume API and preserves provider identity
  in cross-provider fork model selectors.
- The workbench recursively discovers this checkout's `harnesses/` tree by
  default (plus optional `--scan-dir` roots), and UI-created forks now live
  under their source harness at `.hiveloom/forks/<name>` instead of appearing
  as unrelated sibling directories.
- The workbench fork dialog declared `model_override` as a string while the API
  returns an object, and rendered it straight into JSX — a fork created with a
  model override crashed React. The type now matches the API and the override
  renders as `from -> provider:model`.

- **`claude-opus-5` was missing from the builtin model catalog**, so a fresh
  install rejected it in `harness.yaml` even though `models/claude.py` already
  handled its API surface — the provider layer and the catalog had drifted
  apart. Added at its published rate, along with `claude-mythos-5`. A test now
  asserts that every model prefix `models/claude.py` special-cases is one the
  catalog knows, so the two cannot drift again. (Sonnet 5's promotional
  introductory rate is deliberately *not* used: a harness folder outlives the
  promotion, and over-estimating cost only makes the cost guardrail halt
  sooner.)
- **`hiveloom --version`** now exists (`-V` too). The install documentation has
  told new users to run it as their first verification step since 0.4; it
  exited `2` with "No such option".

- **`hiveloom add playbook`** now exists. Playbooks were reachable only from
  the SDK or the generator, so the documented "never hand-edit `harness.yaml`"
  rule had no CLI path for them. Carries `--tools`, `--model`,
  `--model-provider`, `--on-enter`, `--on-exit`, and `--entry`.

### Changed

- **Documentation for the 1.0 surface.** Two new reference pages —
  [`docs/journal.md`](docs/journal.md) (the journal's shape, `trace --verify`,
  `--materialize`, forking, `--resume`, lineage, model hot-swap, and why a
  swapped run is held out of its fitness bucket) and
  [`docs/workbench.md`](docs/workbench.md) (the development UI). The README
  gains a workbench section and a journal section; `docs/architecture.md` gains
  the journal, `fork.py`, `models/router.py`, and `loop/control.py`; the
  `hiveloom-run` skill gains the fork-to-debug loop. `scripts/sync-docs.sh` in
  the hiveloom-cloud checkout publishes all of it to docs.hiveloom.cloud.

- **BREAKING** — `logging.level` values are renamed for what they cost you:
  `full` -> `journal` (forkable) and `tool_calls_only` -> `summary` (no context
  bodies, **not** forkable). The old names still load, in both `harness.yaml`
  and `TraceWriter`, so existing harness folders keep working.

- Distribution metadata is now complete for a PyPI release: `[project.urls]`
  gives the project page its Homepage/Repository/Documentation/Changelog/Issues
  links, and the classifier list gains `Operating System :: OS Independent` and
  `Programming Language :: Python :: 3`. No `License ::` classifier is added on
  purpose — PyPI rejects a distribution that carries both a classifier and the
  PEP 639 `License-Expression` this project already declares.
- The README is the published long description, and PyPI does not resolve
  relative paths, so every in-repo link and image now uses an absolute GitHub
  URL. Behaviour on GitHub is unchanged. The install section leads with
  `uv add hiveloom`.
- The release workflow fails with an instruction when it is dispatched
  against a branch instead of a release tag, rather than reporting a
  mismatch between the branch name and the project version.

## [0.5.0] - 2026-08-15

### Added

- **Run control**: a thread-safe `RunControl` channel (`hiveloom.loop.control`)
  lets a caller stop a running loop gracefully or inject steering messages,
  both consumed at the next turn boundary. A stopped run completes with the
  new status `"stopped"`, trace intact and partial output kept. `hiveloom
  serve` exposes it as `POST /runs/{run_id}/stop` and
  `POST /runs/{run_id}/messages`, and streaming responses now open with a
  `{"type": "run_accepted", "run_id": …}` line so clients can address a run
  while it is still going. `runner.run_harness` accepts `control=` and a
  pre-allocated `run_id=`. Steering messages are traced as `user_steer`.
- **Truncation guard**: tool calls from a `max_tokens`-truncated model
  response are no longer executed on partial arguments — each call gets an
  error result asking the model for a compact retry, traced as
  `tool_truncated`.
- **Playbooks**: named modes a harness switches between during a run. A
  `playbooks:` entry carries a prompt fragment, the tool subset that mode may
  use, mode-scoped validators, and optional `on_enter`/`on_exit` code hooks.
  Declaring any auto-adds a `switch_playbook` tool. One harness with three
  playbooks replaces three harnesses that would otherwise duplicate a system
  prompt and split their evidence three ways.
  - `on_enter` may return `{"context": str}` to inject a note or
    `{"block": True, "reason": str}` to refuse entry (e.g. stale data);
    `on_exit` may refuse the *exit*, making it a boundary gate — "you entered
    targeting and proposed nothing". A stuck exit gate is force-released after
    three consecutive refusals, and the release is traced.
  - Every switch is a `playbook_switch` trace event and a
    `playbook_enter`/`playbook_exit` lifecycle event. The Hive indexes them, so
    `stats` reports success, cost, turns, and refusals **per playbook**, and
    the failure report localizes a problem to one mode.
  - `playbooks.*.on_enter`/`on_exit` execute code and are frozen from
    evolution, enforced by a value-inspecting gate check so rewriting the whole
    `playbooks` list cannot smuggle a hook in. Prompts stay mutable — evolution
    rewrites guidance, never side-effecting code.
  - Construction: `construct.add_playbook` scaffolds the prompt, hooks, and
    validators through the same validate-and-rollback path as everything else;
    because playbooks live in `spec/schema.py`, the JSON schema, annotated
    template, `explain`, and the generator's meta-prompt all pick them up.
- **Multi-turn conversation input**: `run_harness(conversation=[...])` and
  `dry_run(conversation=[...])` take a whole alternating thread. The trailing
  user message becomes the task statement; earlier turns are seeded as history
  and are the first thing compaction reclaims. For callers that own the
  conversation themselves, such as a chat service replaying it each turn.
- **Structured artifacts**: a tool may return a `ToolResult` carrying
  `Artifact(kind=..., data=...)` side-products. They surface on
  `RunResult.artifacts` (and `artifacts_of(kind)`), on the run payload, and on
  the trace — so a harness can drive a real UI with charts or proposals
  without pushing JSON through the model's text channel. Visible to guardrails
  via `RunState.artifacts`.
- **Per-run context injection**: `run_harness(context={...})` passes
  caller-owned values (a DSN, request-scoped state, a mutable accumulator) to
  code tools that declare a `run_context` parameter, and to validators. The
  parameter is hidden from the model's tool schema and cannot be forged by a
  model-supplied key of the same name. Never written to the trace.
- **`load_skill` builtin tool**: progressive disclosure without shipping a
  filesystem reader. Only skills the spec declares are reachable, and the
  schema enumerates them. The skills index points at whichever loader the
  harness actually carries.
- **Deferred outcome labels**: `Hive.record_outcome(run_id, "success"|"failure")`
  and `hiveloom outcome <run-id> <result>` attach a real-world judgement to a
  completed run — a human confirmed or dismissed the proposal, the extracted
  record turned out wrong. Validators grade a run while it happens; this
  records what the world said afterwards. Surfaced by `stats` and by the
  failure report, so it can drive evolution. The run row is never rewritten.
- **Artifacts over MCP.** An MCP server can hand hiveloom caller-facing
  side-products by returning structured content under a `_hiveloom` envelope
  (`{"_hiveloom": {"artifacts": [{"kind": ..., "data": ...}]}}`); the bridge
  lifts them onto `RunResult.artifacts` and keeps the envelope out of the
  model's text. Without this, moving a tool behind MCP silently downgraded it
  to text-only — a domain tool that also drives a UI (a chart spec, a decision
  proposal) could not be hosted remotely.
- Playbook tool subsets may name MCP tools (`mcp__<server>__<tool>`). They are
  exempt from the declared-tool check, since MCP tools are discovered from a
  live server when the registry is built and cannot be known at parse time.
- `ToolResult.retryable`: set `False` on a deterministic error so
  `loop.on_tool_error: retry_once` does not repeat it. A refused playbook
  switch uses it — retrying re-runs the gate's side effects and double-counts
  the refusal in run evidence.
- Two evaluation suites that measure the harness on frontier models, where
  article-extractor only measured the rescue of a weak one. `evals/article-digest`
  (output-heavy digest, Opus 5 / Sonnet 5) shows verification and retry closing
  the contract-compliance tail: 80% → 100% success at flat cost per success.
  `evals/page-audit` (exhaustiveness past a truncated tool view, aggregation,
  date arithmetic) shows the property that matters downstream: silently wrong
  runs drop from 5/6 and 3/6 raw to 0/6 harnessed.
- `evals/README.md`: an index of the three suites, the shared method, and the
  caveats that apply to all of them.
- `docs/models.md`: how the `claude` provider handles adaptive-thinking models.
- Charts for the README's evidence section, regenerated from the committed
  results by `docs/assets/make_plots.py`.

### Changed

- `model.temperature` is now optional and unset by default: when unset it is
  omitted from provider API calls entirely. Current Anthropic models reject
  the parameter as deprecated, so specs should simply not set it.
- The README's article-extractor table showed the pre-0.3.0 sweep, not the
  0.3.1 re-run it linked to. Corrected against the committed `RESULTS.md`
  (Haiku 2%→3% raw and 61%→65% harnessed, cost per success $0.3405→$0.2212
  raw, so 12× rather than 17×), with the Gemma arm — where the harness is
  slightly worse — added rather than omitted, and the statistical caveat that
  only the Haiku delta survives a paired test.

### Fixed

- `dry_run` reported `spec.system_prompt` verbatim instead of the assembled
  system prompt, omitting the skills index and active tools' guidelines. Both
  the reported prompt and `estimated_input_tokens` under-reported what a real
  run sends.
- `_set_dotted` (evolution's change applier) could not address list entries, so
  a dotted path through any list-valued section silently created a mapping and
  the whole batch was then rejected as invalid. Numeric segments now index
  lists, which is what lets evolution target one playbook's prompt.
- `construct._scaffold_hook` raised a bare `ValueError` on a malformed
  `path.py:function` ref instead of an actionable `SpecError`.
- `hiveloom.serve`'s `result_payload` was a second copy of the canonical run
  payload, so fields added to it (notably `artifacts`) were silently missing
  over HTTP. It now delegates.
- `claude` provider: omit `temperature` for the models whose API rejects
  sampling parameters (Opus 4.7 and later, Sonnet 5, Fable/Mythos), even when a
  spec sets one explicitly. Any value at all makes those models 400.
- `claude` provider: preserve `thinking` / `redacted_thinking` blocks on the
  assistant turn. Adaptive-thinking models require the turn to be replayed
  unchanged, so dropping them broke the next call of a tool-use loop.

## [0.4.0] - 2026-08-03

### Added

- Builtin model providers for the major labs, so no configuration is needed
  beyond an API key: `openai`, `gemini`, `mistral`, `deepseek`, `xai`, `groq`,
  `openrouter`, `together`, `fireworks`, `ollama`, and `vllm` join `claude`.
  All are backed by the existing stdlib-only OpenAI-compatible provider.
- `hiveloom models [PROVIDER] [--json]` lists providers with their endpoint,
  API-key variable, whether that key is set (never its value), catalog policy,
  and per-model pricing.
- `hiveloom set model <provider>/<model-id>` (and `construct.set_model`) moves
  provider and id in a single validated commit. Previously a harness could not
  change lab at all: the two fields validate against each other, so either
  single-field ordering was rolled back.
- Open-catalog providers: every builtin except `claude` accepts model ids that
  are not pre-registered, so a model released after a hiveloom version is
  usable immediately. `claude` stays closed, so typos still fail validation.
- `~/.hiveloom/models.yaml` can now extend a builtin provider (omit `base_url`
  to add models or correct pricing) or override one (supply `base_url` to point
  a lab name at a gateway or proxy).
- `docs/models.md`: the full model/provider reference.
- Prompt caching. The `claude` provider marks the system prompt, tool list,
  and conversation tail as cache breakpoints on every call, so the stable
  prefix of an agent loop is written once and read at 0.1x the input price on
  every later turn. Cache read/write tokens are broken out on `Usage`, priced
  in cost estimation (0.1x / 1.25x input), and visible in traces; OpenAI-style
  `cached_tokens` are likewise split out of the prompt count.
- `hiveloom mcp serve DIR [DIR ...]`: expose harnesses as MCP tools over
  stdio — the agent-facing front door. Each harness becomes a `run_<name>`
  tool whose description is the harness description and whose result is
  structured (`status`, `output`, `reason`, `cost_usd`, `turns`, `run_id`,
  `verdicts`), so a calling agent can delegate a task and check the verified
  outcome instead of improvising. Caller input is always literal text
  (mirroring the HTTP servers), trust is enforced per directory at startup,
  and failed runs land in the Hive like any other — so delegated work drives
  evolution too. SDK: `hiveloom.serve.mcp.build_mcp_server`.
- Local harness registry and MCP discovery. `hiveloom registry add|remove|list`
  keeps a machine-level list of harnesses (`~/.hiveloom/registry.yaml`);
  `hiveloom mcp serve --registered` serves all of them at once (broken entries
  are skipped with a stderr warning), and every MCP server now exposes a
  `list_harnesses` tool returning the catalog *with measured fitness* — total
  runs, success rate, average cost/turns from the Hive — so a calling agent
  can pick a harness on evidence, not vibes. Registration is not trust: the
  same per-directory trust gate still applies.
- `hiveloom mcp serve --http [--host] [--port]`: the MCP server over the
  streamable-HTTP transport at `/mcp`, gated by `HIVELOOM_API_KEY` (Bearer or
  `X-API-Key`, constant-time compare, mirroring `hiveloom serve`). A
  non-loopback bind without the key is refused at startup. No TLS — a gateway
  should front this, as with the other HTTP surfaces.
- Parallel tool execution (opt-in): `loop.tool_execution: parallel` preflights
  guardrails and hooks for a turn's tool calls in source order, executes the
  surviving calls concurrently, and finalizes results in source order.
  `TraceWriter` is now thread-safe, and the builtin `file_write` serializes
  writes per resolved path. The default stays `sequential`, where a halt
  during one call still prevents later calls from executing at all.
- Provider middleware events: `before_provider_request` lets a hook patch the
  outgoing request (`system`/`messages`/`tools`; this request only, and always
  after guardrails), and `after_provider_response` observes the wire-level
  accounting (`usage`, `cost_usd`, `stop_reason`) per call.

- Context-overflow recovery. When a provider rejects a request because the
  prompt exceeds the model's context window (the offline token estimate
  under-counted), the loop now force-compacts the history — targeting half the
  current estimate — and retries the turn once, instead of ending the run as an
  `error`. Recovery is traced as `context_overflow_recovery`; a second
  overflow still surfaces as an error run. Overflow rejections are classified
  by both the Anthropic and OpenAI-compatible providers
  (`ContextOverflowError`), and are never blindly retried against the same
  too-long prompt.

### Changed

- `summarize` compaction now requests a structured summary (Goal / Progress /
  Key decisions / Next steps / Critical context) instead of free-form "be
  terse" notes, so post-compaction turns keep direction, not just facts.
- Cost estimation resolves an unregistered model id through its provider's
  default price before the conservative fallback, so an unlisted model on a
  local Ollama or vLLM server is priced at zero instead of Haiku rates. Unknown
  *hosted* models keep the conservative fallback, so budget guardrails still
  never under-count.

### Fixed

- `evolve --apply` now restores the harness folder when validation of an
  approved proposal fails, instead of leaving a mutated spec, a bumped
  `# evolved:` counter, and half-applied code files behind.
- Failure analysis groups verdicts by a normalised template and counts distinct
  runs, so a behaviour that recurs across different inputs shows up as one
  cluster rather than one cluster per input. Analysis is now scoped to the
  current harness version.
- `openai_compat` reports the attempt a model call actually failed on, rather
  than claiming the full retry budget was spent on errors it never retried.
- `evals/article-extractor/scripts/setup_harnesses.sh` creates `harnesses/`, so
  the benchmark can be set up from a fresh clone.

## [0.3.1] - 2026-07-30

### Changed

- Simplified the Python generation SDK: `generate_harness(task, output)` now
  resolves the default strong model like the CLI, while dependency injection
  through `model=` remains supported.
- Added the missing `--json` startup contract to `control-plane`, aligning the
  long-running HTTP commands with the rest of the agent-facing CLI.
- Replaced the single internal structured-logging dependency with the standard
  library logger and added an 85% branch-coverage quality gate.
- Tightened source-distribution exclusions so local traces, caches, generated
  Docker artifacts, lock files, and embedded runtime wheels cannot ship.
- Simplified the README around hiveloom's durable-harness moat and added the
  reproducible article-extractor benchmark results.

## [0.3.0] - 2026-07-30

### Added

- A Hive-backed evolution proposal queue with create/list/show/apply/reject
  flows in the CLI and HTTP control plane.
- The `sequential_steps` loop policy for executing declared `loop.steps` in a
  fixed order.
- Opt-in post-run `evolution.auto_propose` drafting with failure thresholds,
  cooldowns, and proposal deduplication; proposals are never auto-applied.
- MCP server declarations, construction commands, dynamic tool discovery,
  runtime dispatch, and `hiveloom mcp list-tools`.
- A bearer-authenticated, non-production HTTP control plane with ed25519 key
  generation, authorization, signing, bounded run concurrency, and
  run/evolve/proposal endpoints.
- Typed-package metadata (`py.typed`) and SPDX license metadata for PyPI.

### Changed

- Proposal records expose typed proposal/gate/apply-result accessors; queue
  deduplication happens before the strong-model call, and proposal application
  claims are concurrency-safe and retryable.
- The HTTP mutation boundary is derived from `ALWAYS_FROZEN`, and remove
  checks derive list-section roots from the construct API.
- Starlette, Uvicorn, PyJWT with crypto support, and cryptography are direct
  runtime dependencies for the control plane.
- `hiveloom keys authorize` now requires an explicit `--scope` (no `*` default),
  so a key is never granted broad scope by omission.
- Bearer tokens have a 7-day server-side lifetime ceiling enforced at verify
  time, in addition to the 15-minute default TTL.
- The release workflow no longer publishes to PyPI automatically on a tag push;
  a `v*` tag builds and cuts a GitHub Release, while publishing is a deliberate
  manual `workflow_dispatch` with `publish_pypi=true`.

### Fixed

- OpenAI-compatible responses now preserve reasoning-only text, never
  re-serialize empty assistant turns as `content: null`, tolerate dict-shaped
  tool-call arguments, fall back across usage-token field names, and map
  `content_filter` termination. Tool-call arguments that are valid-but-non-object
  JSON (`"null"`, `"[1]"`) and explicit null usage counts no longer crash
  normalization.
- The HTTP control plane freezes the code-execution roots `tools` and
  `verify.validators` and the `name` root over `mutate` scope (closing a remote
  code-execution and a cross-harness rebinding path), and refuses writes to a
  parent of any frozen leaf.
- MCP server names may not contain `__`, keeping the `mcp__<name>__<tool>` tool
  prefix injective so tools from different servers cannot silently collide.
- Auto-propose records a terminal attempt when a draft gates to nothing, so the
  cooldown advances and a failing run no longer re-pays a strong-model call.
- `authorized_keys.json` rows that are non-dict or missing `key_id` fail closed
  as a typed 401 instead of an unhandled 500.
- `hatchling` is pinned to `>=1.27` for the SPDX license metadata it emits.
- Loop-policy dependency injection again distinguishes an omitted policy from
  an explicitly supplied one.
- Auto-propose cooldowns have a real one-minute minimum instead of accepting
  functionally disabled near-zero values.
- MCP transport declares its HTTP dependency, bounds initialization time, and
  rejects tool-name collisions introduced by sanitization.
- The HTTP control plane fails closed on corrupted authorized-key rows and
  blocks sensitive input-file reads, case-variant path bypasses, custom trace
  directory leaks, and mutation access to frozen configuration.
- Proposal queue review fixes cover trust checks, stale specs, confirmation
  ordering, code-path approval, apply claims, and harness-bound HTTP access.

## [0.2.0] - 2026-07-21

### Added

- Deployable analysis and extraction example harnesses alongside the summarizer.
- Per-lifecycle agent skills (`skills/hiveloom-{build,run,evolve,extend,ship}`) for
  progressive disclosure, in addition to the all-in-one `SKILL.md`.
- Atomic spec writes: construction steps validate and roll back on failure instead
  of leaving a harness directory in a partially-written state.
- Trust gating for foreign harness folders — `hiveloom trust`, `--approve`, and
  `HIVELOOM_TRUST` now gate any foreign code before it loads.
- WAL-mode Hive storage with explicit pruning and trace-level honoring.
- CI, security audit, release, and Dependabot workflows.

### Changed

- Guardrails: `add guardrail` now replaces an existing singleton entry instead of
  appending a duplicate.
- Schema validation bounds runtime limits and validates model ids against
  registered providers.
- Evolve gates dangerous mutations and sandboxes code-change paths — regenerated
  code hooks always require explicit approval.
- The agent loop guards every model call and makes run cost/turn accounting precise.
- Model providers retry transient failures without losing usage accounting.
- Packaging excludes every `.env` variant and trace data from built artifacts.
- Shell and `http_get` builtin tools hardened (shell allowlists now match exact
  argv, not just `argv[0]`).

### Fixed

- The CLI translates unexpected errors into a clean message instead of leaking
  raw tracebacks.

## [0.1.0] - 2026-07-16

Initial beta release: the harness spec and loader, explore/construct CLI
commands, the runtime (`run`), the Hive (`trace`/`stats`), generation and
evolution (`generate`/`evolve`), and packaging (`package`).
