"""Tool registry: wraps builtins and code hooks into a uniform dispatch surface.

Each tool carries a name, description, tags, and a JSON-schema input (derived
from type hints for code hooks). The registry produces the Anthropic ``tools``
payload and dispatches normalized :class:`ToolCall`s to implementations.

Tools may be registered *inactive* (a spec entry with ``deferred: true``):
they stay out of the model's tool payload until activated. When any tool is
deferred, :func:`build_registry` auto-adds a ``search_tools`` tool the model
can call to find and activate them — keeping the always-paid payload small
for harnesses with many tools.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
import sys
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, get_type_hints

from pydantic import BaseModel, Field, create_model, field_validator

from hiveloom.errors import HiveloomError, SpecError
from hiveloom.harness.package import resolve_trace_dir, trace_dir_relative_to
from hiveloom.models.provider import ToolCall
from hiveloom.runtime.safety import confine
from hiveloom.runtime.safety.private import RunBoundary, runtime_private_paths
from hiveloom.spec.loader import import_hook
from hiveloom.spec.schema import BuiltinToolRef, CodeToolRef, ConfinementConfig, HarnessSpec


class ToolError(HiveloomError):
    """Raised by a tool when it cannot complete a call.

    ``retryable`` marks a failure a repeat may clear: a dropped connection, a
    transport timeout. The default is a deterministic refusal (an allowlist
    miss, a missing file, a bad argument), which ``loop.on_tool_error:
    retry_once`` must not repeat: the second call fails the same way and only
    adds a turn of noise.
    """

    def __init__(self, message: str = "", *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


# A code tool that declares this parameter is handed the run context instead of
# having the model supply it. Same name the validator contract already uses
# (``validate(run_output, run_context)``), so one word means one thing.
RUN_CONTEXT_PARAM = "run_context"

#: A handle-typed argument expands to the whole stored object, which is large
#: by definition — that is why it was stored. This is the ceiling on one such
#: expansion. Above it the call is refused with a tool error rather than
#: half-expanded: handing a tool the first 4 MB of what the model asked for
#: would be worse than saying no.
MAX_HANDLE_ARG_BYTES = 4 * 1024 * 1024

#: The shape of a spill handle, duplicated here rather than imported: the
#: spill module imports this one, so the dependency may only run one way.
#: :data:`hiveloom.runtime.context.spill.HANDLE_RE` is the same pattern.
_HANDLE_ARG_RE = re.compile(r"tr_[0-9a-f]{16}")


class Artifact(BaseModel):
    """A structured side-product of a tool call, for the embedding application.

    ``content`` is what the *model* reads back; an artifact is what the
    *caller* renders or stores. A charting tool returns "chart registered" to
    the model and the chart spec as an artifact; a proposal tool returns
    "awaiting confirmation" and the proposal rows as an artifact. Keeping the
    two apart means a harness can drive a real UI without smuggling JSON
    through the model's text channel.

    ``kind`` groups artifacts for the caller (``"chart"``, ``"proposal"``);
    ``data`` is arbitrary JSON-serializable payload.
    """

    kind: str
    data: Any

    @field_validator("kind")
    @classmethod
    def _check_kind(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("artifact kind must not be empty")
        return value


class ToolResult(BaseModel):
    """The outcome of dispatching a tool call.

    ``terminate`` is a hint that this result is the final output and the loop
    may skip the follow-up model call — honored only when every result in the
    turn's batch terminates (mirrors pi's semantics).

    ``artifacts`` carries structured output to the embedding caller; see
    :class:`Artifact`. They are recorded on the trace and collected onto
    ``RunResult.artifacts`` in dispatch order.
    """

    content: str
    is_error: bool = False
    terminate: bool = False
    artifacts: list[Artifact] = Field(default_factory=list)
    # An error is deterministic unless the tool says otherwise: only a result
    # (or a ToolError) marked True earns the one repeat under
    # `loop.on_tool_error: retry_once`, so a refusal, a missing record or a
    # policy decision reaches the model at once instead of running twice.
    retryable: bool = False


class Tool(ABC):
    """A callable tool with a JSON-schema input and tags.

    Optional surface (all have safe defaults):

    * ``guidelines`` — usage guidance appended to the system prompt while the
      tool is active;
    * :meth:`prepare` — normalize/repair arguments before execution (cheap
      executors mangle args; pi calls this ``prepareArguments``);
    * ``supports_updates`` + :meth:`run_with_updates` — stream progress from
      long-running tools as ``tool_update`` trace events.
    """

    name: str
    description: str
    tags: list[str]
    input_schema: dict[str, Any]
    guidelines: str = ""
    supports_updates: bool = False
    # Set by tools that declare a ``run_context`` parameter; the registry then
    # injects the run context at dispatch (see :data:`RUN_CONTEXT_PARAM`).
    wants_run_context: bool = False
    # String parameters that accept a spill handle in place of a literal. At
    # dispatch the registry swaps such a value for the stored object's full
    # text, so a large result can be handed to another tool without ever
    # passing through the model's context. Declared per tool because expanding
    # every string that *looks* like a handle would make the shape of an
    # opaque token change a call's meaning.
    handle_params: tuple[str, ...] = ()

    @abstractmethod
    def run(self, **kwargs: Any) -> str | ToolResult:
        """Execute the tool; return a string or a full :class:`ToolResult`."""

    def prepare(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        """Normalize raw call arguments before execution (default: unchanged)."""
        return kwargs

    def run_with_updates(
        self, kwargs: dict[str, Any], on_update: Callable[[str], None]
    ) -> str | ToolResult:
        """Streaming variant; override when ``supports_updates`` is true."""
        return self.run(**kwargs)


class FunctionTool(Tool):
    """Wraps a ``@tool``-decorated code hook."""

    def __init__(self, func, name: str, description: str, tags: list[str],
                 guidelines: str = ""):
        self._func = func
        self.name = name
        self.description = description
        self.tags = tags
        self.guidelines = guidelines
        self.input_schema = schema_from_function(func)
        self.wants_run_context = RUN_CONTEXT_PARAM in inspect.signature(func).parameters
        # Read off the decorator rather than taken as a constructor argument,
        # so ``@tool(handles=[...])`` means the same thing whether the hook is
        # registered from a spec or by an extension pack.
        meta = getattr(func, "__hiveloom_tool__", {})
        self.handle_params = tuple(
            name for name in meta.get("handles", ()) if name in self.input_schema.get(
                "properties", {}
            )
        )

    def run(self, **kwargs: Any) -> str | ToolResult:
        result = self._func(**kwargs)
        if isinstance(result, ToolResult):
            return result
        return result if isinstance(result, str) else str(result)


_CONFINED_WORKER_SCRIPT = Path(__file__).with_name("confined_worker.py")
_CONFINED_DESCRIBE_CACHE: dict[tuple[str, str, str], dict[str, Any]] = {}
_PUBLIC_RUN_CONTEXT_KEYS = (
    "input",
    "harness_dir",
    "workdir",
    "run_id",
    "harness_id",
    "harness_name",
    "harness_version_hash",
)


def _python_runtime_roots() -> list[Path]:
    """Read-only Python interpreter and hiveloom package roots needed inside hide_home."""
    roots = {
        Path(sys.executable).resolve().parent.parent,
        Path(sys.base_prefix).resolve(),
        Path(sys.prefix).resolve(),
        Path(__file__).resolve().parents[2],
    }
    return sorted(p for p in roots if p.exists())


def _python_runtime_links() -> list[Path]:
    """Symlinks crossed on the way to the interpreter, exposed as links only.

    The roots above are resolved, but exec follows ``sys.executable`` through
    every link on its path (a venv's ``bin/python``, uv's ``cpython-3.13-…``
    minor-version link) and a hidden home would otherwise block that hop.
    """
    links: list[Path] = []
    for executable in (sys.executable, getattr(sys, "_base_executable", None)):
        for hop in confine.symlink_hops(executable) if executable else ():
            if hop not in links:
                links.append(hop)
    return links


def _confined_tool_config(
    confinement: ConfinementConfig | None, *, writable: bool
) -> ConfinementConfig:
    base = confinement or ConfinementConfig()
    # Confined helper tools never receive network access, and describe probes
    # never receive filesystem write access.
    return base.model_copy(
        update={
            "network": False,
            "writable": bool(base.writable and writable),
        }
    )


def _parse_worker_frame(stdout: str, stderr: str, *, label: str) -> dict[str, Any]:
    from hiveloom.tools.confined_worker import FRAME_PREFIX

    marker = FRAME_PREFIX.strip()
    for line in reversed(stdout.splitlines()):
        stripped = line.strip()
        if stripped.startswith(marker):
            raw = stripped[len(marker) :]
            return json.loads(raw)
    detail = (stderr.strip() or stdout.strip())[-400:]
    raise SpecError(f"confined tool '{label}' emitted no valid response frame ({detail})")


def describe_confined_tool(
    code_ref: str,
    base_dir: Path,
    *,
    confinement: ConfinementConfig | None = None,
    private_paths: Sequence[str | Path] = (),
) -> dict[str, Any]:
    """Validate and inspect a confined code tool inside a confined subprocess."""
    from hiveloom.tools.builtin import safe_path

    rel_path, func_name = code_ref.rsplit(":", 1)
    try:
        file_path = safe_path(base_dir, rel_path)
    except ToolError as exc:
        raise SpecError(f"confined tool path '{rel_path}' is invalid: {exc}") from exc
    if not file_path.exists():
        raise SpecError(f"code hook file not found: {rel_path} (resolved: {file_path})")

    digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
    cache_key = (str(file_path), digest, func_name)
    cfg = _confined_tool_config(confinement, writable=False)
    # Honor `confinement.mode == "require"` even when cached.
    gap = confine.unavailable_reason(cfg)
    if gap is not None:
        raise confine.ConfinementUnavailable(gap)
    cached = _CONFINED_DESCRIBE_CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)

    mask = list(private_paths) or [base_dir / ".hiveloom", base_dir / ".env"]
    res = confine.run_confined(
        [
            sys.executable,
            str(_CONFINED_WORKER_SCRIPT),
            "--mode",
            "describe",
            "--base",
            str(base_dir.resolve()),
            "--ref",
            code_ref,
        ],
        cwd=base_dir,
        config=cfg,
        mask=mask,
        ro_allow=_python_runtime_roots(),
        ro_links=_python_runtime_links(),
    )
    if res.timed_out:
        raise SpecError(f"confined tool '{code_ref}' timed out during validation")
    frame = _parse_worker_frame(res.stdout, res.stderr, label=code_ref)
    if not frame.get("ok"):
        raise SpecError(frame.get("message") or f"error validating confined tool {code_ref}")
    _CONFINED_DESCRIBE_CACHE[cache_key] = dict(frame)
    return frame


def _sanitize_run_context(raw: dict[str, Any]) -> dict[str, Any]:
    """Keep only JSON-safe, non-secret run_context fields for a confined subprocess."""
    out: dict[str, Any] = {}
    for key in _PUBLIC_RUN_CONTEXT_KEYS:
        if key in raw:
            val = raw[key]
            out[key] = str(val) if isinstance(val, Path) else val
    caller_ctx = raw.get("context")
    if isinstance(caller_ctx, dict):
        safe_ctx: dict[str, Any] = {}
        for k, v in caller_ctx.items():
            try:
                json.dumps(v)
                safe_ctx[str(k)] = v
            except TypeError:
                continue
        out["context"] = safe_ctx
    return out


class ConfinedFunctionTool(Tool):
    """Executes a ``CodeToolRef(confined=True)`` tool in an OS-confined subprocess."""

    def __init__(
        self,
        *,
        code_ref: str,
        base_dir: Path,
        description_override: str,
        confinement: ConfinementConfig | None = None,
        private_paths: Sequence[str | Path] = (),
        workdir: Path | None = None,
    ) -> None:
        meta = describe_confined_tool(
            code_ref,
            base_dir,
            confinement=confinement,
            private_paths=private_paths,
        )
        self._code_ref = code_ref
        self._base_dir = base_dir.resolve()
        self._workdir = (workdir or base_dir).resolve()
        self._config = _confined_tool_config(confinement, writable=True)
        self._mask = list(private_paths) or [
            self._base_dir / ".hiveloom",
            self._base_dir / ".env",
        ]
        self.name = str(meta["name"])
        self.description = description_override or str(meta.get("description", ""))
        self.tags = list(meta.get("tags", []))
        self.guidelines = str(meta.get("guidelines", ""))
        self.input_schema = dict(meta["input_schema"])
        self.wants_run_context = bool(meta.get("wants_run_context", False))
        self.handle_params = tuple(meta.get("handle_params", ()))

    def run(self, **kwargs: Any) -> str | ToolResult:
        call_kwargs = dict(kwargs)
        if self.wants_run_context and RUN_CONTEXT_PARAM in call_kwargs:
            raw_ctx = call_kwargs[RUN_CONTEXT_PARAM]
            call_kwargs[RUN_CONTEXT_PARAM] = (
                _sanitize_run_context(raw_ctx) if isinstance(raw_ctx, dict) else {}
            )
        payload = json.dumps({"kwargs": call_kwargs}, ensure_ascii=False).encode("utf-8")
        ro_roots = list(_python_runtime_roots())
        if self._workdir != self._base_dir and self._base_dir not in ro_roots:
            ro_roots.append(self._base_dir)
        res = confine.run_confined(
            [
                sys.executable,
                str(_CONFINED_WORKER_SCRIPT),
                "--mode",
                "execute",
                "--base",
                str(self._base_dir),
                "--ref",
                self._code_ref,
            ],
            cwd=self._workdir,
            config=self._config,
            mask=self._mask,
            ro_allow=ro_roots,
            ro_links=_python_runtime_links(),
            stdin_data=payload,
        )
        if res.timed_out:
            raise ToolError(
                f"confined tool '{self.name}' timed out after {self._config.timeout_seconds}s"
            )
        try:
            frame = _parse_worker_frame(res.stdout, res.stderr, label=self._code_ref)
        except SpecError as exc:
            raise ToolError(
                f"confined tool '{self.name}' crashed (exit {res.returncode}): {exc}"
            ) from exc

        if not frame.get("ok"):
            kind = frame.get("kind")
            msg = str(frame.get("message") or "confined tool failed")
            if kind == "tool_error":
                raise ToolError(msg, retryable=bool(frame.get("retryable", False)))
            exc_type = frame.get("exc_type") or "RuntimeError"
            raise RuntimeError(f"{exc_type}: {msg}")

        if frame.get("kind") == "tool_result":
            return ToolResult.model_validate(frame["payload"])
        return str(frame.get("payload", ""))


def schema_from_function(func) -> dict[str, Any]:
    """Derive an Anthropic-style JSON input schema from a function's signature.

    ``run_context`` is skipped: it is injected by the runtime, so exposing it
    to the model would both waste tokens and invite the model to forge
    per-run dependencies.
    """
    signature = inspect.signature(func)
    # A hook that takes **kwargs accepts what it does not name; every other
    # signature is closed, so an argument the model invents is refused at
    # dispatch instead of silently dropped.
    accepts_extra = any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()
    )
    # Code hooks commonly opt into postponed annotations via
    # ``from __future__ import annotations``.  ``inspect.signature`` then
    # exposes strings such as ``list[ChartSeries]``; handing those strings to
    # pydantic leaves the generated model unresolved and prevents structured
    # item schemas (TypedDict/BaseModel) from reaching the executor model.
    # Resolve in the hook's own globals first, while retaining the historical
    # fallback for unusual callables whose hints cannot be evaluated.
    try:
        resolved_hints = get_type_hints(func, include_extras=True)
    except (NameError, TypeError):
        resolved_hints = {}
    fields: dict[str, Any] = {}
    for pname, param in signature.parameters.items():
        if param.kind in (inspect.Parameter.VAR_KEYWORD, inspect.Parameter.VAR_POSITIONAL):
            continue
        if pname == RUN_CONTEXT_PARAM:
            continue
        annotation = resolved_hints.get(
            pname,
            param.annotation if param.annotation is not inspect.Parameter.empty else str,
        )
        if param.default is inspect.Parameter.empty:
            fields[pname] = (annotation, ...)
        else:
            fields[pname] = (annotation, param.default)
    if not fields:
        schema: dict[str, Any] = {"type": "object", "properties": {}}
    else:
        model: type[BaseModel] = create_model("ToolInput", **fields)  # type: ignore[call-overload]
        schema = model.model_json_schema()
        schema.pop("title", None)
    if not accepts_extra:
        schema["additionalProperties"] = False
    return schema


def _argument_problem(schema: dict[str, Any], kwargs: dict[str, Any]) -> str | None:
    """Why ``kwargs`` do not fit ``schema``, or None when they do.

    Only the object contract is checked: every ``required`` key present and,
    when the schema closes the object (``additionalProperties: false``, which
    hiveloom's own tools declare), no key outside ``properties``. A schema that
    leaves the object open keeps JSON Schema's default, so a remote MCP tool
    still decides for itself. Types stay with the tool, which already coerces
    or refuses them with a message of its own. Before this check an argument
    the model dropped or invented reached ``run()`` and took the default: a
    ``file_write`` whose ``content`` the output ceiling cut off wrote an empty
    file and reported success, and ``offset``/``limit`` on ``file_read`` were
    silently ignored.
    """
    properties = schema.get("properties")
    if schema.get("type", "object") != "object" or not isinstance(properties, dict):
        return None
    missing = [name for name in schema.get("required") or () if name not in kwargs]
    if missing:
        return f"missing required argument(s): {', '.join(missing)}"
    if schema.get("additionalProperties") is not False:
        return None
    unknown = sorted(name for name in kwargs if name not in properties)
    if unknown:
        accepted = ", ".join(properties) or "none"
        return f"unknown argument(s): {', '.join(unknown)} (accepted: {accepted})"
    return None


class ToolRegistry:
    """Holds tools (active and deferred) and dispatches calls."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._active: set[str] = set()
        self._closers: list[Callable[[], None]] = []

    def add_closer(self, fn: Callable[[], None]) -> None:
        """Register generic resource teardown (not MCP-specific), run by :meth:`close`."""
        self._closers.append(fn)

    def close(self) -> None:
        """Run registered closers in reverse order, swallowing exceptions.

        Never masks a run's real outcome.
        """
        for closer in reversed(self._closers):
            try:
                closer()
            except Exception:  # noqa: BLE001 - teardown must never raise
                pass

    def register(self, tool: Tool, *, active: bool = True) -> None:
        self._tools[tool.name] = tool
        if active:
            self._active.add(tool.name)
        else:
            self._active.discard(tool.name)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def unregister(self, name: str) -> None:
        """Remove a tool entirely (a research execution policy denying it)."""
        self._tools.pop(name, None)
        self._active.discard(name)

    def names(self) -> list[str]:
        """All registered tool names, including deferred ones."""
        return list(self._tools)

    def active_names(self) -> list[str]:
        return [name for name in self._tools if name in self._active]

    def inactive_names(self) -> list[str]:
        return [name for name in self._tools if name not in self._active]

    def activate(self, names: list[str]) -> list[str]:
        """Activate registered tools by name; returns the names that matched."""
        activated = [n for n in names if n in self._tools and n not in self._active]
        self._active.update(activated)
        return activated

    def set_active(self, names: list[str]) -> None:
        """Replace the active set outright (used by playbook tool subsets).

        Unlike :meth:`activate` this also *deactivates*: entering a mode that
        may only read must actually remove the write tools, or the narrowing
        is decorative.
        """
        self._active = {n for n in names if n in self._tools}

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def anthropic_payload(self) -> list[dict[str, Any]]:
        """Build the ``tools`` payload for the model API (active tools only)."""
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.input_schema,
            }
            for tool in self._tools.values()
            if tool.name in self._active
        ]

    def guidelines(self) -> list[str]:
        """Usage guidelines of active tools, for the system prompt."""
        return [
            tool.guidelines
            for tool in self._tools.values()
            if tool.name in self._active and tool.guidelines
        ]

    def dispatch(
        self,
        call: ToolCall,
        on_update: Callable[[str], None] | None = None,
        run_context: dict[str, Any] | None = None,
        resolve_handle: Callable[[str, int], str] | None = None,
    ) -> ToolResult:
        """Run a tool call, converting failures into error results (never crash).

        ``resolve_handle`` is the run's spill resolver (the agent loop passes
        it). It is consulted only for the parameters a tool declares in
        ``handle_params`` — see :meth:`_expand_handles`.
        """
        tool = self._tools.get(call.name)
        if tool is None:
            return ToolResult(content=f"unknown tool '{call.name}'", is_error=True)
        if call.name not in self._active:
            return ToolResult(content=f"tool '{call.name}' is inactive", is_error=True)
        try:
            kwargs = tool.prepare(dict(call.input))
            if tool.wants_run_context:
                # Injected below by the runtime: a model-supplied key of the
                # same name is replaced, never honored.
                kwargs.pop(RUN_CONTEXT_PARAM, None)
            problem = _argument_problem(tool.input_schema, kwargs)
            if problem is not None:
                raise ToolError(problem)
            if tool.handle_params:
                # After prepare() and before the call: the tool sees the bytes,
                # while ``call.input`` — which the journal records and the
                # provider echoed — keeps the handle. The expansion exists only
                # for the duration of the call.
                kwargs = self._expand_handles(tool, kwargs, resolve_handle)
            if tool.wants_run_context:
                # Injected after prepare() so a model-supplied key of the same
                # name can never reach the tool in its place.
                kwargs[RUN_CONTEXT_PARAM] = dict(run_context or {})
            if on_update is not None and tool.supports_updates:
                result = tool.run_with_updates(kwargs, on_update)
            else:
                result = tool.run(**kwargs)
            if isinstance(result, ToolResult):
                return result
            return ToolResult(content=result)
        except ToolError as exc:
            return ToolResult(content=f"tool error: {exc}", is_error=True, retryable=exc.retryable)
        except Exception as exc:  # noqa: BLE001 - tools must never crash the loop
            # A crash is a bug or a bad input, not a flaky call: the same
            # arguments crash the same way again.
            return ToolResult(content=f"tool raised {type(exc).__name__}: {exc}", is_error=True)

    @staticmethod
    def _expand_handles(
        tool: Tool,
        kwargs: dict[str, Any],
        resolve_handle: Callable[[str, int], str] | None,
    ) -> dict[str, Any]:
        """Swap handle-shaped values in declared parameters for the stored text.

        Only a value that matches the handle pattern *in full* is expanded;
        anything else is a literal and passes through untouched. A handle that
        this run cannot resolve is a tool error, never a silent literal —
        writing the string ``tr_1a2b…`` into a file because the object behind
        it could not be read is the one outcome that would be indistinguishable
        from success.
        """
        for name in tool.handle_params:
            value = kwargs.get(name)
            if not isinstance(value, str) or not _HANDLE_ARG_RE.fullmatch(value.strip()):
                continue
            if resolve_handle is None:
                raise ToolError(
                    f"{name} looks like a stored-result handle, but this run has no "
                    "stored results to resolve it against"
                )
            kwargs[name] = resolve_handle(value.strip(), MAX_HANDLE_ARG_BYTES)
        return kwargs


