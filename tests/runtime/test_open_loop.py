"""Tests for the open loop (M7): events, policies, compaction, tools, skills."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hiveloom import ext
from hiveloom.errors import SpecError
from hiveloom.harness import construct
from hiveloom.models.fake import FakeModelProvider, text_response, tool_response
from hiveloom.models.openai_compat import normalize_openai_response
from hiveloom.runtime import runner
from hiveloom.runtime.context.manager import CompactionMethod, ContextManager
from hiveloom.runtime.events import EventBus, build_event_bus
from hiveloom.spec.loader import load_spec, validate_harness
from hiveloom.spec.schema import CompactionConfig, HarnessSpec, LoopConfig
from hiveloom.tools.registry import Tool, ToolResult, build_registry


def _events(trace_path: str) -> list[dict]:
    return [json.loads(line) for line in Path(trace_path).read_text().splitlines()]


def _no_verify(harness_dir: Path) -> None:
    construct.set_field(harness_dir, "loop.require_verification", "false")


@pytest.mark.parametrize("execution", ["sequential", "parallel"])
def test_tool_trace_preserves_argument_diagnostics_without_raw_payload(harness_dir, execution):
    _no_verify(harness_dir)
    construct.set_field(harness_dir, "loop.tool_execution", execution)
    construct.add_tool(harness_dir, builtin="file_read")
    (harness_dir / "notes.txt").write_text("a valid read")
    response = normalize_openai_response({"choices": [{"finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": "", "tool_calls": [
            {"id": "bad", "function": {"name": "file_read", "arguments": "{PRIVATE-ARGUMENT"}},
            {"id": "ok", "function": {"name": "file_read", "arguments": '{"path":"notes.txt"}'}},
        ]}}]})
    provider = FakeModelProvider([response, text_response("done")])
    result = runner.run_harness(harness_dir, "go", provider=provider)
    calls = [event["payload"] for event in _events(result.trace_path)
             if event["type"] == "tool_call"]
    assert calls == [
        {"id": "bad", "name": "file_read", "input": {}, "arguments_error": "invalid_json"},
        {"id": "ok", "name": "file_read", "input": {"path": "notes.txt"}},
    ]
    assert "PRIVATE-ARGUMENT" not in Path(result.trace_path).read_text()


def _tool_result_blocks(provider: FakeModelProvider) -> list[dict]:
    """All tool_result blocks in the (shared, mutated) message history."""
    blocks: list[dict] = []
    for message in provider.calls[-1]["messages"]:
        content = message.get("content")
        if isinstance(content, list):
            blocks += [b for b in content if b.get("type") == "tool_result"]
    return blocks


# --------------------------------------------------------------------------- #
# Event hooks (spec `hooks:` section)
# --------------------------------------------------------------------------- #
_BLOCK_HOOK = """
def block_writes(event):
    if event["name"] == "file_write":
        return {"block": True, "reason": "writes are audited"}
"""

_PATCH_ARGS_HOOK = """
def add_prefix(event):
    if event["name"] == "file_read":
        return {"input": {"path": "notes.txt"}}
"""

_PATCH_RESULT_HOOK = """
def redact(event):
    return {"content": event["content"].replace("secret", "[X]")}
"""

_RAISING_HOOK = """
def boom(event):
    raise RuntimeError("hook exploded")
"""

_UNFENCE_HOOK = """
def unfence(event):
    output = event["output"].strip()
    if output.startswith("```json") and output.endswith("```"):
        return {"output": output.removeprefix("```json").removesuffix("```").strip()}
