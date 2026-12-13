"""The synchronous agent loop engine.

The loop's *strategy* is a pluggable :class:`~hiveloom.loop.policies.LoopPolicy`
(``react``/``plan_then_act``/``sequential_steps``/``best_of_n`` builtin, more
via extensions). The loop drives guardrail hooks, the lifecycle event bus, the
tool registry, context assembly, and the verify step, emitting a trace event at
every step. Designed so an
async version is possible later.

Guardrails and event hooks compose: guardrails are the frozen safety layer
(Allow/Block/Halt), hooks are the extensible middleware layer (block/patch
tool calls, patch results, transform context). Guardrails always run first.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from hiveloom import confine, delegation, ext
from hiveloom.context import spill
from hiveloom.context.manager import ContextManager
from hiveloom.context.notes import (
    FALLBACK_MAX_NOTE_BYTES as FALLBACK_NOTE_BYTES,
)
from hiveloom.context.notes import NOTES_TOOL, NotesStore, NotesTool
from hiveloom.context.spill import SpillError, SpillStore
from hiveloom.delegation import DelegationRecord, PeerCandidate
from hiveloom.egress import EgressFilter
from hiveloom.egress import policy_name as egress_policy_name
from hiveloom.events import EventBus
from hiveloom.execution import (
    ModelCallIdentity,
    RunExecutionEnvelope,
    StepExecutionRecord,
    VerificationSummary,
    execution_fingerprint,
)
from hiveloom.guardrails.base import Guardrail, RunState
from hiveloom.guardrails.builtin import MaxCostGuardrail
from hiveloom.logging.trace import TraceWriter, harness_snapshot, payload_hash
from hiveloom.loop.control import RunControl, TurnStopped, current_stream
from hiveloom.loop.policies import LoopPolicy, StepPolicyHalt, build_policy
from hiveloom.models.provider import (
    BudgetHalt,
    ContextOverflowError,
    ModelConfig,
    ModelProvider,
    ModelResponse,
    ProviderError,
    ProviderUnreachable,
    Usage,
    complete_attempt,
)
from hiveloom.models.router import ModelRouter, portable_messages
from hiveloom.playbooks import PlaybookManager
from hiveloom.private import RunBoundary
from hiveloom.spec.schema import ContextConfig, HarnessSpec
from hiveloom.tools.builtin import PROPOSE_MEMORY_TOOL, ProposeMemoryTool
from hiveloom.tools.registry import SearchToolsTool, ToolError, ToolRegistry, ToolResult
from hiveloom.verify.base import (
    ToolEvidenceRecord,
    VerdictResult,
    VerificationContext,
    Verifier,
    invoke_verifier,
)

# Builtins whose ``path`` argument the compaction summary indexes (see
# ``ContextManager.note_file_access``), with the verb the index shows.
_FILE_TOOLS = {"file_read": "read", "file_write": "written"}
_EVIDENCE_RECORD_LIMIT = 2_000
_EVIDENCE_STRING_LIMIT = 4_000
_EVIDENCE_LIST_LIMIT = 2_000
_EVIDENCE_DICT_LIMIT = 500
_EVIDENCE_DEPTH_LIMIT = 20


def _bound_evidence(value: Any, depth: int = 0) -> tuple[Any, bool]:
    """Bound verifier evidence while preserving JSON structure and scalar IDs."""
    if depth >= _EVIDENCE_DEPTH_LIMIT:
        return "[TRUNCATED: depth limit]", True
    if isinstance(value, str):
        if len(value) <= _EVIDENCE_STRING_LIMIT:
            return value, False
        return value[:_EVIDENCE_STRING_LIMIT] + "[TRUNCATED]", True
    if isinstance(value, dict):
        bounded: dict[str, Any] = {}
        truncated = len(value) > _EVIDENCE_DICT_LIMIT
        for key, item in list(value.items())[:_EVIDENCE_DICT_LIMIT]:
            bounded_item, child_truncated = _bound_evidence(item, depth + 1)
            bounded[str(key)] = bounded_item
            truncated = truncated or child_truncated
        return bounded, truncated
    if isinstance(value, (list, tuple)):
        bounded_items = []
        truncated = len(value) > _EVIDENCE_LIST_LIMIT
        for item in list(value)[:_EVIDENCE_LIST_LIMIT]:
            bounded_item, child_truncated = _bound_evidence(item, depth + 1)
            bounded_items.append(bounded_item)
            truncated = truncated or child_truncated
        return bounded_items, truncated
    if value is None or isinstance(value, (bool, int, float)):
        return value, False
    return str(value)[:_EVIDENCE_STRING_LIMIT], True


class RunResult(BaseModel):
    """The outcome of a harness run."""

    # success | verify_failed | guardrail_halt | step_failed | max_turns
    # truncated | stopped | error
    status: str
    output: str = ""
    # Why a run ended as "error", as a kind a runner can branch on without
    # reading `reason`: provider_unreachable | provider_error |
    # context_overflow | policy (a policy hook failed on its own, at run
    # start or around a model turn) | tool_abort | unknown. A delegated run
    # adopts the peer's kind with its status. Empty for every other status.
    failure_kind: str = ""
    turns: int = 0
    # Compaction's summarization calls: paid for and journaled like any model
    # call, but not turns, so they never spend ``loop.max_turns``.
    compaction_calls: int = 0
    cost_usd: float = 0.0
    duration_seconds: float = 0.0
    run_id: str = ""
    trace_path: str = ""
    verdicts: list[VerdictResult] = Field(default_factory=list)
    reason: str = ""
    # Run-start advisories that did not stop the run (a budget left at its default).
    warnings: list[str] = Field(default_factory=list)
    # Structured tool side-products in dispatch order: {"kind", "data", "tool"}.
    # Populated even on a failed run — a turn that proposed something before
    # hitting max_turns still produced it.
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    # One bounded public receipt per provider call. Opaque provider metadata
    # stays on ModelResponse and in the redacted journal, never in this result.
    provider_calls: list[dict[str, Any]] = Field(default_factory=list)
    # Run-only model/provider choices. ``requested`` retains explicit CLI/SDK
    # overrides; ``resolved`` is the validated config that the router used.
    runtime_config: dict[str, Any] = Field(default_factory=dict)
    execution: RunExecutionEnvelope | None = None
    steps: list[StepExecutionRecord] = Field(default_factory=list)
    # Peer harnesses this run actually handed work to, in order. `cost_usd`
    # above INCLUDES what they spent — the parent's budget is the user's total
    # budget — and `delegated_cost_usd` is that share, so the split is visible.
    delegations: list[DelegationRecord] = Field(default_factory=list)
    # Peers that fit but were not used automatically: who they are, how they
    # measure, and why. This is what lets a run tell the user "ask X instead".
    referrals: list[dict[str, Any]] = Field(default_factory=list)
    delegated_cost_usd: float = 0.0

    def artifacts_of(self, kind: str) -> list[Any]:
        """The ``data`` payloads of every artifact of one kind, in order."""
        return [a["data"] for a in self.artifacts if a.get("kind") == kind]


def _failure_kind(exc: BaseException) -> str:
    """The kind of an exception that ended a run, by type, never by message."""
    if isinstance(exc, ContextOverflowError):
        return "context_overflow"
    if isinstance(exc, ProviderUnreachable):
        return "provider_unreachable"
    if isinstance(exc, ProviderError):
        return "provider_error"
    return "unknown"


class GuardrailHalt(RuntimeError):
    """Internal signal used when a model-call guardrail prevents a request."""


class ToolAbort(RuntimeError):
    """Internal signal used when ``loop.on_tool_error`` is ``abort``."""


def _blocked_result(call: Any, reason: str) -> dict[str, Any]:
    return {"tool_use_id": call.id, "content": f"blocked: {reason}", "is_error": True}


def _terminate_output(dispatched: list[Any], results: list[dict[str, Any]]) -> str | None:
    """The batch terminates only when every finalized result asked to."""
    if dispatched and len(dispatched) == len(results) and all(r.terminate for r in dispatched):
        return dispatched[-1].content
    return None


# How many consecutive turns may hit the output ceiling without producing an
# answer or a tool call before the run stops. One is a long thought; a third in
# a row means the budget cannot fit this model's answer and more turns will not
# change that.
_MAX_TRUNCATED_TURNS = 2


class AgentLoop:
    """Runs a harness to completion and returns a :class:`RunResult`."""

    def __init__(
        self,
        spec: HarnessSpec,
        base_dir: str | Path,
        provider: ModelProvider,
        registry: ToolRegistry,
        guardrails: list[Guardrail],
        verifiers: list[Verifier],
        context: ContextManager,
        trace: TraceWriter,
        run_input: str,
        run_id: str,
        events: EventBus | None = None,
        policy: LoopPolicy | None = None,
        history: list[dict[str, Any]] | None = None,
        context_values: dict[str, Any] | None = None,
        playbooks: PlaybookManager | None = None,
        control: RunControl | None = None,
        router: ModelRouter | None = None,
        resume: bool = False,
        lineage: dict[str, Any] | None = None,
        harness_version_hash: str = "",
        runtime_version: str = "",
        runtime_config: dict[str, Any] | None = None,
        hive_path: str | Path | None = None,
        run_boundary: RunBoundary | None = None,
        approve_network: Callable[[str], bool] | None = None,
    ):
        self._spec = spec
        self._base = Path(base_dir)
        self._provider = provider
        self._registry = registry
        self._initial_active_tools = set(registry.active_names())
        self._guardrails = guardrails
        self._verifiers = verifiers
        self._context = context
        self._trace = trace
        self._run_input = run_input
        self._run_id = run_id
        self._history = list(history or [])
        # A resumed fork seeds a folded conversation that already ends where
        # the parent run was, so there is no new task statement to append.
        self._resume = resume
        self._lineage = lineage
        self._harness_version_hash = harness_version_hash
        self._runtime_version = runtime_version
        self._runtime_config = runtime_config or {
            "requested": {"model": None, "provider": None},
            "resolved": {"model": spec.model.id, "provider": spec.model.provider},
        }
        self._started_at = ""
        # Kept by reference, not copied: a tool may accumulate run-scoped state
        # in it across calls, and the caller reads it back after the run.
        self._context_values = context_values if context_values is not None else {}
        self._playbooks = playbooks
        if playbooks is not None:
            self._context.set_playbooks(playbooks)
            switch_tool = registry.get("switch_playbook")
            if switch_tool is not None:
                switch_tool.bind(self._handle_switch_playbook)
        self._events = events if events is not None else EventBus(trace=trace)
        self._pending_output: str | None = None
        # The reason the newest output was blocked by an output guardrail, so a
        # run that exhausts its turns can say why without returning that output.
        self._last_output_block: str | None = None
        self._policy = policy if policy is not None else build_policy(
            spec.loop.policy, {"steps": spec.loop.steps, "attempts": spec.loop.attempts}
        )
        self._router = router if router is not None else ModelRouter.create(
            self._base,
            ModelConfig(
                id=spec.model.id,
                max_tokens=spec.model.max_tokens,
                temperature=spec.model.temperature,
                provider=spec.model.provider,
                params=spec.model.params,
                reasoning=spec.model.reasoning,
            ),
            provider,
        )
        self._control = control
        # Where this run's evidence will land, so a tool that reads run history
        # (``recall_runs``) reads the same Hive the run will be ingested into
        # rather than whatever the ambient default happens to be.
        self._hive_path = hive_path
        self._run_boundary = run_boundary or RunBoundary.resolve(
            self._base, spec, hive_path=hive_path
        )
        self._approve_network = approve_network
        self._network_decisions: dict[str, bool] = {}
        # The egress filter is built once: its patterns come from the spec, and
        # `logging.redact` feeds it too, so a pattern scrubbed from the journal
        # is also scrubbed from the provider request rather than only from the
        # record of it.
        self._egress = EgressFilter(spec.egress, spec.logging.redact)
        self._state = RunState(tool_names=set(registry.names()))
        self._provider_calls: list[dict[str, Any]] = []
        self._warnings: list[str] = []
        # Delegation bookkeeping. `depth`/`chain` come from the lineage this
        # run was started with, so an inherited chain is what depth and cycle
        # refusals are judged against — not something this run can restate.
        self._delegation = spec.delegation
        self._delegation_depth = int((lineage or {}).get("depth") or 0)
        self._delegation_chain = list((lineage or {}).get("chain") or [])
        self._delegations: list[DelegationRecord] = []
        self._referrals: list[dict[str, Any]] = []
        self._referred: set[str] = set()
        self._candidate_cache: list[PeerCandidate] | None = None
        self._verify_fail_delegated = False
        self._usage = Usage()
        self._verification_attempts = 0
        self._tool_evidence: list[ToolEvidenceRecord] = []
        self._tool_evidence_truncated = False
        self._context.set_compaction_model_call(self._compaction_model_turn)
        # Oversized tool results go to run-private storage beside the journal,
        # readable only through the handle quoted in their preview. Redaction
        # is applied on the way in, so a spilled object carries exactly what
        # the journal would have carried.
        self._spill: SpillStore | None = None
        if spec.context.tool_results.max_inline_bytes:
            self._spill = SpillStore(
                self._run_boundary.spill_dir,
                run_id=run_id,
                config=spec.context.tool_results,
                redact=trace.redact_text,
            )
            self._spill.set_on_derived(self._journal_derived_object)
            for name in spill.TOOL_NAMES:
                tool = registry.get(name)
                if tool is not None:
                    tool.bind(self._spill)
        # `notes` is opt-in and spec-declared, so it is built by the registry
        # and bound here: the loop owns the run directory it writes into, the
        # redaction applied on the way in, and the journal that records it.
        self._notes: NotesStore | None = None
        notes_tool = registry.get(NOTES_TOOL)
        if isinstance(notes_tool, NotesTool):
            inline_budget = spec.context.tool_results.max_inline_bytes
            self._notes = NotesStore(
                self._run_boundary.spill_dir,
                run_id=run_id,
                max_notes=notes_tool.max_notes,
                max_note_bytes=notes_tool.max_note_bytes or inline_budget or FALLBACK_NOTE_BYTES,
                max_read_bytes=inline_budget or FALLBACK_NOTE_BYTES,
                redact=trace.redact_text,
                journal=self._trace.emit,
            )
            notes_tool.bind(self._notes)
            # A callable, not a snapshot: the index has to reflect what the
            # model has written by *this* turn, and it is re-rendered on every
            # assembly like the playbook fragment.
            self._context.set_notes_index(self._notes.index_text)
        # `propose_memory` is opt-in too, and is bound here rather than built
        # with what it needs: the running spec (whose memory budgets bound a
        # proposal, and whose identity scopes it), this run's redaction, and
        # its journal all belong to the loop, and none of them may come from a
        # tool argument.
        propose_memory = registry.get(PROPOSE_MEMORY_TOOL)
        if isinstance(propose_memory, ProposeMemoryTool):
            propose_memory.bind(spec, redact=trace.redact_text, journal=self._trace.emit)

    # ------------------------------------------------------------------ #
    # Public surface for policies and hooks
    # ------------------------------------------------------------------ #
    @property
    def context(self) -> ContextManager:
        return self._context

    @property
    def state(self) -> RunState:
        return self._state

    def set_step_tools(self, names: list[str] | None) -> None:
        """Apply one structured step's tool subset without activating deferred tools."""
        if names is None:
            return
        self._registry.set_active(
            [name for name in names if name in self._initial_active_tools]
        )

    def emit_step_event(self, event: str, **payload: Any) -> None:
        """Emit a policy-owned step event through the run's trace."""
        self._trace.emit(event, **payload)

    @property
    def pending_output(self) -> str | None:
        """The answer a terminating tool produced, while the policy may refuse it.

        Set immediately before ``wants_continue_after_tools`` and read only
        there. A tool that ends the run carries the answer in its result, not
        in the model's text, so a policy handed only the ``ModelResponse``
        would see an empty completion and treat a finished attempt as nothing.
        """
        return self._pending_output

    # ------------------------------------------------------------------ #
    def run(self) -> RunResult:
        try:
            return self._run()
        except TurnStopped as exc:
            return self._finish("stopped", reason=str(exc))
        except BudgetHalt as exc:
            return self._finish("guardrail_halt", reason=str(exc))

    def _run(self) -> RunResult:
        loop = self._spec.loop
        started = self._trace.emit(
            "run_started",
            input=self._run_input,
            policy=loop.policy,
            model=self._router.config.id,
            provider=self._router.config.provider,
            schema_version=self._spec.schema_version,
            hiveloom_version=self._runtime_version,
            runtime_config=self._runtime_config,
            history_turns=len(self._history),
            resumed=self._resume,
            # Where this run came from, when it is a fork: the parent run and
            # the exact journal point it re-entered. This is what lets the Hive
            # compare a fork against its parent on the prefix they share.
            **({"lineage": self._lineage} if self._lineage else {}),
            # What produced this run, not just its 12-hex fingerprint: the
            # dumped spec plus a manifest of every local behavioural file. A
            # journal that only names a version hash cannot be forked without
            # the original folder, and cannot prove the folder never moved.
            harness=harness_snapshot(
                self._spec,
                self._base,
                include_files=self._spec.logging.snapshot_files,
            ),
            # What the machine could actually enforce, not what the spec asked
            # for. A journal that records `mode: auto` says nothing about
            # whether a sandbox existed; this says which one ran, and whether
            # the run's private state was really hidden from what it spawned.
            # Facts only — no absolute paths: a journal is shareable, and the
            # layout of the machine that produced it is not part of the run.
            confinement={
                **confine.describe(self._spec.confinement),
                "private_paths": len(
                    self._run_boundary.private_paths()
                ),
            },
            egress={
                "policy": egress_policy_name(
                    self._spec.egress, self._spec.logging.redact
                ),
                "active": self._egress.enabled,
                "detect_credentials": self._spec.egress.detect_credentials,
            },
            prompt_injection_boundary=confine.risk_facts(
                self._spec, provider_egress_active=self._egress.enabled
            ),
        )
        self._started_at = started.timestamp
        self._events.emit(
            "run_started",
            {
                "input": self._run_input,
                "policy": loop.policy,
                "model": self._router.config.id,
                "history": self._history,
            },
        )

        self._flag_default_context_budget()

        halt = self._guardrail_halt(lambda g: g.before_run(self._state))
        if halt is not None:
            return self._finish("guardrail_halt", reason=halt)

        self._enter_initial_playbook()

        # Prior turns first, so the current input stays the newest message —
        # policies and compaction both rely on that position.
        if self._spill is not None and self._lineage:
            # A resumed fork re-enters a thread that quotes its parent's
            # handles, and `hiveloom fork` copied those objects in. Authority
            # comes from the fork record — written from the parent's *verified*
            # journal — and never from the seeded transcript, which is
            # model-visible text: quoting a handle must not be what grants
            # access to the object behind it.
            inherited = self._spill.inherit(
                self._lineage.get("spill_manifest")
                or self._lineage.get("spill_handles")
                or [],
                self._spill.inherited_dir,
            )
            if inherited:
                self._registry.activate(list(spill.TOOL_NAMES))
                self._trace.emit("spill_inherited", handles=inherited)
        if self._notes is not None and self._lineage:
            # Same rule for notes: `hiveloom fork` copied the notes the
            # parent's verified journal says it wrote, and the manifest in
            # fork.yaml — not the seeded transcript — is what authorizes them.
            manifest = self._lineage.get("notes_manifest") or []
            carried = self._notes.inherit(manifest, self._notes.inherited_dir)
            # A grant narrower than the record — a copy gone or changed on
            # disk, a manifest past `max_notes` — is said, not swallowed: the
            # resumed run would otherwise just lack notes its lineage claims.
            missing = [
                str(item.get("name", ""))
                for item in manifest
                if isinstance(item, dict) and str(item.get("name", "")) not in carried
            ]
            if carried or missing:
                self._trace.emit(
                    "notes_inherited",
                    names=carried,
                    # Content included, as `note_written` does, so a fork of
                    # this fork can rebuild these from its own journal.
                    notes=self._notes.carried(carried),
                    **({"missing": missing} if missing else {}),
                )
        self._context.seed_history(self._history)
        # Relevance-selected memory is chosen from the task before the first
        # call and journaled, so the signal locator can contrast runs that were
        # shown a lesson with runs that were not. Deterministic, so a resumed
        # run rebuilds the same selection from the same input.
        selection = self._context.select_memory(self._run_input)
        if selection is not None:
            ids, scores = selection
            self._trace.emit(
                "memory_selected",
                ids=ids,
                scores=scores,
                stored=len(self._spec.memory.entries),
            )
        if not self._resume:
            self._context.add_user(self._run_input)
        self._setup_delegation_tools()
        if self._delegation_mode("on_start"):
            try:
                delegated = self._delegate_whole_task(mode="on_start")
            except GuardrailHalt as exc:
                return self._finish("guardrail_halt", reason=str(exc))
            if delegated is not None:
                return delegated
        try:
            self._policy.on_run_start(self)
        except StepPolicyHalt as exc:
            return self._finish("step_failed", reason=str(exc))
        except GuardrailHalt as exc:
            return self._finish("guardrail_halt", reason=str(exc))
        except Exception as exc:  # noqa: BLE001 - surface as an error run, not a crash
            # A policy's own model call fails like the main loop's would; only
            # a failure nothing else classifies is the policy's.
            kind = _failure_kind(exc)
            return self._finish(
                "error",
                reason=f"policy failed: {type(exc).__name__}: {exc}",
                failure_kind="policy" if kind == "unknown" else kind,
            )

        retries = 0
        last_verdicts: list[VerdictResult] = []
        while self._state.turns < loop.max_turns:
            # Turn boundary: the one point where outside control is consumed.
            # The state is coherent here — no model call or tool in flight.
            if self._control is not None:
                if self._control.stop_requested():
                    return self._finish(
                        "stopped",
                        output=self._state.output or "",
                        reason=self._control.stop_reason,
                    )
                for steer in self._control.drain_messages():
                    self._trace.emit("user_steer", content=steer)
                    self._context.add_user(
                        "[Operator message received while you were working — "
                        f"take it into account from here on]\n{steer}"
                    )
                for request in self._control.drain_model_switches():
                    self._switch_model(**request)
                for request in self._control.drain_playbook_switches():
                    self._switch_playbook_from_operator(**request)
            truncation_exhausted = False
            policy_incomplete = False
            in_policy_hook = True
            try:
                self._policy.before_model_turn(self)
                in_policy_hook = False
                response = self.model_turn()
                in_policy_hook = True
                self._policy.after_model_turn(self, response)
            except StepPolicyHalt as exc:
                return self._finish("step_failed", reason=str(exc))
            except GuardrailHalt as exc:
                return self._finish("guardrail_halt", reason=str(exc))
            except Exception as exc:  # noqa: BLE001 - surface as an error run, not a crash
                kind = _failure_kind(exc)
                if kind == "unknown" and in_policy_hook:
                    kind = "policy"
                return self._finish(
                    "error", reason=f"{type(exc).__name__}: {exc}", failure_kind=kind
                )

            self._context.add_assistant(self.assistant_blocks(response))

            if response.tool_calls:
                try:
                    halt, terminate_output = self._dispatch_tools(response)
                except StepPolicyHalt as exc:
                    return self._finish("step_failed", reason=str(exc))
                except ToolAbort as exc:
                    return self._finish("error", reason=str(exc), failure_kind="tool_abort")
                if halt is not None:
                    return self._finish("guardrail_halt", reason=halt)
                self._state.tool_turns += 1
                # A turn that reached a tool is productive: the truncation
                # streak is about turns that produce nothing at all.
                self._state.truncated_turns = 0
                if terminate_output is None:
                    nudge = self._policy.after_tool_turn(self, response)
                    if nudge is not None:
                        self._context.add_user(nudge)
                        self._state.policy_nudges += 1
                    continue
                self._pending_output = terminate_output
                nudge = self._policy.wants_continue_after_tools(self, response)
                if nudge is not None:
                    self._context.add_user(nudge)
                    self._state.policy_nudges += 1
                    continue
                # Every tool result in the batch asked to terminate: treat the
                # last result as the final output, skipping a model turn.
                output = terminate_output
            elif response.stop_reason == "max_tokens":
                # A turn cut off at the ceiling is not a completion signal. A
                # reasoning model can spend a whole budget thinking and emit no
                # answer and no tool call; treating that partial text as the
                # final output scores a thought as if it were a result. Feed
                # the truncation back instead — the same failure-as-feedback
                # rule the tool path already applies (see _dispatch_tools).
                self._state.truncated_turns += 1
                self._trace.emit(
                    "turn_truncated",
                    consecutive=self._state.truncated_turns,
                    text_chars=len(response.text or ""),
                    output_tokens=response.usage.output_tokens,
                )
                # Escalation only means something while a turn remains to act on
                # it. Out of turns — a one-turn harness, a loop at its limit, or
                # a model truncating every time — feeding back would discard
                # what the model *did* produce in favour of nothing. Hand the
                # partial text on and let the verifiers rule on it: an answer
                # that parses beats a withheld one, and the run status still
                # records why the turn ended.
                truncation_exhausted = (
                    self._state.truncated_turns > _MAX_TRUNCATED_TURNS
                    or self._state.turns >= loop.max_turns
                )
                if not truncation_exhausted and self._state.turns < loop.max_turns:
                    self._context.add_user(self._truncation_feedback())
                    continue
                output = response.text
                # Salvaging a partial answer cannot bypass required phases/tools.
                policy_incomplete = self._policy.wants_continue(self, response) is not None
            else:
                self._state.truncated_turns = 0
                nudge = self._policy.wants_continue(self, response)
                if nudge is not None:
                    self._context.add_user(nudge)
                    self._state.policy_nudges += 1
                    continue
                # No tool calls -> the model is signalling completion.
                output = response.text

            output = self._policy.select_output(self, output)
            output = self._transform_output(output)

            # Output guardrails run before the output is recorded as the run's
            # answer: a blocked output must never become what a stopped or
            # turn-exhausted run hands back to its caller.
            block = self._on_output(output)
            if block is not None:
                if block.startswith("HALT:"):
                    return self._finish("guardrail_halt", reason=block[5:])
                self._last_output_block = block
                self._context.add_user(
                    f"Your output was blocked ({block}). Produce a compliant result."
                )
                continue
            self._last_output_block = None
            self._state.output = output

            if loop.require_verification:
                verdicts = self._verify(output)
                last_verdicts = verdicts
                if (
                    all(v.passed for v in verdicts)
                    and not policy_incomplete
                    and (not truncation_exhausted or verdicts)
                ):
                    return self._finish("success", output=output, verdicts=verdicts)
                if (
                    not truncation_exhausted
                    and self._spec.verify.on_fail.action == "retry_with_feedback"
                    and retries < self._spec.verify.on_fail.max_retries
                ):
                    retries += 1
                    self._state.verify_retries += 1
                    feedback = "\n".join(v.feedback for v in verdicts if not v.passed)
                    self._context.add_user(
                        f"Verification failed:\n{feedback}\nRevise your answer and try again."
                    )
                    continue
                escalated = self._escalate_on_verify_fail()
                if escalated is not None:
                    return escalated
                if truncation_exhausted:
                    return self._finish(
                        "truncated",
                        output=output,
                        verdicts=verdicts,
                        reason=(
                            self._truncation_reason() + "; loop policy requires further work"
                            if policy_incomplete else self._truncation_reason(verified=False)
                        ),
                    )
                return self._finish("verify_failed", output=output, verdicts=verdicts)

            if truncation_exhausted:
                # Nothing verified this output, and the loop ended on the
                # pathology rather than on the model finishing. Say so.
                return self._finish(
                    "truncated", output=output, reason=self._truncation_reason()
                )
            return self._finish("success", output=output)

        return self._finish(
            "max_turns",
            output=self._policy.fallback_output(self, self._state.output or ""),
            verdicts=last_verdicts,
            reason=(
                f"last output blocked: {self._last_output_block}"
                if self._last_output_block
                else ""
            ),
        )

    def _flag_default_context_budget(self) -> None:
        """Say so when the input budget is the schema default and the model has more.

        The default suits a small model; left in place on a 128K or 200K window
        it compacts every few turns for no reason. The models.yaml entry knows
        the window, so the run can tell the difference between a budget someone
        chose and one nobody looked at.
        """
        budget = self._spec.context.max_input_tokens
        if budget != ContextConfig.model_fields["max_input_tokens"].default:
            return
        model = self._router.config.id
        info = ext.model_info(model)
        window = info.context_window if info is not None else None
        if window is None or window <= budget:
            return
        self._trace.emit(
            "context_budget_default", model=model, max_input_tokens=budget, context_window=window
        )
        self._warnings.append(
            f"context.max_input_tokens is the default {budget} while {model} declares a "
            f"{window}-token context window; set it on purpose "
            "(hiveloom set context.max_input_tokens <n>)"
        )

    # ------------------------------------------------------------------ #
    # Model routing
    # ------------------------------------------------------------------ #
    def _switch_model(
        self,
        *,
        model: str | None = None,
        provider: str | None = None,
        reason: str = "",
        source: str = "operator",
    ) -> bool:
        """Move the executing model. Returns True if anything actually changed.

        Called at a turn boundary only — the same discipline as stop and steer,
        for the same reason: no model call and no tool is in flight, so the
        conversation is in a state another model can be handed.
        """
        previous = self._router.config
        try:
            switch = self._router.switch(
                model=model,
                provider=provider,
                turn=self._state.turns,
                reason=reason,
            )
        except Exception as exc:  # noqa: BLE001 - a bad target must not kill the run
            self._trace.emit(
                "model_swap_failed",
                requested_model=model,
                requested_provider=provider,
                source=source,
                error=f"{type(exc).__name__}: {exc}",
            )
            return False
        if switch is None:
            return False

        # Prior turns may carry blocks only the previous model can validate.
        # Strip them here, once, rather than hoping every provider ignores
        # what it does not recognise.
        dropped = 0
        if switch.provider != previous.provider or switch.model != previous.id:
            self._context.messages, dropped = portable_messages(self._context.messages)

        self._trace.emit(
            "model_swap",
            **{"from": f"{previous.provider}:{previous.id}"},
            to=switch.key,
            turn=switch.turn,
            reason=reason,
            source=source,
            blocks_dropped=dropped,
        )
        return True

    # ------------------------------------------------------------------ #
    def model_turn(self, *, phase: str = "act") -> ModelResponse:
        if self._spill is not None and self._spill.handles:
            # A playbook's tool subset replaces the active set outright, which
            # would strand handles the context still quotes. Re-asserting here
            # covers every path that narrows tools mid-run.
            self._registry.activate(list(spill.TOOL_NAMES))
        system, messages = self._context.assemble()
        tools = self._registry.anthropic_payload()
        try:
            return self._complete_model_call(system, messages, tools, phase)
        except ContextOverflowError as exc:
            # The provider's window overflowed even though the local estimate
            # fit. Compact hard once and retry the turn; a second overflow (or
            # nothing left to compact) surfaces as an error run.
            if not self._context.force_compact():
                raise
            self._trace.emit("context_overflow_recovery", phase=phase, error=str(exc))
            system, messages = self._context.assemble()
            return self._complete_model_call(system, messages, tools, phase)

    def _compaction_model_turn(
        self, system: str, messages: list[dict[str, Any]]
    ) -> ModelResponse:
        return self._complete_model_call(system, messages, [], "compaction")

    def _complete_model_call(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        phase: str,
    ) -> ModelResponse:
        # The last thing that happens before content leaves the machine. Every
        # provider call goes through here — act turns, compaction, playbook
        # gates — so there is one egress point rather than one per phase.
        system, messages, tools = self._screen_egress(system, messages, tools, phase)
        self._events.emit("before_model_call", {"turn": self._state.turns, "phase": phase})
        # Request middleware: patches apply to this request only, and run
        # before the final cost guardrail and wire journal are calculated.
        if self._events.has_handlers("before_provider_request"):
            for outcome in self._events.emit(
                "before_provider_request",
                {
                    "system": system,
                    "messages": messages,
                    "tools": tools,
                    "model": self._router.config.id,
                    "phase": phase,
                },
            ):
                patched = False
                if isinstance(outcome.get("system"), str):
                    system = outcome["system"]
                    patched = True
                if isinstance(outcome.get("messages"), list):
                    messages = outcome["messages"]
                    patched = True
                if isinstance(outcome.get("tools"), list):
                    tools = outcome["tools"]
                    patched = True
                if patched:
                    self._trace.emit(
                        "hook_triggered",
                        event="before_provider_request",
                        hook=outcome["_handler"],
                        action="patch_request",
                    )
        # Hooks are trusted harness code, but they can patch the exact wire
        # request after the first pass above. Screen again at the actual egress
        # point so no provider request can bypass the frozen policy. The first
        # pass remains intentional: it also keeps default credential matches
        # out of the model-call journal payload.
        system, messages, tools = self._screen_egress(system, messages, tools, phase)
        input_tokens = self._router.provider.count_tokens(
            system=system, messages=messages, tools=tools
        )
        config = self._router.config
        compaction_cap = self._spec.context.compaction.max_tokens
        if phase == "compaction" and compaction_cap is not None:
            config = config.model_copy(
                update={"max_tokens": min(config.max_tokens, compaction_cap)}
            )
        self._state.pending_cost_usd = self._router.provider.estimated_cost(
            Usage(input_tokens=input_tokens, output_tokens=config.max_tokens),
            self._router.config.id,
            self._router.config.provider,
        )
        halt = self._guardrail_halt(lambda g: g.before_model_call(self._state))
        if halt is not None:
            self._state.pending_cost_usd = 0.0
            raise GuardrailHalt(halt)
        if phase == "compaction":
            self._trace.emit(
                "model_call",
                turn=self._state.turns,
                phase=phase,
                num_messages=len(messages),
                inline=True,
                system=system,
                messages=messages,
            )
        else:
            system_hash = self._trace.emit_context_system(system)
            tools_hash = self._trace.emit_context_tools(tools)
            self._trace.emit(
                "model_call",
                turn=self._state.turns,
                phase=phase,
                num_messages=len(messages),
                context_head=self._trace.context_head,
                system_hash=system_hash,
                tools_hash=tools_hash,
                input_tokens=input_tokens,
                max_input_tokens=self._spec.context.max_input_tokens,
                # Checksums describe the post-hook, post-screen wire request.
                messages_hash=payload_hash(messages),
                request_hash=payload_hash(
                    {"system": system, "messages": messages, "tools": tools}
                ),
            )
        response = complete_attempt(
            self._router.provider,
            system=system,
            messages=messages,
            tools=tools,
            config=config,
        )
        self._state.model_calls += 1
        if phase == "compaction":
            self._state.compaction_calls += 1
        else:
            self._state.turns += 1
        self._usage = self._usage + response.usage
        estimated_cost = self._router.provider.estimated_cost(
            response.usage, self._router.config.id, self._router.config.provider
        )
        cost, cost_source = response.resolved_cost_usd(estimated_cost)
        self._state.cost_usd += cost
        self._state.pending_cost_usd = 0.0
        provider_call = {
            "turn": self._state.turns,
            "phase": phase,
            "provider": self._router.config.provider,
            "requested_model": self._router.config.id,
            "effective_model": response.model or None,
            "provider_request_id": response.provider_request_id or None,
            "stop_reason": response.stop_reason,
            # No text and no tool call: what a turn that spent its budget
            # reasoning looks like from outside. Reasoning the provider salvaged
            # into the text is still no answer.
            "output_empty": (
                not response.tool_calls
                and (response.text_is_reasoning or not response.text.strip())
            ),
            "reasoning_sent": response.reasoning_sent,
            "usage": response.usage.model_dump(),
            "cost_usd": cost,
            "cost_source": cost_source,
            "billed_cost": response.billed_cost,
            "billed_currency": response.billed_currency or None,
        }
        self._provider_calls.append(provider_call)
        self._events.emit(
            "after_provider_response",
            {
                "phase": phase,
                "model": self._router.config.id,
                "stop_reason": response.stop_reason,
                "usage": response.usage.model_dump(),
                "cost_usd": cost,
                "cost_source": cost_source,
                "effective_model": response.model or None,
                "provider_request_id": response.provider_request_id or None,
                "billed_cost": response.billed_cost,
                "billed_currency": response.billed_currency or None,
                "provider_metadata": response.provider_metadata,
            },
        )
        self._trace.emit(
            "model_response",
            turn=self._state.turns,
            phase=phase,
            text=response.text,
            stop_reason=response.stop_reason,
            tool_calls=[c.name for c in response.tool_calls],
            usage=response.usage.model_dump(),
            cost_usd=cost,
            cost_source=cost_source,
            effective_model=response.model or None,
            provider_request_id=response.provider_request_id or None,
            billed_cost=response.billed_cost,
            billed_currency=response.billed_currency or None,
            billed_cost_usd=response.billed_cost_usd,
            provider_metadata=response.provider_metadata,
            reasoning_sent=response.reasoning_sent,
        )
        self._events.emit(
            "after_model_response",
            {
                "turn": self._state.turns,
                "text": response.text,
                "stop_reason": response.stop_reason,
                "tool_calls": [c.name for c in response.tool_calls],
            },
        )
        halt = self._guardrail_halt(
            lambda g, resp=response: g.after_model_response(self._state, resp)
        )
        if halt is not None:
            raise GuardrailHalt(halt)
        return response

    def _screen_egress(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        phase: str,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        """Apply the egress policy to one outgoing request.

        Findings are journalled as pattern names and counts. The matched text
        is never recorded anywhere — a safeguard that logged what it caught
        would be the leak it exists to prevent.
        """
        if self._egress is None or not self._egress.enabled:
            return system, messages, tools
        verdict = self._egress.apply(system, messages, tools)
        if verdict.clean:
            return system, messages, tools
        if verdict.blocked:
            self._trace.emit(
                "provider_egress_blocked",
                phase=phase,
                patterns=verdict.findings,
                mode="block",
            )
            raise GuardrailHalt(
                "the request was blocked before it left the machine: it matched "
                f"{verdict.summary()} (egress.mode is 'block')"
            )
        self._trace.emit(
            "provider_egress_redacted",
            phase=phase,
            patterns=verdict.findings,
            mode="redact",
        )
        return verdict.system, verdict.messages, verdict.tools

    def _truncation_reason(self, *, verified: bool | None = None) -> str:
        tail = "; the last one's partial output did not verify" if verified is False else ""
        last = self._provider_calls[-1] if self._provider_calls else {}
        if last.get("stop_reason") == "max_tokens" and last.get("output_empty"):
            # Name the cause rather than the symptom: a validator downstream of
            # an empty answer would otherwise report only that nothing matched.
            reasoning = last["usage"].get("reasoning_tokens", 0)
            spent = f" ({reasoning} reasoning tokens)" if reasoning else ""
            return (
                f"the model's last turn hit model.max_tokens "
                f"({self._router.config.max_tokens}) with no answer{spent}: raise "
                f"model.max_tokens or set model.reasoning{tail}"
            )
        return (
            f"{self._state.truncated_turns} consecutive turns hit the "
            f"{self._router.config.max_tokens}-token output ceiling{tail}"
        )

    def _truncation_feedback(self) -> str:
        """What to tell a model that thought until it ran out of room.

        Escalates: the first message names the budget and asks for the shortest
        action that makes progress; a repeat says plainly that thinking longer
        is what is failing, because a model that is losing to its own verbosity
        will otherwise re-read the same instruction and do the same thing.
        """
        ceiling = self._router.config.max_tokens
        if self._state.truncated_turns == 1:
            return (
                f"Your last turn reached the {ceiling}-token output limit while still working, "
                "so it produced no answer and no tool call. What you wrote is above and still "
                "counts — do not restate it. Take the single smallest next action that makes "
                "progress from there: one tool call with your current best guess, however "
                "rough, or the final answer if you already have one."
            )
        return (
            f"Again cut off at {ceiling} tokens before producing anything "
            f"({self._state.truncated_turns} turns in a row). Thinking longer is what is "
            "failing here, not the problem being hard. Emit a tool call or the final answer "
            "as the very first thing in your next turn, before any explanation."
        )

    def _dispatch_tools(self, response: ModelResponse) -> tuple[str | None, str | None]:
        """Dispatch a turn's tool calls.

        Returns ``(halt_reason, terminate_output)``: a halt reason ends the run;
        ``terminate_output`` is set when every finalized result asked to
        terminate (its value is the last result's content).

        ``loop.tool_execution: parallel`` splits the per-call pipeline into
        phases: preflight (guardrails + hooks, source order), execute
        (concurrent), finalize (source order). Sequential mode keeps the
        original semantics — a halt during one call's finalize prevents later
        calls from executing at all.
        """
        if response.stop_reason == "max_tokens":
            # The response was cut off mid-emission, so the calls' argument
            # JSON is untrustworthy (typically missing fields). Executing them
            # would surface confusing errors — or worse, act on partial input.
            truncated = [
                {
                    "tool_use_id": call.id,
                    "content": (
                        f"Call to {call.name} not executed: your response hit the "
                        "max_tokens ceiling and the tool arguments arrived truncated. "
                        "Retry with a more compact call (shorter lists and texts, or "
                        "an aggregate form of the same request)."
                    ),
                    "is_error": True,
                }
                for call in response.tool_calls
            ]
            for call in response.tool_calls:
                self._trace.emit("tool_truncated", name=call.name, id=call.id)
            self._context.add_tool_results(truncated)
            return None, None
        if self._spec.loop.tool_execution == "parallel" and len(response.tool_calls) > 1:
            return self._dispatch_parallel(response)
        results: list[dict[str, Any]] = []
        dispatched: list[Any] = []
        for call in response.tool_calls:
            pre = self._preflight_call(call)
            if pre is not None:
                kind, reason = pre
                if kind == "halt":
                    return reason, None
                results.append(_blocked_result(call, reason))
                continue
            self._trace.emit(
                "tool_call", name=call.name, input=call.input, id=call.id,
                **({"arguments_error": call.arguments_error} if call.arguments_error else {}),
            )
            result = self._execute_call(call)
            halt = self._finalize_call(call, result)
            if halt is not None:
                return halt, None
            self._policy.after_tool_call(
                self, call.name, succeeded=not result.is_error
            )
            self._record_tool_evidence(call, result)
            dispatched.append(result)
            results.append(self._result_block(call, result))
        self._context.add_tool_results(results)
        return None, _terminate_output(dispatched, results)

    def _dispatch_parallel(self, response: ModelResponse) -> tuple[str | None, str | None]:
        plan: list[tuple[Any, str | None]] = []
        for call in response.tool_calls:
            pre = self._preflight_call(call)
            if pre is not None:
                kind, reason = pre
                if kind == "halt":
                    return reason, None
                plan.append((call, reason))
                continue
            self._trace.emit(
                "tool_call", name=call.name, input=call.input, id=call.id,
                **({"arguments_error": call.arguments_error} if call.arguments_error else {}),
            )
            plan.append((call, None))

        runnable = [(i, call) for i, (call, blocked) in enumerate(plan) if blocked is None]
        executed: dict[int, Any] = {}
        abort: ToolAbort | None = None
        if runnable:
            with ThreadPoolExecutor(max_workers=len(runnable)) as pool:
                futures = [
                    (i, pool.submit(copy_context().run, self._execute_call, call))
                    for i, call in runnable
                ]
                for i, future in futures:
                    try:
                        executed[i] = future.result()
                    except ToolAbort as exc:
                        # Keep draining so no worker outlives the batch; the
                        # first abort in source order is the one reported.
                        abort = abort if abort is not None else exc
        if abort is not None:
            raise abort

        results: list[dict[str, Any]] = []
        dispatched: list[Any] = []
        for i, (call, blocked) in enumerate(plan):
            if blocked is not None:
                results.append(_blocked_result(call, blocked))
                continue
            result = executed[i]
            halt = self._finalize_call(call, result)
            if halt is not None:
                return halt, None
            self._policy.after_tool_call(
                self, call.name, succeeded=not result.is_error
            )
            self._record_tool_evidence(call, result)
            dispatched.append(result)
            results.append(self._result_block(call, result))
        self._context.add_tool_results(results)
        return None, _terminate_output(dispatched, results)

    def _journal_derived_object(self, record: Any, source: str, op: str) -> None:
        """Record an object ``transform_result`` minted inside a tool call.

        Emitted as ``tool_spilled`` rather than an event of its own so the fork
        path — which reads minted handles off the verified journal — sees a
        derived object exactly as it sees a spilled one, and can carry it.
        """
        self._trace.emit(
            "tool_spilled",
            name=spill.TRANSFORM_TOOL,
            handle=record.handle,
            bytes=record.total_bytes,
            sha256=record.sha256,
            omitted_bytes=record.omitted_bytes,
            derived_from=source,
            op=op,
        )

    def _result_block(self, call: Any, result: Any) -> dict[str, Any]:
        """The context-facing form of a finalized result, spilled if oversized.

        Called *after* hooks and after-guardrails, so what gets stored is the
        accepted canonical result rather than a value something later rejected
        or rewrote. The journal keeps the whole result either way; this only
        decides how much of it the model carries.
        """
        content = result.content
        handle = ""
        if self._spill is not None and call.name not in spill.EXEMPT_TOOLS:
            record = self._spill.spill(tool=call.name, content=content)
            if record is not None:
                content = record.preview
                handle = record.handle
                # Deferred until now: the readers cost payload on every turn,
                # and until something is spilled there is nothing to read.
                self._registry.activate(list(spill.TOOL_NAMES))
                self._trace.emit(
                    "tool_spilled",
                    id=call.id,
                    name=call.name,
                    handle=record.handle,
                    bytes=record.total_bytes,
                    sha256=record.sha256,
                    omitted_bytes=record.omitted_bytes,
                )
        path = call.input.get("path")
        if call.name in _FILE_TOOLS and not result.is_error and isinstance(path, str) and path:
            self._context.note_file_access(path, _FILE_TOOLS[call.name], handle)
        return {"tool_use_id": call.id, "content": content, "is_error": result.is_error}

    def _preflight_call(self, call: Any) -> tuple[str, str] | None:
        """Guardrails then hooks for one call. ``("halt", r)``/``("block", r)``/None."""
        policy_block = self._policy.before_tool_call(self, call.name)
        if policy_block is not None:
            return "block", policy_block
        for guardrail in self._guardrails:
            decision = guardrail.before_tool_call(self._state, call)
            if decision.kind in ("halt", "block"):
                self._trace.emit(
                    "guardrail_triggered",
                    hook="before_tool_call",
                    guardrail=guardrail.name,
                    kind=decision.kind,
                    reason=decision.reason,
                )
                return decision.kind, decision.reason

        for outcome in self._events.emit(
            "before_tool_call",
            {
                "name": call.name,
                "input": call.input,
                "turn": self._state.turns,
                "cost_usd": self._state.cost_usd,
            },
        ):
            if outcome.get("block"):
                reason = str(outcome.get("reason", f"blocked by hook {outcome['_handler']}"))
                self._trace.emit(
                    "hook_triggered",
                    event="before_tool_call",
                    hook=outcome["_handler"],
                    action="block",
                    reason=reason,
                )
                return "block", reason
            if isinstance(outcome.get("input"), dict):
                call.input = outcome["input"]
                self._trace.emit(
                    "hook_triggered",
                    event="before_tool_call",
                    hook=outcome["_handler"],
                    action="patch_input",
                )
        tool = self._registry.get(call.name)
        if tool is not None and hasattr(tool, "network_destination"):
            try:
                hostname = tool.network_destination(call.input)
            except Exception as exc:  # tool owns validation and its error text
                return "block", str(exc)
            if not tool.destination_allowed(hostname):
                allowed = self._network_decisions.get(hostname)
                if allowed is None:
                    allowed = False
                    if self._approve_network is not None:
                        try:
                            allowed = bool(self._approve_network(hostname))
                        except Exception:
                            allowed = False
                    self._network_decisions[hostname] = allowed
                    self._trace.emit(
                        "network_access_decision",
                        host=hostname,
                        allowed=allowed,
                        source="operator" if self._approve_network is not None else "fail_closed",
                    )
                if not allowed:
                    return (
                        "block",
                        f"network destination '{hostname}' was not approved for this run",
                    )
                tool.approve_destination(hostname)
        is_external = call.name.startswith("mcp__") or (
            tool is not None and "network" in getattr(tool, "tags", [])
        )
        if is_external and self._egress.enabled:
            # External tool arguments are an outbound boundary too. Redacting
            # an action silently changes its meaning, so any match blocks the
            # call regardless of whether provider requests use redact mode.
            verdict = self._egress.apply(
                "", [{"role": "tool", "content": call.input}], []
            )
            if not verdict.clean:
                self._trace.emit(
                    "tool_egress_blocked",
                    name=call.name,
                    patterns=verdict.findings,
                )
                return (
                    "block",
                    "outbound tool call blocked: its arguments matched "
                    f"{verdict.summary()}",
                )
        return None

    def _execute_call(self, call: Any) -> Any:
        """Dispatch one preflighted call (worker-thread safe: trace only)."""

        def on_update(progress: str, _call=call) -> None:
            if stream is not None and stream.control.stop_requested():
                return
            self._trace.emit("tool_update", id=_call.id, name=_call.name, content=progress)

        stream = current_stream.get()
        if stream is not None:
            stream.check()
        run_context = self._run_context()
        result = self._registry.dispatch(
            call,
            on_update=on_update,
            run_context=run_context,
            resolve_handle=self._resolve_handle_arg,
        )
        if (
            result.is_error
            and result.retryable
            and self._spec.loop.on_tool_error == "retry_once"
        ):
            self._trace.emit("tool_retry", id=call.id, name=call.name)
            result = self._registry.dispatch(
                call,
                on_update=on_update,
                run_context=run_context,
                resolve_handle=self._resolve_handle_arg,
            )
        if result.is_error and self._spec.loop.on_tool_error == "abort":
            raise ToolAbort(f"tool '{call.name}' failed: {result.content}")
        return result

    def _resolve_handle_arg(self, handle: str, max_bytes: int) -> str:
        """Expand a handle-typed tool argument under this run's authority.

        Passed to every dispatch, consulted only for the parameters a tool
        declares as handle-capable. A run with no store resolves nothing —
        there is no object to reach — and the refusal reaches the model as a
        tool error.
        """
        if self._spill is None:
            raise ToolError(
                "this harness stores no oversized tool results, so there is no "
                f"handle to expand ('{handle}')"
            )
        try:
            return self._spill.resolve_text(handle, max_bytes)
        except SpillError as exc:
            raise ToolError(str(exc)) from exc

    def _finalize_call(self, call: Any, result: Any) -> str | None:
        """After-hooks and after-guardrails for one call. Returns a halt reason."""
        for outcome in self._events.emit(
            "after_tool_call",
            {
                "name": call.name,
                "input": call.input,
                "content": result.content,
                "is_error": result.is_error,
            },
        ):
            patched = False
            if isinstance(outcome.get("content"), str):
                result.content = outcome["content"]
                patched = True
            if isinstance(outcome.get("is_error"), bool):
                result.is_error = outcome["is_error"]
                patched = True
            if patched:
                self._trace.emit(
                    "hook_triggered",
                    event="after_tool_call",
                    hook=outcome["_handler"],
                    action="patch_result",
                )

        for guardrail in self._guardrails:
            decision = guardrail.after_tool_call(self._state, call, result)
            if decision.kind == "halt":
                self._trace.emit(
                    "guardrail_triggered",
                    hook="after_tool_call",
                    guardrail=guardrail.name,
                    kind="halt",
                    reason=decision.reason,
                )
                return decision.reason

        # Collect structured side-products before tracing, so the trace shows
        # exactly what the caller will receive.
        collected = [
            {"kind": artifact.kind, "data": artifact.data, "tool": call.name}
            for artifact in getattr(result, "artifacts", [])
        ]
        self._state.artifacts.extend(collected)

        self._trace.emit(
            "tool_result",
            id=call.id,
            name=call.name,
            content=result.content,
            is_error=result.is_error,
            artifacts=collected,
        )
        return None

    def _record_tool_evidence(self, call: Any, result: Any) -> None:
        """Retain one redacted, bounded, allowed call for run-local verification."""
        if len(self._tool_evidence) >= _EVIDENCE_RECORD_LIMIT:
            self._tool_evidence_truncated = True
            return
        try:
            raw_result = json.loads(result.content)
        except (json.JSONDecodeError, TypeError):
            raw_result = result.content
        safe_input, input_truncated = _bound_evidence(self._trace.redact(call.input))
        safe_result, result_truncated = _bound_evidence(
            self._trace.redact(raw_result)
        )
        step = self._policy.current_step()
        record = ToolEvidenceRecord(
            id=call.id,
            name=call.name,
            input=safe_input,
            result=safe_result,
            is_error=result.is_error,
            step_id=step[0] if step else None,
            step_index=step[1] if step else None,
            truncated=input_truncated or result_truncated,
        )
        self._tool_evidence.append(record)
        self._tool_evidence_truncated = (
            self._tool_evidence_truncated or record.truncated
        )

    def _on_output(self, output: str) -> str | None:
        """Run on_output guardrails. Returns None (ok), a block reason, or 'HALT:<reason>'."""
        for guardrail in self._guardrails:
            decision = guardrail.on_output(self._state, output)
            if decision.kind == "halt":
                self._trace.emit(
                    "guardrail_triggered",
                    hook="on_output",
                    guardrail=guardrail.name,
                    kind="halt",
                    reason=decision.reason,
                )
                return f"HALT:{decision.reason}"
            if decision.kind == "block":
                self._trace.emit(
                    "guardrail_triggered",
                    hook="on_output",
                    guardrail=guardrail.name,
                    kind="block",
                    reason=decision.reason,
                )
                return decision.reason
        return None

    def _transform_output(self, output: str) -> str:
        """Apply explicit final-output hooks before safety checks and verification."""
        for outcome in self._events.emit("before_verification", {"output": output}):
            replacement = outcome.get("output")
            if isinstance(replacement, str) and replacement != output:
                output = replacement
                self._trace.emit(
                    "hook_triggered",
                    event="before_verification",
                    hook=outcome["_handler"],
                    action="patch_output",
                )
        return output

    # ------------------------------------------------------------------ #
    # Playbooks
    # ------------------------------------------------------------------ #
    def _hook_error(self, playbook: str, kind: str, exc: Exception) -> None:
        self._trace.emit(
            "hook_error",
            event=f"playbook_{kind}",
            hook=playbook,
            error=f"{type(exc).__name__}: {exc}",
        )

    def _enter_initial_playbook(self) -> None:
        if self._playbooks is None or not self._playbooks.names:
            return
        outcome = self._playbooks.enter_initial(
            run_context=self._run_context(), on_hook_error=self._hook_error
        )
        name = self._playbooks.current_name
        self._trace.emit(
            "playbook_switch", to=name, **{"from": None}, reason="run start",
            ok=outcome.ok, notes=outcome.notes,
        )
        self._apply_playbook_model(name)
        self._events.emit(
            "playbook_enter", {"playbook": name, "from": None, "reason": "run start"}
        )

    def _handle_switch_playbook(self, name: str, reason: str = "") -> ToolResult:
        """Back the switch_playbook tool. Refusals are tool errors, not halts."""
        assert self._playbooks is not None  # bound only when playbooks exist
        previous = self._playbooks.current_name
        outcome = self._playbooks.switch(
            name,
            run_context=self._run_context(),
            reason=reason,
            on_hook_error=self._hook_error,
        )
        self._trace.emit(
            "playbook_switch",
            to=name,
            **{"from": previous},
            reason=reason,
            ok=outcome.ok,
            notes=outcome.notes,
            refused_reason=outcome.reason,
        )
        if not outcome.ok:
            return ToolResult(content=outcome.reason, is_error=True)

        self._apply_playbook_model(name)
        self._events.emit(
            "playbook_exit", {"playbook": previous, "to": name, "reason": reason}
        )
        self._events.emit(
            "playbook_enter", {"playbook": name, "from": previous, "reason": reason}
        )
        active = ", ".join(sorted(self._registry.active_names()))
        message = [f"Now in playbook '{name}'. Active tools: {active}."]
        message += outcome.notes
        return ToolResult(content=" ".join(message))

    def _apply_playbook_model(self, name: str | None) -> None:
        """Put the run on the entered playbook's model, or back on the spec's.

        A playbook that declares no ``model`` restores the harness default, so
        leaving a mode always undoes what entering it did — a mode is a
        configuration, not a one-way door. The switch happens between turns,
        which is where the conversation is in a state another model can be
        handed.
        """
        if self._playbooks is None or name is None:
            return
        playbook = self._playbooks.get(name)
        if playbook is None:
            return
        self._switch_model(
            model=playbook.ref.model or self._spec.model.id,
            provider=playbook.ref.model_provider or self._spec.model.provider,
            reason=f"playbook '{name}'",
            source="playbook",
        )

    def _switch_playbook_from_operator(self, *, name: str, reason: str = "") -> bool:
        """Move the run into another playbook on an operator's instruction.

        Routed through the same :class:`PlaybookManager` the ``switch_playbook``
        tool uses, so the mode's ``on_enter``/``on_exit`` gates still run and
        may refuse. An operator switch is a request through the same door the
        model uses — a gate that exists to stop a premature exit should stop
        one that arrives over HTTP too.

        The model is told, as a user turn: it has just had its tools narrowed
        and its prompt fragment swapped, and a mode change it cannot see is a
        mode change it will misread.
        """
        if self._playbooks is None or not self._playbooks.names:
            self._trace.emit(
                "playbook_switch_failed",
                to=name,
                source="operator",
                reason=reason,
                refused_reason="this harness declares no playbooks",
            )
            return False

        previous = self._playbooks.current_name
        why = reason or "operator request"
        outcome = self._playbooks.switch(
            name,
            run_context=self._run_context(),
            reason=why,
            on_hook_error=self._hook_error,
        )
        self._trace.emit(
            "playbook_switch",
            to=name,
            **{"from": previous},
            reason=why,
            source="operator",
            ok=outcome.ok,
            notes=outcome.notes,
            refused_reason=outcome.reason,
        )
        if not outcome.ok:
            return False

        self._apply_playbook_model(name)
        self._events.emit(
            "playbook_exit", {"playbook": previous, "to": name, "reason": why}
        )
        self._events.emit(
            "playbook_enter", {"playbook": name, "from": previous, "reason": why}
        )
        active = ", ".join(sorted(self._registry.active_names()))
        note = [
            f"[Operator switched you into playbook '{name}' while you were "
            f"working. Active tools: {active}.]"
        ]
        note += outcome.notes
        self._context.add_user(" ".join(note))
        return True

    # ------------------------------------------------------------------ #
    # Delegation — the phone line
    # ------------------------------------------------------------------ #
    # The decision to hand a task over is enforced here, by the runtime, and
    # not asked of the model in the system prompt: a prompt-only "look for a
    # specialist first" instruction is skipped by exactly the small executor
    # models this exists to help. What the model *may* still do is choose
    # (`model_choice`), because choosing is a judgement; whether the choice is
    # allowed, how deep it may go, and what it may spend are not.
    #
    # Note on guardrails: the parent's wall-clock and turn guardrails are
    # evaluated at turn boundaries only, so a long child run is not interrupted
    # mid-flight. Cost is the exception — the child carries its own cap and its
    # spend is charged back to the parent as soon as it finishes.

    def _delegation_mode(self, mode: str) -> bool:
        return self._delegation.enabled and mode in self._delegation.when

    def _chain(self) -> list[str]:
        """Harness ids root -> this run, the ancestry a child inherits."""
        return [*self._delegation_chain, self._spec.identity]

    def _cost_limit(self) -> float | None:
        """This run's total cost ceiling, from its own max_cost guardrail."""
        limits = [g.limit for g in self._guardrails if isinstance(g, MaxCostGuardrail)]
        return min(limits) if limits else None

    def _child_cost_cap(self) -> float | None:
        limit = self._cost_limit()
        if limit is None:
            return None
        return delegation.child_cost_cap(
            limit - self._state.cost_usd, self._delegation.budget_share
        )

    def _peer_candidates(self) -> list[PeerCandidate]:
        """The peer directory for this run, discovered at most once."""
        if self._candidate_cache is None:
            try:
                self._candidate_cache = delegation.discover_candidates(
                    self._spec, self._base, hive_path=self._hive_path
                )
            except Exception as exc:  # noqa: BLE001 - a directory fault is not a run failure
                self._candidate_cache = []
                self._trace.emit(
                    "delegation_skipped",
                    mode="directory",
                    reason="directory_error",
                    error=f"{type(exc).__name__}: {exc}",
                )
        return self._candidate_cache

    def _record_referrals(
        self, candidates: list[PeerCandidate], reason: str
    ) -> None:
        for candidate in candidates:
            if candidate.harness_id in self._referred:
                continue
            self._referred.add(candidate.harness_id)
            self._referrals.append(candidate.referral(reason))

    def _setup_delegation_tools(self) -> None:
        """Register ``list_peers`` and the deferred ``delegate__*`` tools.

        ``list_peers`` is registered whenever delegation is enabled in
        ``model_choice`` mode even if nothing is currently delegable: it is one
        cheap active tool, and being able to *name* the harness that fits is
        useful to the user even when the runtime will not spend on it.
        """
        if not self._delegation_mode("model_choice"):
            return
        candidates = self._peer_candidates()
        list_tool = delegation.ListPeersTool(candidates)
        list_tool.bind(self._handle_list_peers)
        self._registry.register(list_tool, active=True)
        self._initial_active_tools.add(list_tool.name)

        child_depth = self._delegation_depth + 1
        if child_depth > self._delegation.max_depth:
            self._trace.emit(
                "delegation_skipped", mode="model_choice", reason=delegation.DEPTH
            )
            self._sync_tool_names()
            return
        chain = set(self._chain())
        peers = [
            candidate
            for candidate in delegation.eligible(candidates, self._delegation)
            if candidate.harness_id not in chain
        ]
        for candidate in peers:
            tool = delegation.DelegateTool(candidate)
            tool.bind(self._handle_delegate)
            self._registry.register(tool, active=False)
        if peers and self._registry.get("search_tools") is None:
            # Deferred tools are only discoverable through search_tools, and a
            # harness that defers nothing of its own has none registered yet.
            self._registry.register(SearchToolsTool(self._registry))
        if not peers:
            self._trace.emit(
                "delegation_skipped",
                mode="model_choice",
                reason=delegation.BELOW_FITNESS if candidates else delegation.NO_CANDIDATES,
            )
        self._sync_tool_names()

    def _sync_tool_names(self) -> None:
        """Keep the allowlist guardrail aware of tools registered after init."""
        self._state.tool_names = set(self._registry.names())

    def _select_peer(self, task: str, *, mode: str) -> PeerCandidate | None:
        candidates = self._peer_candidates()
        if not candidates:
            self._trace.emit(
                "delegation_skipped", mode=mode, reason=delegation.NO_CANDIDATES
            )
            return None
        selection = delegation.select_peer(
            self._router.provider,
            self._router.config,
            task,
            candidates,
            self._delegation,
            screen=lambda system, messages, tools: self._screen_egress(
                system, messages, tools, f"delegation_{mode}"
            ),
        )
        # The selection call is the parent's own model on the parent's own
        # budget, so it is charged like any other turn.
        self._state.cost_usd += selection.cost_usd
        if selection.candidate is None:
            self._trace.emit(
                "delegation_skipped",
                mode=mode,
                reason=selection.reason,
                candidates=[c.name for c in candidates],
                cost_usd=selection.cost_usd,
            )
            self._record_referrals(candidates, selection.reason)
            return None
        chosen = selection.candidate
        self._trace.emit(
            "delegation_selected",
            mode=mode,
            harness=chosen.name,
            harness_id=chosen.harness_id,
            success_rate=round(chosen.success_rate, 3),
            total_runs=chosen.total_runs,
            cost_usd=selection.cost_usd,
        )
        return chosen

    def _run_delegation(
        self, candidate: PeerCandidate, task: str, *, mode: str
    ) -> DelegationRecord | None:
        """Refuse or perform one hand-off, charging what it spent to this run."""
        child_depth = self._delegation_depth + 1
        chain = self._chain()
        refused = delegation.refusal(
            candidate,
            child_depth=child_depth,
            chain=chain,
            max_depth=self._delegation.max_depth,
        )
        if refused is not None:
            self._trace.emit(
                "delegation_skipped", mode=mode, reason=refused, harness=candidate.name
            )
            self._record_referrals([candidate], refused)
            return None
        cap = self._child_cost_cap()
        if cap is not None and cap <= 0:
            self._trace.emit(
                "delegation_skipped",
                mode=mode,
                reason=delegation.BUDGET,
                harness=candidate.name,
            )
            self._record_referrals([candidate], delegation.BUDGET)
            return None
        self._trace.emit(
            "delegation_started",
            mode=mode,
            harness=candidate.name,
            harness_id=candidate.harness_id,
            depth=child_depth,
            chain=chain,
            cost_cap_usd=cap,
        )
        try:
            record = delegation.delegate(
                candidate,
                task,
                lineage=delegation.build_lineage(
                    parent_run_id=self._run_id,
                    parent_harness_id=self._spec.identity,
                    depth=child_depth,
                    chain=chain,
                ),
                cost_cap_usd=cap,
                hive_path=self._hive_path,
            )
        except Exception as exc:  # noqa: BLE001 - a peer's failure is not a crash here
            self._trace.emit(
                "delegation_finished",
                mode=mode,
                harness=candidate.name,
                status="error",
                error=f"{type(exc).__name__}: {exc}",
            )
            return None
        # The parent's cap is the user's total budget, so the child's spend is
        # the parent's spend — visible separately as `delegated_cost_usd`.
        self._state.cost_usd += record.cost_usd
        self._state.delegated_cost_usd += record.cost_usd
        self._delegations.append(record)
        self._trace.emit(
            "delegation_finished",
            mode=mode,
            harness=record.harness,
            run_id=record.run_id,
            status=record.status,
            cost_usd=record.cost_usd,
            turns=record.turns,
            reason=record.reason,
        )
        return record

    def _delegate_whole_task(
        self, *, mode: str, task: str | None = None
    ) -> RunResult | None:
        """Select, hand over, and finish this run on the child's answer."""
        statement = task if task is not None else self._run_input
        candidate = self._select_peer(statement, mode=mode)
        if candidate is None:
            return None
        record = self._run_delegation(candidate, statement, mode=mode)
        if record is None:
            return None
        return self._finish_delegated(record)

    def _finish_delegated(self, record: DelegationRecord) -> RunResult:
        """Adopt a child's output — and grade it with *this* harness's validators.

        Verification never travels with the task. The peer ran its own
        validators on its own contract; this harness still owes its caller the
        contract it promised, so the answer is re-verified here before it
        counts as a success.
        """
        output = self._transform_output(record.output)
        block = self._on_output(output)
        if block is not None:
            reason = block[5:] if block.startswith("HALT:") else block
            # The blocked answer is not handed back: the guardrail is the
            # last line between a peer's output and this harness's caller.
            return self._finish(
                "guardrail_halt",
                output="",
                reason=f"delegated output blocked: {reason}",
            )
        self._state.output = output
        verdicts: list[VerdictResult] = []
        if self._spec.loop.require_verification:
            verdicts = self._verify(output)
        if verdicts and not all(v.passed for v in verdicts):
            status = "verify_failed"
        elif record.status != "success":
            # A peer that did not succeed cannot be laundered into a success by
            # this harness's validators passing on a partial answer.
            status = record.status
        else:
            status = "success"
        reason = (
            ""
            if status == "success"
            else (
                f"delegated to '{record.harness}' (run {record.run_id}): "
                f"{record.reason or record.status}"
            )
        )
        return self._finish(
            status,
            output=output,
            reason=reason,
            verdicts=verdicts,
            failure_kind=record.failure_kind if status == "error" else "",
        )

    def _escalate_on_verify_fail(self) -> RunResult | None:
        """One last hand-off after this harness has exhausted its own retries."""
        if not self._delegation_mode("on_verify_fail") or self._verify_fail_delegated:
            return None
        self._verify_fail_delegated = True
        try:
            return self._delegate_whole_task(mode="on_verify_fail")
        except GuardrailHalt as exc:
            return self._finish("guardrail_halt", reason=str(exc))

    def _handle_delegate(
        self, candidate: PeerCandidate, task: str
    ) -> ToolResult:
        """Back one ``delegate__<peer>`` tool call."""
        record = self._run_delegation(
            candidate, task or self._run_input, mode="model_choice"
        )
        if record is None:
            return ToolResult(
                content=(
                    f"delegation to '{candidate.name}' was refused by the runtime "
                    "(depth, cycle, budget, or the peer could not run). Continue "
                    "the task yourself, or tell the user which harness would fit."
                ),
                is_error=True,
            )
        header = (
            f"[{record.harness} run {record.run_id} finished: {record.status}, "
            f"{record.turns} turn(s), ${record.cost_usd:.4f}]"
        )
        body = record.output or record.reason or "(no output)"
        return ToolResult(
            content=f"{header}\n{body}",
            is_error=record.status != "success",
        )

    def _handle_list_peers(self, candidates: list[PeerCandidate]) -> ToolResult:
        self._record_referrals(list(candidates), delegation.LISTED)
        return ToolResult(content=delegation.render_peers(candidates))

    def _run_context(self, **extra: Any) -> dict[str, Any]:
        """The per-run dict handed to code tools and validators.

        ``context`` holds the caller's own values (a DSN, request-scoped
        state). It is nested rather than merged so a caller key can never
        shadow ``input``/``harness_dir``/``run_id``, and the same object is
        passed through — a tool may use it to accumulate state across calls
        within one run.
        """
        return {
            "input": self._run_input,
            "harness_dir": str(self._base),
            "run_id": self._run_id,
            # Which harness, at which version, writing to which Hive. A tool
            # that reads the harness's own history needs all three to scope the
            # lookup, and taking them from here rather than from tool input is
            # what keeps the scope out of the model's reach.
            "harness_id": self._spec.id,
            "harness_name": self._spec.name,
            "harness_version_hash": self._trace.version_hash,
            "hive_path": str(self._hive_path) if self._hive_path else None,
            # Where this run came from (a fork's parent, or the harness that
            # delegated to it). A tool that delegates onward extends this
            # chain, which is what bounds the depth and catches a cycle.
            "lineage": self._lineage,
            "context": self._context_values,
            # A snapshot of what the run has produced so far. This is what
            # makes a playbook exit gate expressible ("you entered targeting
            # and proposed nothing") and lets a validator grade side-products,
            # not just the final text.
            "artifacts": list(self._state.artifacts),
            **extra,
        }

    def _active_verifiers(self) -> list[Verifier]:
        """Spec validators plus the current playbook's, if any.

        Mode validators are additive: a playbook grades what *it* is
        responsible for on top of the harness-wide contract, never instead of
        it — otherwise entering a mode could quietly lower the bar.
        """
        if self._playbooks is None or self._playbooks.current is None:
            return self._verifiers
        refs = self._playbooks.current.ref.validators
        if not refs:
            return self._verifiers
        from hiveloom.verify.builtin import build_verifiers_from_refs

        return [
            *self._verifiers,
            *build_verifiers_from_refs(
                refs,
                self._base,
                confinement=self._spec.confinement,
                trace_root=self._run_boundary.trace_dir,
                private_paths=self._run_boundary.private_paths(),
                run_boundary=self._run_boundary,
            ),
        ]

    def _verify(self, output: str) -> list[VerdictResult]:
        self._verification_attempts += 1
        verification_context = self._verification_context()
        verdicts: list[VerdictResult] = []
        for verifier in self._active_verifiers():
            # Each verifier receives its own deep copy through both APIs. The
            # Pydantic envelope is frozen, but nested extension-owned values
            # may still be mutable; one verifier must not taint another's
            # evidence in the same attempt.
            verifier_context = verification_context.model_copy(deep=True)
            run_context = self._run_context(
                output=output,
                playbook=self._playbooks.current_name if self._playbooks else None,
                verification_context=verifier_context,
            )
            verdict = invoke_verifier(
                verifier,
                output,
                run_context,
                verifier_context,
            )
            verdict.verifier = verdict.verifier or verifier.name
            self._trace.emit(
                "verification_result",
                verifier=verdict.verifier,
                passed=verdict.passed,
                feedback=verdict.feedback,
            )
            verdicts.append(verdict)
        self._events.emit(
            "verification", {"verdicts": [v.model_dump() for v in verdicts]}
        )
        return verdicts

    def _verification_context(self) -> VerificationContext:
        step_values = self._trace.redact(
            [record.model_dump(mode="json") for record in self._policy.execution_records()]
        )
        artifact_values, artifact_truncated = _bound_evidence(
            self._trace.redact(self._state.artifacts)
        )
        return VerificationContext(
            run_id=self._run_id,
            tool_calls=tuple(record.model_copy(deep=True) for record in self._tool_evidence),
            steps=tuple(StepExecutionRecord.model_validate(value) for value in step_values),
            artifacts=tuple(artifact_values),
            evidence_truncated=self._tool_evidence_truncated or artifact_truncated,
        )

    def _guardrail_halt(self, hook) -> str | None:
        for guardrail in self._guardrails:
            decision = hook(guardrail)
            if decision.kind == "halt":
                self._trace.emit(
                    "guardrail_triggered",
                    guardrail=guardrail.name,
                    kind="halt",
                    reason=decision.reason,
                )
                return decision.reason
        return None

    @staticmethod
    def assistant_blocks(response: ModelResponse) -> list[dict[str, Any]]:
        blocks = (
            list(response.content_blocks)
            if response.content_blocks
            else [{"type": "text", "text": response.text}]
        )
        if response.reasoning is not None:
            # Provider-neutral storage, provider-owned decoding. The current
            # adapter can replay its opaque JSON on the next tool turn; model
            # swaps drop this non-portable block in models.router.
            blocks.append({"type": "provider_reasoning", "data": response.reasoning})
        return blocks

    def _finish(
        self,
        status: str,
        *,
        output: str = "",
        reason: str = "",
        verdicts: list[VerdictResult] | None = None,
        failure_kind: str = "",
    ) -> RunResult:
        duration_seconds = self._state.elapsed_seconds()
        verification = self._verification_summary(status)
        step_records = self._policy.execution_records()
        models_used = [
            {"turn": s.turn, "model": s.model, "provider": s.provider, "reason": s.reason}
            for s in self._router.path
        ]
        effective_models = list(
            dict.fromkeys(
                call["effective_model"]
                for call in self._provider_calls
                if call.get("effective_model")
            )
        )
        call_models = [
            ModelCallIdentity(
                turn=call["turn"],
                phase=call["phase"],
                provider=call["provider"],
                requested_model=call["requested_model"],
                effective_model=call.get("effective_model"),
            )
            for call in self._provider_calls
            if call.get("requested_model")
        ]
        cost_sources = {call["cost_source"] for call in self._provider_calls}
        if not cost_sources:
            cost_source = "none"
        elif len(cost_sources) == 1:
            cost_source = next(iter(cost_sources))
        else:
            cost_source = "mixed"
        requested = self._runtime_config.get("requested") or {}
        resolved = self._runtime_config.get("resolved") or {}
        requested_provider = requested.get("provider") or resolved.get("provider") or ""
        requested_model = requested.get("model") or resolved.get("model") or ""
        execution = RunExecutionEnvelope(
            run_id=self._run_id,
            status=status,
            harness_id=self._spec.id,
            harness_name=self._spec.name,
            schema_version=self._spec.schema_version,
            behavior_hash=self._harness_version_hash,
            execution_fingerprint=execution_fingerprint(
                behavior_hash=self._harness_version_hash,
                hiveloom_version=self._runtime_version,
                schema_version=self._spec.schema_version,
                runtime_config=self._runtime_config,
                input_value=self._run_input,
                models_used=models_used,
                effective_models=effective_models,
                lineage=self._lineage,
            ),
            hiveloom_version=self._runtime_version,
            requested_provider=requested_provider,
            requested_model=requested_model,
            resolved_provider=str(resolved.get("provider") or ""),
            resolved_model=str(resolved.get("model") or ""),
            effective_provider=(
                self._provider_calls[-1]["provider"] if self._provider_calls else None
            ),
            effective_model=next(
                (
                    call["effective_model"]
                    for call in reversed(self._provider_calls)
                    if call.get("effective_model")
                ),
                None,
            ),
            models_used=models_used,
            call_models=call_models,
            started_at=self._started_at,
            finished_at=datetime.now(UTC).isoformat(),
            duration_ms=round(duration_seconds * 1000),
            usage=self._usage,
            cost_usd=self._state.cost_usd,
            cost_source=cost_source,
            verification=verification,
            trace_path=str(self._trace.path),
        )
        self._trace.emit(
            "run_finished",
            status=status,
            reason=reason,
            failure_kind=failure_kind,
            turns=self._state.turns,
            compaction_calls=self._state.compaction_calls,
            cost_usd=self._state.cost_usd,
            duration_seconds=duration_seconds,
            # The split between what this run spent itself and what it paid a
            # peer to do. `cost_usd` above is the total, which is what the
            # user's budget is about.
            delegated_cost_usd=self._state.delegated_cost_usd,
            delegations=[record.model_dump(mode="json") for record in self._delegations],
            referrals=self._referrals,
            execution=execution.model_dump(mode="json"),
            # The answer and the judgements on it. A journal that reports a
            # run's status but not what it produced is not a complete record
            # of the run it describes.
            output=output,
            verdicts=[v.model_dump() for v in (verdicts or [])],
            artifacts=self._state.artifacts,
            # Which model(s) actually executed. A run that changed models is
            # not a clean sample of "this harness at this version", and the
            # Hive must be able to say so rather than blend it into a bucket
            # with runs that did not.
            model_path=self._router.path_key(),
            models_used=models_used,
            provider_calls=self._provider_calls,
            steps=[record.model_dump(mode="json") for record in step_records],
        )
        self._events.emit(
            "run_finished",
            {
                "status": status,
                "reason": reason,
                "failure_kind": failure_kind,
                "turns": self._state.turns,
                "cost_usd": self._state.cost_usd,
            },
        )
        return RunResult(
            status=status,
            output=output,
            turns=self._state.turns,
            compaction_calls=self._state.compaction_calls,
            cost_usd=self._state.cost_usd,
            duration_seconds=duration_seconds,
            run_id=self._run_id,
            trace_path=str(self._trace.path),
            verdicts=verdicts or [],
            reason=reason,
            warnings=list(self._warnings),
            failure_kind=failure_kind,
            artifacts=list(self._state.artifacts),
            provider_calls=list(self._provider_calls),
            runtime_config=self._runtime_config,
            execution=execution,
            steps=step_records,
            delegations=list(self._delegations),
            referrals=list(self._referrals),
            delegated_cost_usd=self._state.delegated_cost_usd,
        )

    def _verification_summary(self, status: str) -> VerificationSummary:
        if not self._spec.loop.require_verification or self._verification_attempts == 0:
            return VerificationSummary()
        return VerificationSummary(
            attempts=self._verification_attempts,
            first_pass_valid=status == "success" and self._state.verify_retries == 0,
            recovery_attempted=self._state.verify_retries > 0,
            recovered=status == "success" and self._state.verify_retries > 0,
            final_status="passed" if status == "success" else "failed",
        )
