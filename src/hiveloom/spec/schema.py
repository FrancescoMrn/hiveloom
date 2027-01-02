"""Pydantic models for the hiveloom harness spec.

This module is the single source of truth for the harness contract: the JSON
schema, the annotated YAML template, ``hiveloom explain``, and the generator's
meta-prompt are all derived from these models (never hand-written), so the
contract and the code can never drift.

The spec is a declarative YAML document with code escape hatches
(``path.py:function``). YAML is what the evolver mutates cheaply; code hooks
carry company-specific logic.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    Tag,
    ValidationInfo,
    field_validator,
    model_validator,
)

from hiveloom.harness import catalog
from hiveloom.models.reasoning import ReasoningLevel


# --------------------------------------------------------------------------- #
# Tool / guardrail / validator references (builtin | code union members)
# --------------------------------------------------------------------------- #
class _CodeRef(BaseModel):
    """A ``path.py:function`` reference to a user code hook."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(
        description="Code hook as 'relative/path.py:function_name'.",
    )

    @field_validator("code")
    @classmethod
    def _check_code_format(cls, value: str) -> str:
        if value.count(":") != 1 or value.endswith(":") or value.startswith(":"):
            raise ValueError(
                "code hook must be 'relative/path.py:function_name' "
                f"(got {value!r})"
            )
        return value


class _BuiltinRef(BaseModel):
    """A reference to a builtin by name, with inline parameters.

    Concrete subclasses set ``_catalog`` so parameters can be validated against
    the single-source-of-truth catalog. Extra keys are the builtin's inline
    parameters (e.g. ``value: 0.50``).
    """

    model_config = ConfigDict(extra="allow")

    builtin: str = Field(description="Name of the builtin (see `hiveloom catalog`).")

    _catalog: ClassVar[dict[str, catalog.CatalogEntry]] = {}
    _kind: ClassVar[str] = "builtin"

    @model_validator(mode="after")
    def _check_builtin(self) -> _BuiltinRef:
        registry = type(self)._catalog
        if self.builtin not in registry:
            valid = ", ".join(sorted(registry))
            raise ValueError(
                f"unknown {type(self)._kind} builtin '{self.builtin}' "
                f"(valid: {valid}). If it comes from an extension pack, "
                "install the pack first (see hiveloom.lock and `hiveloom extensions`)."
            )
        problems = catalog.validate_builtin_params(
            registry[self.builtin], dict(self.model_extra or {})
        )
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def params(self) -> dict[str, Any]:
        """Return the inline parameters supplied for this builtin."""
        return dict(self.model_extra or {})


class BuiltinToolRef(_BuiltinRef):
    """A builtin tool reference (e.g. ``builtin: file_read``)."""

    _catalog = catalog.BUILTIN_TOOLS
    _kind = "tool"

    deferred: bool | None = Field(
        default=None,
        description=(
            "If true, the tool is registered but inactive: it stays out of the "
            "model's tool payload until the auto-added search_tools tool "
            "activates it. Saves context for harnesses with many tools."
        ),
    )


class CodeToolRef(_CodeRef):
    """A code-hook tool reference; a description is required for tools."""

    description: str = Field(description="What the tool does (shown to the model).")
    deferred: bool | None = Field(
        default=None,
        description="If true, inactive until activated via search_tools (see BuiltinToolRef).",
    )
    confined: bool | None = Field(
        default=None,
        description=(
            "If true, execute this code tool out-of-process via OS confinement "
            "(scrubbed environment, network disabled, runtime-private state masked) "
            "instead of importing and calling it inside the hiveloom process."
        ),
    )


class BuiltinGuardrailRef(_BuiltinRef):
    """A builtin guardrail reference (e.g. ``builtin: max_cost_usd``)."""

    _catalog = catalog.BUILTIN_GUARDRAILS
    _kind = "guardrail"


class CodeGuardrailRef(_CodeRef):
    """A code-hook guardrail reference."""

    description: str | None = Field(default=None, description="Optional human note.")


class BuiltinValidatorRef(_BuiltinRef):
    """A builtin verifier reference (e.g. ``builtin: output_schema``)."""

    _catalog = catalog.BUILTIN_VALIDATORS
    _kind = "validator"


class CodeValidatorRef(_CodeRef):
    """A code-hook verifier reference (the primary correctness extension point)."""

    description: str | None = Field(default=None, description="Optional human note.")


def _check_event_name(value: str) -> str:
    from hiveloom.runtime.events import EVENTS

    if value not in EVENTS:
        raise ValueError(f"unknown event '{value}' (valid: {', '.join(EVENTS)})")
    return value


class BuiltinHookRef(_BuiltinRef):
    """An extension-registered event handler (e.g. ``builtin: audit_log``).

    The field is named ``event`` (not ``on``) because unquoted ``on`` is a
    boolean in YAML 1.1 — a hand-edited spec would silently break.
    """

    _catalog = catalog.BUILTIN_HOOKS
    _kind = "hook"

    event: str = Field(
        description="Lifecycle event to handle (see hiveloom.runtime.events.EVENTS)."
    )

    _check_event = field_validator("event")(_check_event_name)


class CodeHookRef(_CodeRef):
    """A code-hook event handler attached to a lifecycle event."""

    event: str = Field(
        description="Lifecycle event to handle (see hiveloom.runtime.events.EVENTS)."
    )
    description: str | None = Field(default=None, description="Optional human note.")

    _check_event = field_validator("event")(_check_event_name)


def _ref_kind(value: Any) -> str | None:
    """Discriminate a ref as ``'builtin'`` or ``'code'`` by its shape."""
    if isinstance(value, BaseModel):
        if hasattr(value, "builtin"):
            return "builtin"
        if hasattr(value, "code"):
            return "code"
        return None
    if isinstance(value, dict):
        if "builtin" in value:
            return "builtin"
        if "code" in value:
            return "code"
    return None


ToolRef = Annotated[
    Annotated[BuiltinToolRef, Tag("builtin")] | Annotated[CodeToolRef, Tag("code")],
    Discriminator(_ref_kind),
]

GuardrailRef = Annotated[
    Annotated[BuiltinGuardrailRef, Tag("builtin")] | Annotated[CodeGuardrailRef, Tag("code")],
    Discriminator(_ref_kind),
]

ValidatorRef = Annotated[
    Annotated[BuiltinValidatorRef, Tag("builtin")] | Annotated[CodeValidatorRef, Tag("code")],
    Discriminator(_ref_kind),
]

HookRef = Annotated[
    Annotated[BuiltinHookRef, Tag("builtin")] | Annotated[CodeHookRef, Tag("code")],
    Discriminator(_ref_kind),
]


# --------------------------------------------------------------------------- #
# MCP server references (stdio | http union, discriminated on `transport`)
# --------------------------------------------------------------------------- #
_MCP_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def _check_mcp_server_name(value: str) -> str:
    if not _MCP_NAME_RE.match(value):
        raise ValueError(
            f"mcp server name {value!r} must match [a-zA-Z0-9_-]+ (it becomes "
            "the mcp__<name>__<tool> prefix on every tool it exposes)"
        )
    # `__` is the delimiter in `mcp__<name>__<tool>`. If a server name may
    # contain it, the prefix is no longer injective — server `a__b` tool `c`
    # and server `a` tool `b__c` both flatten to `mcp__a__b__c`, and one
    # silently shadows the other in the registry. Forbid it so the mapping
    # stays one-to-one.
    if "__" in value:
        raise ValueError(
            f"mcp server name {value!r} must not contain '__' (it is the "
            "delimiter in the mcp__<name>__<tool> tool prefix)"
        )
    return value


class McpStdioServerRef(BaseModel):
    """An MCP server launched as a local subprocess and spoken to over stdio.

    ARBITRARY LOCAL EXEC: ``command`` runs with the harness's own permissions
    the moment its tool registry is built (``build_registry`` connects
    eagerly, including for ``run --dry-run``). Same risk class as
    ``extensions`` — see ``ALWAYS_FROZEN``.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        description=(
            "Unique identifier for this server; becomes the mcp__<name>__<tool> "
            "prefix on every tool it exposes. Must match [a-zA-Z0-9_-]+."
        )
    )
    transport: Literal["stdio"] = Field(
        default="stdio",
        description=(
            "Discriminates this variant from `McpHttpServerRef`. Must be written "
            "explicitly as `transport: stdio` in YAML — the union dispatches on "
            "this literal tag before field defaults apply."
        ),
    )
    command: str = Field(
        description=(
            "Executable to launch. ARBITRARY LOCAL EXEC — runs with the "
            "harness's permissions. Use `hiveloom add mcp-server` to add one."
        )
    )
    args: list[str] = Field(
        default_factory=list, description="Command-line arguments passed to `command`."
    )
    env: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Literal environment variables merged into a minimal safe env for "
            "the subprocess — NOT a full host environment passthrough."
        ),
    )
    env_from_host_env: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "target-var -> host env-var name, resolved from this process's "
            "environment at connect time (for secrets that must not live in YAML)."
        ),
    )
    cwd: str | None = Field(
        default=None,
        description=(
            "Working directory for the subprocess, resolved relative to the "
            "harness directory (defaults to the harness directory itself when "
            "unset). NOT a security boundary: unlike file_read/file_write, "
            "traversal (e.g. '../..') is not constrained, and an absolute path "
            "here overrides the harness directory entirely — `command` is "
            "already arbitrary local exec, so sandboxing `cwd` alone would not "
            "add a real boundary."
        ),
    )
    tools: list[str] | None = Field(
        default=None,
        description=(
            "Allowlist of remote tool names to expose; omit to expose every "
            "tool the server reports."
        ),
    )
    deferred: bool = Field(
        default=False,
        description=(
            "Register discovered tools inactive; the auto-added search_tools "
            "tool activates them on demand."
        ),
    )
    timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        le=600,
        description="Timeout in seconds for connect/initialize and for each tool call.",
    )

    _check_name = field_validator("name")(_check_mcp_server_name)


class McpHttpServerRef(BaseModel):
    """An MCP server reached over the Streamable HTTP transport."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        description=(
            "Unique identifier for this server; becomes the mcp__<name>__<tool> "
            "prefix on every tool it exposes. Must match [a-zA-Z0-9_-]+."
        )
    )
    transport: Literal["http"] = Field(
        default="http",
        description=(
            "Discriminates this variant from `McpStdioServerRef`. Must be written "
            "explicitly as `transport: http` in YAML — the union dispatches on "
            "this literal tag before field defaults apply."
        ),
    )
    url: str = Field(description="Base URL of the server's Streamable HTTP endpoint.")
    headers: dict[str, str] = Field(
        default_factory=dict, description="Literal HTTP headers sent with every request."
    )
    header_env: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "header-name -> host env-var name, resolved from this process's "
            "environment at connect time (e.g. Authorization -> ACME_MCP_TOKEN)."
        ),
    )
    tools: list[str] | None = Field(
        default=None,
        description=(
            "Allowlist of remote tool names to expose; omit to expose every "
            "tool the server reports."
        ),
    )
    deferred: bool = Field(
        default=False,
        description=(
            "Register discovered tools inactive; the auto-added search_tools "
            "tool activates them on demand."
        ),
    )
    timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        le=600,
        description="Timeout in seconds for connect/initialize and for each tool call.",
    )

    _check_name = field_validator("name")(_check_mcp_server_name)


