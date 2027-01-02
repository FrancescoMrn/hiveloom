"""Files, data, one-shot runs, outcomes, OpenAPI and access rules of `hiveloom serve`."""

from __future__ import annotations

import base64
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import pytest
import yaml
from serve_client import KEY, Script, build_harness, serving

from hiveloom.errors import SpecError
from hiveloom.evolve.autopilot.dataset import LivingDataset
from hiveloom.harness import construct
from hiveloom.models.fake import tool_response
from hiveloom.runtime.safety import confine
from hiveloom.serve import HarnessServer, simple

INPUT_SCHEMA = {
    "type": "object",
    "required": ["invoice_id"],
    "properties": {"invoice_id": {"type": "string"}, "amount": {"$ref": "#/$defs/money"}},
    "additionalProperties": False,
    "$defs": {"money": {"type": "number", "minimum": 0}},
}
VENDORS = [
    {"vendor_id": "V-100", "name": "Acme GmbH", "vat_rate": 0.19, "active": True, "tags": ["a"]},
    {"vendor_id": "V-101", "name": "Globex Inc", "vat_rate": 0.0, "active": False},
]


def _typed(directory: Path) -> Path:
    build_harness(directory, output_schema=True)
    (directory / "schemas" / "input.json").write_text(json.dumps(INPUT_SCHEMA))
    construct.set_value(directory, "input_schema", "./schemas/input.json")
    return directory


def _reader(directory: Path, *paths: str) -> tuple[Path, Script]:
    """A harness whose run reads ``paths`` with file_read, then answers."""
    build_harness(directory)
    construct.add_tool(directory, builtin="file_read")
    steps = [tool_response("file_read", {"path": p}, call_id=f"c{i}") for i, p in enumerate(paths)]
    script = Script(
        lambda messages: (
            steps[len(script.calls) - 1 :][:1][0] if len(script.calls) <= len(steps) else "done"
        )
    )  # noqa: E501
    return directory, script


# -- files ------------------------------------------------------------------- #