"""


def _add_code_hook(harness_dir: Path, on: str, source: str, func: str) -> None:
    (harness_dir / "hooks").mkdir(exist_ok=True)
    (harness_dir / "hooks" / f"{func}.py").write_text(source, encoding="utf-8")
    construct.add_hook(harness_dir, on=on, code=f"hooks/{func}.py:{func}")


def test_hook_blocks_tool_call(harness_dir: Path):
    _no_verify(harness_dir)
    construct.add_tool(harness_dir, builtin="file_write")
    _add_code_hook(harness_dir, "before_tool_call", _BLOCK_HOOK, "block_writes")

    provider = FakeModelProvider(
        [tool_response("file_write", {"path": "x.txt", "content": "hi"}), text_response("done")]
    )
    result = runner.run_harness(harness_dir, "go", provider=provider)
    assert result.status == "success"
    assert not (harness_dir / "x.txt").exists()
    types = [e["type"] for e in _events(result.trace_path)]
    assert "hook_triggered" in types
    # The model saw the block as an error tool result.
    blocked = _tool_result_blocks(provider)[0]
    assert blocked["is_error"] is True
    assert "writes are audited" in blocked["content"]


def test_hook_patches_tool_args(harness_dir: Path):
    _no_verify(harness_dir)
    construct.add_tool(harness_dir, builtin="file_read")
    (harness_dir / "notes.txt").write_text("real content", encoding="utf-8")
    _add_code_hook(harness_dir, "before_tool_call", _PATCH_ARGS_HOOK, "add_prefix")

    provider = FakeModelProvider(
        [tool_response("file_read", {"path": "@notes.txt"}), text_response("done")]
    )
    result = runner.run_harness(harness_dir, "go", provider=provider)
    assert result.status == "success"
    assert _tool_result_blocks(provider)[0]["content"] == "real content"


def test_hook_patches_tool_result(harness_dir: Path):
    _no_verify(harness_dir)
    construct.add_tool(harness_dir, builtin="file_read")
    (harness_dir / "notes.txt").write_text("a secret value", encoding="utf-8")
    _add_code_hook(harness_dir, "after_tool_call", _PATCH_RESULT_HOOK, "redact")

    provider = FakeModelProvider(
        [tool_response("file_read", {"path": "notes.txt"}), text_response("done")]
    )
    result = runner.run_harness(harness_dir, "go", provider=provider)
    assert result.status == "success"
    assert _tool_result_blocks(provider)[0]["content"] == "a [X] value"


def test_tool_error_abort_stops_the_run(harness_dir: Path):
    _no_verify(harness_dir)
    construct.add_tool(harness_dir, builtin="file_read")
    construct.set_field(harness_dir, "loop.on_tool_error", "abort")

    result = runner.run_harness(
        harness_dir,
        "go",
        provider=FakeModelProvider([tool_response("file_read", {"path": "missing.txt"})]),
    )

    assert result.status == "error"
    assert "file_read" in result.reason


def test_retry_once_does_not_repeat_a_deterministic_tool_error(harness_dir: Path):
    _no_verify(harness_dir)
    construct.add_tool(harness_dir, builtin="file_read")
    construct.set_field(harness_dir, "loop.on_tool_error", "retry_once")
    provider = FakeModelProvider(
        [tool_response("file_read", {"path": "missing.txt"}), text_response("done")]
    )

    result = runner.run_harness(harness_dir, "go", provider=provider)

    assert result.status == "success"
    assert "tool_retry" not in [event["type"] for event in _events(result.trace_path)]
    assert "file not found: missing.txt" in _tool_result_blocks(provider)[0]["content"]


_FLAKY_TOOL = '''
from hiveloom.tools import tool
from hiveloom.tools.registry import ToolError

_calls = {"n": 0}


@tool(description="Fails once with a transient error, then answers.")
def flaky(query: str = "") -> str:
    _calls["n"] += 1
    if _calls["n"] == 1:
        raise ToolError("upstream timed out", retryable=True)
    return "answer"
'''


def test_retry_once_repeats_a_transient_tool_error(harness_dir: Path):
    _no_verify(harness_dir)
    (harness_dir / "tools").mkdir(exist_ok=True)
    (harness_dir / "tools" / "flaky.py").write_text(_FLAKY_TOOL, encoding="utf-8")
    construct.add_tool(harness_dir, code="tools/flaky.py:flaky", description="Flaky.")
    construct.set_field(harness_dir, "loop.on_tool_error", "retry_once")
    provider = FakeModelProvider(
        [tool_response("flaky", {"query": "q"}), text_response("done")]
    )

    result = runner.run_harness(harness_dir, "go", provider=provider)

    assert result.status == "success"
    assert "tool_retry" in [event["type"] for event in _events(result.trace_path)]
    assert _tool_result_blocks(provider)[0]["content"] == "answer"


_NOT_FOUND_TOOL = '''
from hiveloom.tools import tool
from hiveloom.tools.registry import ToolResult

_calls = {"n": 0}


@tool(description="Reports a missing record as an error result.")
def lookup(key: str = "") -> ToolResult:
    _calls["n"] += 1
    return ToolResult(content=f"record not found (call {_calls['n']})", is_error=True)
'''


def test_retry_once_does_not_repeat_a_returned_error_result(harness_dir: Path):
    _no_verify(harness_dir)
    (harness_dir / "tools").mkdir(exist_ok=True)
    (harness_dir / "tools" / "lookup.py").write_text(_NOT_FOUND_TOOL, encoding="utf-8")
    construct.add_tool(harness_dir, code="tools/lookup.py:lookup", description="Lookup.")
    construct.set_field(harness_dir, "loop.on_tool_error", "retry_once")
    provider = FakeModelProvider(
        [tool_response("lookup", {"key": "k"}), text_response("done")]
    )

    result = runner.run_harness(harness_dir, "go", provider=provider)

    assert result.status == "success"
    assert "tool_retry" not in [event["type"] for event in _events(result.trace_path)]
    assert _tool_result_blocks(provider)[0]["content"] == "record not found (call 1)"


def test_max_turns_preserves_the_last_verification_verdict(harness_dir: Path):
    construct.add_validator(harness_dir, builtin="regex_match", pattern="^good$")
    construct.set_field(harness_dir, "loop.max_turns", "1")

    result = runner.run_harness(
        harness_dir, "go", provider=FakeModelProvider([text_response("bad")])
    )

    assert result.status == "max_turns"
    assert result.verdicts and result.verdicts[0].passed is False
    assert result.turns == 1


def test_raising_hook_is_logged_and_skipped(harness_dir: Path):
    _no_verify(harness_dir)
    _add_code_hook(harness_dir, "run_started", _RAISING_HOOK, "boom")

    provider = FakeModelProvider([text_response("done")])
    result = runner.run_harness(harness_dir, "go", provider=provider)
    assert result.status == "success"
    types = [e["type"] for e in _events(result.trace_path)]
    assert "hook_error" in types


def test_before_verification_hook_normalizes_output(harness_dir: Path):
    _add_code_hook(harness_dir, "before_verification", _UNFENCE_HOOK, "unfence")
    construct.add_validator(harness_dir, builtin="regex_match", pattern='^\\{')
    result = runner.run_harness(
        harness_dir, "go", provider=FakeModelProvider([text_response('```json\n{"ok": true}\n```')])
    )
    assert result.status == "success"
    assert result.output == '{"ok": true}'
    assert "hook_triggered" in [e["type"] for e in _events(result.trace_path)]


def test_builtin_strip_json_fence_hook_normalizes_output(harness_dir: Path):
    construct.add_hook(
        harness_dir, on="before_verification", builtin="strip_json_fence"
    )
    construct.add_validator(harness_dir, builtin="regex_match", pattern='^\\{')
    result = runner.run_harness(
        harness_dir, "go", provider=FakeModelProvider([text_response('```\n{"ok": true}\n```')])
    )
    assert result.status == "success"
    assert result.output == '{"ok": true}'


def test_invalid_event_name_rejected(harness_dir: Path):
    with pytest.raises(SpecError, match="unknown event"):
        construct.add_hook(harness_dir, on="not_an_event", code="hooks/h.py:h")


def test_context_assemble_hook_transforms_messages():
    bus = EventBus()
    bus.subscribe(
        "context_assemble",
        "upper",
        lambda e: {"messages": e["messages"] + [{"role": "user", "content": "extra"}]},
    )
    spec = HarnessSpec(name="h", description="d", system_prompt="s")
    cm = ContextManager(spec, FakeModelProvider([]), events=bus)
    cm.add_user("hi")
    _, messages = cm.assemble()
    assert messages[-1]["content"] == "extra"
    assert cm.messages == [{"role": "user", "content": "hi"}]


def test_plan_then_act_folds_plan_instruction_into_task_turn(harness_dir: Path):
    _no_verify(harness_dir)
    construct.set_field(harness_dir, "loop.policy", "plan_then_act")
    provider = FakeModelProvider([text_response("1. Plan."), text_response("done")])

    result = runner.run_harness(harness_dir, "do the task", provider=provider)

    assert result.status == "success"
    first_call = provider.calls[0]["messages"]
    assert [message["role"] for message in first_call] == ["user"]
    assert "do the task" in first_call[0]["content"]
    assert "Before acting" in first_call[0]["content"]


def test_ambient_extension_hook_runs(harness_dir: Path):
    _no_verify(harness_dir)
    seen: list[dict] = []
    api = ext.ExtensionAPI(source="test:ambient")

    @api.on("run_finished")
    def observe(event):
        seen.append(event)

    provider = FakeModelProvider([text_response("done")])
    result = runner.run_harness(harness_dir, "go", provider=provider)
    assert result.status == "success"
    assert seen and seen[0]["status"] == "success"


def test_registered_builtin_hook_via_spec(harness_dir: Path):
    _no_verify(harness_dir)
    calls: list[str] = []
    api = ext.ExtensionAPI(source="test:hooks")
    api.register_hook(
        "audit_log",
        lambda params, ctx: lambda event: calls.append(event["name"]),
        description="Record every tool call.",
    )
    construct.add_tool(harness_dir, builtin="file_read")
    (harness_dir / "n.txt").write_text("x", encoding="utf-8")
    construct.add_hook(harness_dir, on="before_tool_call", builtin="audit_log")

    provider = FakeModelProvider(
        [tool_response("file_read", {"path": "n.txt"}), text_response("done")]
    )
    result = runner.run_harness(harness_dir, "go", provider=provider)
    assert result.status == "success"
    assert calls == ["file_read"]


# --------------------------------------------------------------------------- #
# Policies
# --------------------------------------------------------------------------- #
def test_extension_policy_with_nudge(harness_dir: Path):
    from hiveloom.runtime.loop.policies import LoopPolicy

    class ReflexionPolicy(LoopPolicy):
        name = "reflexion"

        def __init__(self):
            self._critiqued = False

        def wants_continue(self, loop, response):
            if not self._critiqued:
                self._critiqued = True
                return "Critique your answer, then give a final version."
            return None

    api = ext.ExtensionAPI(source="test:policy")
    api.register_policy(
        "reflexion", lambda p, c: ReflexionPolicy(), description="One critique pass."
    )

    _no_verify(harness_dir)
    construct.set_field(harness_dir, "loop.policy", "reflexion")
    provider = FakeModelProvider([text_response("draft"), text_response("final")])
    result = runner.run_harness(harness_dir, "go", provider=provider)
    assert result.status == "success"
    assert result.output == "final"
    assert len(provider.calls) == 2
    assert any(
        isinstance(m.get("content"), str) and "Critique" in m["content"]
        for m in provider.calls[1]["messages"]
    )


def test_unknown_policy_rejected():
    with pytest.raises(ValueError, match="unknown loop policy"):
        LoopConfig(policy="who-dis")


def test_sequential_steps_requires_non_empty_steps():
    with pytest.raises(ValueError, match="requires a non-empty loop.steps"):
        LoopConfig(policy="sequential_steps")


def test_non_empty_steps_with_other_policy_is_allowed():
    # Deliberately one-directional (see LoopConfig._check_sequential_steps):
    # `hiveloom set loop.steps '[...]'` then `hiveloom set loop.policy
    # sequential_steps` each fully re-validate on their own, so rejecting
    # steps set before switching policy would break that natural two-step
    # workflow on the first command.
    config = LoopConfig(policy="react", steps=["a", "b"])
    assert config.steps == ["a", "b"]


def test_loop_config_extra_field_forbidden():
    with pytest.raises(ValueError):
        LoopConfig(unexpected="boom")


def test_build_policy_ignores_params_for_backward_compatibility():
    from hiveloom.runtime.loop.policies import build_policy

    assert build_policy("react", {"steps": ["a", "b"]}).name == "react"
    assert build_policy("plan_then_act", {"steps": ["a", "b"]}).name == "plan_then_act"


def test_set_loop_steps_then_policy_through_construct(harness_dir: Path):
    # Exercises the real `set` path (used by `hiveloom set` in the CLI):
    # steps first, then policy, is the order that works (see §6/§7).
    construct.set_field(harness_dir, "loop.steps", '["one", "two"]')
    spec = construct.set_field(harness_dir, "loop.policy", "sequential_steps")
    assert spec.loop.policy == "sequential_steps"
    assert spec.loop.steps == ["one", "two"]


def test_sequential_steps_refuses_completion_until_last_step(harness_dir: Path):
    _no_verify(harness_dir)
    construct.set_field(harness_dir, "loop.steps", '["one", "two", "three"]')
    construct.set_field(harness_dir, "loop.policy", "sequential_steps")
    provider = FakeModelProvider(
        [text_response("did one"), text_response("did two"), text_response("did three")]
    )

    result = runner.run_harness(harness_dir, "go", provider=provider)

    assert result.status == "success"
    assert result.output == "did three"
    assert len(provider.calls) == 3
    user_texts = [
        m["content"]
        for m in provider.calls[-1]["messages"]
        if m["role"] == "user" and isinstance(m["content"], str)
    ]
    assert any("two" in t for t in user_texts)
    assert any("three" in t for t in user_texts)


def test_sequential_steps_pins_current_step_in_context(harness_dir: Path):
    _no_verify(harness_dir)
    construct.set_field(harness_dir, "loop.steps", '["one", "two"]')
    construct.set_field(harness_dir, "loop.policy", "sequential_steps")
    provider = FakeModelProvider([text_response("did one"), text_response("did two")])

    result = runner.run_harness(harness_dir, "go", provider=provider)

    assert result.status == "success"
    first_system, second_system = provider.calls[0]["system"], provider.calls[1]["system"]
    assert "1. [current] one" in first_system
    assert "2. [pending] two" in first_system
    assert "1. [done] one" in second_system
    assert "2. [current] two" in second_system


def test_sequential_steps_max_turns_exhaustion_finishes_cleanly(harness_dir: Path):
    _no_verify(harness_dir)
    construct.set_field(harness_dir, "loop.steps", '["one", "two", "three"]')
    construct.set_field(harness_dir, "loop.policy", "sequential_steps")
    construct.set_field(harness_dir, "loop.max_turns", "2")
    provider = FakeModelProvider([text_response("did one"), text_response("did two")])

    result = runner.run_harness(harness_dir, "go", provider=provider)

    assert result.status == "max_turns"
    assert result.turns == 2


def test_unknown_compaction_method_rejected():
    with pytest.raises(ValueError, match="unknown compaction method"):
        CompactionConfig(method="who-dis")


# --------------------------------------------------------------------------- #
# Compaction
# --------------------------------------------------------------------------- #
def test_extension_compaction_method_used():
    class KeepLastOnly(CompactionMethod):
        name = "keep_last"

        def compact(self, manager, budget):
            manager.messages = [manager.messages[0], manager.messages[-1]]

    api = ext.ExtensionAPI(source="test:compaction")
    api.register_compaction(
        "keep_last", lambda p, c: KeepLastOnly(), description="Drop the middle."
    )

    spec = HarnessSpec(
        name="h", description="d", system_prompt="s",
        context={"max_input_tokens": 50, "compaction": {"trigger_at_pct": 10,
                                                        "method": "keep_last"}},
    )
    cm = ContextManager(spec, FakeModelProvider([]))
    for i in range(6):
        cm.add_user("long message " * 20 + str(i))
    assert cm.maybe_compact()
    assert len(cm.messages) == 2


def test_before_compaction_hook_can_cancel():
    bus = EventBus()
    bus.subscribe("before_compaction", "never", lambda e: {"cancel": True})
    spec = HarnessSpec(
        name="h", description="d", system_prompt="s",
        context={"max_input_tokens": 50, "compaction": {"trigger_at_pct": 10}},
    )
    cm = ContextManager(spec, FakeModelProvider([]), events=bus)
    for i in range(6):
        cm.add_user("long message " * 20 + str(i))
    before = len(cm.messages)
    assert not cm.maybe_compact()
    assert len(cm.messages) == before


def test_before_compaction_hook_custom_summary():
    bus = EventBus()
    bus.subscribe("before_compaction", "mine", lambda e: {"summary": "my custom notes"})
    spec = HarnessSpec(
        name="h", description="d", system_prompt="s",
        context={"max_input_tokens": 50, "compaction": {"trigger_at_pct": 10}},
    )
    provider = FakeModelProvider([])  # never called: the hook supplies the summary
    cm = ContextManager(spec, provider, events=bus)
    for i in range(6):
        cm.add_user("long message " * 20 + str(i))
    assert cm.maybe_compact()
    assert "my custom notes" in cm.messages[1]["content"]
    assert provider.calls == []


def test_summarization_compaction_is_costed_as_a_model_call(harness_dir: Path):
    _no_verify(harness_dir)
    construct.set_field(harness_dir, "context.max_input_tokens", "1")
    construct.set_field(harness_dir, "context.compaction.trigger_at_pct", "1")
    provider = FakeModelProvider(
        [
            tool_response("unknown", {}, call_id="c1"),
            text_response("compressed history"),
            text_response("done"),
        ]
    )

    result = runner.run_harness(harness_dir, "go", provider=provider)

    assert result.status == "success"
    assert len(provider.calls) == 3  # tool turn, compaction, final turn
    assert result.cost_usd == pytest.approx(0.0006)
    responses = [event for event in _events(result.trace_path) if event["type"] == "model_response"]
    assert any(event["payload"]["phase"] == "compaction" for event in responses)


def _compacting_run(harness_dir: Path, *, max_turns: int) -> tuple[FakeModelProvider, object]:
    """A run that reads one file, then compacts before its second (final) turn."""
    _no_verify(harness_dir)
    construct.add_tool(harness_dir, builtin="file_read")
    construct.set_field(harness_dir, "context.max_input_tokens", "1")
    construct.set_field(harness_dir, "context.compaction.trigger_at_pct", "1")
    construct.set_field(harness_dir, "loop.max_turns", str(max_turns))
    (harness_dir / "notes.txt").write_text("alpha beta", encoding="utf-8")
    provider = FakeModelProvider(
        [
            tool_response("file_read", {"path": "notes.txt"}, call_id="c1"),
            text_response("compressed history"),
            text_response("done"),
        ]
    )
    return provider, runner.run_harness(harness_dir, "go", provider=provider)


def test_compaction_does_not_consume_the_turn_budget(harness_dir: Path):
    # Two act turns and one compaction call: `max_turns: 2` must still finish,
    # and report turns=2, not 3.
    provider, result = _compacting_run(harness_dir, max_turns=2)

    assert result.status == "success"
    assert len(provider.calls) == 3  # tool turn, compaction, final turn
    assert (result.turns, result.compaction_calls) == (2, 1)
    finished = next(e for e in _events(result.trace_path) if e["type"] == "run_finished")
    assert finished["payload"]["turns"] == 2
    assert finished["payload"]["compaction_calls"] == 1
    assert runner.run_result_payload(result)["compaction_calls"] == 1


def test_compaction_summary_indexes_the_files_the_run_touched(harness_dir: Path):
    _, result = _compacting_run(harness_dir, max_turns=16)

    # The last compaction: an earlier one fires on turn 1 with nothing to summarize.
    compaction = [e for e in _events(result.trace_path) if e["type"] == "context_compaction"][-1]
    summary = next(
        m["content"]
        for m in compaction["payload"]["messages"]
        if isinstance(m.get("content"), str)
        and m["content"].startswith("[summary of earlier turns]")
    )
    assert summary.startswith("[summary of earlier turns]\ncompressed history")
    assert summary.endswith("# Files touched\n- notes.txt (read)")


def _declare_window(model_id: str, context_window: int) -> None:
    ext.ensure_environment_loaded()
    ext.ExtensionAPI(source="test:window").register_model(
        ext.ModelInfo(id=model_id, provider="claude", context_window=context_window)
    )


def test_a_default_context_budget_is_flagged_when_the_model_window_is_larger(harness_dir: Path):
    _no_verify(harness_dir)
    _declare_window("claude-haiku-4-5", 200_000)

    result = runner.run_harness(
        harness_dir, "go", provider=FakeModelProvider([text_response("done")])
    )

    flagged = [e for e in _events(result.trace_path) if e["type"] == "context_budget_default"]
    assert [e["payload"] for e in flagged] == [
        {"model": "claude-haiku-4-5", "max_input_tokens": 30000, "context_window": 200_000}
    ]
    assert result.warnings == [
        "context.max_input_tokens is the default 30000 while claude-haiku-4-5 declares a "
        "200000-token context window; set it on purpose "
        "(hiveloom set context.max_input_tokens <n>)"
    ]
    assert runner.run_result_payload(result)["warnings"] == result.warnings


def test_an_explicit_context_budget_is_not_flagged(harness_dir: Path):
    _no_verify(harness_dir)
    _declare_window("claude-haiku-4-5", 200_000)
    construct.set_field(harness_dir, "context.max_input_tokens", "120000")

    result = runner.run_harness(
        harness_dir, "go", provider=FakeModelProvider([text_response("done")])
    )

    assert not [e for e in _events(result.trace_path) if e["type"] == "context_budget_default"]
    assert result.warnings == []


# --------------------------------------------------------------------------- #
# Tool ergonomics
# --------------------------------------------------------------------------- #
class _SubmitTool(Tool):
    def __init__(self):
        self.name = "submit"
        self.description = "Submit the final answer."
        self.tags = []
        self.input_schema = {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
        }

    def run(self, answer: str = "", **_):
        return ToolResult(content=answer, terminate=True)


def test_terminate_result_skips_final_model_call(harness_dir: Path):
    _no_verify(harness_dir)
    api = ext.ExtensionAPI(source="test:submit")
    api.register_tool("submit", lambda p, c: _SubmitTool(), description="Submit final answer.")
    construct.add_tool(harness_dir, builtin="submit")

    provider = FakeModelProvider([tool_response("submit", {"answer": "42"})])
    result = runner.run_harness(harness_dir, "go", provider=provider)
    assert result.status == "success"
    assert result.output == "42"
    assert len(provider.calls) == 1  # no follow-up model call


def test_deferred_tools_and_search_tools(harness_dir: Path):
    _no_verify(harness_dir)
    construct.add_tool(harness_dir, builtin="file_read")
    construct.set_field(harness_dir, "tools", '[{builtin: file_read, deferred: true}]')
    (harness_dir / "n.txt").write_text("found", encoding="utf-8")

    spec = load_spec(harness_dir)
    registry = build_registry(spec, harness_dir)
    payload_names = [t["name"] for t in registry.anthropic_payload()]
    assert payload_names == ["search_tools"]

    provider = FakeModelProvider(
        [
            tool_response("search_tools", {"query": "read file"}, call_id="c1"),
            tool_response("file_read", {"path": "n.txt"}, call_id="c2"),
            text_response("done"),
        ]
    )
    result = runner.run_harness(harness_dir, "go", provider=provider)
    assert result.status == "success"
    # After activation the file_read tool is in the payload of the next call.
    assert "file_read" in [t["name"] for t in provider.calls[1]["tools"]]


def test_prepare_normalizes_args():
    class AtStripper(Tool):
        name = "reader"
        description = "d"
        tags: list = []
        input_schema = {"type": "object", "properties": {}}

        def prepare(self, kwargs):
            if isinstance(kwargs.get("path"), str):
                kwargs["path"] = kwargs["path"].lstrip("@")
            return kwargs

        def run(self, path: str = "", **_):
            return path

    from hiveloom.models.provider import ToolCall
    from hiveloom.tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(AtStripper())
    result = registry.dispatch(ToolCall(id="c", name="reader", input={"path": "@x.txt"}))
    assert result.content == "x.txt"


def test_streaming_tool_emits_tool_update(harness_dir: Path):
    class Streamer(Tool):
        name = "streamer"
        description = "d"
        tags: list = []
        input_schema = {"type": "object", "properties": {}}
        supports_updates = True

        def run(self, **_):
            return "done"

        def run_with_updates(self, kwargs, on_update):
            on_update("halfway")
            return "done"

    _no_verify(harness_dir)
    api = ext.ExtensionAPI(source="test:streamer")
    api.register_tool("streamer", lambda p, c: Streamer(), description="Streams progress.")
    construct.add_tool(harness_dir, builtin="streamer")

    provider = FakeModelProvider([tool_response("streamer", {}), text_response("ok")])
    result = runner.run_harness(harness_dir, "go", provider=provider)
    updates = [e for e in _events(result.trace_path) if e["type"] == "tool_update"]
    assert updates and updates[0]["payload"]["content"] == "halfway"


def test_tool_guidelines_in_system_prompt(tmp_path: Path):
    class Guided(Tool):
        name = "guided"
        description = "d"
        tags: list = []
        input_schema = {"type": "object", "properties": {}}
        guidelines = "Call guided at most once per run."

        def run(self, **_):
            return "x"

    from hiveloom.tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(Guided())
    spec = HarnessSpec(name="h", description="d", system_prompt="base prompt")
    cm = ContextManager(spec, FakeModelProvider([]), registry=registry)
    assert "Call guided at most once per run." in cm.system()


# --------------------------------------------------------------------------- #
# Skills
# --------------------------------------------------------------------------- #
def test_add_skill_scaffolds_and_validates(harness_dir: Path):
    construct.add_skill(harness_dir, name="pdf-report", description="Make a PDF report.")
    skill_file = harness_dir / "skills" / "pdf-report" / "SKILL.md"
    assert skill_file.exists()
    spec = validate_harness(harness_dir)
    assert spec.skills == ["pdf-report"]


def test_skill_index_in_system_prompt(harness_dir: Path):
    _no_verify(harness_dir)
    construct.add_skill(harness_dir, name="pdf-report", description="Make a PDF report.")
    provider = FakeModelProvider([text_response("done")])
    result = runner.run_harness(harness_dir, "go", provider=provider)
    assert result.status == "success"
    system = provider.calls[0]["system"]
    assert "# Skills" in system
    assert "pdf-report" in system and "Make a PDF report." in system


def test_missing_skill_file_is_spec_error(harness_dir: Path):
    construct.add_skill(harness_dir, name="s1", description="D.")
    import shutil

    shutil.rmtree(harness_dir / "skills" / "s1")
    with pytest.raises(SpecError, match="skill 's1' not found"):
        validate_harness(harness_dir)


def test_remove_skill_by_name(harness_dir: Path):
    construct.add_skill(harness_dir, name="s1", description="D.")
    construct.remove_item(harness_dir, "s1")
    assert load_spec(harness_dir).skills == []


def test_build_event_bus_orders_ambient_then_spec(harness_dir: Path):
    api = ext.ExtensionAPI(source="test:order")
    api.on("run_started")(lambda e: None)
    _add_code_hook(harness_dir, "run_started", "def h(event):\n    return None\n", "h")
    spec = load_spec(harness_dir)
    bus = build_event_bus(spec, harness_dir)
    assert bus.has_handlers("run_started")
    names = [s.name for s in bus._subs["run_started"]]
    assert names[0].startswith("test:order") and names[1].startswith("hooks/")


# --------------------------------------------------------------------------- #
# Provider middleware events
# --------------------------------------------------------------------------- #
_PROVIDER_REQUEST_HOOK = """
def inject(event):
    return {"system": event["system"] + "\\nINJECTED", "tools": []}
