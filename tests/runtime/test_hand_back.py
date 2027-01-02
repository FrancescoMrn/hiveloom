"""A routed run may give its task back; every other run cannot."""

from __future__ import annotations

import json

from serve_client import build_harness

from hiveloom.harness import construct
from hiveloom.logging.hive import Hive
from hiveloom.models.fake import FakeModelProvider, text_response, tool_response
from hiveloom.runtime import runner
from hiveloom.runtime.handback import Peer
from hiveloom.spec.loader import load_spec

PEERS = [Peer("payroll", "Answers questions about salaries.")]


def _run(harness, *answers, peers=PEERS):
    provider = FakeModelProvider(list(answers))
    result = runner.run_harness(
        harness, "Pay Ada", literal_input=True, provider=provider, hand_back_to=peers
    )
    return result, provider


def _tools(provider):
    return {tool["name"]: tool for tool in provider.calls[0]["tools"]}


def test_the_tool_ends_the_run_without_an_answer(tmp_path):
    harness = build_harness(tmp_path / "invoices", output_schema=True)
    given = {"reason": "not_mine", "note": "This is about a salary.", "to": "payroll"}
    result, provider = _run(harness, tool_response("hand_back", given), text_response("late"))
    assert (result.status, result.kind, result.output) == ("handed_back", "", "")
    assert result.hand_back == given and result.reason == given["note"]
    assert len(provider.calls) == 1
    assert "payroll: Answers questions about salaries." in _tools(provider)["hand_back"][
        "description"
    ]
    payload = runner.run_result_payload(result)
    assert payload["ok"] is False and payload["hand_back"] == given


def test_a_run_nobody_routed_has_no_such_tool(tmp_path):
    harness = build_harness(tmp_path / "invoices")
    _, provider = _run(harness, text_response("fine"), peers=None)
    assert "hand_back" not in _tools(provider)
    _, alone = _run(harness, text_response("fine"), peers=[])
    assert "to" not in _tools(alone)["hand_back"]["input_schema"]["properties"]


def test_an_unknown_reason_is_refused_and_an_unknown_harness_ignored(tmp_path):
    harness = build_harness(tmp_path / "invoices")
    result, provider = _run(
        harness,
        tool_response("hand_back", {"reason": "bored", "note": "x"}, call_id="a"),
        tool_response("hand_back", {"reason": "too_big", "note": "x", "to": "nobody"}, call_id="b"),
    )
    assert (result.status, len(provider.calls)) == ("handed_back", 2)
    assert result.hand_back == {"reason": "too_big", "note": "x", "to": ""}


def test_a_playbook_that_narrows_the_tools_keeps_it(tmp_path):
    harness = build_harness(tmp_path / "invoices")
    construct.add_tool(harness, builtin="file_read")
    construct.set_value(
        harness,
        "playbooks",
        [
            {"name": "a", "description": "A.", "entry": True, "tools": []},
            {"name": "b", "description": "B."},
        ],
    )
    _, provider = _run(harness, text_response("fine"))
    assert set(_tools(provider)) == {"switch_playbook", "hand_back"}


def test_a_task_given_back_says_nothing_about_the_harness(tmp_path):
    harness = build_harness(tmp_path / "invoices")
    construct.set_value(harness, "evolution.autopilot.enabled", True)
    result, _ = _run(harness, tool_response("hand_back", {"reason": "too_big", "note": "Year."}))
    key = load_spec(harness).identity
    with Hive() as hive:
        summary = hive.summary(key)
        assert (summary["total_runs"], summary["handed_back"]) == (0, 1)
        assert hive.failure_count(key) == 0 and hive.recent_failures(key) == []
        assert hive.get_run(result.run_id)["status"] == "handed_back"
    cases = list((harness / ".hiveloom").rglob("*.jsonl"))
    assert not any("Pay Ada" in path.read_text() for path in cases if "traces" not in path.parts)
    assert json.loads(open(result.trace_path).read().splitlines()[-1])["payload"]["hand_back"]
