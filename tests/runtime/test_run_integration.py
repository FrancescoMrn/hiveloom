"""End-to-end integration tests of `run` on the example harness (fake provider)."""

from __future__ import annotations

import json
import logging
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fixture_paths import HARNESSES

from hiveloom.harness import construct
from hiveloom.harness.generate.llm import FakeStrongModel, StrongModel
from hiveloom.logging.hive import Hive
from hiveloom.logging.journal import state_at
from hiveloom.logging.trace import payload_hash
from hiveloom.models.fake import FakeModelProvider, text_response, tool_response
from hiveloom.models.provider import ContextOverflowError
from hiveloom.runtime import runner
from hiveloom.spec.loader import load_spec

EXAMPLE_HARNESS = HARNESSES / "example-summarizer"

_VALID_SUMMARY = json.dumps(
    {"title": "Fox", "summary": "A fox jumps a dog.", "key_points": ["fox", "dog"]}
)


def _make_harness(tmp_path: Path) -> Path:
    target = tmp_path / "summarizer"
    shutil.copytree(EXAMPLE_HARNESS, target)
    (target / "notes.txt").write_text("The quick brown fox jumps over the lazy dog. " * 20)
    return target


def _event_types(trace_path: str) -> list[str]:
    return [json.loads(line)["type"] for line in Path(trace_path).read_text().splitlines()]


def test_full_run_success_emits_ordered_events(tmp_path: Path):
    harness = _make_harness(tmp_path)
    provider = FakeModelProvider(
        [
            tool_response("file_read", {"path": "notes.txt"}, call_id="c1"),
            text_response(_VALID_SUMMARY),
        ]
    )
    result = runner.run_harness(harness, "notes.txt", provider=provider)

    assert result.status == "success"
    assert result.output == _VALID_SUMMARY
    assert result.cost_usd > 0

    events = _event_types(result.trace_path)
    assert events[0] == "run_started"
    assert events[-1] == "run_finished"
    assert "tool_call" in events and "tool_result" in events
    assert events.count("verification_result") == 2  # output_schema + code validator
    # The conversation is journalled progressively, so a model_call references
    # the folded context rather than carrying a copy of it.
    journal = [json.loads(line) for line in Path(result.trace_path).read_text().splitlines()]
    model_call = next(e for e in journal if e["type"] == "model_call")
    assert "messages" not in model_call["payload"]
    assert model_call["payload"]["context_head"] >= 0
    state = state_at(journal, model_call["seq"], inclusive=False)
    assert state.messages and state.system
    assert payload_hash(state.messages) == model_call["payload"]["messages_hash"]


def test_verify_failure_triggers_retry_with_feedback(tmp_path: Path):
    harness = _make_harness(tmp_path)
    provider = FakeModelProvider(
        [
            text_response("not valid json at all"),
            text_response(_VALID_SUMMARY),
        ]
    )
    result = runner.run_harness(harness, "notes.txt", provider=provider)

    assert result.status == "success"
    # First attempt fails verification, second passes.
    verifications = [
        json.loads(line)
        for line in Path(result.trace_path).read_text().splitlines()
        if json.loads(line)["type"] == "verification_result"
    ]
    assert any(v["payload"]["passed"] is False for v in verifications)
    assert any(v["payload"]["passed"] is True for v in verifications)


def test_guardrail_halts_on_cost(tmp_path: Path):
    harness = _make_harness(tmp_path)
    # One response with huge output tokens: 100k out * $5/1M = $0.50 > the 0.25 limit.
    provider = FakeModelProvider([text_response(_VALID_SUMMARY, output_tokens=100_000)])
    result = runner.run_harness(harness, "notes.txt", provider=provider)

    assert result.status == "guardrail_halt"
    assert "cost" in result.reason
    assert "guardrail_triggered" in _event_types(result.trace_path)


