"""A message in words becomes the fields a harness takes, or a question."""

from __future__ import annotations

import json

import pytest
from serve_client import build_harness

from hiveloom.errors import SpecError
from hiveloom.evolve.autopilot.harvest import harvest_run
from hiveloom.harness import construct
from hiveloom.logging.hive import Hive
from hiveloom.models.fake import FakeModelProvider, text_response, tool_response
from hiveloom.runtime import runner
from hiveloom.runtime.fork import fork_points
from hiveloom.runtime.handback import Peer
from hiveloom.runtime.intake import Intake
from hiveloom.spec.io_contract import FILES_NOTE, filled_task
from hiveloom.spec.loader import load_spec

SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["invoice", "country"],
    "properties": {
        "invoice": {"type": "string"},
        "country": {"$ref": "#/$defs/country"},
        "note": {"type": "string"},
    },
    "$defs": {"country": {"type": "string", "pattern": "^[A-Z]{2}$"}},
}
FIELDS = {"invoice": "A-17", "country": "IT"}
RECORD = json.dumps({"total": 12.5, "currency": "EUR"})
WORDS = "Can you do A-17 from Italy? It is urgent."


def _with_schema(directory, schema, **options):
    harness = build_harness(directory, **options)
    (harness / "schemas" / "input.json").write_text(json.dumps(schema))
    construct.set_field(harness, "input_schema", value="./schemas/input.json")
    return harness


@pytest.fixture
def harness(tmp_path):
    return _with_schema(tmp_path / "invoices", SCHEMA, output_schema=True)


def _fill(question="", **fields):
    return tool_response("start_task", {"fields": fields, "question": question})


def _run(harness, *answers, words=WORDS, expect="any", **options):
    provider = FakeModelProvider(
        [text_response(a) if isinstance(a, str) else a for a in answers]
    )
    options.setdefault("literal_input", True)
    message = {} if "conversation" in options else {"input_value": words}
    result = runner.run_harness(
        harness, **message, provider=provider, expect=expect, fill_input=True, **options
    )
    return result, provider


def _events(result, kind=None):
    lines = open(result.trace_path, encoding="utf-8").read().splitlines()
    events = [json.loads(line) for line in lines]
    return events if kind is None else [e["payload"] for e in events if e["type"] == kind]


def test_words_become_the_fields_and_the_answer_is_checked(harness):
    context: dict = {}
    result, provider = _run(harness, _fill(**FIELDS), RECORD, context=context)
    assert (result.status, result.kind, result.input) == ("success", "result", FIELDS)
    assert result.missing == [] and context["input"] == FIELDS
    first, second = provider.calls
    assert [tool["name"] for tool in first["tools"]] == ["start_task"]
    assert second["messages"][-1]["content"] == filled_task(WORDS, FIELDS)
    assert WORDS in second["messages"][-1]["content"]
    assert _events(result, "input_filled") == [{"input": FIELDS, "by": "model"}]
    payload = runner.run_result_payload(result)
    assert payload["input"] == FIELDS and payload["missing"] == []


def test_the_first_call_is_paid_for_but_is_no_turn_and_no_fork_point(harness):
    result, _ = _run(harness, _fill(**FIELDS), RECORD)
    assert result.turns == 1
    assert runner.run_result_payload(result)["usage"]["input_tokens"] == 200
    calls = _events(result, "model_call")
    assert [call["phase"] for call in calls] == ["intake", "act"]
    assert [point.phase for point in fork_points(_events(result))] == ["act"]


def test_the_model_sees_a_tool_that_does_not_ask_it_to_invent(harness):
    _, provider = _run(harness, _fill(**FIELDS), RECORD)
    schema = provider.calls[0]["tools"][0]["input_schema"]
    assert "required" not in schema["properties"]["fields"]
    assert schema["$defs"] == SCHEMA["$defs"]
    assert "Needed: invoice, country." in provider.calls[0]["tools"][0]["description"]