McpServerRef = Annotated[McpStdioServerRef | McpHttpServerRef, Field(discriminator="transport")]


# --------------------------------------------------------------------------- #
# Section models
# --------------------------------------------------------------------------- #
class ModelConfig(BaseModel):
    """Which model runs *inside* the harness, and its sampling settings."""

    model_config = ConfigDict(extra="forbid")

    provider: str = Field(
        default="claude",
        description=(
            "Model provider name. Builtins cover the major labs (claude, openai, "
            "gemini, mistral, deepseek, xai, groq, openrouter, together, fireworks, "
            "ollama, vllm); more come from extensions or ~/.hiveloom/models.yaml "
            "(see `hiveloom models`)."
        ),
    )
    id: str = Field(default="claude-haiku-4-5", description="Model id to execute with.")
    max_tokens: int = Field(
        default=4096,
        gt=0,
        le=1_000_000,
        description=(
            "Max output tokens per call. The absolute bound here is a typo guard, "
            "not a capability claim: what a model may actually emit differs by "
            "orders of magnitude between models, so a registered model's declared "
            "`max_output_tokens` is what this is checked against when one exists. "
            "The runtime retains this per-call budget during recovery."
        ),
    )
    temperature: float | None = Field(
        default=None, ge=0.0, le=1.0,
        description="Sampling temperature. None omits it — required for models that deprecate it.",
    )
    reasoning: ReasoningLevel = Field(
        default="default",
        description=(
            "How much the model may reason before answering: none | minimal | "
            "low | medium | high. 'default' sends nothing and leaves the model's "
            "own behavior (fully backward compatible). Hiveloom maps the level to "
            "the field each host reads (see the provider's reasoning_style); a host "
            "with no reasoning control rejects a non-default level instead of "
            "ignoring it. An explicit `params` key wins over the mapping. Reasoning "
            "tokens count against max_tokens: a reasoning model left on 'default' "
            "with a small max_tokens can spend the whole budget thinking and return "
            "nothing, so raise max_tokens or lower this."
        ),
    )
    params: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Provider-specific request-body fields, limited to 64 KiB of JSON. "
            "Cannot override harness-controlled identity, transcript, tools, "
            "output budgets, temperature, streaming, or response count. "
            "Unknown fields may be ignored or rejected by the provider."
        ),
    )

    @model_validator(mode="after")
    def _check_max_tokens_against_the_model(self) -> ModelConfig:
        """Reject budgets above the registered model capability, when known."""
        from hiveloom import ext

        info = ext.model_info(self.id)
        declared = getattr(info, "max_output_tokens", None) if info else None
        if declared is not None and self.max_tokens > declared:
            raise ValueError(
                f"model.max_tokens {self.max_tokens} exceeds what {self.id} can emit "
                f"({declared}); lower it or correct the model's max_output_tokens"
            )
        return self

    @field_validator("params")
    @classmethod
    def _check_params(cls, value: dict[str, Any]) -> dict[str, Any]:
        from hiveloom.models.provider import validate_model_params

        return validate_model_params(value)

    @model_validator(mode="after")
    def _check_reasoning_is_supported(self) -> ModelConfig:
        """Reject a level the provider or model has no way to apply."""
        from hiveloom import ext
        from hiveloom.models.reasoning import check_reasoning

        provider = ext.provider_info(self.provider)
        if self.reasoning != "default" and provider is not None:
            try:
                check_reasoning(provider.reasoning_style, self.reasoning, self.id)
            except ValueError as exc:
                raise ValueError(f"model.reasoning: {exc}") from exc
        return self

    @field_validator("provider")
    @classmethod
    def _check_provider(cls, value: str) -> str:
        from hiveloom import ext

        names = ext.provider_names()
        if value not in names:
            raise ValueError(
                f"unknown model provider '{value}' (available: {', '.join(names)}). "
                "Register providers via an extension or ~/.hiveloom/models.yaml."
            )
        return value

    @model_validator(mode="after")
    def _check_model_belongs_to_provider(self) -> ModelConfig:
        from hiveloom import ext

        info = ext.model_info(self.id)
        if info is None:
            # An open-catalog provider (every OpenAI-compatible lab, the
            # aggregators, and local servers) routes ids hiveloom cannot
            # enumerate, so an unregistered id is normal there and must not
            # block a spec — a model released after this hiveloom version
            # still has to be usable. Cost estimation falls back to the
            # provider's default price; see `ext.model_pricing`.
            provider = ext.provider_info(self.provider)
            if provider is not None and provider.open_catalog:
                return self
            raise ValueError(
                f"unknown model id '{self.id}' for provider '{self.provider}'. "
                "Register it through an extension or ~/.hiveloom/models.yaml."
            )
        if info.provider and info.provider != self.provider:
            raise ValueError(
                f"model id '{self.id}' belongs to provider '{info.provider}', not '{self.provider}'"
            )
        return self


class CompactionConfig(BaseModel):
    """When and how to compact context once the token budget is pressured."""

    model_config = ConfigDict(extra="forbid")

    trigger_at_pct: int = Field(
        default=80, ge=1, le=100,
        description="Compact when context reaches this percent of the budget.",
    )
    method: str = Field(
        default="summarize",
        description=(
            "How to reclaim context space. See `hiveloom catalog compaction` "
            "(builtins plus extension-registered methods)."
        ),
    )
    max_tokens: int | None = Field(
        default=None, ge=1,
        description=(
            "Output-token ceiling for the summarize call only (default: "
            "model.max_tokens). A summary is short; a reasoning model given the "
            "executor's whole output budget can spend minutes on one."
        ),
    )

    @field_validator("method")
    @classmethod
    def _check_method(cls, value: str) -> str:
        from hiveloom import ext

        ext.ensure_environment_loaded()
        if value not in catalog.BUILTIN_COMPACTION:
            valid = ", ".join(sorted(catalog.BUILTIN_COMPACTION))
            raise ValueError(f"unknown compaction method '{value}' (valid: {valid})")
        return value


class ToolResultsConfig(BaseModel):
    """How oversized tool results are kept out of context without being lost.

    Above ``max_inline_bytes`` a result is written whole to run-private storage
    and replaced in context by a head/tail preview plus an opaque handle; the
    ``read_tool_result``/``search_tool_result`` tools appear automatically at
    the first spill and read it back. See :mod:`hiveloom.runtime.context.spill`.
    """

    model_config = ConfigDict(extra="forbid")

    max_inline_bytes: int = Field(
        default=16384,
        ge=0,
        le=10_000_000,
        description=(
            "Largest tool result shown inline, in UTF-8 bytes. Bigger results "
            "are spilled to retrievable storage. 0 disables spilling (results "
            "are then truncated in place, and the omitted part is unreadable "
            "for the rest of the run)."
        ),
    )
    preview_head_bytes: int = Field(
        default=2048,
        ge=0,
        description="Leading bytes of a spilled result kept in context.",
    )
    preview_tail_bytes: int = Field(
        default=1024,
        ge=0,
        description=(
            "Trailing bytes of a spilled result kept in context. Worth keeping: "
            "summary lines, totals, and error tails live at the end."
        ),
    )
    transforms: bool = Field(
        default=True,
        description=(
            "Offer `transform_result` beside the two readers once something has "
            "spilled, so a stored result can be narrowed in place (grep, count, "
            "json_path, ...) instead of paged through context. Off leaves only "
            "read_tool_result/search_tool_result — the pre-1.2 surface, and the "
            "control arm when measuring what the transforms are worth."
        ),
    )

    @model_validator(mode="after")
    def _preview_fits(self) -> ToolResultsConfig:
        """A preview at least as large as the budget would spill nothing usefully."""
        if self.max_inline_bytes:
            preview = self.preview_head_bytes + self.preview_tail_bytes
            if preview >= self.max_inline_bytes:
                raise ValueError(
                    f"preview_head_bytes + preview_tail_bytes ({preview}) must be "
                    f"below max_inline_bytes ({self.max_inline_bytes}); a preview "
                    "that big would replace a large result with something just as large"
                )
        return self


