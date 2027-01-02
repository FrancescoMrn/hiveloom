# Harness spec reference

`harness.yaml` declares one task: its model, tools, limits, checks, and what may
change. Code plugs in as `path/to/file.py:function`. The schema in the installed
version is the source of truth:

```bash
hiveloom schema --json        # the JSON schema
hiveloom schema --annotated   # a valid, commented YAML template
hiveloom explain <path>       # one field, e.g. context.compaction
hiveloom catalog <kind>       # tools, guardrails, validators, policies, compaction, hooks
```

Build and change it with `init`, `add`, `set` and `remove`, never by hand: those
validate the whole file and roll back on an error.

## Sections

*Frozen* means evolution can never change it; the full list is in
[What evolution can never change](task-confinement.md#what-evolution-can-never-change).

| Section | Purpose | Notable fields |
|---|---|---|
| `schema_version` | Harness document format | defaults to `0.2.0`; legacy `version` still loads and `hiveloom migrate HARNESS --json` rewrites it atomically |
| `name` / `description` | Identity (Hive + packaging) | required. In a project, `description` is what [the project address](http-api.md#the-project-address) picks a harness by: say what it does and what it does not |
| `input_schema` | What callers may send | path of a JSON Schema, e.g. `./schemas/input.json`; checked by `run` and `serve` before any model call and published in `openapi.json`; a message in plain words is [read into its fields](http-api.md#words-become-fields); part of the version hash once set; frozen. The output side is the `output_schema` validator |
| `model` | The executor model | `provider` (builtin: `claude`), `id` (default `claude-haiku-4-5`), `max_tokens` (validated against registered `max_output_tokens` when known), `reasoning` (`default`\|`none`\|`minimal`\|`low`\|`medium`\|`high`; `default` sends nothing; see [models.md](models.md#reasoning-control)), `params` (bounded provider fields; see [models.md](models.md#provider-request-parameters)), `temperature` (optional; unset = omitted from API calls — current Anthropic models reject it as deprecated) |
| `system_prompt` | System prompt for the executor | required; the evolver may rewrite it |
| `tools` | Tools available to the loop | list of `{builtin: name}` or `{code: path.py:fn, description: ...}` |
| `mcp_servers` | MCP servers whose tools join the loop | `transport: stdio\|http`; discovered eagerly (incl. `run --dry-run`); frozen |
| `extensions` | Harness-local extension modules | paths/modules loaded before validation; frozen |
| `skills` | Progressive-disclosure instructions | names of `skills/<name>/SKILL.md` folders |
| `playbooks` | Named modes the run switches between | `name`, `description`, `prompt` (md fragment), `tools` (active subset), `validators`, `model`/`model_provider` (frozen), `on_enter`/`on_exit` (frozen), `entry` |
| `hooks` | Lifecycle middleware | code or catalog handlers attached by `event` |
| `context` | Context assembly & budgeting | `max_input_tokens`, `strategy` (`rolling`\|`full`\|`summary`), `compaction.{trigger_at_pct,method,max_tokens}`, `pinned`, `tool_results.{max_inline_bytes,preview_head_bytes,preview_tail_bytes}` |
| `memory` | Durable lessons rendered into the system prompt | `enabled`, `max_entries`, `max_entry_chars`, `prompt_budget_chars`, `selection`, `max_selected` (all frozen), `entries` (evolvable) |
| `guardrails` | Safety gates | list of builtins/code; frozen |
| `loop` | Loop policy & stop conditions | `policy` (`react`\|`plan_then_act`\|`sequential_steps`), `steps` (string objectives or structured phases), `max_turns` (act turns; compaction's summarization calls are reported separately as `compaction_calls`), `on_tool_error`, `require_verification` |
| `verify` | Verification (the reward signal) | `validators` (builtins/code), `on_fail.{action,max_retries}` |
| `confinement` | OS confinement for spawned processes | `mode` (`auto`\|`off`\|`require`), `network`, `writable`, `hide_home`, `env_passthrough`, `timeout_seconds`, `max_output_bytes`, `max_memory_mb`, `max_processes`; frozen |
| `egress` | What may leave in a model request | `mode` (`redact`\|`block`\|`off`), `detect_credentials`, `patterns`; frozen |
| `logging` | Journal policy | `trace_dir` (in-folder by default), `level` (`journal`/`summary`), `snapshot_files`, `redact.{keys,paths,patterns}` (frozen; legacy regex lists still load), optional `retention.{days,max_runs,max_bytes}` |
| `evolution` | What the evolver may change | `enabled`, `mutable`, `frozen`, `auto_propose` (draft trigger; optional `friction_trigger.{category,component,min_events,cooldown_hours}` drafts on matching friction even after a successful run), `reflect` (post-run lesson drafting), `trace_excerpts` (bounded incident evidence), `objectives` (metric goals); all four nested policies are frozen |

## Builtins

Parameters are given when you add the entry, as `--param name=value` (the value is
read as YAML):

```bash
hiveloom add tool --builtin shell \
  --param 'commands: ["wc -l app.log", {argv: [grep], allow_extra_args: true}]' --json
hiveloom add tool --builtin http_get --host example.com --host '*.example.org' --json
```

| Kind | Entries |
|---|---|
| **Tools: files** | `file_read`, `file_write`, `list_dir`, `glob`, `grep`: inside the harness folder, never its private state |
| **Tools: outside** | `shell` (allowlist only), `http_get` (declared hosts, or an operator's decision) |
| **Tools: memory** | [`notes`](#notes), [`recall_runs`](#recalling-prior-runs), [`propose_memory`](#letting-the-executor-propose-a-lesson), `load_skill` |
| **Guardrails** | `max_cost_usd`, `max_wall_clock_seconds`, `max_turns_hard_cap`, `tool_allowlist`, `no_network_write`, `regex_output_filter`. Adding one again replaces it, except `regex_output_filter`, which adds up |
| **Validators** | `output_schema`, `regex_match`, `file_exists`, `command_succeeds` (exit 0 passes; `timeout` 600 s by default), [`grounded_references`](#grounded-references) |
| **Policies** | `react`, `plan_then_act`, [`sequential_steps`](#sequential-steps), [`best_of_n`](#best-of-n-experimental) |
| **Compaction** | `summarize`, `truncate_oldest` |
| **Hooks** | `strip_json_fence` |

### Code hooks

- **A tool** is a function decorated with `@hiveloom.tools.tool`. Its input schema
  comes from the type hints.
- **A validator** is `validate(run_output, run_context) -> {"passed": bool,
  "feedback": str}`. The pair `(passed, feedback)` and a plain `bool` are read the
  same way. An optional third parameter, `verification_context`, holds this run's
  redacted tool calls, step receipts and artifacts.
- A tool that declares a `run_context` parameter receives the run's identity and
  the caller's `context`, from `run_harness(context=...)`. The model never sees that
  parameter and cannot forge it.
- A tool may return a `ToolResult` with `Artifact(kind=..., data=...)` entries.
  They reach the caller on `RunResult.artifacts` without passing through the model.

`hiveloom add tool|validator --code path.py:fn` writes a stub with the right
signature.

### Sequential steps

Fixed phases, each with its own tools and limits:

```yaml
loop:
  policy: sequential_steps
  steps:
    - id: search
      instruction: Find and verify candidates.
      tools: [search_and_verify_candidates]
      require_tool_calls: [search_and_verify_candidates]
      max_model_calls: 2
      max_tool_calls: 1
    - id: answer
      instruction: Produce the final answer.
      tools: []
```

- Leaving out `tools` keeps the current set; `tools: []` means none.
- A step moves on when its required calls have succeeded. Without required calls,
  an answer with no tool call ends it.
- Calls to a tool outside the step are blocked. Running out of a limit ends the
  run with `step_failed` (exit 4).
- A step may also be a plain string: instruction only, nothing enforced.
- Steps with `tools` cannot be combined with playbooks, and a deferred tool cannot
  be required.
- When several calls are really one operation, write one tool that does them all.
  Keep calls apart when they need separate permissions, review, or parallel runs.

`hiveloom run --dry-run --json` shows the tools and limits of every step.

### Grounded references

Checks that ids in the answer really came from this run's tool results:

```bash
hiveloom add validator --builtin grounded_references \
  --output-path '$.selected[*].talent_id' \
  --evidence-path 'search_candidates=$.candidates[*].talent_id' \
  --dir ./h --json
```

Repeat `--evidence-path TOOL=JSON_PATH` for more tools. Paths support `$`, dotted
keys, `[*]` and list indexes. Only successful calls count, and the feedback names
the missing references without the records around them.

### Best of n (experimental)

`policy: best_of_n` with `loop.attempts` samples the answer several times and
keeps the most common one. `max_turns` is shared by all attempts. Its limits:

- Only the conversation is rewound. Tool side effects stay, so use it with
  read-only tools.
- Verification sees the evidence of every attempt, not only the chosen one.
- Answers that differ only in whitespace count as equal.
- Compaction during an attempt can move the rewind point, and journal replay
  ignores the rewind.

## Large tool results

A result above `context.tool_results.max_inline_bytes` (16 KB) is stored whole
beside the journal. The model gets its first 2 KB, its last 1 KB, and a handle:

```
[hiveloom spill] handle=tr_9f2c1a04b7e35d16 — this result was 184320 bytes;
181248 are omitted here and stored whole.
```

Three tools then appear by themselves: `read_tool_result`, `search_tool_result`
and `transform_result`. A harness that never stores a result never pays for them.
Set `max_inline_bytes: 0` to cut large results instead (the rest is then lost), or
`transforms: false` to leave only the two readers.

### Reshaping a stored result in place

`transform_result` works on the stored bytes and returns only what it produced:

| `op` | Arguments | Returns |
|---|---|---|
| `lines` | `start` (from 1), `count` | a numbered range |
| `head`, `tail` | `bytes` | the first or last bytes |
| `grep` | `pattern`, `max_matches` (≤ 200), `context_lines` (≤ 5), `raw` | matching lines; with `raw: true`, the bare lines (≤ 10,000) |
| `json_path` | `path` | the selection, as JSON |
| `count` | `pattern` (optional) | lines, bytes, matching lines |
| `sort` | `unique` | the lines in order |
| `unique` | | distinct lines, first seen first |
| `concat` | `handles` (≤ 8) | the objects joined |

An output that is still too large is stored under a new handle, so it can be
narrowed again. An op reads at most 32 MB and writes at most 4 MB. A pattern has at
most 256 characters and is refused if it could backtrack without bound.

### Handing a stored result to another tool

A tool parameter that accepts handles gets the stored text in place of the handle.
`file_write` takes one as `content`, so a large result reaches a file without the
model retyping it (up to 4 MiB):

```json
{"path": "report.txt", "content": "tr_9f2c1a04b7e35d16"}
```

A handle this run cannot resolve is a tool error. For your own tools, see
[Handle-typed parameters](extending.md#handle-typed-parameters).

### What a handle allows

- Storage happens after hooks and guardrails, and `logging.redact` runs first. The
  journal still records the full result.
- Knowing a handle grants nothing: a run reads only what it stored itself, or what
  `hiveloom fork` listed for it from a verified journal.
- Spawned processes never see the store.
- If storing fails, the full result goes to the model unchanged.

## Notes

`notes` is opt-in scratch space for one run. Notes survive compaction, because the
prompt carries only their index:

```yaml
tools:
  - builtin: notes
    max_notes: 32         # hard cap 256
    max_note_bytes: 0     # 0 = context.tool_results.max_inline_bytes
```

The model calls it with `action: write | read | delete` and a `name`
(`^[a-z0-9][a-z0-9_-]{0,63}$`). Going over a limit is a tool error, never a silent
drop. Notes are redacted before they are written, recorded in the journal, passed
on to a fork, and discarded with the run. Lessons that should last belong in
[memory](#memory).

## Recalling prior runs

`recall_runs` lets the executor look up this harness's own earlier runs:

```yaml
tools:
  - builtin: recall_runs
    limit: 3              # per call; hard cap 10
    include_output: true  # include what a past success produced
    scope: harness        # or: version
```

The model passes `status` (`success`, `failed` or `any`), an optional `query` and
a `limit`. A failed run comes back with the feedback that rejected it. It can never
reach another harness's runs, and it returns only what was already redacted.

## Memory

Lessons the harness carries into every run, as a section of the system prompt:

```yaml
memory:
  enabled: true
  max_entries: 24            # hard cap 200
  max_entry_chars: 600       # hard cap 4000
  prompt_budget_chars: 6000  # hard cap 40000
  selection: all             # or: relevant
  max_selected: 8            # with `relevant`
  entries:                   # the only part evolution may change
    - id: iso-dates
      kind: rule             # fact | rule | example
      title: Dates in ISO 8601
      content: Emit dates as YYYY-MM-DD; the validators reject locale formats.
      evidence: 3 runs rejected by the date_format validator   # for reviewers, never in the prompt
      pinned: false          # with `relevant`, always shown
```

```bash
hiveloom memory list ./h --json        # entries, and how full the budgets are
hiveloom memory add ./h --kind rule --title "Dates in ISO 8601" \
  --content "Emit dates as YYYY-MM-DD." --evidence "3 runs rejected by date_format"
hiveloom memory show ./h iso-dates     # and: forget
```

- Going over a budget is an error when you write (exit 3), never a silent cut when
  you run.
- A changed entry changes the version hash, so its effect is measured like any
  other change. `enabled: false` hides the entries, to see whether they help.
- **`selection: relevant`** shows the pinned entries plus the ones closest to the
  task (tf-idf, chosen once per run), up to `max_selected`. The read-only
  `search_memory` tool finds the rest, and the choice is journaled as
  `memory_selected`.

How lessons get proposed and reviewed:
[Lessons in memory](improving.md#lessons-in-memory).

### Letting the executor propose a lesson

```bash
hiveloom add tool --builtin propose_memory --param max_per_run=2 --json
```

The model calls it with `kind`, `title`, `content` and optional `evidence`. The
lesson is redacted, checked against the budgets, and queued with
`trigger: executor`. It never touches `harness.yaml`.

- `max_per_run` is 3 by default, 10 at most. A lesson already stored or pending is
  not queued again.
- A run started by `hiveloom eval` queues nothing and only records a
  `memory_proposed` event. If you run cells yourself, pass `eval_run_id` in the
  caller's `context` for the same behavior.
- When memory is off or the Hive cannot be reached, the tool says so and the run
  goes on.

## Playbooks

A **skill** is reference text the model reads. A **playbook** is a mode the runtime
applies: its own prompt fragment, tools, validators and, if you want, model.

```yaml
playbooks:
  - name: overview
    description: Read the segment landscape. No actions.
    prompt: playbooks/overview.md
    tools: [run_sql, render_chart]
    entry: true
  - name: targeting
    description: Turn a cohort into a confirmable proposal.
    prompt: playbooks/targeting.md
    tools: [run_sql, render_chart, propose_decisions]
    validators:
      - code: validators/proposal.py:check_consent
    on_exit: hooks/require_proposal.py:check
```

- The model moves between modes with `switch_playbook`, which is always available.
  The run starts in the `entry` playbook, or the first one.
- **Gates.** `on_enter` and `on_exit` may return `None`, `{"context": str}` to add a
  note, or `{"block": True, "reason": str}` to refuse. A gate that refuses three
  times in a row is released, and the release is recorded.
- **Its own model.** `model:` and `model_provider:` apply while the mode is active.
  Leaving it restores the harness's model.
- **Evidence.** `hiveloom stats` reports success, cost and refusals per playbook. A
  run that used two modes counts once for each.
- Evolution may rewrite a playbook's prompt, never its gates or model.

## MCP servers

Tools of a declared server join the loop as `mcp__<server>__<tool>`:

```bash
hiveloom add mcp-server --name search --stdio-command npx \
  --stdio-arg -y --stdio-arg @foo/mcp-search \
  --env-from-host API_KEY=FOO_SEARCH_API_KEY --dir ./h --json
hiveloom add mcp-server --name jira --url https://mcp.acme.example/mcp \
  --header-env 'Authorization=ACME_MCP_TOKEN' --tool search_issues --dir ./h --json
hiveloom mcp list-tools --dir ./h --json   # what the servers really expose
```

- **A stdio server runs a program on your machine.** It is covered by the same
  [trust](extending.md#trust) decision as any other code in the harness.
- **It gets a minimal environment:** `HOME`, `LOGNAME`, `PATH`, `SHELL`, `TERM`,
  `USER`, and `HIVELOOM_HOME`/`HIVELOOM_DB` when set. Name each credential with
  `--env-from-host`; none is passed on by itself.
- **Discovery is eager.** `run --dry-run` contacts the servers, although it never
  calls a model.
- `timeout_seconds` (30, at most 600) covers connecting and each call.
- `--tool` limits which tools are exposed. What a server says about its own tools,
  such as `readOnlyHint`, is not a security boundary.
- A tool can also return something for the caller:
  `{"_hiveloom": {"artifacts": [{"kind": "chart", "data": {...}}]}}` lands on
  `RunResult.artifacts` and never enters the model's text.

## Versions and identity

| Identity | Says |
|---|---|
| `schema_version` | which document format the file uses |
| behavior hash (`version_hash`) | the spec plus every prompt, hook, extension, skill and schema it refers to |
| execution fingerprint | one run's setup: behavior hash, runtime, model, overrides, input and lineage |

`hiveloom migrate HARNESS --json` moves an older file from `version` to
`schema_version` and drops the `delegation` block that 1.2 to 1.4 wrote. It does
not change the behavior hash.

## Numeric metrics

Scores are not part of `harness.yaml`. They are attached to a run afterwards, by an
[eval](evaluating.md) or with `hiveloom metrics record|import`, and each has a name,
value, direction, unit, source and scope. See
[Numeric evaluator signals](journal.md#numeric-evaluator-signals).

## The harness directory

```
<harness-name>/
├── harness.yaml
├── tools/  validators/  schemas/  playbooks/  skills/
├── .hiveloom/
│   ├── traces/           # this harness's journals
│   └── forks/<name>/     # experiments on this harness
├── .env.example          # every variable the spec and hooks refer to
├── pyproject.toml        # hiveloom==<pinned>, plus what the hooks need
└── README.md
```

`hiveloom package` bundles it into `<name>-<version_hash>.zip`, without `.env` and
`.hiveloom/`.