def test_a_missing_field_ends_the_run_with_one_question(harness):
    result, provider = _run(harness, _fill("From which country is it?", invoice="A-17"))
    assert (result.status, result.kind) == ("success", "reply")
    assert result.output == "From which country is it?"
    assert (result.missing, result.input, len(provider.calls)) == (["country"], None, 1)
    assert _events(result, "run_finished")[0]["missing"] == ["country"]


@pytest.mark.parametrize("blank", ["", "  ", None])
def test_a_blank_value_is_a_missing_one(harness, blank):
    result, _ = _run(harness, _fill(invoice="A-17", country=blank))
    assert result.missing == ["country"] and "country" in result.output


def test_a_caller_that_takes_only_results_hears_what_is_missing(harness):
    result, provider = _run(harness, _fill("Which country?", invoice="A-17"), expect="result")
    assert (result.status, result.kind, result.missing) == ("verify_failed", "", ["country"])
    assert result.reason == "the request does not give: country"
    assert result.output == "Which country?" and len(provider.calls) == 1
    asked, provider = _run(harness, "none", expect="result")
    assert (asked.status, asked.missing, len(provider.calls)) == ("verify_failed", [], 1)


def test_a_value_that_does_not_fit_gets_one_more_try(harness):
    wrong = _fill(invoice="A-17", country="Italy")
    result, provider = _run(harness, wrong, _fill(**FIELDS), RECORD)
    assert result.input == FIELDS
    assert "does not match" in provider.calls[1]["messages"][0]["content"]
    refused, provider = _run(harness, wrong, wrong, RECORD)
    assert (refused.kind, refused.missing, len(provider.calls)) == ("reply", ["country"], 2)


def test_a_question_is_answered_in_words_and_never_as_a_result(harness):
    result, provider = _run(harness, "none", "I read invoices.", words="What do you do?")
    assert (result.status, result.kind, result.input) == ("success", "reply", None)
    assert "This message is not a task" in provider.calls[1]["system"]
    # Even a well-formed record: nothing checked what it was made from.
    record, _ = _run(harness, "none", RECORD, words="What do you do?")
    assert (record.kind, record.verdicts) == ("reply", [])


def test_without_an_output_format_the_fields_still_tell_a_result_from_words(tmp_path):
    harness = _with_schema(tmp_path / "letters", SCHEMA)
    done, _ = _run(harness, _fill(**FIELDS), "Dear Ada, ...")
    asked, _ = _run(harness, "none", "I write letters.")
    assert (done.kind, asked.kind) == ("result", "reply")


def test_no_model_is_asked_when_code_can_tell(tmp_path, harness):
    written, provider = _run(harness, RECORD, words=json.dumps(FIELDS))
    assert (written.input, len(provider.calls)) == (FIELDS, 1)
    assert _events(written, "input_filled")[0]["by"] == "code"
    assert provider.calls[0]["messages"][0]["content"] == filled_task(json.dumps(FIELDS), FIELDS)
    schema = {
        "type": "object",
        "required": ["question"],
        "properties": {"question": {"type": "string"}},
    }
    one = _with_schema(tmp_path / "answers", schema)
    result, provider = _run(one, "Because.", words="Why?")
    assert (result.input, len(provider.calls)) == ({"question": "Why?"}, 1)


def test_a_field_can_take_the_whole_message(tmp_path):
    schema = {
        "type": "object",
        "required": ["text", "language"],
        "properties": {"text": {"type": "string"}, "language": {"type": "string"}},
    }
    harness = _with_schema(tmp_path / "translate", schema)
    note = f"\n\n{FILES_NOTE}\n- files/a.pdf"
    result, provider = _run(
        harness, _fill(text="<message>", language="it"), "Ciao", words=WORDS + note
    )
    assert result.input == {"text": WORDS, "language": "it"}
    task = provider.calls[1]["messages"][0]["content"]
    assert task.count(WORDS) == 1 and task.endswith("- files/a.pdf")


