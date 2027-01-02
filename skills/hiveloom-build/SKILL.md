---
name: hiveloom-build
description: >-
  Build a new hiveloom harness for a repetitive, verifiable task — explore the
  contract, construct incrementally with validated CLI steps, then dry-run.
  Use when the user wants a durable, versioned harness for a task (extraction,
  reconciliation, triage, summarization) instead of doing it inline. Triggers:
  "make a harness", "build a harness for X", "hiveloom", "cheap model for X".
---

# Building a hiveloom harness

A harness is the task-specific half of **agent = model + harness**: a
self-contained folder (`harness.yaml` + code hooks) that declares the tools,
loop policy, context, budgets, guardrails, and verification around a small
executor model (default `claude-haiku-4-5`). You are the builder agent; create a
boundary that lets that smaller model perform one repeatable job reliably.

**Never hand-edit `harness.yaml`.** Drive the CLI — every mutating command
validates the full spec and rolls back on error, so the folder is never left
invalid. Pass `--json` and check each result.

## Is a harness the right shape?

Build one when the task is **repetitive + verifiable** — it has a checkable
notion of "done": a JSON shape, a regex, a file, or a passing command. For
one-off, unverifiable, or creative work, do the task inline instead.

## Step 1 — learn the contract (read-only, no API key)

```bash
hiveloom schema --annotated        # a valid, commented YAML template
hiveloom schema --json             # the JSON schema
hiveloom migrate ./h --json        # atomic legacy version -> schema_version rewrite
hiveloom catalog tools             # also: guardrails|validators|policies|compaction|hooks
hiveloom explain context.compaction  # field-level docs for any spec path
hiveloom extensions                # loaded packs/providers — the catalog may be extended
```

Builtin and extension-registered entries must appear in `catalog`; MCP tools
are discovered dynamically from declared servers and instead appear in
`hiveloom mcp list-tools`.

## Step 2 — construct incrementally

```bash
hiveloom init ./h --name my-harness --task "One-line task."
hiveloom set system_prompt --file prompt.txt --dir ./h
hiveloom set loop.max_turns 15 --dir ./h
hiveloom add tool --builtin file_read --dir ./h
hiveloom add tool --builtin shell --param 'commands=["wc -l app.log"]' --dir ./h
hiveloom add validator --builtin output_schema --schema-file ./schemas/output.json --dir ./h
hiveloom add guardrail --builtin max_cost_usd --value 0.50 --dir ./h
hiveloom remove file_read --dir ./h      # remove by identifier, or delete a field path
```

`set`/`remove` paths are dotted and may be indexed into an existing list item
for read-modify-write, e.g. `hiveloom set guardrails.0.value 0.05 --dir ./h`
(the default cost guardrail `init` seeds) or `hiveloom remove guardrails.1
--dir ./h`; an out-of-range index is a clear error naming the list's length —
there is no append-via-`set`, use `add`. A `set` value normally parses as
YAML (so `"30"` becomes `30`), except a plain string field such as
`system_prompt` keeps the CLI text verbatim so `": "` and the like can't be
misread as a YAML mapping; use `--file` for anything long, multi-line, or
that this heuristic can't resolve.

Add an MCP server's tools the same way — no live connection is made, so a
typo in the command/URL only surfaces at `run`/`--dry-run`/`mcp list-tools`:

```bash
hiveloom add mcp-server --name jira --url https://mcp.acme.example/mcp \
  --header-env Authorization=ACME_MCP_TOKEN --timeout-seconds 120 --dir ./h
```

`--timeout-seconds` (default 30, must be `> 0` and `<= 600`) covers
connect/initialize and each tool call — raise it for a slow server.

To dictate a fixed, ordered list of objectives instead of free-form react,
set `loop.steps` **before** switching `loop.policy` to `sequential_steps`
(each `set` fully re-validates, and an empty-steps `sequential_steps` is
rejected):

```bash
hiveloom set loop.steps '["extract fields", "validate schema", "write report"]' --dir ./h
hiveloom set loop.policy sequential_steps --dir ./h
```

Use object steps when the workflow needs enforcement, not only guidance:

```bash
hiveloom set loop.steps '[{"id":"read","instruction":"Read input.","tools":["file_read"],"require_tool_calls":["file_read"],"max_model_calls":2,"max_tool_calls":1},{"id":"answer","instruction":"Return the answer.","tools":[],"max_model_calls":1}]' --dir ./h
hiveloom set loop.policy sequential_steps --dir ./h
hiveloom run ./h --input-file sample.txt --dry-run --json
```

`tools: []` is deliberately tool-free; omitted `tools` preserves the active
set. A required call must succeed. Hidden calls are blocked before dispatch,
and a per-step limit ends the run with exit 4. Read the dry-run `steps` array
before spending model budget. Legacy strings keep their existing behavior.

If the executor is a reasoning model, its thinking is spent from
`model.max_tokens`: a small budget can come back empty. `validate` and
`--dry-run` warn about this when the model is known to reason. Bound the
thinking with `model.reasoning` instead of host-specific `model.params`:

```bash
hiveloom set model.reasoning low --dir ./h   # none | minimal | low | medium | high
```

`default` (the initial value) sends nothing. Hiveloom maps the level to the
field the provider's host reads; a host with no known control rejects a level
rather than ignoring it (`hiveloom guide models`, "Reasoning control"). A run
that ends `truncated` with "hit model.max_tokens ... with no answer" needs a
larger `model.max_tokens` or a lower `model.reasoning`.

Builtin quick reference (list live versions with `hiveloom catalog <kind>`):