class SwitchPlaybookTool(Tool):
    """Switches the run's active playbook (auto-added when a spec declares any).

    Registered by :func:`build_registry` so it appears in ``run --dry-run``
    like any other tool, then bound by the agent loop, which owns what a
    switch actually does (gates, tracing, prompt swap).
    """

    def __init__(self, playbooks: list[tuple[str, str]]):
        self._names = [name for name, _ in playbooks]
        self._handler: Callable[[str, str], ToolResult] | None = None
        self.name = "switch_playbook"
        listing = "; ".join(f"{name}: {desc}" for name, desc in playbooks)
        self.description = (
            "Switch to another playbook when the work moves into its area. "
            "The active tools and guidance change with it. Available — "
            f"{listing}"
        )
        self.tags = ["meta", "playbook"]
        self.input_schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Playbook to switch to.",
                    "enum": self._names,
                },
                "reason": {
                    "type": "string",
                    "description": "One line on why this mode fits what comes next.",
                },
            },
            "required": ["name"],
        }

    def bind(self, handler: Callable[[str, str], ToolResult]) -> None:
        self._handler = handler

    def run(self, name: str = "", reason: str = "", **_: Any) -> ToolResult:
        if self._handler is None:
            raise ToolError("switch_playbook is not available in this context")
        return self._handler(name, reason)


