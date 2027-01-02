# hiveloom architecture

For people changing hiveloom itself: where the code is, what happens in a run, and
the rules every change must keep. What a harness promises its user is in
[Task confinement](task-confinement.md).

## The pieces

```
src/hiveloom/
  spec/             the harness contract
    schema.py       every field/type/default: the single source of truth for
                    schema, template, explain, and generator
    loader.py       YAML <-> spec (round-trip safe), code-hook import and
                    signature checks
    annotate.py     JSON schema, annotated template, `explain`
    migrate.py      rename legacy document fields
    io_contract.py  typed input and output;  json_path.py: the selector subset

  harness/          the folder on disk
    construct.py    init/set/add/remove: the ONE path that builds a harness
                    (CLI and generator both call it), validate and roll back
    catalog.py      entries: tools/guardrails/validators/policies/compaction/
                    hooks/eval components
    package.py      portable <name>-<hash>.zip (+ Dockerfile, packs)
    project.py      several harnesses that are served and deployed together
    generate/       strong model -> construction plan -> construct.py
    bootstrap/      a loose task -> a first self-improving harness

  runtime/          one run
    runner.py       assemble and drive a run: `hiveloom run [--stream]`
    events.py       lifecycle event bus (spec `hooks:` + ambient);  hooks.py
    playbooks.py    named modes;  skills.py: progressive-disclosure SKILL.md
    execution.py    the serializable record of a finished run
    intake.py       a request in words -> the fields of `input_schema`
    fork.py         re-enter a finished run at a model call; lineage
    loop/           the engine + pluggable policies (react | plan | ...)
      control.py    RunControl: stop, steer, switch playbook/model
    context/        assembly, budgeting, compaction, spill, notes, memory
    guardrails/     Allow/Block/Halt hooks (frozen from evolution)
    safety/         what a run may touch
      trust.py      trust store gating foreign harness folders
      private.py    effective RunBoundary: one private-state view
      confine.py    OS confinement for spawned processes: bwrap /
                    sandbox-exec + rlimits, scrubbed env, timeouts
      egress.py     provider and external-tool outbound screening

  tools/            registry (active/deferred), sandboxed builtins, MCP bridge
  models/           ModelProvider ABC -> Claude | OpenAI-compatible | Fake
    capabilities.py declared/live probes, identity policy, cache
    router.py       which model is current and which provider serves it
    reasoning.py    `model.reasoning` -> the request field each host reads
  verify/           validators = the reward signal

  logging/          the evidence
    trace.py        append-only JSONL;  journal.py: events -> context state,
                    and chain verification;  retention.py
    hive.py         the SQLite index;  metrics.py: numeric signals on a run
  evals/            spec.py (the document), runner.py (resumable), reports.py
  evolve/           analyzer (Hive) -> propose -> gate -> apply
    proposals.py    queue: create/list/get/apply/reject (Hive-backed)
    research/       director + measuring engine: `evolve --research` (research.md)
    autopilot/      harvest, milestone cycle, promotion, rollback (improving.md)

  cli/              Typer CLI over all of the above, one module per command group
  serve/            the HTTP API a backend calls: `hiveloom serve`
    router.py       the project address: pick a harness, follow a task handed back
    ask.py          one request without a server: `hiveloom ask`
  cloud/            linked mode: link.py (one harness), project.py (all of them)

  ext.py            the open catalog: ExtensionAPI, pack/user/harness extension
                    discovery, provider registry, pricing (see extending.md)
  guide.py          AGENTS.md, skills/ and reference docs, packaged: `hiveloom guide`
  errors.py         error types and exit codes
  paths.py          ~/.hiveloom and the locations under it
  _compat.py        module paths from 1.4 and earlier, still importable

devtools/ui/        the workbench, published to npm as `hiveloom-workbench`
                    (workbench.md)
```

`tools`, `models`, `verify` and `ext` sit at the top because harness folders and
extension packs import from them. A module that moved keeps its old import path:
`hiveloom.construct` and `hiveloom.harness.construct` are the same module object.

## Data flow of a run

```mermaid
flowchart TD
    accTitle: Data flow of a run
    start(["hiveloom run ./h --input notes.txt"]) --> prepare["Load the spec and its hooks, resolve the RunBoundary, build tools, guardrails and verifiers"]
    prepare --> intake["Intake, only for words sent to a harness with input fields: a model call fills them"]
    intake -- "a field is missing: ask" --> done
    intake --> assemble

    subgraph turns["AgentLoop, turn by turn"]
        assemble["Assemble the context, compact it if needed"] --> model["Model call, between before_model_call and after_model_response guardrails"]
        model -- "tool calls" --> tools["Tools, between before_tool_call and after_tool_call guardrails"]
        tools -- "results" --> assemble
        model -- "an answer" --> check["on_output guardrails, then the verifiers"]
        check -- "failed, retries left: feedback" --> assemble
    end

    check -- "passed, or no retries left" --> done(["Result, and the journal indexed in the Hive"])
```