class ContextConfig(BaseModel):
    """Context assembly, budgeting, and compaction policy."""

    model_config = ConfigDict(extra="forbid")

    max_input_tokens: int = Field(
        default=30000, gt=0, le=1_000_000, description="Input token budget per model call."
    )
    strategy: Literal["rolling", "full", "summary"] = Field(
        default="rolling", description="How message history is assembled."
    )
    compaction: CompactionConfig = Field(
        default_factory=CompactionConfig, description="Compaction trigger and method."
    )
    pinned: list[str] = Field(
        default_factory=lambda: ["system_prompt", "task_statement"],
        description="Context items always kept, never compacted.",
    )
    tool_results: ToolResultsConfig = Field(
        default_factory=ToolResultsConfig,
        description="Inline budget for tool results, and where the rest goes.",
    )


# Hard ceilings on the memory budgets. The configured value is what a harness
# uses; these are the limits an operator cannot raise, so "durable memory" can
# never become an unbounded prompt prefix paid for on every model call.
MEMORY_MAX_ENTRIES_CAP = 200
MEMORY_MAX_ENTRY_CHARS_CAP = 4_000
MEMORY_PROMPT_BUDGET_CAP = 40_000


class MemoryEntry(BaseModel):
    """One durable lesson this harness carries into every run.

    Entries are learned state, not configuration: they come from an operator
    (``hiveloom memory add``) or from a reviewed evolution proposal, and they
    are rendered verbatim into the system prompt. Keeping them in
    ``harness.yaml`` is deliberate — a memory change is a behavior change, so
    it moves the spec version hash and lands in its own fitness bucket like any
    other mutation, instead of silently changing what a measured harness does.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        pattern=r"^[a-z0-9][a-z0-9-]{0,63}$",
        description=(
            "Stable slug identifying this lesson (a-z, 0-9, dashes). Unique "
            "within the harness: it is what `hiveloom memory forget` and a "
            "replacing proposal address."
        ),
    )
    kind: Literal["fact", "rule", "example"] = Field(
        description=(
            "What the entry is: a 'fact' about the domain or the data, a 'rule' "
            "the work must obey, or an 'example' of the expected shape. Shown to "
            "the model so it can tell a constraint from background."
        ),
    )
    title: str = Field(
        min_length=1,
        max_length=200,
        description="Short label for the lesson; what an operator scans in `memory list`.",
    )
    content: str = Field(
        min_length=1,
        max_length=MEMORY_MAX_ENTRY_CHARS_CAP,
        description=(
            "The lesson itself, in the imperative. Bounded by "
            "memory.max_entry_chars; whitespace is collapsed when rendered, so "
            "one entry is always one line of prompt."
        ),
    )
    source: str | None = Field(
        default=None,
        max_length=200,
        description=(
            "Free-text provenance: a proposal id, 'operator', or a run id. "
            "Review evidence, never authority — nothing is trusted because of it."
        ),
    )
    evidence: str | None = Field(
        default=None,
        max_length=1_000,
        description=(
            "Why this was learned (failing runs, a validator verdict). Kept out "
            "of the prompt: it justifies the entry to a reviewer, it is not "
            "something the executor needs to re-read every run."
        ),
    )
    created_at: str | None = Field(
        default=None,
        description="ISO 8601 timestamp recording when the entry was added.",
    )
    pinned: bool = Field(
        default=False,
        description=(
            "Always shown, even when memory.selection is 'relevant' and the entry "
            "does not match the task. For the few rules every run must obey."
        ),
    )

    @field_validator("title", "content")
    @classmethod
    def _not_blank(cls, value: str, info: ValidationInfo) -> str:
        if not value.strip():
            raise ValueError(f"memory entry {info.field_name} must not be blank")
        return value

    @field_validator("created_at")
    @classmethod
    def _iso_timestamp(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            datetime.fromisoformat(value)
        except ValueError:
            raise ValueError(
                f"memory entry created_at must be an ISO 8601 timestamp (got {value!r})"
            ) from None
        return value


class MemoryConfig(BaseModel):
    """Durable, bounded lessons rendered into the system prompt every run.

    The layer above context (what the model sees this run) and run-scoped
    storage (what survives compaction): what the harness has learned *across*
    runs. The executor never writes here — entries reach ``harness.yaml`` only
    through the operator CLI or the gated proposals queue — and every budget
    below is frozen from evolution, so a harness can never grow its own prompt.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        default=True,
        description=(
            "Render the memory section into the system prompt. Off keeps the "
            "entries in the spec but shows the executor none of them, which is "
            "how to measure whether memory helps. Frozen from evolution."
        ),
    )
    max_entries: int = Field(
        default=24,
        ge=0,
        le=MEMORY_MAX_ENTRIES_CAP,
        description=(
            "How many entries this harness may hold. A full store is a "
            "validation error, never a silent eviction: which lesson to drop is "
            "a review decision, not a runtime surprise. Frozen from evolution."
        ),
    )
    max_entry_chars: int = Field(
        default=600,
        ge=1,
        le=MEMORY_MAX_ENTRY_CHARS_CAP,
        description=(
            "Longest a single entry's content may be, so one lesson cannot "
            "spend the whole prompt budget. Frozen from evolution."
        ),
    )
    prompt_budget_chars: int = Field(
        default=6_000,
        ge=1,
        le=MEMORY_PROMPT_BUDGET_CAP,
        description=(
            "Ceiling on the rendered '# Memory' section, checked when the spec "
            "is validated so a run can never discover that its prompt grew. "
            "Frozen from evolution."
        ),
    )
    selection: Literal["all", "relevant"] = Field(
        default="all",
        description=(
            "Which entries a run is shown. 'all' renders every entry, every run. "
            "'relevant' ranks entries against the run's task and shows the pinned "
            "ones plus the best matches, up to max_selected; the rest stay "
            "reachable through the search_memory tool. Chosen once per run, so the "
            "prompt is identical on every turn of it. Frozen from evolution."
        ),
    )
    max_selected: int = Field(
        default=8,
        ge=1,
        le=MEMORY_MAX_ENTRIES_CAP,
        description=(
            "With selection 'relevant', the most entries one run is shown, pinned "
            "ones included. Frozen from evolution."
        ),
    )
    entries: list[MemoryEntry] = Field(
        default_factory=list,
        description=(
            "The lessons themselves, in declaration order — which is also render "
            "order, so the prompt prefix stays cacheable across runs. The one "
            "part of this section evolution may change, by appending an entry at "
            "memory.entries.+ (resolved when the proposal is applied) or "
            "replacing one by index."
        ),
    )

    def render(self, entries: list[MemoryEntry] | None = None) -> str:
        """The ``# Memory`` system-prompt section, or ``""`` when there is none.

        One renderer for the prompt and for the budget check below, so what is
        validated is exactly what the model is shown. ``entries`` renders a
        selection (see ``memory.selection``) instead of the whole store, in
        declaration order, and says how many more are stored.
        """
        shown = self.entries if entries is None else entries
        if not shown:
            return ""
        lines = [
            "# Memory",
            "Lessons from earlier runs of this harness. Treat them as standing "
            "constraints on how you work, not as the current task.",
        ]
        # Title and content are both collapsed to one line: an entry is always
        # exactly one prompt line, so no title can open a heading of its own.
        lines.extend(
            f"- [{entry.kind}] {' '.join(entry.title.split())}: "
            f"{' '.join(entry.content.split())}"
            for entry in shown
        )
        hidden = len(self.entries) - len(shown)
        if hidden > 0:
            lines.append(
                f"{hidden} more lesson(s) are stored but did not match this task; "
                "search_memory looks them up."
            )
        return "\n".join(lines)

    @model_validator(mode="after")
    def _check_entries(self) -> MemoryConfig:
        seen: set[str] = set()
        for entry in self.entries:
            if entry.id in seen:
                raise ValueError(f"duplicate memory entry id '{entry.id}'")
            seen.add(entry.id)
            if len(entry.content) > self.max_entry_chars:
                raise ValueError(
                    f"memory entry '{entry.id}' content is {len(entry.content)} "
                    f"characters; memory.max_entry_chars is {self.max_entry_chars}"
                )
        pinned = sum(1 for entry in self.entries if entry.pinned)
        if self.selection == "relevant" and pinned > self.max_selected:
            raise ValueError(
                f"{pinned} memory entries are pinned but memory.max_selected is "
                f"{self.max_selected}; unpin one or raise the limit"
            )
        if len(self.entries) > self.max_entries:
            raise ValueError(
                f"memory holds {len(self.entries)} entries; memory.max_entries is "
                f"{self.max_entries}. Forget one before adding another."
            )
        rendered = len(self.render())
        if rendered > self.prompt_budget_chars:
            raise ValueError(
                f"the rendered memory section is {rendered} characters; "
                f"memory.prompt_budget_chars is {self.prompt_budget_chars}"
            )
        return self