class SearchToolsTool(Tool):
    """Finds and activates deferred tools (auto-added when a spec defers any)."""

    def __init__(self, registry: ToolRegistry):
        self._registry = registry
        self.name = "search_tools"
        self.description = (
            "Search the harness's deferred tools by keyword and activate the "
            "matches so they become callable. Use when no active tool fits."
        )
        self.tags = ["meta"]
        self.input_schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords to match against tool names/descriptions/tags.",
                }
            },
            "required": ["query"],
        }

    def run(self, query: str = "", **_: Any) -> str:
        words = [w for w in query.lower().split() if w]
        # Runtime machinery (the spill readers) is inactive but not deferred:
        # the loop activates it when it has something to read. Offering it here
        # would promise a capability with nothing to point it at.
        candidates = [
            tool
            for tool in (self._registry.get(n) for n in self._registry.inactive_names())
            if "meta" not in tool.tags
        ]
        matches: list[Tool] = []
        for tool in candidates:
            haystack = " ".join([tool.name, tool.description, " ".join(tool.tags)]).lower()
            if not words or any(w in haystack for w in words):
                matches.append(tool)
        if not matches:
            available = ", ".join(t.name for t in candidates) or "none"
            return f"no deferred tools matched '{query}' (still inactive: {available})"
        self._registry.activate([t.name for t in matches])
        lines = [f"activated {len(matches)} tool(s):"]
        lines += [f"- {t.name}: {t.description}" for t in matches]
        return "\n".join(lines)