def test_tool_allowlist_blocks_unregistered_tool(tmp_path: Path):
    harness = _make_harness(tmp_path)
    provider = FakeModelProvider(
        [
            tool_response("evil_tool", {}, call_id="c1"),
            text_response(_VALID_SUMMARY),
        ]
    )
    result = runner.run_harness(harness, "notes.txt", provider=provider)

    assert result.status == "success"  # blocked tool is surfaced, run recovers
    events = _event_types(result.trace_path)
    assert "guardrail_triggered" in events


def test_dry_run_uses_no_provider(tmp_path: Path):
    harness = _make_harness(tmp_path)
    info = runner.dry_run(harness, "notes.txt")
    assert info["name"] == "example-summarizer"
    assert "file_read" in [t["name"] for t in info["tools"]]
    assert info["estimated_input_tokens"] > 0


def test_runtime_model_override_is_in_memory(tmp_path: Path):
    harness = _make_harness(tmp_path)
    yaml_path = harness / "harness.yaml"
    original = yaml_path.read_bytes()
    configured = runner.dry_run(harness, "notes.txt")
    overridden = runner.dry_run(
        harness,
        "notes.txt",
        model_override="qwen3.5-9b",
        provider_override="openrouter",
    )

    assert yaml_path.read_bytes() == original
    assert configured["model"] != overridden["model"]
    assert overridden["runtime_config"] == {
        "requested": {"model": "qwen3.5-9b", "provider": "openrouter"},
        "resolved": {"model": "qwen3.5-9b", "provider": "openrouter"},
    }

    configured_result = runner.run_harness(
        harness,
        "literal task",
        provider=FakeModelProvider([text_response(_VALID_SUMMARY)]),
        literal_input=True,
        ingest=False,
    )
    overridden_result = runner.run_harness(
        harness,
        "literal task",
        provider=FakeModelProvider([text_response(_VALID_SUMMARY)]),
        literal_input=True,
        model_override="qwen3.5-9b",
        provider_override="openrouter",
        ingest=False,
    )
    configured_start = json.loads(Path(configured_result.trace_path).read_text().splitlines()[0])
    overridden_start = json.loads(Path(overridden_result.trace_path).read_text().splitlines()[0])

    assert yaml_path.read_bytes() == original
    assert configured_start["harness_version_hash"] != overridden_start["harness_version_hash"]
    assert overridden_start["payload"]["model"] == "qwen3.5-9b"
    assert overridden_start["payload"]["provider"] == "openrouter"


def test_custom_run_id_and_trace_dir_are_durable(tmp_path: Path):
    harness = _make_harness(tmp_path)
    trace_dir = tmp_path / "retained-traces"
    provider = FakeModelProvider([text_response(_VALID_SUMMARY)])

    result = runner.run_harness(
        harness,
        "literal task",
        provider=provider,
        literal_input=True,
        run_id="eval.case-17",
        trace_dir=trace_dir,
    )

    assert result.run_id == "eval.case-17"
    assert Path(result.trace_path) == trace_dir / "eval.case-17.jsonl"
    assert Path(result.trace_path).is_file()


def test_invalid_custom_run_id_cannot_escape_trace_dir(tmp_path: Path):
    harness = _make_harness(tmp_path)
    provider = FakeModelProvider([text_response(_VALID_SUMMARY)])

    with pytest.raises(ValueError, match="run_id must be"):
        runner.run_harness(
            harness,
            "literal task",
            provider=provider,
            literal_input=True,
            run_id="../escape",
            trace_dir=tmp_path / "traces",
        )

    assert not (tmp_path / "escape.jsonl").exists()


# --------------------------------------------------------------------------- #
# The post-run auto-propose trigger (opt-in `evolution.auto_propose`)
# --------------------------------------------------------------------------- #
_AUTO_PROPOSAL_PAYLOAD = json.dumps(
    {
        "rationale": "tighten",
        "target": {"signal": "success_rate", "expect": "increase"},
        "yaml_changes": [{"path": "loop.max_turns", "value": 10}],
    }
)