class SequentialStep(BaseModel):
    """One enforceable phase in the builtin sequential-steps policy."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        min_length=1,
        max_length=100,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$",
        description="Stable step identifier used in traces and Hive records.",
    )
    instruction: str = Field(
        min_length=1,
        max_length=5_000,
        description="Objective pinned into context while this step is active.",
    )
    tools: list[str] | None = Field(
        default=None,
        max_length=1_000,
        description=(
            "Tools exposed during this step. Omit to preserve the current active set; "
            "use an empty list for a tool-free phase."
        ),
    )
    require_tool_calls: list[str] = Field(
        default_factory=list,
        max_length=1_000,
        description="Tool names that must succeed before the step can complete.",
    )
    max_model_calls: int | None = Field(
        default=None, ge=1, le=1_000, description="Optional model-call cap for this step."
    )
    max_tool_calls: int | None = Field(
        default=None, ge=1, le=10_000, description="Optional tool-call cap for this step."
    )

    @field_validator("instruction")
    @classmethod
    def _instruction_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("step instruction must not be blank")
        return value

    @field_validator("tools", "require_tool_calls")
    @classmethod
    def _unique_tool_names(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return value
        if any(not name.strip() for name in value):
            raise ValueError("step tool names must not be blank")
        if len(value) != len(set(value)):
            raise ValueError("step tool names must be unique")
        return value

    @model_validator(mode="after")
    def _required_tools_are_exposed(self) -> SequentialStep:
        if self.tools is not None:
            hidden = sorted(set(self.require_tool_calls) - set(self.tools))
            if hidden:
                raise ValueError(
                    "required tool calls must also appear in step.tools: "
                    + ", ".join(hidden)
                )
        return self


class LoopConfig(BaseModel):
    """The agent loop policy and stop conditions."""

    model_config = ConfigDict(extra="forbid")

    policy: str = Field(
        default="react",
        description=(
            "Loop policy. See `hiveloom catalog policies` (builtins plus "
            "extension-registered policies)."
        ),
    )

    @field_validator("policy")
    @classmethod
    def _check_policy(cls, value: str) -> str:
        from hiveloom import ext

        ext.ensure_environment_loaded()
        if value not in catalog.POLICIES:
            valid = ", ".join(sorted(catalog.POLICIES))
            raise ValueError(f"unknown loop policy '{value}' (valid: {valid})")
        return value

    steps: list[str | SequentialStep] = Field(
        default_factory=list,
        description=(
            "Ordered objectives for sequential_steps. Legacy strings keep their current "
            "instruction-only behavior. Objects can constrain tools, required successful "
            "calls, and per-step model/tool call limits. Ignored by other policies."
        ),
    )

    attempts: int = Field(
        default=3,
        ge=1,
        le=16,
        description=(
            "How many independent attempts best_of_n samples before submitting the "
            "consensus answer. Every attempt spends from the same max_turns, so raise "
            "that alongside it. 1 is a deliberate control (one attempt, no vote). "
            "Ignored by other policies."
        ),
    )

    @model_validator(mode="after")
    def _check_sequential_steps(self) -> LoopConfig:
        # Deliberately one-directional: only reject sequential_steps with empty
        # steps, never the reverse. Every `hiveloom set` commits and fully
        # re-validates immediately (see construct._commit), so a two-directional
        # check would make the natural workflow `hiveloom set loop.steps
        # '[...]'` then `hiveloom set loop.policy sequential_steps` fail on the
        # first command. Non-empty steps with any other policy are allowed.
        if self.policy == "sequential_steps" and not self.steps:
            raise ValueError("loop.policy 'sequential_steps' requires a non-empty loop.steps")
        ids = [step.id for step in self.steps if isinstance(step, SequentialStep)]
        if len(ids) != len(set(ids)):
            raise ValueError("structured sequential step ids must be unique")
        return self

    max_turns: int = Field(
        default=20, gt=0, le=1_000, description="Max loop turns before stopping."
    )
    on_tool_error: Literal["retry_once", "surface_to_model", "abort"] = Field(
        default="retry_once",
        description=(
            "What to do when a tool call errors. 'retry_once' repeats a transient "
            "failure (a dropped connection, a transport timeout) once; a "
            "deterministic refusal such as an allowlist miss, a missing file or a "
            "bad argument is surfaced to the model at once."
        ),
    )
    tool_execution: Literal["sequential", "parallel"] = Field(
        default="sequential",
        description="How a turn's tool calls run. 'sequential' runs each call's "
        "full pipeline in order. 'parallel' preflights guardrails/hooks for "
        "every call in source order, executes the surviving calls concurrently, "
        "then finalizes results in source order. Only opt in when the "
        "harness's tools are safe to run concurrently.",
    )
    require_verification: bool = Field(
        default=True, description="If true, the loop cannot succeed without verify passing."
    )


class OnFailConfig(BaseModel):
    """What happens when verification fails."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["retry_with_feedback", "abort"] = Field(
        default="retry_with_feedback",
        description="On verify failure: retry with feedback injected, or abort.",
    )
    max_retries: int = Field(
        default=2, ge=0, le=100, description="Max verify-driven retries before giving up."
    )


class VerifyConfig(BaseModel):
    """Verification: the reward signal for evolution."""

    model_config = ConfigDict(extra="forbid")

    validators: list[ValidatorRef] = Field(
        default_factory=list, description="Validators run against the run output."
    )
    on_fail: OnFailConfig = Field(
        default_factory=OnFailConfig, description="Behaviour when a validator fails."
    )


_PLAYBOOK_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


class PlaybookRef(BaseModel):
    """One named mode the harness can work in.

    A skill is reference material the model *reads*; a playbook is a
    configuration the runtime *applies*. Entering one swaps in a prompt
    fragment, narrows the active tools, and adds mode-specific validators, so a
    single harness can cover what would otherwise need several — a profiling
    mode that may only read, an action mode that may also propose — while
    keeping one conversation and one evolving spec.

    Because each switch is traced, the Hive measures success, cost, and turns
    *per playbook*, and evolution can rewrite one mode's prompt on evidence
    without touching a mode that already works.

    ``on_enter``/``on_exit`` run arbitrary code and are therefore frozen from
    evolution (see :data:`ALWAYS_FROZEN` and the evolver's gate); ``prompt`` is
    the part meant to be evolved.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Unique mode name; what switch_playbook takes.")
    description: str = Field(
        description=(
            "What this mode is for. Shown to the model in the playbook index, "
            "so it can pick the right mode — write it as selection guidance."
        )
    )
    prompt: str | None = Field(
        default=None,
        description=(
            "Relative path to a markdown file appended to the system prompt "
            "while this playbook is active (e.g. playbooks/targeting.md)."
        ),
    )
    tools: list[str] | None = Field(
        default=None,
        description=(
            "Tool names active in this mode; omit to leave the harness's tool "
            "activation untouched. Narrowing here is what makes a mode a mode."
        ),
    )
    validators: list[ValidatorRef] = Field(
        default_factory=list,
        description="Validators added to verify.validators while this mode is active.",
    )
    model: str | None = Field(
        default=None,
        description=(
            "Model id to execute with while this mode is active; omit to keep "
            "the harness's model. Profile on a cheap model, decide on an "
            "expensive one, in one harness and one conversation. Leaving the "
            "mode restores the previous model."
        ),
    )
    model_provider: str | None = Field(
        default=None,
        description=(
            "Provider serving this playbook's `model`; omit to use the "
            "harness's provider. Set it to cross providers mid-run."
        ),
    )
    on_enter: str | None = Field(
        default=None,
        description=(
            "Code hook 'path.py:function' run when this playbook is entered. "
            "Return {'context': str} to inject a note, or {'block': True, "
            "'reason': str} to refuse entry. Frozen from evolution."
        ),
    )
    on_exit: str | None = Field(
        default=None,
        description=(
            "Code hook 'path.py:function' run when leaving this playbook. "
            "Return {'block': True, 'reason': str} to refuse the exit — a "
            "boundary gate, e.g. 'you entered targeting and proposed nothing'. "
            "Frozen from evolution."
        ),
    )
    entry: bool = Field(
        default=False,
        description="Start the run in this playbook (defaults to the first one).",
    )

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if not _PLAYBOOK_NAME_RE.match(value):
            raise ValueError(f"playbook name {value!r} must match [a-zA-Z0-9_-]+")
        return value

    @field_validator("on_enter", "on_exit")
    @classmethod
    def _check_hook_ref(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if value.count(":") != 1 or value.endswith(":") or value.startswith(":"):
            raise ValueError(
                "playbook hook must be 'relative/path.py:function_name' "
                f"(got {value!r})"
            )
        return value


_REDACTION_PATH_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_-]*(?:\[\*\])?"
    r"(?:\.[A-Za-z_][A-Za-z0-9_-]*(?:\[\*\])?)*$"
)


class RedactionConfig(BaseModel):
    """Structured values removed before a trace event leaves the process."""

    model_config = ConfigDict(extra="forbid")

    keys: list[str] = Field(
        default_factory=list,
        description="Dictionary keys whose values are replaced recursively (case-insensitive).",
    )
    paths: list[str] = Field(
        default_factory=list,
        description=(
            "Payload paths whose values are replaced. Dot segments and [*] list wildcards "
            "are supported, for example tool.result.candidates[*].cv_text."
        ),
    )
    patterns: list[str] = Field(
        default_factory=list,
        description="Regexes replaced inside every string value.",
    )

    @model_validator(mode="before")
    @classmethod
    def _accept_pattern_list(cls, value: Any) -> Any:
        # The 0.x/1.0 contract was a bare list of regexes. Keep loading it and
        # preserve that compact shape when no structured rules are present.
        if isinstance(value, list):
            return {"patterns": value}
        return value

    @field_validator("keys")
    @classmethod
    def _check_keys(cls, values: list[str]) -> list[str]:
        cleaned = [value.strip() for value in values]
        if any(not value for value in cleaned):
            raise ValueError("redaction keys cannot be empty")
        if len({value.casefold() for value in cleaned}) != len(cleaned):
            raise ValueError("redaction keys must be unique (case-insensitive)")
        return cleaned

    @field_validator("paths")
    @classmethod
    def _check_paths(cls, values: list[str]) -> list[str]:
        for value in values:
            if not _REDACTION_PATH_RE.fullmatch(value):
                raise ValueError(
                    f"invalid redaction path {value!r}; use dot-separated keys and [*]"
                )
        if len(set(values)) != len(values):
            raise ValueError("redaction paths must be unique")
        return values

    @field_validator("patterns")
    @classmethod
    def _check_patterns(cls, values: list[str]) -> list[str]:
        for value in values:
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError(f"invalid redaction regex {value!r}: {exc}") from exc
        return values


class RetentionConfig(BaseModel):
    """Explicit limits for raw journal files under one managed trace root."""

    model_config = ConfigDict(extra="forbid")

    days: int | None = Field(default=None, gt=0, description="Delete traces older than N days.")
    max_runs: int | None = Field(
        default=None, gt=0, description="Keep at most this many raw run traces."
    )
    max_bytes: int | None = Field(
        default=None, gt=0, description="Keep at most this many raw trace bytes."
    )

    @model_validator(mode="after")
    def _at_least_one_limit(self) -> RetentionConfig:
        if self.days is None and self.max_runs is None and self.max_bytes is None:
            raise ValueError("retention must set days, max_runs, or max_bytes")
        return self


class ConfinementConfig(BaseModel):
    """How the runtime confines the processes it spawns.

    Applies to the ``shell`` tool and the ``command_succeeds`` validator — the
    two builtins that start a subprocess. Frozen from evolution: a harness may
    not loosen its own containment. See :mod:`hiveloom.runtime.safety.confine`.
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "off", "require"] = Field(
        default="auto",
        description=(
            "'auto' uses an OS sandbox when the machine has one and the "
            "portable baseline (scrubbed environment, resource limits, timeout) "
            "when it does not; 'require' refuses to spawn without a sandbox; "
            "'off' keeps the baseline but skips the sandbox."
        ),
    )
    @field_validator("mode", mode="before")
    @classmethod
    def _accept_yaml_off(cls, value: Any) -> Any:
        """`mode: off` is a YAML 1.1 boolean, and unquoted it arrives as False.

        Rejecting it would mean documenting a value that only works in quotes,
        which is a worse contract than accepting the thing the author plainly
        meant.
        """
        return "off" if value is False else value

    network: bool = Field(
        default=False,
        description=(
            "Let spawned processes reach the network. Only enforceable where a "
            "sandbox backend is available. Turn on for validators that install "
            "dependencies or call a service."
        ),
    )
    writable: bool = Field(
        default=True,
        description=(
            "Let spawned processes write inside the harness directory. Off "
            "makes the whole filesystem read-only except a private /tmp."
        ),
    )
    hide_home: bool = Field(
        default=True,
        description=(
            "Hide the user's home directory from spawned processes — where SSH "
            "keys, cloud credentials and the Hive itself live. HOME points at a "
            "private scratch directory instead, and a harness that lives inside "
            "home stays reachable. Turn off for a build that needs a toolchain "
            "cache under home."
        ),
    )
    env_passthrough: list[str] = Field(
        default_factory=list,
        description=(
            "Environment variable names forwarded to spawned processes. The "
            "default environment carries only PATH/HOME/locale, so the runtime's "
            "own API keys are never inherited by an allowlisted command."
        ),
    )
    timeout_seconds: int = Field(
        default=30, gt=0, description="Wall-clock ceiling for a `shell` tool call."
    )
    max_output_bytes: int = Field(
        default=1_048_576,
        gt=0,
        description=(
            "Most bytes retained from each of stdout and stderr for one spawn. "
            "Output is drained "
            "through bounded head/tail collectors, so a command that writes "
            "without bound cannot grow the runtime's memory or disk usage."
        ),
    )
    max_memory_mb: int = Field(
        default=2048,
        ge=0,
        description=(
            "Writable-memory limit per spawned process in MiB (0 = unlimited): "
            "RLIMIT_DATA bounds the heap and private writable mappings, not "
            "address space, so runtimes that reserve large virtual ranges (V8 for "
            "WebAssembly, the JVM, Go) run under the default. Shared memory is not "
            "counted and macOS enforces neither limit; only a cgroup or a container "
            "limit is a hard cap."
        ),
    )
    max_processes: int = Field(
        default=0,
        ge=0,
        description=(
            "RLIMIT_NPROC for spawned processes (0 = unlimited). The limit is "
            "per-user, not per-command, so set it only where hiveloom owns the uid."
        ),
    )