- **Tools:** `file_read`, `file_write` (sandboxed to the working dir),
  `list_dir`, `glob`, `grep` (read-only discovery under the same sandbox,
  bounded output; prefer them to shell `ls`/`find`/`grep`, which need exact
  allowlisted argv), `shell`
  (allowlist-only; variable file-reading arguments need an OS sandbox),
  `http_get` (declare repeatable `hosts`; new hosts otherwise need an
  interactive operator decision and fail closed in agent/JSON runs).
  Add them with repeated `--host` flags; never hand-edit the tool entry.
  Opt-in memory tools: `recall_runs` (this harness's own prior runs), `notes`
  (run-scoped storage that survives compaction), `propose_memory` (queue a
  durable lesson for review; it never writes the spec — curate entries with
  `hiveloom memory list|show|add|forget`).
- **Validators** (the reward signal — always add at least one):
  `output_schema --schema-file`, `regex_match --pattern`, `file_exists --path`,
  `command_succeeds --command`, `grounded_references --output-path
  --evidence-path TOOL=JSON_PATH` (repeat the evidence flag as needed).
- **Guardrails:** `max_cost_usd`, `max_wall_clock_seconds`,
  `max_turns_hard_cap`, `tool_allowlist`, `no_network_write`,
  `regex_output_filter --pattern`. The cost guardrail defaults **on**
  (`max_cost_usd: 1.00`) even if omitted.

### Task-specific logic → code hooks

```bash
hiveloom add tool --code tools/fetch.py:fetch --description "..." --dir ./h
hiveloom add tool --code tools/confined/parse.py:parse --confined --description "..." --dir ./h
hiveloom add validator --code validators/check.py:validate --dir ./h
hiveloom add hook --on before_tool_call --code hooks/audit.py:audit --dir ./h
hiveloom add skill pdf-report --description "Build a PDF report." --dir ./h
```

`--confined` registers a helper under `tools/confined/*.py` that runs inside an
OS-isolated subprocess (`network: false`, hidden home, `.hiveloom/` masked) so
autonomous evolution can safely optimize deterministic parsing and helper code.

`--code` scaffolds a correctly-signed stub for you to fill in. A validator has
the signature `validate(run_output, run_context) -> {"passed": bool,
"feedback": str}` (a `(passed, feedback)` pair or a plain `bool` also works) and may add a third `verification_context` parameter for
bounded, redacted current-run tool evidence. A tool is a
`@hiveloom.tools.tool`-decorated function whose
JSON schema is derived from its type hints. `add skill` scaffolds a
progressive-disclosure `skills/<name>/SKILL.md` the executor reads on demand —
pair it with the `file_read` tool.

When the output selects IDs, add `grounded_references` as well as an output
schema. Shape validation alone cannot prove that a selected ID came from an
allowed tool call. Inspect `hiveloom catalog validators --json` before building
the command.

When several upstream calls form one domain operation with an invariant
between them, prefer one deterministic composite tool. Search followed by an
eligibility check is a good example: unverified hits should not cross the tool
boundary. Keep tools separate when calls are independently useful, need
different permissions, should run in parallel, or must remain separately
visible for audit or human review. Use structured steps for ordering and tool
availability; do not hide phase filtering in a provider adapter.

### Rules, lookups and sums → one tool that ends the run

When a task is "read this, then apply rules we already know", let the model do
only the reading. Give it one code tool that takes the values it read, does the
lookups, comparisons and sums, and returns the finished record:

```python
import json

from hiveloom.tools import ToolResult, tool


@tool(description="Check one invoice against our records and file it.")
def file_invoice(number: str, net: float, vat: float, gross: float) -> ToolResult:
    if not number.strip():
        return ToolResult(content="invoice number is empty: read it again", is_error=True)
    adds_up = abs(net + vat - gross) <= 0.02
    record = {"number": number, "gross": gross, "decision": "approve" if adds_up else "hold"}
    return ToolResult(content=json.dumps(record), terminate=True)
```

- `terminate=True` makes the record the run's output, without another model
  call. Validators still run on it.
- `is_error=True` sends the message back to the model, which corrects the value
  and calls again.
- Keep a validator that compares the record with the source text. Code computes
  correctly from a value the model copied wrongly.
- Prompt text for a rule that is now code can go.

What this saved, measured on three models:
[evals/accounts-payable](https://github.com/FrancescoMrn/hiveloom/blob/main/evals/accounts-payable/RESULTS.md).

### A harness a backend will call

Put it in the application's repository, one folder per harness, so
`hiveloom serve ./hiveloom` and `hiveloom cloud push` handle all of them:

```bash
hiveloom init hiveloom/harnesses/invoices --name invoices --task "Turn invoice text into JSON."
hiveloom set input_schema ./schemas/input.json --dir hiveloom/harnesses/invoices
```

- `init` creates `hiveloom/project.yaml` when it is missing. The folder name
  is the slug in the API address (`http-api#projects-and-slugs`).
- `input_schema` is the path of a JSON Schema inside the harness folder. Write
  the file first. Input that does not match is refused before any model call:
  exit `3` from `run` (also with `--dry-run`), `422` from `serve`. It is frozen
  from evolution.
- `description` says what the harness does and what it leaves to others. The project's
  router picks by it (`http-api#the-project-address`).
- Write a `description` for each field in the `input_schema`, and mark as `required`
  only what the job cannot do without. A request in plain words is read into these
  fields, and each required one that is left out costs the caller a question
  (`http-api#words-become-fields`).
- `description` in `project.yaml` says what the whole project is for. Ask the user for
  that sentence; do not invent it (`http-api#what-the-project-is-for`).
- One harness is one problem, not one format. Do not write "answer only with JSON" for
  every case into the prompt: a message may be answered in words, and a caller that
  needs the record asks for it (`http-api#results-and-replies`).
- Give it an `output_schema` validator too. Corrections the backend sends back
  are graded on the fields that schema requires
  (`http-api#outcomes-and-corrections`).

## Step 3 — finish

```bash
hiveloom validate ./h                              # spec + code-hook import/signature checks
hiveloom run ./h --input sample.txt --dry-run      # no model call; MCP discovery still does I/O
```

Read the dry-run output: does the system prompt, tool list, and input framing
look like what the executor needs?

## One-shot and self-improving alternatives

```bash
hiveloom generate "task description" -o ./h            # static one-shot generation
hiveloom generate "task" -o ./h --blueprint scraper    # apply a house-style blueprint
hiveloom bootstrap "loose task" -o ./h --json          # self-improving harness + living dataset
```

`generate` has a strong model drive the construct commands once. `bootstrap`
(or `generate --self-improving`) runs the packaged `bootstrap-builder` agent to
author working confined helpers, seed `working.jsonl` + sealed
`regression.jsonl`, and enable `evolution.autopilot` (`hiveloom guide 'improving#autopilot'`).

## Next steps

Running and interpreting results: `hiveloom-run` skill. Improving after
failures: `hiveloom-evolve` skill. Full spec reference: `docs/spec.md`.