def _auto_harness(
    tmp_path: Path,
    *,
    name: str = "auto-demo",
    min_failures: int = 1,
    cooldown_hours: float = 24.0,
) -> Path:
    """A freshly-constructed harness with auto_propose opted in."""
    target = tmp_path / name
    construct.init_harness(target, name=name, task="Do a small thing.")
    construct.set_value(target, "evolution.auto_propose.enabled", True)
    construct.set_value(target, "evolution.auto_propose.min_failures", min_failures)
    construct.set_value(target, "evolution.auto_propose.cooldown_hours", cooldown_hours)
    return target


def _failing_provider() -> FakeModelProvider:
    # 300k output tokens at the $5/1M fallback rate = $1.50, over the default
    # $1.00 max_cost_usd guardrail every freshly constructed harness gets.
    return FakeModelProvider([text_response("x", output_tokens=300_000)])


class _RaisingStrongModel(StrongModel):
    """Simulates a network/API failure resolving the strong model."""

    def generate(self, *, system: str, user: str, max_tokens: int = 4096) -> str:
        raise RuntimeError("boom: no network in tests")


def test_auto_propose_drafts_after_one_failing_run(tmp_path: Path):
    harness = _auto_harness(tmp_path, min_failures=1)
    model = FakeStrongModel([_AUTO_PROPOSAL_PAYLOAD])

    result = runner.run_harness(harness, "x", provider=_failing_provider(), strong_model=model)

    assert result.status == "guardrail_halt"
    with Hive() as hive:
        proposals = hive.list_proposals(harness_name=load_spec(harness).identity)
    assert len(proposals) == 1
    assert proposals[0]["status"] == "pending"
    assert proposals[0]["trigger"] == "auto"


def test_auto_propose_second_failure_dedups_and_skips_the_model(tmp_path: Path):
    """The auto path benefits from the same dedup-before-model-call ordering
    as `evolve --propose`: a second failing run must not pay for a second
    strong-model call just because it re-attempts create_proposal."""
    harness = _auto_harness(tmp_path, min_failures=1, cooldown_hours=24.0)
    model = FakeStrongModel([_AUTO_PROPOSAL_PAYLOAD])  # only ONE response scripted

    runner.run_harness(harness, "x", provider=_failing_provider(), strong_model=model)
    with Hive() as hive:
        first = hive.list_proposals(harness_name=load_spec(harness).identity)
        assert len(first) == 1
        # Force the cooldown window open regardless of real elapsed wall-clock
        # time between the two run_harness() calls below, so the second run
        # reaches create_proposal's dedup pre-check instead of being blocked
        # by the cooldown guard first (which would prove nothing about dedup).
        hive.update_proposal(
            first[0]["id"], created_at=(datetime.now(UTC) - timedelta(hours=48)).isoformat()
        )

    runner.run_harness(harness, "x", provider=_failing_provider(), strong_model=model)

    with Hive() as hive:
        after = hive.list_proposals(harness_name=load_spec(harness).identity)
    assert len(after) == 1  # dedup held — no duplicate proposal
    assert len(model.prompts) == 1  # the strong model was never called a second time


def test_auto_propose_successful_run_creates_nothing(tmp_path: Path):
    harness = _auto_harness(tmp_path, min_failures=1)
    model = FakeStrongModel([])

    result = runner.run_harness(
        harness, "x", provider=FakeModelProvider([text_response("done")]), strong_model=model
    )

    assert result.status == "success"
    with Hive() as hive:
        assert hive.list_proposals(harness_name=load_spec(harness).identity) == []
    assert model.prompts == []


def test_auto_propose_default_disabled_makes_no_hive_proposals_query(
    tmp_path: Path, monkeypatch
):
    target = tmp_path / "plain"
    construct.init_harness(target, name="plain-demo", task="Do a small thing.")
    # evolution.auto_propose.enabled defaults to False — left untouched on purpose.

    calls: list[str] = []

    def spy_on(method: str) -> None:
        original = getattr(Hive, method)

        def spy(self, *args, **kwargs):
            calls.append(method)
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Hive, method, spy)

    spy_on("failure_count")
    spy_on("friction_summary")

    result = runner.run_harness(
        target, "x", provider=_failing_provider(), strong_model=FakeStrongModel([])
    )

    assert result.status == "guardrail_halt"
    assert calls == []  # disabled short-circuits before either gate queries the Hive
    with Hive() as hive:
        assert hive.list_proposals(harness_name="plain-demo") == []