def test_what_was_said_before_counts(harness):
    history = [
        {"role": "user", "content": "I have invoice A-17."},
        {"role": "assistant", "content": "From which country?"},
        {"role": "user", "content": "Italy"},
    ]
    result, provider = _run(harness, _fill(**FIELDS), RECORD, conversation=history)
    assert "I have invoice A-17." in provider.calls[0]["messages"][0]["content"]
    assert result.kind == "result"
    assert [m["content"] for m in provider.calls[1]["messages"][:2]] == [
        "I have invoice A-17.",
        "From which country?",
    ]


def test_a_task_can_be_given_back_before_it_starts(harness):
    given = {"reason": "not_mine", "note": "This is a salary.", "to": "payroll"}
    peers = [Peer("payroll", "Salaries.")]
    result, provider = _run(harness, tool_response("hand_back", given), hand_back_to=peers)
    assert (result.status, result.hand_back) == ("handed_back", given)
    assert [t["name"] for t in provider.calls[0]["tools"]] == ["start_task", "hand_back"]
    again, provider = _run(
        harness, tool_response("hand_back", {"reason": "bored"}), "none", "No.", hand_back_to=peers
    )
    assert again.kind == "reply" and "reason must be" in str(provider.calls[1]["messages"])


def test_the_limits_of_a_run_hold_for_the_first_call(harness):
    capped, provider = _run(harness, _fill(**FIELDS), cost_cap_usd=1e-9)
    assert (capped.status, provider.calls) == ("guardrail_halt", [])
    broken, _ = _run(harness, RuntimeError("down"))
    assert broken.status == "error" and "down" in broken.reason


def test_typed_input_and_plain_harnesses_are_left_alone(tmp_path, harness):
    provider = FakeModelProvider([text_response(RECORD)])
    result = runner.run_harness(harness, json.dumps(FIELDS), literal_input=True, provider=provider)
    assert (result.input, len(provider.calls)) == (None, 1)
    plain = build_harness(tmp_path / "plain")
    result, provider = _run(plain, "fine")
    assert (result.kind, len(provider.calls)) == ("result", 1)
    for schema in ({"type": "string"}, {"type": "object"}, {"$ref": "#/$defs/x", "$defs": {}}):
        (harness / "schemas" / "input.json").write_text(json.dumps(schema))
        assert Intake.of(load_spec(harness), harness) is None


def test_direct_callers_opt_in_to_words(harness):
    provider = FakeModelProvider([_fill(**FIELDS), text_response(RECORD)])
    options = {"literal_input": True, "check_input": True}
    with pytest.raises(SpecError, match="input_schema"):
        runner.run_harness(harness, WORDS, provider=provider, **options)
    with pytest.raises(SpecError, match="input_schema"):
        runner.run_harness(harness, '{"invoice": 1}', provider=provider, expect="any", **options)
    result = runner.run_harness(harness, WORDS, provider=provider, expect="any", **options)
    assert result.kind == "result"
    assert runner.dry_run(harness, WORDS, expect="any", **options)["fills_input"] is True


def test_what_did_not_start_says_nothing_about_the_harness(harness):
    done, _ = _run(harness, _fill(**FIELDS), RECORD)
    missing, _ = _run(harness, _fill(invoice="A-17"), expect="result")
    with Hive() as hive:
        assert hive.get_run(done.run_id)["task"] == filled_task(WORDS, FIELDS)
        assert hive.get_run(missing.run_id)["held_out"] == "missing_input"
        summary = hive.summary(load_spec(harness).id or "invoices")
    assert (summary["total_runs"], summary["missing_input"]) == (1, 1)
    refused = harvest_run(load_spec(harness), harness, WORDS, missing)
    assert refused == {"harvested": False, "reason": "missing_input"}