- A spec that does not validate, or a code hook that does not import, fails before any
  model call. The `RunBoundary` includes this run's path overrides.
- A guardrail can halt the run at each of its hooks, and `loop.max_turns` ends the loop.
- Every step is appended, hash-chained, to `.hiveloom/traces/<run_id>.jsonl` as it
  happens.

What is easy to get wrong here:

- **`loop.max_turns` counts calls that act.** Compaction's summaries are model calls
  too (screened, journaled, paid for), but they are counted in
  `RunResult.compaction_calls`. `max_turns_hard_cap` counts both.
- **`sequential_steps` is not a second loop.** It filters the tool registry before
  each phase and blocks hidden calls at dispatch. Receipts are on `RunResult.steps`.
- **Verifiers get their own copy** of a bounded, redacted `VerificationContext` built
  from this run's allowed calls. It is never rebuilt from a journal.
- **`RunControl` is the only way into a live run**: stop, message, playbook, model.
  Everything applies at the next turn boundary. `hiveloom serve` and the workbench
  are clients of it.
- **`run_id` is the only identity of a run**, in the CLI, the API, the Hive and the
  journal. A fork is a new run that points at its parent.

### Truncated turns

A reply that ends at `max_tokens` without a tool call is incomplete:

- While turns remain, the loop keeps the partial text and tells the model it was cut
  off. Three in a row, or no turns left, ends the attempt.
- The partial answer is still verified. If the checks pass, the run succeeded.
  Otherwise, or without checks, it ends `truncated` (exit 4).
- Tool calls in a cut-off reply are never run. Each gets an error asking for a
  shorter call. This holds even when a server reports `tool_calls` as the reason.
- The runtime never raises the budget by itself; you do, with
  `hiveloom set model.max_tokens N`. See
  [Reasoning control](models.md#reasoning-control) for models that spend it thinking.

## The journal and the Hive

- `logging/trace.py` writes the journal, and `logging/journal.py` folds it back into
  a conversation. That fold is the only one: `trace`, `fork` and the workbench share
  it. See [the journal](journal.md).
- `runtime/fork.py` rebuilds the harness that ran from the record and checks it
  against its hashes.
- `logging/hive.py` is a SQLite index, filled from journals and safe to fill twice.
  Everything evolution reads comes from here, **per version hash**.
- Runs whose model changed midway are kept out of their version's numbers.
- Friction rows hold summaries and fingerprints, never tool or model text.
- Metrics are grouped by name, source, scope, unit and direction, and never mixed.

The eval runner sits outside the loop: a loader makes the cases, the normal runtime
runs them, and scorers read the finished `RunResult`. A failing scorer never changes
a run's status. Manifests are saved under `HIVELOOM_HOME/evals` after every cell, and
`resume` refuses to continue if the eval, harness, adapter or model changed.

## Evolution and the safety boundary

A model proposes. Code decides:

1. The change may not touch anything in
   [the frozen list](task-confinement.md#what-evolution-can-never-change)
   (`schema.ALWAYS_FROZEN`, `PLAYBOOK_FROZEN_FIELDS`, and the harness's own `frozen`).
2. It must be inside the harness's `mutable` set.
3. Code needs a person's approval, apart from confined helpers in autopilot's
   `auto_confirmed` mode.
4. The whole spec is validated again, and rolled back on an error.

The result gets a new version hash, over the spec and every file it refers to. That
hash is what lets `stats` and `assess` say whether a change helped.

## Design invariants

- **One way to build.** The CLI, the generator and evolution all go through
  `harness/construct.py`, and the loader is the one place that enforces the rules.
- **One schema.** The JSON schema, the template, `explain` and the generator's prompt
  all come from `spec/schema.py`.
- **The folder is the harness, not the runtime.** hiveloom itself is installed
  wherever the folder lands.
- **The catalog shows everything that can run.** Extensions add entries through
  `hiveloom.ext`. They widen what a person may choose, never what evolution may do.
- **"We cannot tell" is its own answer**, different from "it was changed".
- **Numbers belong to what actually ran.** Do not average in a run that did something
  else.
- **Safety lives in code, not in a prompt or a convention.**