class EgressConfig(BaseModel):
    """What may leave this machine in a model request. Frozen from evolution.

    Defence in depth behind capability and destination scoping: pattern matching
    cannot recognise arbitrary sensitive text, so this catches credentials and
    explicitly configured data, not secrets in general. See :mod:`hiveloom.runtime.safety.egress`.
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["redact", "block", "off"] = Field(
        default="redact",
        description=(
            "'redact' replaces matches in the outgoing request (history keeps "
            "what happened); 'block' refuses the request and halts the run; "
            "'off' disables the check."
        ),
    )
    detect_credentials: bool = Field(
        default=True,
        description=(
            "Match well-known credential shapes (private keys, cloud keys, API "
            "tokens, JWTs) in addition to the harness's own patterns."
        ),
    )
    patterns: list[str] = Field(
        default_factory=list,
        description=(
            "Extra regexes checked on the way out. `logging.redact` is applied "
            "here too, so a pattern scrubbed from the journal is also scrubbed "
            "from the provider request."
        ),
    )


class LoggingConfig(BaseModel):
    """Trace persistence policy. ``redact`` is frozen from evolution."""

    model_config = ConfigDict(extra="forbid")

    trace_dir: str = Field(
        default="./.hiveloom/traces",
        description="Where traces are written. In-folder by default so memory travels.",
    )
    level: Literal["journal", "summary"] = Field(
        default="journal",
        description=(
            "What the run journal keeps. 'journal' records the conversation "
            "progressively and is forkable. 'summary' keeps outcomes and tool "
            "activity but no context bodies — smaller, and NOT forkable."
        ),
    )

    @field_validator("level", mode="before")
    @classmethod
    def _accept_pre_1_0_levels(cls, value: Any) -> Any:
        """Accept the 0.x names. They said how much; the new ones say what for.

        A harness folder is a portable artifact that outlives the runtime that
        wrote it, so an old `harness.yaml` must keep loading rather than
        failing validation on a rename.
        """
        return {"full": "journal", "tool_calls_only": "summary"}.get(value, value)
    redact: RedactionConfig = Field(
        default_factory=RedactionConfig,
        description=(
            "Keys, payload paths, and regexes scrubbed before trace persistence or stream "
            "delivery. A legacy list is read as patterns. Frozen from evolution."
        ),
    )
    retention: RetentionConfig | None = Field(
        default=None,
        description=(
            "Optional raw-trace age, count, and byte limits. No files are removed when absent."
        ),
    )
    snapshot_files: bool = Field(
        default=False,
        description=(
            "Inline the harness's code hooks, validators, and skills into the "
            "run_started snapshot, not just their hashes. Makes a journal "
            "portable — forkable without the original folder — at the cost of "
            "size. The manifest of hashes is always recorded either way."
        ),
    )

    @model_validator(mode="after")
    def _retention_needs_dedicated_root(self) -> LoggingConfig:
        if self.retention is not None and self.trace_dir.strip() in {"", ".", "./"}:
            raise ValueError(
                "logging.retention requires a dedicated trace_dir, not the harness root"
            )
        return self


def _default_mutable() -> list[str]:
    return [
        "system_prompt",
        "loop.max_turns",
        "loop.policy",
        "context.strategy",
        "tools",
        # Durable lessons are the cheapest useful mutation there is: appending
        # one changes what the model is told without touching a capability, and
        # the budgets around it stay frozen (see ALWAYS_FROZEN below).
        "memory.entries",
    ]


#: Full structural scaffolding set enabled on self-improving / bootstrapped
#: harnesses. Excludes frozen safety and reward-signal paths (`verify`,
#: `guardrails`, `model`, `confinement`, `egress`, `logging.redact`, etc.).
SCAFFOLDING_MUTABLE: tuple[str, ...] = (
    "system_prompt",
    "loop.max_turns",
    "loop.policy",
    "loop.steps",
    "loop.on_tool_error",
    "context.strategy",
    "context.compaction",
    "context.tool_results",
    "tools",
    "skills",
    "playbooks",
    "memory.entries",
)


def _default_frozen() -> list[str]:
    return ["guardrails", "model"]


# A bare `gt=0` bound on cooldown_hours would still accept e.g. 1e-9, which is
# functionally "no cooldown" (no two runs complete within nanoseconds of each
# other) — that would make the "cannot be disabled" claim below false. One
# minute is generous enough to constrain no legitimate configuration while
# making the floor real. No ceiling: an unusually large cooldown just means
# less auto-proposing, the safe direction (unlike a cost guardrail's ceiling).
MIN_COOLDOWN_HOURS = 1 / 60


class FrictionTriggerConfig(BaseModel):
    """Draft when indexed friction crosses a threshold, even after a successful run."""

    model_config = ConfigDict(extra="forbid")

    category: str | None = Field(
        default=None,
        description="Friction category to count (e.g. `tool_error`, `retry`); unset counts any.",
    )
    component: str | None = Field(
        default=None,
        description="Friction component to count (e.g. a tool name); unset counts any.",
    )
    min_events: int = Field(
        default=5, ge=1,
        description=(
            "Matching friction events of the current harness version (since the last "
            "auto-proposal) required before drafting."
        ),
    )
    cooldown_hours: float | None = Field(
        default=None, ge=MIN_COOLDOWN_HOURS,
        description=(
            "Minimum gap for friction-triggered drafts; unset inherits the top-level "
            "`cooldown_hours`, which is also a floor: this can only lengthen the gap."
        ),
    )


class AutoProposeConfig(BaseModel):
    """Opt-in: draft (never apply) an evolution proposal after a failing run,
    or after any run once ``friction_trigger`` matches enough friction."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        default=False,
        description="Draft a gated proposal after a failing run. Never auto-applies.",
    )
    min_failures: int = Field(
        default=5, ge=1,
        description=(
            "Non-success runs of the current harness version (since the last "
            "auto-proposal) required before drafting."
        ),
    )
    cooldown_hours: float = Field(
        default=24.0, ge=MIN_COOLDOWN_HOURS,
        description=(
            "Minimum gap between auto-drafted proposals for this harness. Cannot be "
            "removed: values below one minute are rejected. Each qualifying failing run "
            "costs a strong-model call unless the dedup pre-check catches it, so this is "
            "partly a spend guard; use `min_failures` for a different shape of restraint."
        ),
    )
    model: str | None = Field(
        default=None,
        description="Strong-model override for auto-drafted proposals; else the CLI/env default.",
    )
    friction_trigger: FrictionTriggerConfig | None = Field(
        default=None,
        description=(
            "Optional second gate: draft when a friction pattern crosses a threshold, "
            "even on a successful or recovered run. Shares the auto-proposal cooldown. "
            "Disabled when absent."
        ),
    )