def test_an_uploaded_file_is_readable_by_the_run(tmp_path):
    harness, script = _reader(tmp_path / "h", "files/inv 401.txt")
    boundary = "xYz"
    content = b"total\r\n--not the boundary\r\n12\x00\xff"
    multipart = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="ttl_seconds"\r\n\r\n60\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            'filename="../../inv 401.bin"\r\nContent-Type: application/octet-stream\r\n\r\n'
        ).encode()
        + content
        + f"\r\n--{boundary}--\r\n".encode()
    )
    with serving(harness, script) as client:
        status, _headers, raw = client.raw(
            "POST",
            "/v1/files",
            multipart,
            {"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        binary = json.loads(raw)
        text = client.ok(
            "POST",
            "/v1/harnesses/h/files",
            {"name": "inv 401.txt", "content_base64": base64.b64encode(b"IBAN 7").decode()},
        )
        run = client.ok("POST", "/v1/runs", {"input": "read it", "file_ids": [text["file_id"]]})
        listed = client.ok("GET", "/v1/files")["files"]
        client.ok("DELETE", f"/v1/files/{text['file_id']}")
        gone = client.call("GET", f"/v1/files/{text['file_id']}")
        used = client.call("POST", "/v1/runs", {"input": "x", "file_ids": [text["file_id"]]})
        stored = client.server.engine.runtime("h").state.files.root / binary["file_id"]
        assert stored.read_bytes() == content
    assert status == 201 and binary["name"] == "inv 401.bin" and binary["bytes"] == len(content)
    assert binary["expires_at"] and text["expires_at"] is None
    assert run["ok"] and "IBAN 7" in json.dumps(script.calls[1][-1])
    assert "- files/inv 401.txt" in script.calls[0][-1]["content"]
    assert {f["file_id"] for f in listed} == {binary["file_id"], text["file_id"]}
    assert gone[0] == used[0] == 404 and used[1]["code"] == "file_not_found"


def test_expired_files_and_bad_uploads(tmp_path, monkeypatch):
    encoded = base64.b64encode(b"x" * 100).decode()
    with serving(build_harness(tmp_path / "h")) as client:
        stored = client.ok(
            "POST", "/v1/files", {"name": "a.txt", "content_base64": encoded, "ttl_seconds": 60}
        )
        state = client.server.engine.runtime("h").state
        with state.transaction() as db:
            db.execute("UPDATE files SET expires_at = '2020-01-01T00:00:00Z'")
        assert client.call("GET", f"/v1/files/{stored['file_id']}")[0] == 404
        state.purge_expired()
        assert not (state.files.root / stored["file_id"]).exists()
        for body, code in (
            ({"name": "..", "content_base64": encoded}, "invalid_file"),
            ({"name": "a", "content_base64": "%%"}, "invalid_base64"),
            ({"name": "a", "content_base64": encoded, "ttl_seconds": 0}, "invalid_ttl"),
            ({"name": "a", "content_base64": encoded, "ttl_seconds": True}, "invalid_ttl"),
            ({"name": "a", "content_base64": encoded, "path": "x"}, "unknown_field"),
        ):
            status, refused = client.call("POST", "/v1/files", body)
            assert (status, refused["code"]) == (400, code), body
        monkeypatch.setattr(simple, "MAX_UPLOAD_BYTES", 50)
        assert client.call("POST", "/v1/files", {"name": "a", "content_base64": encoded})[0] == 413


def test_two_files_with_one_name_both_reach_the_session(tmp_path):
    harness, script = _reader(tmp_path / "h")
    with serving(harness, script) as client:
        first, second = (
            client.ok("POST", "/v1/files", {"name": "a.txt", "content_base64": data})["file_id"]
            for data in ("MQ==", "Mg==")
        )
        ses = client.ok("POST", "/v1/sessions", {"file_ids": [first]})["session_id"]
        client.ok("POST", f"/v1/sessions/{ses}/messages", {"content": "go", "file_ids": [second]})
    note = script.calls[0][-1]["content"]
    assert "- files/a.txt\n" in note and f"- files/a-{second}.txt" in note


# -- data -------------------------------------------------------------------- #


def test_data_is_replaced_upserted_described_and_deleted(tmp_path):
    with serving(build_harness(tmp_path / "h")) as client:
        path = "/v1/data/vendors"
        put = client.ok("PUT", path, {"primary_key": "vendor_id", "records": VENDORS})
        changed = [{"vendor_id": "V-101", "name": "Globex SA"}, {"vendor_id": "V-102", "n": 1}]
        upserted = client.ok("POST", f"{path}/upsert", {"records": changed})
        got = client.ok("GET", path)
        database = client.server.engine.runtime("h").state.data.root / "vendors.db"
        with sqlite3.connect(database) as db:
            rows = db.execute("SELECT vendor_id, name, vat_rate FROM records ORDER BY 1").fetchall()
        refused = [
            client.call("POST", f"{path}/upsert", {"primary_key": "name", "records": changed}),
            client.call("PUT", path, {"primary_key": "vendor_id", "records": [VENDORS[0]] * 2}),
            client.call("PUT", path, {"primary_key": "vendor_id", "records": [{"name": "x"}]}),
            client.call("PUT", path, {"records": ["x"]}),
            client.call("PUT", "/v1/data/..%2Fetc", {"records": []}),
            client.call("POST", "/v1/data/new/upsert", {"records": changed}),
        ]
        assert client.ok("GET", path) == got  # a refused write changes nothing
        assert [c["collection"] for c in client.ok("GET", "/v1/data")["collections"]] == ["vendors"]
        client.ok("DELETE", path)
        assert client.call("GET", path)[0] == 404 and not database.exists()
    assert put["count"] == 2 and upserted["count"] == got["count"] == 3
    assert {f["name"]: f["type"] for f in put["fields"]} == {
        "vendor_id": "string", "name": "string", "vat_rate": "number", "active": "boolean",
        "tags": "array",
    }  # fmt: skip
    # An upsert replaces the record: what it leaves out is gone, not kept.
    assert rows == [
        ("V-100", "Acme GmbH", 0.19), ("V-101", "Globex SA", None), ("V-102", None, None),
    ]  # fmt: skip
    assert [r[1]["code"] for r in refused] == [
        "primary_key_mismatch", "duplicate_key", "invalid_record", "invalid_record",
        "invalid_collection", "primary_key_required",
    ]  # fmt: skip


def test_records_are_read_in_pages_and_searched(tmp_path):
    records = [
        {"id": n, "name": f"Vendor {n}", "note": "100% café" if n == 7 else "a_b"}
        for n in range(1, 11)
    ]
    changed = []
    with serving(build_harness(tmp_path / "h"), on_storage_changed=changed.append) as client:
        client.ok("PUT", "/v1/data/vendors", {"primary_key": "id", "records": records})
        path = "/v1/data/vendors/records"
        first = client.ok("GET", f"{path}?limit=4")
        rest = client.ok("GET", f"{path}?limit=200&after={first['next']}")
        found = client.ok("GET", f"{path}?search={quote('100% CAF')}")
        literal = client.ok("GET", f"{path}?search={quote('aXb')}")
        refused = [
            client.call("GET", f"{path}?after=x"),
            client.call("GET", f"{path}?limit=0"),
            client.call("GET", "/v1/data/nothing/records"),
        ]
        client.ok("POST", "/v1/files", {"name": "a.txt", "content_base64": "MQ=="})
        usage = client.server.storage_usage()["h"]
        client.ok("DELETE", "/v1/data/vendors")
    assert first["records"] == records[:4] and first["matching"] == 10
    assert rest["records"] == records[4:] and rest["next"] is None
    assert [r["id"] for r in found["records"]] == [7] and found["matching"] == 1
    assert literal["records"] == [] and literal["next"] is None
    assert [r[1]["code"] for r in refused] == [
        "invalid_page", "invalid_limit", "collection_not_found",
    ]  # fmt: skip
    assert usage["files"] == 1 and usage["files_bytes"] == 1
    assert [(c["collection"], c["count"]) for c in usage["collections"]] == [("vendors", 10)]
    assert changed == ["h", "h", "h"]


LOOKUP = """
import os, sqlite3
from pathlib import Path
from hiveloom.tools import tool

@tool(description="Look a vendor up.")
def vendor(vendor_id: str) -> str:
    db = sqlite3.connect("file:data/vendors.db?mode=ro", uri=True)
    row = db.execute("SELECT name FROM records WHERE vendor_id = ?", (vendor_id,)).fetchone()
    found = [row[0], Path("files/note.txt").read_text()]
    for private in PRIVATE:
        try:
            found.append("LEAK " + str(len(Path(private).read_bytes())))
        except OSError as exc:
            found.append("hidden")
    return " | ".join(found)
"""


@pytest.mark.skipif(confine.available_backend() == "none", reason="no process sandbox here")
def test_a_confined_tool_queries_data_but_not_the_server_state(tmp_path):
    project = tmp_path / "app"
    harness = build_harness(project / "harnesses" / "desk")
    other = build_harness(project / "harnesses" / "other")
    (project / "project.yaml").write_text("project: app\n")
    private = [str(h / ".hiveloom" / "serve" / "sessions.db") for h in (harness, other)]
    (harness / "tools" / "lookup.py").write_text(f"PRIVATE = {private!r}\n{LOOKUP}")
    construct.add_tool(
        harness, code="tools/lookup.py:vendor", description="Look up.", confined=True
    )
    script = Script(
        lambda messages: (
            tool_response("vendor", {"vendor_id": "V-100"}, call_id="c1")
            if len(script.calls) == 1
            else "done"
        )
    )
    with serving(project, script) as client:
        client.ok(
            "PUT",
            "/v1/harnesses/desk/data/vendors",
            {"primary_key": "vendor_id", "records": VENDORS},
        )
        note = client.ok(
            "POST", "/v1/harnesses/desk/files", {"name": "note.txt", "content_base64": "bm90ZQ=="}
        )
        client.ok(
            "POST",
            "/v1/harnesses/desk/messages",
            {"content": "who?", "file_ids": [note["file_id"]]},
        )
    assert "Acme GmbH | note | hidden | hidden" in json.dumps(script.calls[1][-1])


# -- runs -------------------------------------------------------------------- #


def test_typed_input_is_checked_before_any_model_call(tmp_path):
    script = Script(lambda messages: json.dumps({"total": 1, "currency": "EUR"}))
    with serving(_typed(tmp_path / "h"), script) as client:
        for bad in ({"amount": 1}, {"invoice_id": "I", "amount": -1}, "free text", ["x"]):
            status, refused = client.call("POST", "/v1/runs", {"input": bad})
            assert (status, refused["code"]) == (422, "invalid_input"), bad
        assert script.calls == []
        good = {"invoice_id": "INV-1", "amount": 2}
        run = client.ok("POST", "/v1/runs", {"input": good})
        client.ok("POST", "/v1/runs", {"input": json.dumps(good)})  # already serialized
        status, _ = client.call("POST", "/v1/messages", {"input": {"amount": 1}})
        chat = client.ok("POST", "/v1/messages", {"content": "a plain follow-up"})
    assert run["parsed_output"] == {"total": 1, "currency": "EUR"} and "trace_path" not in run
    assert json.loads(script.calls[0][-1]["content"]) == good
    assert status == 422 and chat["ok"]


def test_an_async_run_is_polled_then_read_from_its_journal(tmp_path):
    with serving(build_harness(tmp_path / "h")) as client:
        status, accepted = client.call("POST", "/v1/runs", {"input": "x", "mode": "async"})
        done = client.until_done(f"/v1/runs/{accepted['run_id']}")
        state = client.server.engine.runtime("h").state
        with state.transaction() as db:
            db.execute("UPDATE runs SET finished_at = '2020-01-01T00:00:00Z'")
        state.purge_expired()
        later = client.ok("GET", f"/v1/runs/{accepted['run_id']}")
        journal = client.raw("GET", f"/v1/traces/{accepted['run_id']}")[2]
        unknown = client.call("GET", "/v1/runs/run_0000000000000000")
    assert status == 202 and done["output"] == later["output"] == "answer to: x"
    assert later["usage"]["input_tokens"] == 100 and later["cost_usd"] == done["cost_usd"]
    assert json.loads(journal.splitlines()[0])["type"] == "run_started"
    assert unknown[0] == 404


def test_a_queued_run_can_be_stopped_before_it_starts(tmp_path):
    entered, opened = threading.Event(), threading.Event()

    def reply(messages):
        entered.set()
        assert opened.wait(15)
        return "ok"

    script = Script(reply)
    with serving(build_harness(tmp_path / "h"), script, concurrency=1) as client:
        with ThreadPoolExecutor() as pool:
            first = pool.submit(client.ok, "POST", "/v1/runs", {"input": "one"})
            assert entered.wait(10)
            _status, queued = client.call("POST", "/v1/runs", {"input": "two", "mode": "async"})
            full = client.call("POST", "/v1/runs", {"input": "three"})
            client.ok("POST", f"/v1/runs/{queued['run_id']}/stop", {"reason": "not needed"})
            stopped = client.ok("GET", f"/v1/runs/{queued['run_id']}")
            opened.set()
            first.result(20)
    assert full[0] == 429
    assert stopped["status"] == "stopped" and stopped["reason"] == "not needed"
    assert len(script.calls) == 1


def test_an_isolated_run_sees_the_harness_files_but_cannot_change_them(tmp_path):
    harness, script = _reader(tmp_path / "h", "reference/rules.txt", ".env", "secrets.txt")
    (harness / "reference").mkdir()
    (harness / "reference" / "rules.txt").write_text("rule one")
    (harness / ".env").write_text("TOKEN=abc123")
    (tmp_path / "outside.txt").write_text("outside")
    (harness / "secrets.txt").symlink_to(tmp_path / "outside.txt")
    with serving(harness, script, isolate_runs=True) as client:
        client.ok("POST", "/v1/runs", {"input": "go"})
    said = json.dumps(script.calls[-1])
    assert "rule one" in said and "abc123" not in said and "outside\\n" not in said


# -- outcomes ---------------------------------------------------------------- #


def test_a_correction_becomes_a_graded_case(tmp_path):
    harness = _typed(tmp_path / "h")
    construct.set_value(harness, "evolution.autopilot.enabled", True)
    LivingDataset(harness).save_contract(
        {
            "criteria": [
                {
                    "id": "right-total",
                    "says": "the total is right",
                    "check": {"kind": "json_field", "field": "total"},
                }
            ]
        }
    )
    script = Script(lambda messages: json.dumps({"total": 1, "currency": "EUR"}))
    with serving(harness, script) as client:
        run = client.ok("POST", "/v1/runs", {"input": {"invoice_id": "INV-401"}})
        body = {
            "run_id": run["run_id"],
            "outcome": "failure",
            "detail": "the clerk corrected it",
            "corrected_output": {"total": 1250.5, "currency": "USD", "lines": [1], "note": "x"},
        }
        recorded = client.ok("POST", "/v1/outcomes", body)
        refined = {**body, "corrected_output": {"total": 1250.75, "currency": "USD"}}
        client.ok("POST", "/v1/outcomes", refined)
        bad = [
            client.call("POST", "/v1/outcomes", {**body, "outcome": "meh"}),
            client.call("POST", "/v1/outcomes", {**body, "run_id": "run_0000000000000000"}),
            client.call("POST", "/v1/outcomes", {**body, "run_id": "../../x"}),
        ]
    dataset = LivingDataset(harness)
    (case,) = dataset.working()
    assert recorded["harvest"]["expected_fields"] == ["currency", "right-total"]
    assert case.expected == {"right-total": 1250.75, "currency": "USD"}
    assert json.loads(case.input) == {"invoice_id": "INV-401"}
    contract = dataset.load_contract()
    assert [c.id for c in contract.criteria] == ["right-total", "currency"]
    assert dataset.regression() == []  # the failed label took the case out of the holdout
    assert [status for status, _ in bad] == [400, 404, 400]


def test_outcomes_of_later_turns_and_of_file_runs(tmp_path):
    harness = build_harness(tmp_path / "h")
    construct.set_value(harness, "evolution.autopilot.enabled", True)
    with serving(harness) as client:
        ses = client.ok("POST", "/v1/sessions")["session_id"]
        path = f"/v1/sessions/{ses}/messages"
        client.ok("POST", path, {"content": "my order is 7"})
        turn = client.ok("POST", path, {"content": "cancel it"})
        client.ok("POST", "/v1/outcomes", {"run_id": turn["run_id"], "outcome": "failure"})
        file_id = client.ok("POST", "/v1/files", {"name": "a", "content_base64": "MQ=="})["file_id"]
        with_file = client.ok("POST", "/v1/runs", {"input": "read", "file_ids": [file_id]})
        skipped = client.ok(
            "POST", "/v1/outcomes", {"run_id": with_file["run_id"], "outcome": "failure"}
        )
    (case,) = LivingDataset(harness).working()
    # On its own "cancel it" could not be replayed; the case carries the thread.
    assert case.input == (
        "Conversation so far:\nuser: my order is 7\nassistant: answer to: my order is 7\n\n"
        "Current message:\ncancel it"
    )
    assert skipped["harvest"] == {"harvested": False, "reason": "depends_on_uploaded_files"}


# -- contract, projects, access ----------------------------------------------- #


def _refs(node):
    if isinstance(node, dict):
        if isinstance(node.get("$ref"), str):
            yield node["$ref"]
        for value in node.values():
            yield from _refs(value)
    elif isinstance(node, list):
        for value in node:
            yield from _refs(value)


def test_openapi_describes_the_routes_and_embeds_the_schemas(tmp_path):
    with serving(_typed(tmp_path / "h")) as client:
        document = client.ok("GET", "/v1/harnesses/h/openapi.json")
        assert client.ok("GET", "/v1/openapi.json") == document
    assert document["openapi"] == "3.1.0"
    schemas = document["components"]["schemas"]
    assert schemas["HarnessInput"]["required"] == ["invoice_id"]
    assert schemas["HarnessOutput"]["properties"]["currency"] == {
        "$ref": "#/components/schemas/HarnessOutput/$defs/code"
    }
    for reference in set(_refs(document)):
        node = document
        for part in reference.removeprefix("#/").split("/"):
            node = node[part]
    prefix = "/v1/harnesses/h/"
    described = {
        tuple("*" if part.startswith("{") else part for part in path[len(prefix) :].split("/")): {
            method.upper() for method in item if method != "parameters"
        }
        for path, item in document["paths"].items()
    }
    served = {route: set(methods) for route, methods in simple._ROUTES.items()}
    # Two routes are for operators and tooling, not for a generated client.
    del served[("runs", "*", "model")], served[("openapi.json",)]
    assert described == served
    operations = [
        operation["operationId"]
        for item in document["paths"].values()
        for method, operation in item.items()
        if method != "parameters"
    ]
    assert len(operations) == len(set(operations))


def _project(root: Path) -> Path:
    for slug in ("invoices", "support"):
        build_harness(root / "harnesses" / slug)
    (root / "project.yaml").write_text(
        yaml.safe_dump({"project": "acme", "serve": {"cors_origins": ["https://app.example"]}})
    )
    return root


def test_a_project_serves_every_harness_separately(tmp_path):
    with serving(_project(tmp_path / "hiveloom")) as client:
        listed = client.ok("GET", "/v1/harnesses")
        health = client.raw("GET", "/healthz", headers={"X-API-Key": ""})
        ses = client.ok("POST", "/v1/harnesses/support/sessions")["session_id"]
        statuses = {
            path: client.call("GET", path)[0]
            for path in (
                f"/v1/harnesses/support/sessions/{ses}",
                f"/v1/harnesses/invoices/sessions/{ses}",
                f"/v1/sessions/{ses}",
                "/v1/harnesses/nope/sessions",
            )
        }
        run = client.ok("POST", "/v1/harnesses/invoices/runs", {"input": "x"})
        foreign = client.call(
            "POST",
            "/v1/harnesses/support/outcomes",
            {"run_id": run["run_id"], "outcome": "success"},
        )
        cors = client.raw("OPTIONS", "/v1/harnesses", headers={"Origin": "https://app.example"})
        other = client.raw("OPTIONS", "/v1/harnesses", headers={"Origin": "https://evil.example"})
        client.server.remove_harness("support")
        assert client.call("GET", "/v1/harnesses/support/sessions")[0] == 404
    assert listed["project"] == "acme"
    assert [h["slug"] for h in listed["harnesses"]] == ["invoices", "support"]
    assert listed["harnesses"][0]["evolved"] == 0 and listed["harnesses"][0]["version_hash"]
    assert json.loads(health[2])["harnesses"] == 2
    assert list(statuses.values()) == [200, 404, 404, 404] and foreign[0] == 404
    assert cors[1]["Access-Control-Allow-Origin"] == "https://app.example"
    assert "Access-Control-Allow-Origin" not in other[1]


def test_every_route_but_health_needs_the_key(tmp_path):
    with serving(build_harness(tmp_path / "h")) as client:
        routes = [
            (method, "/v1/" + "/".join("x" if part == "*" else part for part in route))
            for route, methods in simple._ROUTES.items()
            for method in methods
        ]
        for method, path in [*routes, ("GET", "/v1/harnesses"), ("POST", "/runs")]:
            for headers in ({"X-API-Key": ""}, {"X-API-Key": "wrong"}, {"X-API-Key": "é"}):
                encoded = {k: v.encode("utf-8").decode("latin-1") for k, v in headers.items()}
                assert client.call(method, path, {}, encoded)[0] == 401, (method, path)
        assert client.call("GET", "/healthz", headers={"X-API-Key": ""})[0] == 200
        assert client.call("DELETE", "/v1/files")[1]["code"] == "method_not_allowed"


def test_without_a_key_a_web_page_cannot_drive_the_server(tmp_path, monkeypatch):
    monkeypatch.delenv("HIVELOOM_API_KEY", raising=False)
    with serving(build_harness(tmp_path / "h"), api_key=None) as client:
        page = {"Origin": "https://evil.example"}
        status, refused = client.call("POST", "/v1/runs", {"input": "x"}, page)
        assert client.ok("POST", "/v1/runs", {"input": "x"})["ok"]
    assert (status, refused["code"]) == (403, "origin_not_allowed")


# -- embedding --------------------------------------------------------------- #

EXTENSION = """
def hiveloom_extension(hive):
    from hiveloom.tools.registry import FunctionTool
    def stamp() -> str:
        return "VERSION"
    hive.register_function_tool(stamp, description="Stamp.")
"""


def _versioned(directory: Path, version: str) -> Path:
    build_harness(directory)
    (directory / "ext.py").write_text(EXTENSION.replace("VERSION", version))
    raw = yaml.safe_load((directory / "harness.yaml").read_text())
    raw.update(id="hl-000000000001", extensions=["ext.py"], tools=[{"builtin": "stamp"}])
    (directory / "harness.yaml").write_text(yaml.safe_dump(raw))
    return directory


def test_a_harness_is_replaced_without_losing_state_or_running_work(tmp_path):
    entered, opened = threading.Event(), threading.Event()
    script = Script()

    def reply(messages):
        if messages[-1]["content"] == "slow":
            entered.set()
            assert opened.wait(15)
            return "slow done"
        if messages[-1]["role"] == "user" and isinstance(messages[-1]["content"], str):
            return tool_response("stamp", {}, call_id="c1")
        return json.dumps(messages[-1])

    script.reply = reply
    old, new = _versioned(tmp_path / "v1", "first"), _versioned(tmp_path / "v2", "second")
    records = []
    broken = build_harness(tmp_path / "v3")
    (broken / "harness.yaml").write_text("name: [")
    with serving(
        {}, script, state_dir=tmp_path / "state", on_run_finished=records.append
    ) as client:
        assert client.call("GET", "/v1/harnesses")[1]["harnesses"] == []
        client.server.load_harness("desk", old)
        base = "/v1/harnesses/desk"
        ses = client.ok("POST", f"{base}/sessions")["session_id"]
        first = client.ok("POST", f"{base}/sessions/{ses}/messages", {"content": "a"})
        with ThreadPoolExecutor() as pool:
            slow = pool.submit(client.ok, "POST", f"{base}/runs", {"input": "slow"})
            assert entered.wait(10)
            client.server.load_harness("desk", new)
            second = client.ok("POST", f"{base}/sessions/{ses}/messages", {"content": "b"})
            opened.set()
            in_flight = slow.result(20)
        with pytest.raises(SpecError):
            client.server.load_harness("desk", broken)
        third = client.ok("POST", f"{base}/sessions/{ses}/messages", {"content": "c"})
        trace = client.raw("GET", f"{base}/traces/{first['run_id']}")
        usage = client.server.storage_usage()["desk"]
    assert "first" in first["output"] and "second" in second["output"]
    assert "second" in third["output"]  # a version that cannot load changes nothing
    assert in_flight["version_hash"] == first["version_hash"] != second["version_hash"]
    assert trace[0] == 200 and usage["sessions_bytes"] > 0
    record = records[0]
    assert (record.slug, record.session_id, record.message_id) == ("desk", ses, first["message_id"])
    assert record.trigger == "api" and record.result["parsed_output"] is None
    assert record.result["usage"]["input_tokens"] == 200 and record.duration_ms >= 0
    assert Path(record.trace_path).is_file() and record.started_at <= record.finished_at


def test_reporting_and_internal_hooks(tmp_path):
    def failing(record):
        raise RuntimeError("control plane is down")

    seen = []

    def internal(method, path, body):
        seen.append((method, path, body))
        return 200, {"ok": True}

    with serving(
        build_harness(tmp_path / "h"), on_run_finished=failing, internal_handler=internal
    ) as client:
        run = client.ok("POST", "/v1/runs", {"input": "x"}, **{"X-Hiveloom-Trigger": "schedule"})
        client.ok("POST", "/internal/reload", {"harnesses": []})
        assert client.call("POST", "/internal/reload", {}, {"X-API-Key": "no"})[0] == 401
    assert run["ok"] and seen == [("POST", "/internal/reload", {"harnesses": []})]
    with serving(tmp_path / "h") as client:
        assert client.call("POST", "/internal/reload", {})[0] == 404


def test_two_harnesses_cannot_claim_the_same_extension_name(tmp_path):
    first, second = _versioned(tmp_path / "a", "one"), _versioned(tmp_path / "b", "two")
    with pytest.raises(SpecError, match="harness 'b' cannot be served: .*already registered"):
        HarnessServer({"a": first, "b": second}, port=0, api_key=KEY)
