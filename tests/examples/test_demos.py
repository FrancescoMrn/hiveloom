"""The three demos behind one backend, offline: a scripted model, everything else real.

The model is a function here, so what is under test is the demo itself: its MCP
server, its shell and spill store, its retrieval tool, its validators, and the
project file that serves the three together.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest
from fixture_paths import REPO_ROOT
from serve_client import Script, serving

from hiveloom import __version__
from hiveloom.harness import construct
from hiveloom.harness.project import load_project
from hiveloom.models.fake import text_response, tool_response
from hiveloom.models.provider import ModelResponse, ToolCall, Usage

DEMOS = REPO_ROOT / "harnesses"
# The demo starts its server with `uv run --with fastmcp`, which downloads it.
# This stand-in gives the same `@mcp.tool` decorator from the installed `mcp`.
FASTMCP = """
from mcp.server import MCPServer


class FastMCP(MCPServer):
    def tool(self, function):
        return super().tool()(function)
"""


@pytest.fixture()
def demos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("HIVELOOM_TRUST", "always")
    root = tmp_path / "harnesses"
    shutil.copytree(DEMOS, root, ignore=shutil.ignore_patterns(".hiveloom", "__pycache__", ".env"))
    (tmp_path / "shim").mkdir()
    (tmp_path / "shim" / "fastmcp.py").write_text(FASTMCP)
    triage = root / "ticket-triage"
    construct.set_value(triage, "mcp_servers.0.command", sys.executable)
    construct.set_value(triage, "mcp_servers.0.args", ["mcp_server.py"])
    construct.set_value(triage, "mcp_servers.0.env", {"PYTHONPATH": str(tmp_path / "shim")})
    return root


def _tool_text(messages: list[dict[str, Any]]) -> list[str]:
    """What each tool call so far returned, as the model reads it."""
    blocks = [b for m in messages if isinstance(m["content"], list) for b in m["content"]]
    results = [b["content"] for b in blocks if b.get("type") == "tool_result"]
    return [r if isinstance(r, str) else "".join(p.get("text", "") for p in r) for r in results]


def _triage(messages: list[dict[str, Any]]) -> ModelResponse:
    results = _tool_text(messages)
    if not results:
        return tool_response("mcp__tickets__list_tickets", {"status": "open"})
    tickets = sorted(set(re.findall(r"TCK-\d+", results[0])))
    if len(results) == 1:
        calls = [
            ToolCall(id=f"read-{t}", name="mcp__tickets__get_ticket", input={"ticket_id": t})
            for t in tickets
        ]
        blocks = [
            {"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls
        ]
        return ModelResponse(
            text="", tool_calls=calls, stop_reason="tool_use", content_blocks=blocks,
            usage=Usage(input_tokens=100, output_tokens=20),
        )
    # The first report leaves a ticket out; the validator's feedback names it.
    told = json.dumps(messages[-1]["content"])
    listed = tickets if "missing from the report" in told else tickets[1:]
    entry = {"category": "bug", "priority": "normal", "reason": "From the ticket body."}
    return text_response(json.dumps({"tickets": [{"id": t, **entry} for t in listed]}))


def _investigate(messages: list[dict[str, Any]]) -> ModelResponse:
    results = _tool_text(messages)
    if not results:
        return tool_response("shell", {"command": "cat data/service.log"})
    handle = re.search(r"tr_[0-9a-zA-Z_-]+", results[0])
    assert handle, results[0][:400]
    if len(results) == 1:
        return tool_response(
            "search_tool_result", {"handle": handle[0], "query": "ERROR"}, call_id="search"
        )
    # The search ignores case, so it also counts `errors=` on the SUMMARY line.
    # Trusting that number is wrong by one, and the validator says so.
    corrected = "count ERROR lines only" in json.dumps(messages[-1]["content"])
    count = re.search(r"errors=(\d+)" if corrected else r"(\d+) match", results[not corrected])
    digest = re.search(r"digest=(\S+)", results[0])  # in the tail of the preview
    assert digest and count, results
    return text_response(
        json.dumps(
            {
                "dominant_failure_code": "POOL_EXHAUSTED",
                "error_count": int(count[1]),
                "build_digest": digest[1],
            }
        )
    )


def _retrieve(messages: list[dict[str, Any]]) -> ModelResponse:
    results = _tool_text(messages)
    if not results:
        return tool_response(
            "search_and_verify_records", {"query": "PostgreSQL query performance", "limit": 5}
        )
    ids = [c["record_id"] for c in json.loads(results[0])["candidates"]][:3]
    return text_response(json.dumps({"selected": [{"record_id": i, "reason": "x"} for i in ids]}))


def test_the_three_demos_answer_as_one_backend(demos: Path):
    models = {"triage": _triage, "investigate": _investigate, "rank": _retrieve}
    script = Script(lambda messages: models[_task(messages)](messages))
    with serving(demos, script) as client:
        assert client.ok("GET", "/healthz")["ok"]
        listed = client.ok("GET", "/v1/harnesses")
        assert listed["project"] == "hiveloom-demos"
        assert [h["slug"] for h in listed["harnesses"]] == [
            "log-forensics", "ranked-retrieval", "ticket-triage",
        ]

        triage = client.ok("POST", "/v1/harnesses/ticket-triage/runs", {"input": "triage"})
        assert triage["status"] == "success", triage
        assert triage["turns"] == 4  # list, read them all at once, a gap, the fixed report
        rows = (demos / "ticket-triage/data/tickets.jsonl").read_text().splitlines()
        still_open = {r["id"] for r in map(json.loads, rows) if r["status"] == "open"}
        assert {t["id"] for t in json.loads(triage["output"])["tickets"]} == still_open

        log = client.ok("POST", "/v1/harnesses/log-forensics/runs", {"input": "investigate"})
        assert log["status"] == "success", log
        assert log["turns"] == 5  # read, search, conclude, answer one too high, correct it
        lines = (demos / "log-forensics/data/service.log").read_text().splitlines()
        errors = [line for line in lines if " ERROR " in line]
        assert log["parsed_output"] == {
            "dominant_failure_code": "POOL_EXHAUSTED",
            "error_count": len(errors),
            "build_digest": "8F2C-77A1-DE30",
        }
        assert "8F2C-77A1-DE30" in lines[-1]

        ranked = client.ok("POST", "/v1/harnesses/ranked-retrieval/runs", {"input": "rank"})
        assert ranked["status"] == "success", ranked
        assert ranked["parsed_output"]["selected"][0]["record_id"].startswith("record-")

        wrong = client.ok(
            "POST", "/v1/harnesses/ranked-retrieval/outcomes",
            {"run_id": ranked["run_id"], "outcome": "failure", "detail": "wrong order"},
        )
        assert wrong["ok"]


def _task(messages: list[dict[str, Any]]) -> str:
    first = json.dumps(messages[0]["content"])
    return next(word for word in ("triage", "investigate", "rank") if word in first)


def test_every_shipped_harness_pins_this_release():
    fixtures = REPO_ROOT / "tests" / "fixtures" / "harnesses"
    pins = [*DEMOS.glob("*/pyproject.toml"), *fixtures.glob("*/pyproject.toml")]
    assert len(pins) >= 10
    assert [p for p in pins if f'"hiveloom=={__version__}"' not in p.read_text()] == []
    assert list(load_project(DEMOS).harnesses()) == [
        "log-forensics", "ranked-retrieval", "ticket-triage",
    ]