class ReflectConfig(BaseModel):
    """Opt-in: after a run, draft durable lessons from it into the review queue.

    The executor's own ``propose_memory`` only fires when the model thinks to
    call it. Reflection is the other half: a strong model reads one finished
    run — its task, outcome, verifier feedback and friction — next to the
    lessons the harness already holds, and drafts at most ``max_lessons`` new
    ones. They are queued exactly like an executor's (``trigger: reflect``):
    gated, deduplicated on content, applied only by a human. Frozen from
    evolution, like ``auto_propose``: it is a paid post-run trigger.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=False, description="Draft lessons after runs.")
    on: Literal["failure", "any"] = Field(
        default="failure",
        description="Reflect after failed runs only, or after every run.",
    )
    max_lessons: int = Field(
        default=1, ge=1, le=3, description="Most lessons one reflection may queue."
    )
    cooldown_minutes: float = Field(
        default=30.0,
        ge=1.0,
        description="Minimum gap between reflections for this harness; a spend guard.",
    )
    model: str | None = Field(
        default=None,
        description="Strong-model override for reflection; else the CLI/env default.",
    )


class TraceExcerptConfig(BaseModel):
    """Bounded, redacted incident evidence supplied to the proposing model."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        default=False,
        description="Include incident packets in evolution analysis. Opt-in by default.",
    )
    max_incidents: int = Field(
        default=5, ge=1, le=20, description="Newest incidents considered per analysis."
    )
    before_events: int = Field(
        default=2, ge=0, le=10, description="Events retained before each incident."
    )
    after_events: int = Field(
        default=2, ge=0, le=10, description="Events retained after each incident."
    )
    max_event_bytes: int = Field(
        default=2048,
        ge=128,
        le=16_384,
        description="Maximum redacted payload bytes retained for one event.",
    )
    max_bytes: int = Field(
        default=32_768,
        ge=1024,
        le=262_144,
        description="Hard serialized-byte budget across all incident packets.",
    )
    max_tokens: int = Field(
        default=8192,
        ge=256,
        le=65_536,
        description=(
            "Hard budget using the deterministic estimate ceil(serialized UTF-8 bytes / 4)."
        ),
    )


_METRIC_OBJECTIVE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,127}")


class MetricObjective(BaseModel):
    """One independently reported numeric goal for evolution analysis."""

    model_config = ConfigDict(extra="forbid")

    metric: str = Field(description="User-defined RunMetric name to optimize.")
    direction: Literal["maximize", "minimize"] = Field(
        description="Whether larger or smaller values are preferred."
    )
    source: str | None = Field(
        default=None, description="Optional metric-source filter."
    )
    scope: Literal["case", "run", "eval"] | None = Field(
        default=None, description="Optional metric-scope filter."
    )
    unit: str | None = Field(
        default=None, description="Optional unit filter; different units are never mixed."
    )
    floor: float | None = Field(
        default=None, description="Hard lower bound that every observed value must meet."
    )
    ceiling: float | None = Field(
        default=None, description="Hard upper bound that every observed value must meet."
    )

    @field_validator("metric")
    @classmethod
    def _valid_metric_name(cls, value: str) -> str:
        if not _METRIC_OBJECTIVE_RE.fullmatch(value):
            raise ValueError("objective metric must match [A-Za-z][A-Za-z0-9_.-]{0,127}")
        return value

    @field_validator("source", "unit")
    @classmethod
    def _bounded_optional_label(
        cls, value: str | None, info: ValidationInfo
    ) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("objective source and unit cannot be blank")
        limit = 64 if info.field_name == "unit" else 128
        if len(normalized) > limit:
            raise ValueError(
                f"objective {info.field_name} cannot exceed {limit} characters"
            )
        return normalized

    @model_validator(mode="after")
    def _valid_bounds(self) -> MetricObjective:
        for label, value in (("floor", self.floor), ("ceiling", self.ceiling)):
            if value is not None and not math.isfinite(value):
                raise ValueError(f"objective {label} must be finite")
        if self.floor is not None and self.ceiling is not None and self.floor > self.ceiling:
            raise ValueError("objective floor cannot exceed ceiling")
        return self


AutopilotMode = Literal["manual", "auto_declarative", "auto_confirmed"]


class AutopilotConfig(BaseModel):
    """Opt-in autonomous self-improvement lifecycle (harvest, optimize, promote, rollback).

    Frozen from evolution (`ALWAYS_FROZEN`) so a harness can never widen its own
    autonomy tier, spend ceiling, or rollback guards.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        default=False,
        description="Continuously harvest usage runs and trigger background optimization.",
    )
    mode: AutopilotMode = Field(
        default="auto_confirmed",
        description=(
            "Promotion policy when a background cycle confirms an improvement on the "
            "working split and passes the sealed regression holdout: 'manual' queues a "
            "proposal for human apply; 'auto_declarative' auto-promotes YAML, skill, "
            "playbook, and memory wins while leaving Python files queued; "
            "'auto_confirmed' also auto-promotes confined Python helpers under "
            "tools/confined/*.py."
        ),
    )
    min_runs: int = Field(
        default=8,
        ge=1,
        le=10_000,
        description="Minimum live runs of the current version before a cycle triggers.",
    )
    min_failures: int = Field(
        default=2,
        ge=1,
        le=10_000,
        description="Failing runs of the current version that immediately qualify a cycle.",
    )
    min_friction_events: int = Field(
        default=4,
        ge=1,
        le=10_000,
        description="Recovered friction events of the current version that qualify a cycle.",
    )
    cooldown_minutes: float = Field(
        default=15.0,
        ge=1.0,
        description="Minimum gap in minutes between autopilot optimization cycles.",
    )
    max_usd_per_cycle: float = Field(
        default=1.0,
        gt=0,
        le=100.0,
        description="Maximum USD budget for a single autopilot research cycle.",
    )
    max_total_usd: float = Field(
        default=10.0,
        gt=0,
        le=1000.0,
        description="Cumulative USD spend ceiling across all autopilot cycles for this harness.",
    )
    rounds_per_cycle: int = Field(
        default=3,
        ge=1,
        le=20,
        description="Maximum research rounds per autopilot optimization cycle.",
    )
    director_model: str | None = Field(
        default=None,
        description="Optional provider/model-id override for the autopilot research director.",
    )
    tool_modes: dict[str, Literal["allow", "sandbox", "replay", "deny"]] = Field(
        default_factory=dict,
        description=(
            "Per-tool execution mode during autopilot optimization cycles "
            "(allow | sandbox | replay | deny). Unlisted effectful tools default "
            "to replay when recorded, otherwise deny."
        ),
    )
    max_working_cases: int = Field(
        default=48,
        ge=2,
        le=500,
        description="Maximum cases retained in the living working dataset.",
    )
    max_regression_cases: int = Field(
        default=32,
        ge=1,
        le=500,
        description="Maximum cases retained in the sealed regression dataset.",
    )
    auto_rollback: bool = Field(
        default=True,
        description=(
            "Automatically revert an autopilot-promoted version if subsequent live runs "
            "show a statistically significant regression."
        ),
    )
    rollback_window_runs: int = Field(
        default=8,
        ge=2,
        le=500,
        description="Live runs of an auto-promoted version needed before checking regression.",
    )


class EvolutionConfig(BaseModel):
    """What the evolver may and may not change."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="Whether evolution is allowed at all.")
    mutable: list[str] = Field(
        default_factory=_default_mutable,
        description="Spec paths the evolver MAY change.",
    )
    frozen: list[str] = Field(
        default_factory=_default_frozen,
        description="Spec paths the evolver must NEVER change.",
    )
    auto_propose: AutoProposeConfig = Field(
        default_factory=AutoProposeConfig,
        description="Automatic post-run proposal drafting (opt-in; drafts only, never applies).",
    )
    reflect: ReflectConfig = Field(
        default_factory=ReflectConfig,
        description=(
            "Post-run lesson drafting into the proposal queue (opt-in; drafts only, "
            "never applies). Frozen from evolution."
        ),
    )
    trace_excerpts: TraceExcerptConfig = Field(
        default_factory=TraceExcerptConfig,
        description=(
            "Opt-in redacted incident packets for evolution. Configuration is frozen from "
            "evolution because it controls private evidence sent to the proposing model."
        ),
    )
    objectives: list[MetricObjective] = Field(
        default_factory=list,
        max_length=10,
        description=(
            "Numeric RunMetric objectives supplied as grouped aggregate and paired history "
            "to evolution. Objective policy is frozen from evolution."
        ),
    )
    autopilot: AutopilotConfig = Field(
        default_factory=AutopilotConfig,
        description=(
            "Opt-in continuous usage harvesting, background research optimization, "
            "guarded auto-promotion, and live auto-rollback. Frozen from evolution."
        ),
    )

    @model_validator(mode="after")
    def _unique_objective_metrics(self) -> EvolutionConfig:
        names = [objective.metric for objective in self.objectives]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(
                "evolution objective metric names must be unique: " + ", ".join(duplicates)
            )
        return self