def _recovering_provider() -> FakeModelProvider:
    # An unknown tool call is a recovered tool_error once the run then succeeds.
    return FakeModelProvider(
        [tool_response("no_such_tool", {}), text_response("done")]
    )


def _friction_harness(tmp_path: Path, *, category: str | None = None) -> Path:
    harness = _auto_harness(tmp_path, min_failures=1, cooldown_hours=24.0)
    construct.set_value(harness, "evolution.auto_propose.friction_trigger.min_events", 1)
    if category is not None:
        construct.set_value(
            harness, "evolution.auto_propose.friction_trigger.category", category
        )
    return harness


def test_auto_propose_friction_trigger_drafts_on_a_successful_run(tmp_path: Path):
    harness = _friction_harness(tmp_path, category="tool_error")
    model = FakeStrongModel([_AUTO_PROPOSAL_PAYLOAD])

    result = runner.run_harness(harness, "x", provider=_recovering_provider(), strong_model=model)

    assert result.status == "success"
    identity = load_spec(harness).identity
    with Hive() as hive:
        assert hive.friction_summary(identity, category="tool_error", recovered=True)[
            "events"
        ] >= 1
        proposals = hive.list_proposals(harness_name=identity)
    assert len(proposals) == 1
    assert proposals[0]["status"] == "pending"
    assert proposals[0]["trigger"] == "auto"
    assert len(model.prompts) == 1


_BLOCKING_ENTER = '''
def on_enter(event):
    return {"block": True, "reason": "data is stale, refresh first"}
'''


def test_auto_propose_friction_trigger_drafts_on_a_playbook_gate_refusal(tmp_path: Path):
    harness = _friction_harness(tmp_path, category="playbook_gate_refusal")
    (harness / "hooks").mkdir(exist_ok=True)
    (harness / "hooks" / "enter.py").write_text(_BLOCKING_ENTER)
    construct.add_playbook(harness, name="start", description="S", entry=True)
    construct.add_playbook(
        harness, name="gated", description="G", on_enter="hooks/enter.py:on_enter"
    )
    model = FakeStrongModel([_AUTO_PROPOSAL_PAYLOAD])
    provider = FakeModelProvider(
        [
            tool_response("switch_playbook", {"name": "gated"}, call_id="c1"),
            text_response("done"),
        ]
    )

    result = runner.run_harness(harness, "go", provider=provider, strong_model=model)

    assert result.status == "success"  # the refusal is non-fatal
    identity = load_spec(harness).identity
    with Hive() as hive:
        [refusal] = hive.list_friction(identity, category="playbook_gate_refusal")
        proposals = hive.list_proposals(harness_name=identity)
    assert (refusal["component"], refusal["recovered"]) == ("gated", True)
    assert len(proposals) == 1
    assert proposals[0]["status"] == "pending"
    assert proposals[0]["trigger"] == "auto"
    assert len(model.prompts) == 1


def test_auto_propose_friction_trigger_shares_the_failure_cooldown(tmp_path: Path):
    harness = _friction_harness(tmp_path)  # any category
    payload_two = json.dumps(
        {
            "rationale": "tighten more",
            "target": {"signal": "success_rate", "expect": "increase"},
            "yaml_changes": [{"path": "loop.max_turns", "value": 12}],
        }
    )
    model = FakeStrongModel([_AUTO_PROPOSAL_PAYLOAD, payload_two])
    identity = load_spec(harness).identity

    runner.run_harness(harness, "x", provider=_recovering_provider(), strong_model=model)
    with Hive() as hive:
        first = hive.list_proposals(harness_name=identity)
    assert len(first) == 1 and len(model.prompts) == 1

    # A failing run meeting min_failures is held by the shared cooldown.
    runner.run_harness(harness, "x", provider=_failing_provider(), strong_model=model)
    with Hive() as hive:
        assert len(hive.list_proposals(harness_name=identity)) == 1
        hive.update_proposal(
            first[0]["id"], created_at=(datetime.now(UTC) - timedelta(hours=48)).isoformat()
        )
    assert len(model.prompts) == 1

    # Once the cooldown has elapsed, the failure path drafts again.
    runner.run_harness(harness, "x", provider=_failing_provider(), strong_model=model)
    with Hive() as hive:
        after = hive.list_proposals(harness_name=identity)
    assert len(after) == 2
    assert {p["trigger"] for p in after} == {"auto"}
    assert len(model.prompts) == 2


