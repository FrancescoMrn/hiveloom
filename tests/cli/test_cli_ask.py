"""``hiveloom ask`` and ``hiveloom requests``: a project without a server."""

from __future__ import annotations

import json

import pytest
from serve_client import build_harness
from typer.testing import CliRunner

from hiveloom import serve
from hiveloom.cli import app
from hiveloom.harness import construct
from hiveloom.harness.project import load_project
from hiveloom.models.fake import FakeModelProvider, text_response, tool_response
from hiveloom.serve import HarnessServer

TOTAL = json.dumps({"total": 12.5, "currency": "EUR"})
PURPOSE = "Paper work of a small company."
SCHEMA = {
    "type": "object",
    "required": ["invoice", "year"],
    "properties": {"invoice": {"type": "string"}, "year": {"type": "integer"}},
}


@pytest.fixture
def cli(monkeypatch):
    """Run a command against a scripted model: ``cli([answers], *arguments)``."""
    calls: list[dict] = []

    def call(answers, *arguments, code=0):
        provider = FakeModelProvider(
            [text_response(a) if isinstance(a, str) else a for a in answers]
        )
        provider.calls = calls

        def server(*args, **kwargs):
            return HarnessServer(*args, provider_factory=lambda: provider, **kwargs)

        monkeypatch.setattr(serve, "HarnessServer", server)
        result = CliRunner().invoke(app, list(arguments))
        assert result.exit_code == code, result.output
        return json.loads(result.output) if "--json" in arguments else result.output

    call.calls = calls
    return call


@pytest.fixture
def project(tmp_path, cli):
    root = tmp_path / "app" / "hiveloom"
    made = cli(
        [], "init", str(root), "--project", "acme", "--description", PURPOSE, "--json"
    )
    assert made["description"] == PURPOSE
    invoices = build_harness(root / "harnesses" / "invoices", output_schema=True)
    (invoices / "schemas" / "input.json").write_text(json.dumps(SCHEMA))
    construct.set_field(invoices, "input_schema", value="./schemas/input.json")
    build_harness(root / "harnesses" / "payroll")
    return root


def _fill(question="", **fields):
    return tool_response("start_task", {"fields": fields, "question": question})


def test_words_reach_the_right_harness_and_a_question_can_be_answered(project, cli):
    # The folder of the application works: the project is found in hiveloom/.
    where = ["-d", str(project.parent), "--json"]
    first = cli(["invoices", _fill("Which year?", invoice="7")], "ask", "Total of 7?", *where)
    assert (first["harness"], first["kind"], first["missing"]) == ("invoices", "reply", ["year"])
    then = cli(
        [_fill(invoice="7", year=2026), TOTAL],
        "ask", "2026", "--session", first["session_id"], *where,
    )
    assert (then["kind"], then["input"]) == ("result", {"invoice": "7", "year": 2026})
    assert then["reply"]["parsed_output"] == json.loads(TOTAL)


def test_what_a_person_sees(project, cli):
    where = ["-d", str(project)]
    said = cli(["invoices", _fill("Which year?", invoice="7")], "ask", "Total of 7?", *where)
    assert "-> invoices" in said and "Which year?" in said and "needs year" in said
    assert "--session ses_" in said
    nobody = cli(["none"], "ask", "Draft a contract.", *where, code=1)
    assert "unrouted" in nobody and "hiveloom requests" in nobody
    assert "Draft a contract." in cli([], "requests", *where)
    refused = cli(["off_topic"], "ask", "Write a poem.", *where, code=1)
    assert "out_of_scope" in refused and PURPOSE in refused


def test_requests_lists_what_nobody_took(project, cli):
    where = ["-d", str(project), "--json"]
    assert cli([], "requests", *where) == {"ok": True, "project": "acme", "requests": []}
    cli(["none"], "ask", "Draft a contract.", *where, code=1)
    cli(["off_topic"], "ask", "Write a poem.", *where, code=1)
    (kept,) = cli([], "requests", *where)["requests"]
    assert (kept["status"], kept["content"]) == ("unrouted", "Draft a contract.")
    everything = cli([], "requests", "--status", "all", *where)["requests"]
    assert [r["status"] for r in everything] == ["out_of_scope", "unrouted"]


def test_a_file_and_typed_input(project, cli, tmp_path):
    paper, typed = tmp_path / "march.csv", tmp_path / "input.json"
    paper.write_text("a,b\n")
    typed.write_text(json.dumps({"invoice": "7", "year": 2026}))
    state = ["-d", str(project), "--state-dir", str(tmp_path / "state"), "--json"]
    # Only both harnesses' schemas leave a choice; payroll takes anything.
    answer = cli(
        ["invoices", TOTAL], "ask", "--input-file", str(typed), "--file", str(paper), *state
    )
    assert answer["kind"] == "result" and "march.csv" in str(cli.calls[1]["messages"])
    assert (tmp_path / "state" / "_project" / "files").is_dir()
    assert not load_project(project).state_dir.exists()


def test_a_single_harness_can_be_asked_too(tmp_path, cli):
    harness = build_harness(tmp_path / "letters")
    answer = cli(["Dear Ada"], "ask", "Write to Ada.", "-d", str(harness), "--json")
    assert (answer["harness"], answer["reply"]["content"]) == ("letters", "Dear Ada")
    again = cli(
        ["Dear Bob"], "ask", "Now to Bob.", "--session", answer["session_id"],
        "-d", str(harness), "--json",
    )
    assert again["session_id"] == answer["session_id"]
    assert len(cli.calls[-1]["messages"]) == 3
    assert "no project.yaml" in cli([], "requests", "-d", str(harness), "--json", code=3)["error"]


def test_a_failed_check_and_wrong_requests_have_their_own_exit_codes(project, cli, tmp_path):
    where = ["-d", str(project), "--json"]
    strict = cli(
        ["invoices", _fill(invoice="7")], "ask", "Total?", "--expect", "result", *where, code=1
    )
    assert (strict["status"], strict["missing"]) == ("verify_failed", ["year"])
    for wrong, message in (
        (["ask"], "say what you want"),
        (["ask", "x", "--file", str(tmp_path / "no.pdf")], "file not found"),
        (["ask", "x", "--input-file", str(tmp_path / "no.json")], "input file not found"),
        (["ask", "x", "--expect", "json"], "--expect"),
        (["ask", "x", "--session", "ses_0"], "no session"),
    ):
        assert message in cli([], *wrong, *where, code=3)["error"]
    down = cli([RuntimeError("down")], "ask", "Total?", *where, code=4)
    assert "could not choose" in down["error"]


def test_a_running_server_keeps_its_state_and_says_so(project, cli):
    with_server = HarnessServer(project, port=0)
    try:
        refused = cli([], "ask", "Total?", "-d", str(project), "--json", code=3)
        assert "already using" in refused["error"] and "/v1/messages" in refused["error"]
        assert cli([], "requests", "-d", str(project), "--json")["requests"] == []
    finally:
        with_server.server_close()


def test_a_description_belongs_to_a_project(tmp_path, cli):
    options = ["--name", "a", "--task", "b", "--description", "c", "--json"]
    assert "--project" in cli([], "init", str(tmp_path / "a"), *options, code=3)["error"]
    long = ["--project", "p", "--description", "x" * 2001, "--json"]
    assert "2000" in cli([], "init", str(tmp_path / "p"), *long, code=3)["error"]