# Paths the evolver must never touch, regardless of a spec's declared `frozen`
# list. Enforced in the evolver and declared here as the safety contract.
# `extensions` load arbitrary code, so evolution can never add or change them.
# Hooks can transform tool inputs/results and final output, placing them
# upstream of guardrails. They therefore share the non-negotiable evolution
# boundary with guardrails themselves. `mcp_servers` is the same risk class as
# `extensions` (arbitrary local exec / arbitrary network endpoint).
# `evolution.auto_propose` is its own paid, post-run trigger — a harness must
# never be able to enable that trigger via evolution itself (docs/task-confinement.md
# documents it as never mutable; this is what makes that claim true).
# `evolution.trace_excerpts` controls which private journal evidence can reach
# the proposing model, so evolution cannot widen its own evidence boundary.
# `evolution.objectives` is evaluator-owned policy. Letting the proposer rewrite
# its own scorecard would make an apparent improvement meaningless.
# `id` is identity, not behaviour: letting evolution (or a remote caller)
# rewrite it would detach a harness from its own accumulated evidence.
# `confinement` bounds what a spawned process may do; a harness that could
# widen its own containment does not have one.
# The `memory` budgets are the same shape of promise one level down: evolution
# may append a lesson (`memory.entries`, in the default mutable set), but it
# can never raise the ceiling on how many lessons there are, how long one may
# be, or how much prompt they may occupy — nor switch the section off to hide
# what it already wrote. Writing the `memory` mapping itself is an ancestor of
# all four and is refused by `touches_frozen` for that reason.
ALWAYS_FROZEN: tuple[str, ...] = (
    "id",
    "guardrails",
    "model",
    "logging.redact",
    "input_schema",
    "extensions",
    "hooks",
    "mcp_servers",
    "evolution.auto_propose",
    "evolution.reflect",
    "evolution.trace_excerpts",
    "evolution.objectives",
    "evolution.autopilot",
    "confinement",
    "egress",
    "memory.enabled",
    "memory.max_entries",
    "memory.max_entry_chars",
    "memory.prompt_budget_chars",
    "memory.selection",
    "memory.max_selected",
)

# Playbook fields that execute code, and so share the boundary above. They
# cannot be expressed in ALWAYS_FROZEN because playbooks are a *list*: the
# dotted paths would need an index or a wildcard, and both `_covered` and
# `touches_frozen` match literal dotted prefixes only. The evolver enforces
# these with a dedicated value-inspecting check (`_touches_playbook_code`),
# the same shape as its dangerous-tool check, so that rewriting the whole
# `playbooks` list cannot smuggle a hook in either.
# `model`/`model_provider` join them: top-level `model` is already in
# ALWAYS_FROZEN, and a per-playbook executor is the same decision by another
# route. Evolution must not be able to move a harness onto a pricier model —
# or onto a different lab — on its own initiative.
PLAYBOOK_FROZEN_FIELDS: tuple[str, ...] = (
    "on_enter",
    "on_exit",
    "model",
    "model_provider",
)


# --------------------------------------------------------------------------- #
# Top-level spec
# --------------------------------------------------------------------------- #
#: Top-level fields earlier releases wrote and this one no longer has. A document
#: that names one still loads; the field is dropped and never written back.
RETIRED_FIELDS: tuple[str, ...] = ("delegation",)


def is_retired_path(path: Any) -> bool:
    """Whether a dotted spec path addresses a retired field."""
    return isinstance(path, str) and path.split(".", 1)[0] in RETIRED_FIELDS


@dataclass(frozen=True)
class RetiredFields:
    """What a loaded document said about :data:`RETIRED_FIELDS`."""

    #: Retired blocks that were switched on, so dropping them changed behavior.
    enabled: tuple[str, ...] = ()
    #: ``evolution.mutable`` / ``evolution.frozen`` exactly as written, when the
    #: document listed them.
    evolution: dict[str, list[Any]] = field(default_factory=dict)


def _retired_fields(raw: Any) -> RetiredFields | None:
    if not isinstance(raw, dict):
        return None
    evolution = raw.get("evolution")
    written = {
        key: list(evolution[key])
        for key in ("mutable", "frozen")
        if isinstance(evolution, dict) and isinstance(evolution.get(key), list)
    }
    blocks = [name for name in RETIRED_FIELDS if name in raw]
    if not blocks and not any(is_retired_path(p) for paths in written.values() for p in paths):
        return None
    return RetiredFields(
        enabled=tuple(
            name
            for name in blocks
            if isinstance(raw[name], dict) and raw[name].get("enabled") is True
        ),
        evolution=written,
    )


def removed_fields(raw: dict[str, Any]) -> list[str]:
    """The dotted places where ``raw`` still names a retired field."""
    found = [name for name in RETIRED_FIELDS if name in raw]
    evolution = raw.get("evolution")
    for key in ("mutable", "frozen"):
        paths = evolution.get(key) if isinstance(evolution, dict) else None
        if isinstance(paths, list) and any(is_retired_path(path) for path in paths):
            found.append(f"evolution.{key}")
    return found


def without_retired_fields(raw: dict[str, Any]) -> dict[str, Any]:
    """``raw`` without the fields a release removed; the input is not modified."""
    data = {key: value for key, value in raw.items() if key not in RETIRED_FIELDS}
    evolution = data.get("evolution")
    if isinstance(evolution, dict):
        data["evolution"] = {
            key: (
                [path for path in value if not is_retired_path(path)]
                if key in ("mutable", "frozen") and isinstance(value, list)
                else value
            )
            for key, value in evolution.items()
        }
    return data