def test_auto_propose_friction_trigger_ignores_other_categories(tmp_path: Path):
    harness = _friction_harness(tmp_path, category="retry")
    model = FakeStrongModel([_AUTO_PROPOSAL_PAYLOAD])
    identity = load_spec(harness).identity

    result = runner.run_harness(harness, "x", provider=_recovering_provider(), strong_model=model)

    assert result.status == "success"
    with Hive() as hive:
        assert hive.list_proposals(harness_name=identity) == []
    assert model.prompts == []

    runner.run_harness(harness, "x", provider=_failing_provider(), strong_model=model)
    with Hive() as hive:
        proposals = hive.list_proposals(harness_name=identity)
    assert len(proposals) == 1
    assert proposals[0]["trigger"] == "auto"


def test_auto_propose_raising_strong_model_does_not_fail_the_run(
    tmp_path: Path, caplog
):
    harness = _auto_harness(tmp_path, min_failures=1)

    with caplog.at_level(logging.WARNING, logger="hiveloom.runtime.runner"):
        result = runner.run_harness(
            harness, "x", provider=_failing_provider(), strong_model=_RaisingStrongModel()
        )

    assert result.status == "guardrail_halt"  # unaffected by the auto-propose crash
    assert caplog.messages == [
        "auto-propose failed for harness auto-demo: RuntimeError: boom: no network in tests"
    ]
    with Hive() as hive:
        assert hive.list_proposals(harness_name=load_spec(harness).identity) == []


def test_auto_propose_malformed_model_output_does_not_fail_the_run(tmp_path: Path):
    """A raising create_proposal (here: evolver.propose chokes on bad JSON) must
    not fail the run either — same never-fail discipline as trace-ingest."""
    harness = _auto_harness(tmp_path, min_failures=1)
    model = FakeStrongModel(["not valid json at all"])

    result = runner.run_harness(harness, "x", provider=_failing_provider(), strong_model=model)

    assert result.status == "guardrail_halt"
    with Hive() as hive:
        assert hive.list_proposals(harness_name=load_spec(harness).identity) == []


def test_context_overflow_recovery_compacts_and_retries(tmp_path: Path):
    """A provider context-window rejection forces a compaction and retries the
    turn instead of ending the run as an error."""
    harness = _make_harness(tmp_path)
    provider = FakeModelProvider(
        [
            tool_response("file_read", {"path": "notes.txt"}, call_id="c1"),
            ContextOverflowError("prompt is too long"),
            text_response("compact summary of earlier turns"),  # the summarize call
            text_response(_VALID_SUMMARY),
        ]
    )
    result = runner.run_harness(harness, "notes.txt", provider=provider)

    assert result.status == "success"
    assert result.output == _VALID_SUMMARY
    events = _event_types(result.trace_path)
    assert "context_compaction" in events
    assert "context_overflow_recovery" in events


def test_context_overflow_with_nothing_to_compact_is_an_error_run(tmp_path: Path):
    """Overflow on the very first call (only the task message in history)
    cannot be recovered and must surface as an error run, not a crash."""
    harness = _make_harness(tmp_path)
    provider = FakeModelProvider([ContextOverflowError("prompt is too long")])
    result = runner.run_harness(harness, "notes.txt", provider=provider)

    assert result.status == "error"
    assert "ContextOverflowError" in result.reason
