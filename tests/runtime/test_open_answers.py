"""``expect="any"``: a harness with a result format may also answer in words."""

from __future__ import annotations

import json

import pytest
from serve_client import build_harness

from hiveloom.evolve.autopilot.harvest import harvest_outcome, harvest_run
from hiveloom.harness import construct
from hiveloom.logging.hive import Hive
from hiveloom.models.fake import FakeModelProvider, text_response
from hiveloom.runtime import runner
from hiveloom.spec.io_contract import is_result_attempt
from hiveloom.spec.loader import load_spec

RECORD = json.dumps({"total": 12.5, "currency": "EUR"})
WRONG = json.dumps({"total": "a lot"})
WORDS = "I read the total from the last page. Which invoice do you mean?"


@pytest.fixture
def harness(tmp_path):
    return build_harness(tmp_path / "invoices", output_schema=True)


def _run(harness, *answers, expect="any", **options):
    provider = FakeModelProvider([text_response(answer) for answer in answers])
    result = runner.run_harness(
        harness, "Hello", literal_input=True, provider=provider, expect=expect, **options
    )
    return result, provider


def _events(result, kind):
    lines = open(result.trace_path, encoding="utf-8").read().splitlines()
    return [e["payload"] for e in map(json.loads, lines) if e["type"] == kind]


def test_words_are_a_reply_and_no_check_judged_them(harness):
    result, provider = _run(harness, WORDS)
    assert (result.status, result.kind, result.output) == ("success", "reply", WORDS)
    assert len(provider.calls) == 1 and result.verdicts == []
    assert _events(result, "run_finished")[0]["kind"] == "reply"
    assert runner.run_result_payload(result)["kind"] == "reply"


def test_a_record_is_a_checked_result(harness):
    result, _ = _run(harness, RECORD)
    assert (result.status, result.kind) == ("success", "result")
    assert [v.passed for v in result.verdicts] == [True]


def test_a_wrong_record_is_refused_and_words_do_not_get_around_it(harness):
    result, provider = _run(harness, WRONG, WORDS, WORDS, WORDS, WORDS)
    assert (result.status, result.kind) == ("verify_failed", "")
    assert len(provider.calls) > 1
    fixed, _ = _run(harness, WRONG, RECORD)
    assert (fixed.status, fixed.kind) == ("success", "result")


def test_an_empty_answer_is_not_a_reply(harness):
    result, provider = _run(harness, "", WORDS)
    assert (result.status, result.kind) == ("success", "reply")
    assert len(provider.calls) == 2


def test_the_default_stays_strict_and_says_nothing_new_to_the_model(harness):
    result, provider = _run(harness, WORDS, RECORD, expect="result")
    assert (result.status, result.kind) == ("success", "result")
    assert "Two kinds of answer" not in provider.calls[0]["system"]
    assert "expect" not in _events(result, "run_started")[0]
    _, opened = _run(harness, WORDS)
    assert opened.calls[0]["system"].startswith(provider.calls[0]["system"])
    assert "Two kinds of answer" in opened.calls[0]["system"]


def test_without_a_result_format_every_answer_is_the_result(tmp_path):
    harness = build_harness(tmp_path / "desk")
    construct.add_validator(harness, builtin="regex_match", pattern="^OK")
    result, provider = _run(harness, WORDS, "OK then")
    assert (result.status, result.kind, result.output) == ("success", "result", "OK then")
    assert "Two kinds of answer" not in provider.calls[0]["system"]


def test_guardrails_hold_for_a_reply_too(harness):
    construct.add_guardrail(harness, builtin="regex_output_filter", pattern="secret")
    result, provider = _run(harness, "the secret is 42", WORDS)
    assert (result.kind, result.output) == ("reply", WORDS)
    assert len(provider.calls) == 2


def test_a_record_is_checked_in_whatever_playbook_the_model_stayed(harness):
    construct.set_value(
        harness,
        "playbooks",
        [
            {"name": "talk", "description": "Questions.", "entry": True},
            {"name": "record", "description": "Invoices."},
        ],
    )
    result, _ = _run(harness, WRONG, WRONG, WRONG, WRONG)
    assert result.status == "verify_failed"


def test_an_unknown_expectation_is_refused(harness):
    with pytest.raises(ValueError, match="expect must be one of"):
        _run(harness, WORDS, expect="anything")


@pytest.mark.parametrize(
    ("output", "attempt"),
    [
        (RECORD, True),
        ("  \n[1, 2]", True),
        ("[]", True),
        ('[{"a": 1}]', True),
        ('{"cut": "off', True),
        (f"```json\n{RECORD}\n```", True),
        (f"```\n{RECORD}\n```", True),
        ("The record would be {}.", False),
        ("[Note] nothing was attached.", False),
        ("```python\nprint(1)\n```", False),
        ("42 invoices came in.", False),
    ],
)
def test_what_looks_like_a_result(output, attempt):
    assert is_result_attempt(output) is attempt


def test_a_plain_number_is_a_result_only_where_the_format_is_one(harness, tmp_path):
    assert _run(harness, "42")[0].kind == "reply"
    (harness / "schemas" / "output.json").write_text(json.dumps({"type": "integer"}))
    result, _ = _run(harness, "42")
    assert result.kind == "result" and result.verdicts[0].passed


def test_replies_are_in_the_hive_and_in_no_rate(harness):
    kept = [_run(harness, RECORD)[0]]
    replies = [_run(harness, WORDS)[0] for _ in range(3)]
    key, version = load_spec(harness).identity, kept[0].execution.behavior_hash
    with Hive() as hive:
        summary = hive.summary(key)
        assert (summary["total_runs"], summary["success_rate"]) == (1, 1.0)
        assert (summary["plain_replies"], summary["handed_back"]) == (3, 0)
        assert [(v["runs"], v["swapped_runs"]) for v in summary["versions"]] == [(1, 0)]
        assert [r["run_id"] for r in hive.recent_successes(key, 5)] == [kept[0].run_id]
        assert [r["run_id"] for r in hive.recall(key, limit=9)] == [kept[0].run_id]
        assert len(hive.recall(key, status="any", limit=9)) == 4
        assert hive.failure_count(key, version=version) == 0
        assert hive.get_run(replies[0].run_id)["held_out"] == "plain_reply"


def test_a_reply_becomes_a_case_only_with_the_right_answer(harness):
    construct.set_value(harness, "evolution.autopilot.enabled", True)
    result, _ = _run(harness, WORDS)
    spec = load_spec(harness)
    assert harvest_run(spec, harness, "Hello", result)["reason"] == "plain_reply"
    with Hive() as hive:
        ignored = harvest_outcome(hive, result.run_id, "success", harness_dir=harness)
        corrected = harvest_outcome(
            hive,
            result.run_id,
            "failure",
            harness_dir=harness,
            corrected_output=json.loads(RECORD),
        )
    assert ignored == {"harvested": False, "reason": "plain_reply"}
    assert corrected["harvested"] is True and "total" in str(corrected["expected_fields"])