class HarnessSpec(BaseModel):
    """A complete, validated harness specification."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(
        default="0.2.0",
        description=(
            "Harness document format version. Legacy `version` loads as this field; "
            "use `hiveloom migrate` to rewrite it canonically."
        ),
    )
    name: str = Field(description="Harness name (used for display and packaging).")
    id: str = Field(
        default="",
        description=(
            "Stable harness identity, generated by `init` (e.g. hl-3f2a...). "
            "The Hive keys run evidence, evolutions, and proposals on it, so "
            "two harnesses that happen to share a *name* can never pollute "
            "each other's stats. Empty on a pre-1.0 harness, which stays "
            "keyed by name; adopt one with `hiveloom set id hl-<hex>` — runs "
            "recorded before adoption remain keyed by the name. Frozen from "
            "evolution and from remote mutation."
        ),
    )
    description: str = Field(description="One-line description of the task.")
    input_schema: str | None = Field(
        default=None,
        description=(
            "Relative path of a JSON Schema for what callers send, for example "
            "./schemas/input.json. `run` and `serve` check a run's input "
            "against it before any model call, and `openapi.json` publishes "
            "it. The output side is the `output_schema` validator. Frozen "
            "from evolution: it is the contract callers rely on."
        ),
    )
    extensions: list[str] = Field(
        default_factory=list,
        description=(
            "Extension modules loaded before this spec is validated: relative "
            ".py paths or installed module names, each exposing "
            "hiveloom_extension(hive). Frozen from evolution."
        ),
    )
    model: ModelConfig = Field(default_factory=ModelConfig, description="Model config.")
    system_prompt: str = Field(description="System prompt for the harness model.")
    tools: list[ToolRef] = Field(default_factory=list, description="Tools available to the loop.")
    mcp_servers: list[McpServerRef] = Field(
        default_factory=list,
        description=(
            "MCP servers whose tools become ordinary dispatchable tools inside "
            "the loop (mcp__<name>__<tool>). Discovered eagerly when the tool "
            "registry is built — including for `run --dry-run` — and frozen "
            "from evolution: same risk class as `extensions` (arbitrary "
            "code/process). stdio servers are arbitrary local exec. Use "
            "`hiveloom add mcp-server` to add one."
        ),
    )
    skills: list[str] = Field(
        default_factory=list,
        description=(
            "Skill names: each is a skills/<name>/SKILL.md folder. Only the "
            "name + description enter the system prompt; the model reads the "
            "full skill on demand (progressive disclosure — pair with the "
            "file_read tool)."
        ),
    )
    playbooks: list[PlaybookRef] = Field(
        default_factory=list,
        description=(
            "Named modes the harness can switch between mid-run: each carries a "
            "prompt fragment, an active tool subset, extra validators, and "
            "enter/exit code hooks. Declaring any auto-adds the "
            "switch_playbook tool. Measured per playbook in the Hive."
        ),
    )
    hooks: list[HookRef] = Field(
        default_factory=list,
        description=(
            "Lifecycle event handlers (code hooks or extension-registered "
            "builtins). See hiveloom.runtime.events for events and mutation semantics."
        ),
    )
    context: ContextConfig = Field(
        default_factory=ContextConfig, description="Context management policy."
    )
    memory: MemoryConfig = Field(
        default_factory=MemoryConfig,
        description=(
            "Durable lessons carried across runs and rendered into the system "
            "prompt. Budgets are frozen from evolution; `memory.entries` is "
            "evolvable and is written only by `hiveloom memory` or an applied "
            "proposal, never by the executor."
        ),
    )
    guardrails: list[GuardrailRef] = Field(
        default_factory=list, description="Guardrails (frozen from evolution by design)."
    )
    loop: LoopConfig = Field(default_factory=LoopConfig, description="Agent loop policy.")
    verify: VerifyConfig = Field(default_factory=VerifyConfig, description="Verification policy.")
    logging: LoggingConfig = Field(
        default_factory=LoggingConfig, description="Trace/logging policy."
    )
    confinement: ConfinementConfig = Field(
        default_factory=ConfinementConfig,
        description="OS confinement for spawned processes (frozen from evolution).",
    )
    egress: EgressConfig = Field(
        default_factory=EgressConfig,
        description="What may leave in a model request (frozen from evolution).",
    )
    evolution: EvolutionConfig = Field(
        default_factory=EvolutionConfig, description="Evolution policy."
    )

    # What a document written by an earlier release still said about fields that
    # no longer exist. Never serialized: it exists for the behavior hash and
    # for one warning (see ``spec.loader``).
    _retired: RetiredFields | None = PrivateAttr(default=None)

    @model_validator(mode="wrap")
    @classmethod
    def _accept_retired_fields(
        cls, value: Any, handler: ModelWrapValidatorHandler[HarnessSpec]
    ) -> HarnessSpec:
        """Load a document that still carries a field a release removed.

        A harness folder outlives the runtime that wrote it, and until 1.4
        every dumped spec spelled out a ``delegation`` block. Dropping it is
        safe (it could only add capability); failing on it would break every
        harness already on disk.
        """
        retired = _retired_fields(value)
        if retired is None:
            return handler(value)
        spec = handler(without_retired_fields(value))
        spec._retired = retired
        return spec

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_version_field(cls, value: Any) -> Any:
        if not isinstance(value, dict) or "version" not in value:
            return value
        data = dict(value)
        legacy = data.pop("version")
        if "schema_version" in data and data["schema_version"] != legacy:
            raise ValueError(
                "conflicting version and schema_version values; migrate from a "
                "document with one unambiguous format version"
            )
        data.setdefault("schema_version", legacy)
        return data

    @property
    def version(self) -> str:
        """Compatibility alias for SDK callers; serialize ``schema_version``."""
        return self.schema_version

    @property
    def identity(self) -> str:
        """The Hive key for this harness: its stable ``id``, or the name for a
        pre-1.0 spec that never adopted one."""
        return self.id or self.name

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("name must not be empty")
        return value

    @model_validator(mode="after")
    def _ensure_cost_guardrail(self) -> HarnessSpec:
        """Safety invariant: the cost guardrail defaults ON even if omitted.

        If no ``max_cost_usd`` guardrail is present, inject one at 1.00 USD.
        """
        has_cost = any(
            isinstance(g, BuiltinGuardrailRef) and g.builtin == "max_cost_usd"
            for g in self.guardrails
        )
        if not has_cost:
            self.guardrails.append(BuiltinGuardrailRef(builtin="max_cost_usd", value=1.00))
        for guardrail in self.guardrails:
            if not isinstance(guardrail, BuiltinGuardrailRef):
                continue
            value = guardrail.params().get("value")
            limits = {
                "max_cost_usd": 10_000.0,
                "max_wall_clock_seconds": 86_400,
                "max_turns_hard_cap": 10_000,
            }
            if guardrail.builtin in limits and (
                not isinstance(value, (int, float)) or not 0 < value <= limits[guardrail.builtin]
            ):
                raise ValueError(
                    f"{guardrail.builtin}.value must be greater than 0 and at most "
                    f"{limits[guardrail.builtin]}"
                )
        return self

    @model_validator(mode="after")
    def _check_mcp_server_names_unique(self) -> HarnessSpec:
        seen: set[str] = set()
        for server in self.mcp_servers:
            if server.name in seen:
                raise ValueError(f"duplicate mcp server name '{server.name}'")
            seen.add(server.name)
        return self

    def tool_names(self) -> set[str]:
        """Names the spec's tools will register under.

        A builtin registers under its catalog name; a code tool registers under
        its function name, which is the part after the colon in its ``code``
        ref. Derivable without importing anything, which is what lets playbook
        tool subsets be checked at validation time.
        """
        names: set[str] = set()
        for tool in self.tools:
            if isinstance(tool, BuiltinToolRef):
                names.add(tool.builtin)
            else:
                names.add(tool.code.split(":", 1)[1])
        return names

    @model_validator(mode="after")
    def _check_structured_steps(self) -> HarnessSpec:
        deferred: set[str] = set()
        for ref in self.tools:
            if not ref.deferred:
                continue
            deferred.add(
                ref.builtin
                if isinstance(ref, BuiltinToolRef)
                else ref.code.split(":", 1)[1]
            )
        deferred_mcp_prefixes = {
            f"mcp__{server.name}__" for server in self.mcp_servers if server.deferred
        }
        available = self.tool_names()
        if deferred or deferred_mcp_prefixes:
            available.add("search_tools")
        if self.playbooks:
            available.add("switch_playbook")
        # The spill readers are auto-added and re-asserted by the loop while a
        # handle is live, exactly as the playbook subset validator below already
        # allows. A step that reads back an oversized result has to be able to
        # say so: without these, `tool_results` spilling and `sequential_steps`
        # cannot be used together at all.
        available |= {"read_tool_result", "search_tool_result"}
        for step in self.loop.steps:
            if not isinstance(step, SequentialStep):
                continue
            declared = set(step.tools or []) | set(step.require_tool_calls)
            known = {name for name in declared if not name.startswith("mcp__")}
            unknown = sorted(known - available)
            if unknown:
                raise ValueError(
                    f"sequential step '{step.id}' lists unknown tool(s): "
                    f"{', '.join(unknown)}. Declared tools: "
                    f"{', '.join(sorted(available)) or '(none)'}"
                )
            deferred_required = sorted(
                name
                for name in step.require_tool_calls
                if name in deferred
                or any(name.startswith(prefix) for prefix in deferred_mcp_prefixes)
            )
            if deferred_required:
                raise ValueError(
                    f"sequential step '{step.id}' requires deferred tool(s): "
                    f"{', '.join(deferred_required)}"
                )
            if self.playbooks and (step.tools is not None or step.require_tool_calls):
                raise ValueError(
                    "structured step tool constraints cannot be combined with playbooks; "
                    f"step '{step.id}' must omit tools and require_tool_calls"
                )
        return self

    @model_validator(mode="after")
    def _check_grounded_reference_validators(self) -> HarnessSpec:
        from hiveloom.spec.json_path import parse_json_path

        refs = [*self.verify.validators]
        for playbook in self.playbooks:
            refs.extend(playbook.validators)
        available = self.tool_names() | {"switch_playbook", "search_tools"}
        for ref in refs:
            if not (
                isinstance(ref, BuiltinValidatorRef)
                and ref.builtin == "grounded_references"
            ):
                continue
            params = ref.params()
            parse_json_path(params["output_path"])
            evidence_paths = params["evidence_paths"]
            if not evidence_paths:
                raise ValueError("grounded_references evidence_paths must not be empty")
            for index, evidence in enumerate(evidence_paths):
                if not isinstance(evidence, dict) or set(evidence) != {"tool", "path"}:
                    raise ValueError(
                        "grounded_references evidence_paths entries must contain only "
                        f"tool and path (entry {index})"
                    )
                tool = evidence["tool"]
                path = evidence["path"]
                if not isinstance(tool, str) or not tool.strip():
                    raise ValueError("grounded_references evidence tool must be a name")
                if not isinstance(path, str):
                    raise ValueError("grounded_references evidence path must be a string")
                parse_json_path(path)
                if not tool.startswith("mcp__") and tool not in available:
                    raise ValueError(
                        f"grounded_references lists unknown evidence tool '{tool}'"
                    )
            if params.get("normalize", "string") != "string":
                raise ValueError("grounded_references normalize must be 'string'")
        return self

    @model_validator(mode="after")
    def _check_playbooks(self) -> HarnessSpec:
        seen: set[str] = set()
        entries: list[str] = []
        for playbook in self.playbooks:
            if playbook.name in seen:
                raise ValueError(f"duplicate playbook name '{playbook.name}'")
            seen.add(playbook.name)
            if playbook.entry:
                entries.append(playbook.name)
        if len(entries) > 1:
            raise ValueError(
                "at most one playbook may set entry: true "
                f"(got {', '.join(entries)})"
            )

        # A tool subset naming a tool the harness does not have would silently
        # deactivate everything on entry and strand the model with no way back.
        # Catch the typo at validation time instead.
        #
        # MCP tools are exempt: they are discovered from a live server when the
        # registry is built, so their names cannot be known here. Validating
        # them would mean either refusing valid specs or requiring every
        # declared server to be reachable just to parse the YAML.
        # The runtime-managed tools count as available: `switch_playbook` and
        # `search_tools` are auto-added by the registry, and the spill readers
        # are re-asserted by the loop while any handle is live, so naming them
        # in a subset is redundant rather than wrong.
        available = self.tool_names() | {
            "switch_playbook",
            "search_tools",
            "read_tool_result",
            "search_tool_result",
        }
        for playbook in self.playbooks:
            declared = {t for t in (playbook.tools or []) if not t.startswith("mcp__")}
            unknown = sorted(declared - available)
            if unknown:
                raise ValueError(
                    f"playbook '{playbook.name}' lists unknown tool(s): "
                    f"{', '.join(unknown)}. Declared tools: "
                    f"{', '.join(sorted(available)) or '(none)'}"
                )
        return self