def build_registry(
    spec: HarnessSpec,
    base_dir: str | Path,
    *,
    run_boundary: RunBoundary | None = None,
) -> ToolRegistry:
    """Instantiate catalog tools and import code-hook tools from a spec."""
    from hiveloom.tools import builtin  # local import to avoid cycles

    base = Path(base_dir)
    if base.is_file():
        base = base.parent
    # So file_read/file_write can refuse the configured trace directory too,
    # not just the .hiveloom/.env* coverage they get regardless — the same
    # protection the evolver's code-change containment gets when it has a
    # spec loaded.
    trace_dir = (
        run_boundary.trace_dir_relative
        if run_boundary is not None
        else trace_dir_relative_to(base, spec.logging.trace_dir)
    )
    # The absolute form too: `shell` masks it from the processes it spawns,
    # and a trace directory outside the harness still has to be masked even
    # though it has no harness-relative path to refuse.
    trace_root = (
        run_boundary.trace_dir
        if run_boundary is not None
        else resolve_trace_dir(base, spec.logging.trace_dir)
    )
    private_paths = (
        run_boundary.private_paths()
        if run_boundary is not None
        else runtime_private_paths(base, spec)
    )

    tool_workdir = run_boundary.effective_workdir if run_boundary is not None else base
    registry = ToolRegistry()
    has_deferred = False
    for tool_ref in spec.tools:
        active = not bool(tool_ref.deferred)
        has_deferred = has_deferred or not active
        if isinstance(tool_ref, BuiltinToolRef):
            tool = builtin.make_builtin_tool(
                tool_ref,
                tool_workdir,
                trace_dir=trace_dir,
                skills=spec.skills,
                confinement=spec.confinement,
                trace_root=trace_root,
                private_paths=private_paths,
                run_boundary=run_boundary,
            )
            registry.register(tool, active=active)
        elif isinstance(tool_ref, CodeToolRef):
            if tool_ref.confined:
                registry.register(
                    ConfinedFunctionTool(
                        code_ref=tool_ref.code,
                        base_dir=base,
                        description_override=tool_ref.description,
                        confinement=spec.confinement,
                        private_paths=private_paths,
                        workdir=tool_workdir,
                    ),
                    active=active,
                )
            else:
                func = import_hook(tool_ref.code, base)
                meta = getattr(func, "__hiveloom_tool__", {})
                registry.register(
                    FunctionTool(
                        func,
                        name=func.__name__,
                        description=tool_ref.description or meta.get("description", ""),
                        tags=list(meta.get("tags", [])),
                        guidelines=meta.get("guidelines", ""),
                    ),
                    active=active,
                )

    if spec.mcp_servers:
        from hiveloom.tools.mcp import McpBridge, connect_mcp_server  # local import to avoid cycles

        bridge = McpBridge()
        registry.add_closer(bridge.close)
        try:
            for server_ref in spec.mcp_servers:
                active = not server_ref.deferred
                has_deferred = has_deferred or not active
                for adapter in connect_mcp_server(server_ref, base, bridge):
                    registry.register(adapter, active=active)
        except Exception:
            # A later server failing to connect must not leak an earlier
            # server's already-open session/subprocess or portal thread.
            registry.close()
            raise

    if has_deferred:
        registry.register(SearchToolsTool(registry))
    if spec.context.tool_results.max_inline_bytes:
        # Registered *after* the deferred check and inactive: these are runtime
        # machinery, not spec-deferred tools, so they must neither pull in
        # search_tools nor be findable by it. The agent loop binds them to the
        # run's store and activates them on the first spill — a harness that
        # never spills never pays for them in its tool payload.
        from hiveloom.runtime.context.spill import spill_tools  # local import to avoid cycles

        for tool in spill_tools(transforms=spec.context.tool_results.transforms):
            registry.register(tool, active=False)
    if spec.playbooks:
        registry.register(
            SwitchPlaybookTool([(p.name, p.description) for p in spec.playbooks])
        )
    memory = spec.memory
    if memory.enabled and memory.selection == "relevant" and memory.entries:
        # With relevance selection a run sees only part of the store; this is
        # the read-only way back to the rest. Runtime machinery like the spill
        # readers, so it is registered here rather than declared in `tools`.
        from hiveloom.runtime.context.memory_select import SearchMemoryTool  # avoid cycles

        registry.register(SearchMemoryTool(memory))
    return registry
