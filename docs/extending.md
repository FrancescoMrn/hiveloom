# Extending hiveloom

Tools, guardrails, validators, loop policies, compaction methods, hooks, eval
datasets and scorers, and model providers are all **catalog entries**. An extension
registers new ones. They then appear in `hiveloom catalog`, validate like a builtin,
and are offered by `hiveloom generate`.

For one harness you often need no extension: a `path.py:function`
[code hook](spec.md#code-hooks) or an [MCP server](spec.md#mcp-servers) is enough.

## Writing an extension

An extension is any module exposing `hiveloom_extension(hive)`:

```python
# my_ext.py
from hiveloom.ext import ExtensionAPI

def hiveloom_extension(hive: ExtensionAPI) -> None:
    # a plain function tool (schema derived from type hints)
    def ping() -> str:
        """Reply with pong."""
        return "pong"
    hive.register_function_tool(ping)

    # a configurable tool: factory(params, ctx) -> Tool; params come from the
    # spec entry `{builtin: slack_post, default_channel: "#ops"}`
    hive.register_tool(
        "slack_post", make_slack_tool,
        description="Post a message to a Slack channel.",
        tags=["network", "write"],
        params=[{"name": "default_channel", "type": "str"}],
    )

    hive.register_guardrail("pii_filter", make_pii_guardrail,
                            description="Block outputs containing PII.")
    hive.register_validator("json_diff", make_json_diff,
                            description="Diff output against a golden file.",
                            params=[{"name": "golden", "type": "str", "required": True}])
    hive.register_policy("reflexion", lambda p, c: ReflexionPolicy(),
                         description="One self-critique pass before finishing.")
    hive.register_compaction("keep_files", lambda p, c: KeepFilesCompaction(),
                             description="File-aware summarization.")
    hive.register_hook("audit_log", make_audit_handler,
                       description="Record every tool call to the audit sink.")
    hive.register_dataset("local_cases", make_dataset,
                          description="Load held-out local eval cases.")
    hive.register_scorer("task_quality", make_scorer,
                         description="Score a verified run against expected data.")
    hive.register_blueprint("scraper", "Always add no_network_write. Task: $ARGUMENTS")

    # ambient: runs for every harness in this process (e.g. org-wide audit)
    @hive.on("run_finished")
    def report(event):
        ...
```

Base classes to implement: `hiveloom.tools.registry.Tool`,
`hiveloom.runtime.guardrails.base.Guardrail`, `hiveloom.verify.base.Verifier`,
`hiveloom.runtime.loop.policies.LoopPolicy`,
`hiveloom.runtime.context.manager.CompactionMethod`. A pack that also supports
hiveloom 1.4 leaves `runtime.` out of these paths; both forms work here.
Eval factories return a loader with `load()` or a scorer with
`score(ScorerContext)`; see [evaluating.md](evaluating.md).

Validators may keep the legacy two-argument method or request structured
run-local evidence with a third argument:

```python
from hiveloom import VerificationContext
from hiveloom.verify import VerdictResult, Verifier

class SelectedRecordsExist(Verifier):
    name = "selected_records_exist"

    def validate(
        self,
        run_output: str,
        run_context: dict,
        verification_context: VerificationContext,
    ) -> VerdictResult:
        calls = verification_context.tool_calls
        return VerdictResult(passed=any(call.name == "lookup" for call in calls))
```

`VerificationContext` contains bounded, redacted `tool_calls`, structured step
receipts, declared artifacts, and the current `run_id`. Tool evidence includes
only allowed calls that executed in this run. Read the typed context directly;
do not parse a trace or retain its private payloads. The same context is also
available at `run_context["verification_context"]` for code-hook compatibility.

## Where extensions load from

| Source | Scope | Failure behavior |
|---|---|---|
| pip packages with a `hiveloom.extensions` entry point (**packs**) | everywhere | collected, never crashes (`hiveloom extensions` shows errors) |
| `~/.hiveloom/extensions/*.py` | this user | collected, never crashes |
| `extensions:` list in `harness.yaml` (paths or module names) | that harness | `SpecError` — the harness can't run without it |

A **pack** declares its entry point in `pyproject.toml`:

```toml
[project.entry-points."hiveloom.extensions"]
acme-tools = "acme_tools:hiveloom_extension"
```

`hiveloom package` records the packs a spec's entries come from in
`hiveloom.lock` (`packs:` with name + version), and a run against a missing
pack fails with a message naming it. `hiveloom extensions` lists everything
loaded plus any load errors.

The `extensions:` spec path is **always frozen** — evolution can never add or
change the code a harness loads.

## Model providers

Any OpenAI-compatible server needs only an entry in `models.yaml`, and the builtin
providers need nothing: see [Models and providers](models.md). Write code only for an
API that speaks something else:

```python
def hiveloom_extension(hive):
    hive.register_provider(
        "mylab",
        lambda ctx: MyProvider(),        # returns a ModelProvider
        api_key_env="MYLAB_API_KEY",
        open_catalog=False,              # only the ids below validate
        reasoning_style="none",          # see models.md#reasoning-control
        models=[{"id": "mylab-small", "input_cost_per_mtok": 0.1,
                 "output_cost_per_mtok": 0.4, "supports_tool_calling": True}],
    )
```

A name that already exists is refused. Only `models.yaml` may override a builtin.

Your adapter returns a `ModelResponse`. `text` and `usage` are enough; the rest adds
detail to the record:

```python
from hiveloom.models import ModelResponse, Usage

return ModelResponse(
    text=answer,
    usage=Usage(input_tokens=120, output_tokens=20),
    model=raw["model"],                # the model that really answered
    provider_request_id=raw["id"],
    billed_cost=raw["usage"]["cost"],  # what this call was charged
    billed_currency="USD",
    reasoning=replay_data,             # JSON the next turn must send back
    provider_metadata={"route": "fast"},
)
```

- For a charge in another currency, set `billed_cost_usd` only after a real
  conversion. Otherwise the cost guardrail uses the token price.
- `reasoning` and `provider_metadata` must be JSON and are limited in size. Never put
  a credential in them.
- Honor `config.reasoning`, and report what you sent in `reasoning_sent`.
- Override `probe_capabilities(config)` if your API can say more than a live tool call
  shows.
- For an OpenAI-like API, reuse `to_openai_messages`, `to_openai_tool` and
  `normalize_openai_response` from `hiveloom.models.openai_compat`.

## Lifecycle event hooks

One event taxonomy serves the spec's `hooks:` section, ambient `hive.on(...)`
handlers, and the trace. Handlers get one dict payload; returning a dict
steers the run, returning `None` observes:

| Event | A returned dict may… |
|---|---|
| `context_assemble` | `{"messages": [...]}` — replace the message list |
| `before_provider_request` | `{"system": ...}` / `{"messages": [...]}` / `{"tools": [...]}` — patch the outgoing request (this request only; runs after guardrails) |
| `before_tool_call` | `{"block": True, "reason": ...}` or `{"input": {...}}` |
| `after_tool_call` | `{"content": ...}` / `{"is_error": ...}` — patch the result |
| `before_verification` | `{"output": ...}` — replace final output before guardrails and validators |
| `before_compaction` | `{"cancel": True}` or `{"summary": "..."}` |
| `run_started` / `before_model_call` / `after_provider_response` / `after_model_response` / `verification` / `run_finished` | observe only |

```bash
hiveloom add hook --on before_tool_call --code hooks/audit.py:audit --dir ./h
hiveloom add hook --on before_verification --builtin strip_json_fence --dir ./h
```

(In `harness.yaml` the field is `event:` — unquoted `on:` is a YAML boolean.)
Handlers must not raise; one that does is logged as a `hook_error` trace event
and skipped. Guardrails remain the frozen safety layer and always run first;
hooks are the extensible middleware layer.

## Skills, deferred tools, tool ergonomics

**Skills** (progressive disclosure): `hiveloom add skill pdf-report
--description "..."` scaffolds `skills/pdf-report/SKILL.md` and lists it in the
spec. Only name + description enter the system prompt; the model reads the full
file on demand with `load_skill` or `file_read`.

**Deferred tools**: mark a tool `deferred: true` and it stays out of the model's
payload until the auto-added `search_tools` tool activates it — keeps context
small for harnesses with many tools.

**Tool authors** get: `guidelines` (usage rules injected while the tool is
active), `prepare(kwargs)` (normalize model-mangled args before validation),
`run_with_updates(kwargs, on_update)` (+`supports_updates`) for streaming
progress as `tool_update` trace events, and `ToolResult(terminate=True)` to
end the run without a final model call (honored when every result in the batch
terminates). Raise `ToolError` for a refusal, or return
`ToolResult(is_error=True)`; pass `retryable=True` only when a repeat may clear
it (a dropped connection, a timeout), because `loop.on_tool_error: retry_once`
repeats nothing else. Arguments are checked against the tool's schema before
`run()`: a missing required one is refused, and so is an undeclared one unless
the function takes `**kwargs`.

### Handle-typed parameters

A large tool result is stored whole and reaches the model as a preview plus a
handle (see [Large tool results](spec.md#large-tool-results)). A tool that
consumes such a result should not make the model retype it. Name the string
parameters that may be given a handle instead of a literal:

```python
from hiveloom.tools import tool


@tool(description="Index a document for retrieval.", handles=["text"])
def index_document(text: str, label: str = "") -> str:
    return f"indexed {len(text)} characters as {label}"
```

At dispatch the runtime replaces a value matching the handle pattern *in full*
with the stored object's text, resolved under the run's authority; anything
else is passed through unchanged. An unresolvable handle is a tool error rather
than a literal, one expansion is capped at 4 MiB, and the journal and the
provider both keep the handle — the tool sees the bytes, the transcript does
not. A `Tool` subclass declares the same thing as `handle_params = ("text",)`;
the builtin `file_write` declares `content` that way.

## Blueprints (generator house style)

A blueprint is a markdown fragment appended to `hiveloom generate`'s
meta-prompt — preferred tools, guardrail posture, validator patterns for a
family of tasks. `$ARGUMENTS`/`$@` expand to the task, `$1..$9` to its words.

```bash
hiveloom generate "extract top HN stories" -o ./hn --blueprint scraper
```

Lookup order: `~/.hiveloom/blueprints/<name>.md`, then pack-registered
(`hive.register_blueprint`).

## Trust

Harness folders carry executable code. Folders **built on this machine**
(via `init`/construct/generate) are trusted automatically; a foreign folder
(unzipped artifact, clone) is gated before any of its code loads:

```bash
hiveloom trust ./foreign-harness      # or: hiveloom run ./foreign --approve
HIVELOOM_TRUST=always hiveloom run .  # CI; `never` refuses instead
```

Decisions live in `~/.hiveloom/trust.json`. Frozen paths protect a harness
from its evolution; trust protects a machine from a foreign harness.

## Embedding hiveloom

**Any language** — stream trace events as JSONL over stdout:

```bash
hiveloom run ./h --input notes.txt --stream
# {"type":"run_started",...}
# {"type":"tool_call",...}
# ...
# {"type":"run_result","ok":true,"status":"success",...}
```

**Python** — the semver-stable SDK:

```python
from hiveloom import run_harness, generate_harness, Hive

result = run_harness("./h", "notes.txt", on_event=lambda e: print(e.type))
```

`$HIVELOOM_HOME` relocates everything user-level (extensions, models.yaml,
blueprints, trust.json, the default Hive DB) — useful for tests and CI.