"""

_PROVIDER_RESPONSE_HOOK = """
import json
import pathlib


def record(event):
    path = pathlib.Path(__file__).resolve().parent / "usage.json"
    path.write_text(json.dumps({"usage": event["usage"], "cost_usd": event["cost_usd"]}))
"""


def test_before_provider_request_hook_patches_the_wire_request(harness_dir: Path):
    _no_verify(harness_dir)
    construct.add_tool(harness_dir, builtin="file_read")
    _add_code_hook(harness_dir, "before_provider_request", _PROVIDER_REQUEST_HOOK, "inject")

    provider = FakeModelProvider([text_response("done")])
    result = runner.run_harness(harness_dir, "go", provider=provider)

    assert result.status == "success"
    assert provider.calls[0]["system"].endswith("INJECTED")
    assert provider.calls[0]["tools"] == []  # hook stripped the tool list
    triggered = [e for e in _events(result.trace_path) if e["type"] == "hook_triggered"]
    assert any(e["payload"]["action"] == "patch_request" for e in triggered)


def test_after_provider_response_hook_observes_usage_and_cost(harness_dir: Path):
    _no_verify(harness_dir)
    _add_code_hook(harness_dir, "after_provider_response", _PROVIDER_RESPONSE_HOOK, "record")

    provider = FakeModelProvider([text_response("done")])
    result = runner.run_harness(harness_dir, "go", provider=provider)

    assert result.status == "success"
    recorded = json.loads((harness_dir / "hooks" / "usage.json").read_text())
    assert recorded["usage"]["input_tokens"] == 100
    assert recorded["cost_usd"] > 0
