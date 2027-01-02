# Task confinement

What a harness limits, how each limit is enforced, and what it does not promise.

## Agent = model + harness

The model reasons. The harness is everything around it for one repeatable task:
instructions, tools, limits and acceptance checks. Three roles share the work:

- a **builder** (a person or a capable agent) declares the boundary once;
- a small **executor** model works inside it, many times;
- a **caller** (your application, or another agent) gets back a checked status.

## What the harness confines

| Boundary | Declared or enforced by |
|---|---|
| **Purpose** | the task input and `system_prompt` |
| **Capabilities** | `tools`, `skills`, `playbooks`, hooks, `mcp_servers` |
| **Autonomy** | turn, time, cost and context limits; guardrails |
| **Acceptance** | validators; `require_verification` stops an unchecked answer from counting |
| **Change** | what evolution may touch, below |
| **Evidence** | a version hash and a journal for every run |

The runtime enforces these, not the prompt. A model cannot declare its own answer
valid, raise its budget, or add a tool. If the checks still fail after the
allowed retries, the run ends `verify_failed` rather than returning a wrong
answer quietly.

## What evolution can never change

This is the one full list. `evolve`, research and autopilot are all held to it in
code:

- `id`, `guardrails`, `model`, `input_schema`, `confinement`, `egress`
- `logging.redact`
- `extensions`, `hooks`, `mcp_servers`
- `memory.enabled`, `memory.max_entries`, `memory.max_entry_chars`,
  `memory.prompt_budget_chars`, `memory.selection`, `memory.max_selected`
- `evolution.auto_propose`, `evolution.reflect`, `evolution.trace_excerpts`,
  `evolution.objectives`, `evolution.autopilot`
- a playbook's `on_enter`, `on_exit`, `model` and `model_provider`, also when the
  whole `playbooks` list is rewritten
- anything the harness lists in `evolution.frozen`, and anything missing from
  `evolution.mutable`

`verify.validators` is not on the list, but it is left out of `evolution.mutable`
by default, and autopilot never changes it. Unless you list it there, a playbook's own
`validators` are protected too, even where `playbooks` is mutable: a proposal may add
builtin checks, but it is rejected when it removes, loosens or renames away one a
playbook already had, or makes runs start in a playbook without them.

Code always needs a person's approval. The one exception is
[confined Python helpers](improving.md#confined-python-helpers) under autopilot's
`auto_confirmed` mode. You can change every one of these fields yourself with
`hiveloom set`.

## Prompt injection: confine the consequences

hiveloom does not claim to recognize a malicious instruction. It treats task
input, documents and tool results as untrusted, and limits what a model that obeys
them can do:

- Injected text cannot add a tool, widen its scope, authorize a stored result,
  change a frozen field, or pass its own check.
- `http_get` reaches only hosts listed in its `hosts`. Any other host asks the
  operator in an interactive run, and is refused in a non-interactive one.
  Redirects are checked too.
- A shell command that takes arguments from the model may read files only where
  an OS sandbox is active. Without one, it must be declared as an exact command.
- Outgoing requests and tool arguments are screened for credentials and for
  whatever you redact.

Prefer narrow, typed tools that take their authority from the run, not from
arguments the model writes.

## Process confinement

The `shell` tool and the `command_succeeds` validator start processes. `shell` is
off until you give it an allowlist. What an allowed command may then do is set
here:

```yaml
confinement:
  mode: auto                # auto | off | require
  network: false
  writable: true            # inside the harness folder
  hide_home: true
  env_passthrough: []       # extra environment variables to forward
  timeout_seconds: 30       # for a `shell` call
  max_output_bytes: 1048576 # kept per stream
  max_memory_mb: 2048       # 0 = unlimited
  max_processes: 0          # per user, so 0 unless hiveloom owns the uid
```

**Always, on every platform:** a scrubbed environment (no API keys), closed input,
a private `HOME`, bounded output, resource limits, and a timeout that ends the
whole process tree.

**With a sandbox** (`bwrap` on Linux, `sandbox-exec` on macOS), also: writes only
in the harness folder and a private scratch, no network, no home directory, and
[runtime-private state](#runtime-private-state) hidden.

| `mode` | Without a sandbox on the machine |
|---|---|
| `auto` | runs with the always-on limits, which are **not** file-system isolation |
| `require` | refuses to start any process |
| `off` | never looks for a sandbox; same limits as `auto` |

```bash
hiveloom confinement ./h --json   # what this machine will enforce for this harness
hiveloom confinement              # what this machine can do at all
```

The journal's `run_started` records which sandbox was used.

Details that matter when a command fails:

- The allowlist is part of the tool's description, so the model reads it. Never
  put a secret in a rule; use `env_passthrough`.
- Pipes are never interpreted. Interpreters (`python3`, `sh`) and `find` with
  `-exec` or `-delete` are refused by `hiveloom validate`.
- A result is `exit=N`, then the output, with `[stderr]` before `[stdout]`.
- `max_memory_mb` limits written memory, not reserved address space. A JVM's
  initial heap counts, so set `-Xms` on a large host. macOS does not enforce it.

### Runtime-private state

Tools and spawned processes are kept away from hiveloom's own files, wherever an
override puts them: `.hiveloom/` and the trace folder, stored tool results, the
Hive database, the trust and key stores, `$HIVELOOM_HOME`, `.env` and other
credential files. The `shell` tool refuses arguments that point there on every
platform. Only a sandbox also stops a recursive walk that never names them.

## What may leave the machine

```yaml
egress:
  mode: redact              # redact | block | off
  detect_credentials: true
  patterns: []              # extra regexes, on top of logging.redact
```

- Every request to a model provider is screened after hooks run, using all of
  `logging.redact` plus known credential shapes (private keys, AWS, Anthropic,
  OpenAI, GitHub, Slack and Google tokens, JWTs, bearer headers).
- `redact` replaces a match in the outgoing copy only. `block` halts the run.
- Arguments to `http_get` and MCP tools are screened too, and a match blocks the
  call.
- The journal records which pattern matched and how often, never the text.

Pattern matching cannot recognize arbitrary private data, such as a customer's
name. Narrow tools and declared hosts are the main control.

## What task confinement does not mean

- **It is not a virtual machine.** Python hooks and extensions run inside the
  hiveloom process, and MCP servers do their own input and output. Both are the
  author's code, and a harness from elsewhere must be
  [trusted](extending.md#trust) before any of it loads.
- **Without a sandbox, a process is limited but not isolated.** Use `require` when
  that matters.
- **For harnesses you do not trust, use a container** or another OS boundary.
  `hiveloom package --docker` builds the image; the deployment policy is yours.

## Enforced in code

1. The cost guardrail is on by default (`max_cost_usd: 1.00`), even when the spec
   leaves it out.
2. Redaction runs before a journal is written.
3. A stored tool result's handle grants nothing by itself. A fork inherits one only
   from a verified journal.
4. `recall_runs` sees only the running harness's own history.
5. `propose_memory` queues a suggestion. It never writes the spec.

## When a task fits

It is repeated, narrow enough to state as one job, checkable by code, and worth
protecting from silent failure or runaway cost. One-off creative work with no way
to check the result suits a general agent better.
