"""The UI backend: identity, discovery, and the invariants its routes rest on.

``devtools/`` is not packaged and not importable as ``hiveloom.*``, so the module
is loaded from its path. What is tested here is the behavior a UI would get
wrong silently: a spec edit must never leave an unloadable file on disk, and an
untrusted harness must not run just because the caller is local.
"""

from __future__ import annotations

import importlib.util
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from fixture_paths import HARNESSES, REPO_ROOT
from starlette.testclient import TestClient

SERVER = REPO_ROOT / "devtools" / "ui" / "server.py"
EXAMPLE = HARNESSES / "example-summarizer"


def _load():
    spec = importlib.util.spec_from_file_location("hiveloom_ui_server", SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ui = _load()


@pytest.fixture
def harness_copy(tmp_path: Path) -> Path:
    """A throwaway copy, so a test that writes a spec cannot damage the example."""
    import shutil

    target = tmp_path / "summarizer"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns(".hiveloom"))
    return target


@pytest.fixture
def client(harness_copy: Path, monkeypatch) -> TestClient:
    # An empty registry keeps the catalog to the one --dir harness, so tests do
    # not depend on what the developer running them happens to have registered.
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])
    monkeypatch.setenv("HIVELOOM_DB", str(harness_copy.parent / "ui-hive.db"))
    monkeypatch.setenv("HIVELOOM_UI_DB", str(harness_copy.parent / "workbench.db"))
    # The trust store is a real user-level file. Creating a harness records a
    # decision in it, so the tests get a home of their own rather than leaving
    # trust decisions behind on the machine that ran them.
    monkeypatch.setenv("HIVELOOM_HOME", str(harness_copy.parent / "hiveloom-home"))
    return TestClient(ui.build_app([str(harness_copy)]))


def test_slug_addresses_a_harness_by_name() -> None:
    assert ui._slug("Example Summarizer") == "example-summarizer"
    assert ui._slug("///") == "harness"


def test_catalog_lists_explicit_dirs(harness_copy: Path, monkeypatch) -> None:
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])
    found = ui._catalog([str(harness_copy)])
    assert found["example-summarizer"]["ok"] is True
    assert found["example-summarizer"]["explicit"] is True


def test_catalog_recursively_scans_a_harness_tree(tmp_path: Path, monkeypatch) -> None:
    from hiveloom.harness import construct

    root = tmp_path / "harnesses"
    parent = root / "demo"
    nested_fork = parent / ".hiveloom" / "forks" / "probe"
    construct.init_harness(parent, name="demo", task="Parent task.")
    construct.init_harness(nested_fork, name="demo", task="Fork task.")
    # A research program's candidates are full harness copies, but the engine's
    # working state: a scan that listed them would flood the rail.
    candidate = parent / ".hiveloom" / "research" / "quotes" / "candidates" / "c0"
    construct.init_harness(candidate, name="demo", task="Candidate task.")
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])

    found = ui._catalog([], [str(root)])

    assert set(found) == {"demo", "probe"}
    assert found["demo"]["path"] == str(parent.resolve())
    assert found["probe"]["path"] == str(nested_fork.resolve())


def test_scan_is_refreshed_on_each_request(tmp_path: Path, monkeypatch) -> None:
    from hiveloom.harness import construct

    root = tmp_path / "harnesses"
    construct.init_harness(root / "one", name="one", task="First.")
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])
    scan_client = TestClient(ui.build_app([], [str(root)]))
    assert [row["id"] for row in scan_client.get("/api/harnesses").json()["harnesses"]] == [
        "one"
    ]

    construct.init_harness(root / "two", name="two", task="Second.")
    assert [row["id"] for row in scan_client.get("/api/harnesses").json()["harnesses"]] == [
        "one",
        "two",
    ]


def test_broken_harness_is_a_row_not_a_crash(tmp_path: Path, monkeypatch) -> None:
    """One unloadable harness must not cost the UI every other one."""
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "harness.yaml").write_text("name: [unclosed", encoding="utf-8")
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])

    found = ui._catalog([str(broken)])
    assert found["broken"]["ok"] is False
    assert found["broken"]["error"]


def test_list_and_detail(client: TestClient) -> None:
    rows = client.get("/api/harnesses").json()["harnesses"]
    assert [r["id"] for r in rows] == ["example-summarizer"]

    detail = client.get("/api/harnesses/example-summarizer").json()
    first_spec_line = next(
        line for line in detail["yaml"].splitlines() if line.strip() and not line.startswith("#")
    )
    assert first_spec_line.startswith("schema_version:")
    assert detail["spec"]["name"] == "example-summarizer"


def test_unknown_harness_is_a_typed_404(client: TestClient) -> None:
    response = client.get("/api/harnesses/nope")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_invalid_spec_is_refused_and_rolled_back(client: TestClient, harness_copy: Path) -> None:
    """The editor is free-form YAML; a bad save must not break the harness."""
    original = (harness_copy / "harness.yaml").read_text(encoding="utf-8")

    response = client.put(
        "/api/harnesses/example-summarizer/spec",
        json={"yaml": "name: broken\nthis is: not a harness\n"},
    )
    assert response.status_code == 400
    assert (harness_copy / "harness.yaml").read_text(encoding="utf-8") == original


def test_valid_spec_is_written(client: TestClient, harness_copy: Path) -> None:
    original = (harness_copy / "harness.yaml").read_text(encoding="utf-8")
    edited = original.replace(
        "Summarize a text file into a structured JSON summary.",
        "Summarize a text file. Edited by the UI.",
    )
    assert edited != original

    assert (
        client.put("/api/harnesses/example-summarizer/spec", json={"yaml": edited}).status_code
        == 200
    )
    assert "Edited by the UI" in (harness_copy / "harness.yaml").read_text(encoding="utf-8")


def test_untrusted_harness_will_not_run(client: TestClient, monkeypatch) -> None:
    """Being a local UI is not a reason to skip the trust gate."""
    monkeypatch.setattr(ui.trust_mod, "is_trusted", lambda _path: False)

    response = client.post(
        "/api/harnesses/example-summarizer/run", json={"input": "summarize this"}
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "trust_required"


def test_run_requires_exactly_one_input_form(client: TestClient) -> None:
    both = client.post(
        "/api/harnesses/example-summarizer/run",
        json={"input": "a", "messages": [{"role": "user", "content": "b"}]},
    )
    assert both.status_code == 400
    assert client.post("/api/harnesses/example-summarizer/run", json={}).status_code == 400


def test_run_streams_ndjson(client: TestClient, monkeypatch) -> None:
    """The stream ends with a run_result frame, which is what the UI waits for."""

    class _Verdict:
        verifier, passed, feedback = "json", True, ""

    class _Result:
        status, output, turns = "success", "done", 1
        cost_usd, duration_seconds = 0.01, 0.5
        run_id, trace_path, reason = "run_test", "", ""
        artifacts: list = []
        verdicts = [_Verdict()]

    class _Event:
        def model_dump_json(self) -> str:
            return json.dumps({"type": "model_call", "seq": 0})

    def fake_run(_dir, _input, **kwargs):
        kwargs["on_event"](_Event())
        return _Result()

    monkeypatch.setattr(ui.trust_mod, "is_trusted", lambda _path: True)
    monkeypatch.setattr(ui.runner_mod, "run_harness", fake_run)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-placeholder")  # the run is faked

    with client.stream(
        "POST", "/api/harnesses/example-summarizer/run", json={"input": "go"}
    ) as response:
        assert response.status_code == 200
        frames = [json.loads(line) for line in response.iter_lines() if line.strip()]

    # The stream opens by announcing the pre-allocated run id, so the UI can
    # address stop/steer/model/playbook before the first model call returns.
    assert frames[0]["type"] == "run_accepted"
    assert frames[0]["run_id"].startswith("run_")
    assert frames[1]["type"] == "model_call"
    assert frames[-1]["type"] == "run_result"
    assert frames[-1]["ok"] is True
    assert frames[-1]["verdicts"] == [{"verifier": "json", "passed": True, "feedback": ""}]


def test_run_passes_a_control_and_the_announced_id_to_the_runtime(
    client, monkeypatch
) -> None:
    """The announced id must be the id the run actually uses, or control 404s."""
    seen: dict = {}

    class _Result:
        status, output, turns = "success", "done", 1
        cost_usd, duration_seconds = 0.01, 0.5
        run_id, trace_path, reason = "run_test", "", ""
        artifacts: list = []
        verdicts: list = []

    def fake_run(_dir, _input, **kwargs):
        seen.update(kwargs)
        return _Result()

    monkeypatch.setattr(ui.trust_mod, "is_trusted", lambda _path: True)
    monkeypatch.setattr(ui.runner_mod, "run_harness", fake_run)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-placeholder")  # the run is faked

    with client.stream(
        "POST",
        "/api/harnesses/example-summarizer/run",
        json={"input": "go"},
    ) as response:
        frames = [json.loads(line) for line in response.iter_lines() if line.strip()]

    assert seen["run_id"] == frames[0]["run_id"]
    assert seen["control"] is not None


def test_catalog_endpoint_is_the_single_source_of_names(client: TestClient) -> None:
    """The UI must never carry its own list of tool or validator names."""
    catalog = client.get("/api/catalog").json()["catalog"]
    assert "tools" in catalog and "validators" in catalog
    assert any(entry["name"] == "file_read" for entry in catalog["tools"])


def test_trajectory_detail_exposes_native_debugger_evidence(
    client: TestClient, harness_copy: Path
) -> None:
    """The workbench reads integrity, context, lineage, and artifacts from the journal."""
    from hiveloom.logging.trace import TraceWriter, payload_hash

    messages = [{"role": "user", "content": "debug this run"}]
    writer = TraceWriter(
        harness_copy / ".hiveloom" / "traces",
        run_id="run_ui_debug",
        harness_name="example-summarizer",
        version_hash="abc123def456",
    )
    writer.emit("run_started", input="debug this run", policy="react", model="fake")
    writer.emit_context_system("You are a test harness.")
    writer.emit_context_tools([{"name": "file_read", "description": "Read a file"}])
    writer.emit("context_append", message=messages[0])
    call = writer.emit(
        "model_call",
        turn=0,
        phase="act",
        num_messages=1,
        context_head=writer.context_head,
        messages_hash=payload_hash(messages),
    )
    writer.emit(
        "model_response",
        turn=0,
        phase="act",
        text="done",
        stop_reason="end_turn",
        usage={"input_tokens": 12, "output_tokens": 1},
        cost_usd=0.0001,
    )
    writer.emit("verification_result", verifier="contains", passed=True, feedback="")
    writer.emit(
        "run_finished",
        status="success",
        reason="",
        turns=1,
        cost_usd=0.0001,
        duration_seconds=0.25,
        output="done",
        artifacts=[{"kind": "summary", "data": {"answer": "done"}}],
        model_path="fake:debug",
    )

    runs = client.get("/api/harnesses/example-summarizer/runs").json()["runs"]
    assert [run["run_id"] for run in runs] == ["run_ui_debug"]

    detail = client.get("/api/runs/run_ui_debug")
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["integrity"]["ok"] is True
    assert payload["integrity"]["chained"] is True
    assert payload["integrity"]["checked"] == 8
    assert payload["fork_points"] == [
        {
            "seq": call.seq,
            "turn": 0,
            "phase": "act",
            "num_messages": 1,
            "timestamp": call.timestamp,
        }
    ]
    assert payload["run"]["verifications"][0]["verifier"] == "contains"
    assert payload["artifacts"] == [{"kind": "summary", "data": {"answer": "done"}}]
    assert payload["lineage"]["run"]["run_id"] == "run_ui_debug"

    context = client.get(f"/api/runs/run_ui_debug/context/{call.seq}")
    assert context.status_code == 200
    materialized = context.json()
    assert materialized["available"] is True
    assert materialized["faithful"] is True
    assert materialized["request"]["system"] == "You are a test harness."
    assert materialized["request"]["messages"] == messages
    assert materialized["request"]["tools"][0]["name"] == "file_read"


def test_a_journal_with_events_from_a_removed_feature_still_opens(
    client: TestClient, harness_copy: Path
) -> None:
    """hiveloom 1.2 to 1.4 could hand a task to another harness.

    Their journals and Hive rows carry events, payload keys and a lineage kind
    nothing writes any more. Opening one must still work, from both ends.
    """
    from hiveloom.logging.trace import TraceWriter

    traces = harness_copy / ".hiveloom" / "traces"
    ending = {"status": "success", "reason": "", "turns": 1, "cost_usd": 0.03,
              "duration_seconds": 2.5, "output": "ranked", "artifacts": []}

    parent = TraceWriter(traces, run_id="run_ui_parent", harness_name="example-summarizer",
                         version_hash="abc123def456")
    parent.emit("run_started", input="rank these documents", policy="react", model="fake")
    parent.emit("delegation_started", mode="on_start", harness="ranked-retrieval", depth=1)
    parent.emit("delegation_finished", mode="on_start", harness="ranked-retrieval",
                run_id="run_ui_child", status="success")
    parent.emit("run_finished", **ending, delegated_cost_usd=0.03, referrals=[],
                delegations=[{"harness": "ranked-retrieval", "run_id": "run_ui_child"}])

    child = TraceWriter(traces, run_id="run_ui_child", harness_name="example-summarizer",
                        version_hash="abc123def456")
    child.emit("run_started", input="rank these documents", policy="react", model="fake",
               lineage={"kind": "delegation", "parent_run_id": "run_ui_parent", "depth": 1})
    child.emit("run_finished", **ending)

    detail = client.get("/api/runs/run_ui_parent").json()
    assert detail["integrity"]["ok"] is True
    assert [event["type"] for event in detail["events"]][1:3] == [
        "delegation_started", "delegation_finished"]
    assert "delegations" not in detail
    [row] = detail["lineage"]["children"]
    assert (row["run_id"], row["lineage_kind"]) == ("run_ui_child", "delegation")
    assert client.get("/api/runs/run_ui_child").json()["run"]["parent_run_id"] == "run_ui_parent"


def test_created_harnesses_are_remembered_across_a_restart(
    harness_copy: Path, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("HIVELOOM_HOME", str(tmp_path / "home"))
    assert ui._catalog([]) == {}

    ui._remember_harness(harness_copy)
    ui._remember_harness(harness_copy)

    # The file and its shape predate the workbench owning it, so a list written
    # by an older hiveloom keeps filling the rail.
    remembered = yaml.safe_load((tmp_path / "home" / "registry.yaml").read_text())
    assert remembered == {"harnesses": [str(harness_copy.resolve())]}
    assert list(ui._catalog([])) == ["example-summarizer"]
    ui._forget_harness(harness_copy)
    assert ui._catalog([]) == {}


def test_context_endpoint_has_typed_missing_event(client: TestClient) -> None:
    response = client.get("/api/runs/no-such-run/context/12")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_context_endpoint_does_not_claim_legacy_empty_fold_is_exact(
    client: TestClient, harness_copy: Path
) -> None:
    from hiveloom.logging.trace import TraceWriter

    writer = TraceWriter(
        harness_copy / ".hiveloom" / "traces",
        run_id="run_ui_legacy",
        harness_name="example-summarizer",
        version_hash="legacy123456",
    )
    writer.emit("run_started", input="old run", policy="react", model="fake")
    call = writer.emit("model_call", turn=0, phase="act", num_messages=1)
    writer.emit(
        "run_finished",
        status="error",
        reason="legacy",
        turns=1,
        cost_usd=0,
        duration_seconds=0.1,
    )
    client.get("/api/harnesses/example-summarizer/runs")

    materialized = client.get(f"/api/runs/run_ui_legacy/context/{call.seq}").json()
    assert materialized["available"] is False
    assert materialized["faithful"] is False


# --------------------------------------------------------------------------- #
# Live run control
# --------------------------------------------------------------------------- #
@pytest.fixture
def live_run(client, monkeypatch):
    """A run parked mid-flight, so control endpoints have something to address.

    The fake run blocks until released, which is the only way to exercise a
    surface whose whole point is acting on a run that has not finished.
    """
    import threading

    started = threading.Event()
    release = threading.Event()
    captured: dict = {}

    class _Result:
        status, output, turns = "stopped", "partial", 1
        cost_usd, duration_seconds = 0.0, 0.0
        run_id, trace_path, reason = "run_test", "", "stopped"
        artifacts: list = []
        verdicts: list = []

    def fake_run(_dir, _input, **kwargs):
        captured["control"] = kwargs["control"]
        captured["run_id"] = kwargs["run_id"]
        started.set()
        release.wait(timeout=5)
        return _Result()

    monkeypatch.setattr(ui.trust_mod, "is_trusted", lambda _path: True)
    monkeypatch.setattr(ui.runner_mod, "run_harness", fake_run)
    # The run is faked, but the endpoint first checks that the harness's model
    # can run here; a placeholder key keeps it on its own model.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-placeholder")

    frames: list = []
    stream_done = threading.Event()

    def consume():
        with client.stream(
            "POST", "/api/harnesses/example-summarizer/run", json={"input": "go"}
        ) as response:
            for line in response.iter_lines():
                if line.strip():
                    frames.append(json.loads(line))
        stream_done.set()

    reader = threading.Thread(target=consume, daemon=True)
    reader.start()
    assert started.wait(timeout=5), "the fake run never started"

    yield {
        "run_id": captured["run_id"],
        "control": captured["control"],
        "release": release,
        "frames": frames,
        "done": stream_done,
    }

    release.set()
    stream_done.wait(timeout=5)


def test_stop_reaches_the_runtime_control(client, live_run) -> None:
    response = client.post(
        f"/api/runs/{live_run['run_id']}/stop", json={"reason": "changed my mind"}
    )
    assert response.status_code == 200
    assert live_run["control"].stop_requested()
    assert live_run["control"].stop_reason == "changed my mind"


def test_steering_messages_can_be_queued_listed_edited_and_withdrawn(
    client, live_run
) -> None:
    run_id = live_run["run_id"]

    first = client.post(f"/api/runs/{run_id}/messages", json={"content": "exclude X"})
    second = client.post(f"/api/runs/{run_id}/messages", json={"content": "typo"})
    assert first.status_code == 200

    listed = client.get(f"/api/runs/{run_id}/messages").json()["messages"]
    assert [m["content"] for m in listed] == ["exclude X", "typo"]

    edited = client.patch(
        f"/api/runs/{run_id}/messages/{second.json()['id']}",
        json={"content": "actually include Y"},
    )
    assert edited.status_code == 200
    # An edit must not reorder the queue — the agent is told things in order.
    listed = client.get(f"/api/runs/{run_id}/messages").json()["messages"]
    assert [m["content"] for m in listed] == ["exclude X", "actually include Y"]

    assert client.delete(
        f"/api/runs/{run_id}/messages/{first.json()['id']}"
    ).status_code == 200
    remaining = client.get(f"/api/runs/{run_id}/messages").json()["messages"]
    assert [m["content"] for m in remaining] == ["actually include Y"]

    # And the loop still sees plain strings.
    assert live_run["control"].drain_messages() == ["actually include Y"]


def test_editing_a_delivered_message_is_reported_not_silently_ignored(
    client, live_run
) -> None:
    run_id = live_run["run_id"]
    queued = client.post(f"/api/runs/{run_id}/messages", json={"content": "late"}).json()
    live_run["control"].drain_messages()  # the loop consumed it

    response = client.patch(
        f"/api/runs/{run_id}/messages/{queued['id']}", json={"content": "too late"}
    )
    assert response.status_code == 404
    assert "already delivered" in response.json()["error"]["message"]


def test_model_and_playbook_switches_reach_the_control(client, live_run) -> None:
    run_id = live_run["run_id"]

    assert client.post(
        f"/api/runs/{run_id}/model", json={"model": "claude-opus-5", "reason": "stuck"}
    ).status_code == 200
    assert client.post(
        f"/api/runs/{run_id}/playbook", json={"name": "targeting"}
    ).status_code == 200

    assert live_run["control"].drain_model_switches() == [
        {"model": "claude-opus-5", "provider": None, "reason": "stuck"}
    ]
    assert live_run["control"].drain_playbook_switches() == [
        {"name": "targeting", "reason": ""}
    ]


def test_control_on_an_unknown_run_is_a_clean_404(client) -> None:
    response = client.post("/api/runs/run_nope/stop", json={})
    assert response.status_code == 404
    assert "not running in this process" in response.json()["error"]["message"]


def test_an_empty_steering_message_is_rejected(client, live_run) -> None:
    response = client.post(
        f"/api/runs/{live_run['run_id']}/messages", json={"content": "   "}
    )
    assert response.status_code == 400


# --------------------------------------------------------------------------- #
# Fork and export
# --------------------------------------------------------------------------- #
def _real_run(harness_copy: Path) -> str:
    """A genuine finished run, so the journal is real and forkable."""
    from hiveloom.models.fake import FakeModelProvider, text_response
    from hiveloom.runtime import runner

    (harness_copy / "notes.txt").write_text("The quick brown fox. " * 40)
    result = runner.run_harness(
        harness_copy,
        "notes.txt",
        provider=FakeModelProvider([text_response("not json")]),
    )
    return result.run_id


def test_export_returns_the_journal_bytes_verbatim(client, harness_copy) -> None:
    """A re-serialized export would not verify against the hash chain."""
    from hiveloom.logging.hive import Hive

    run_id = _real_run(harness_copy)
    response = client.get(f"/api/runs/{run_id}/export")

    assert response.status_code == 200
    with Hive() as hive:
        on_disk = Path(hive.get_run(run_id)["trace_path"]).read_bytes()
    assert response.content == on_disk


def test_fork_creates_a_runnable_variant_inside_the_harness(
    client, harness_copy
) -> None:
    run_id = _real_run(harness_copy)

    response = client.post(f"/api/runs/{run_id}/fork", json={"name": "probe"})

    assert response.status_code == 200, response.text
    payload = response.json()
    directory = Path(payload["directory"])
    assert directory.parent == harness_copy / ".hiveloom" / "forks"
    assert (directory / "harness.yaml").is_file()
    assert (directory / "fork.yaml").is_file()
    assert payload["parent_run_id"] == run_id


def test_fork_with_a_model_override_rehashes_the_variant(client, harness_copy) -> None:
    from hiveloom.spec.loader import load_spec

    run_id = _real_run(harness_copy)

    response = client.post(
        f"/api/runs/{run_id}/fork", json={"name": "on-sonnet", "model": "claude-sonnet-5"}
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["model_override"]["model"] == "claude-sonnet-5"
    spec = load_spec(Path(payload["directory"]) / "harness.yaml")
    assert spec.model.id == "claude-sonnet-5"


def test_a_browser_supplied_fork_name_cannot_escape_the_directory(
    client, harness_copy
) -> None:
    """A fork writes files; the caller must never choose where."""
    run_id = _real_run(harness_copy)

    for name in ("../escape", "/etc/hiveloom", "a/b"):
        response = client.post(f"/api/runs/{run_id}/fork", json={"name": name})
        assert response.status_code == 400, name


def test_forking_an_unknown_run_is_a_clean_404(client) -> None:
    assert client.post("/api/runs/run_nope/fork", json={}).status_code == 404


def test_providers_report_key_presence_never_its_value(client: TestClient, monkeypatch) -> None:
    """The model directory is routinely read over someone's shoulder."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret-value")
    body = client.get("/api/providers").json()
    claude = next(p for p in body["providers"] if p["name"] == "claude")
    assert claude["api_key_env"] == "ANTHROPIC_API_KEY"
    assert claude["api_key_set"] is True
    assert "sk-secret-value" not in json.dumps(body)


def test_a_key_in_the_harness_env_counts_as_set(client: TestClient, harness_copy: Path) -> None:
    """The provider factories read `<harness>/.env` before the environment.

    That file is where `hiveloom init` tells people to put the key, so a
    directory that only consulted `os.environ` called the one configured
    provider unconfigured — and the pickers, having nothing left to offer,
    fell back to offering every provider hiveloom knows.
    """
    (harness_copy / ".env").write_text("ANTHROPIC_API_KEY=sk-lives-in-the-harness\n")

    body = client.get("/api/providers?harness=example-summarizer").json()
    claude = next(p for p in body["providers"] if p["name"] == "claude")
    assert (claude["api_key_set"], claude["api_key_from"]) == (True, "harness")
    assert "sk-lives-in-the-harness" not in json.dumps(body)

    # Reading it must not load it: the API process's own environment is not a
    # place a GET gets to write to, and every other harness would inherit it.
    import os

    assert "ANTHROPIC_API_KEY" not in os.environ

    # And without the harness there is no .env to read, so the answer narrows
    # back to what the process itself can prove.
    plain = client.get("/api/providers").json()
    assert next(p for p in plain["providers"] if p["name"] == "claude")["api_key_set"] is False


def test_the_workbench_env_supplies_keys_to_every_harness(
    harness_copy: Path, monkeypatch, tmp_path: Path
) -> None:
    """`~/.hiveloom/.env` is the workbench's own credential, not a harness's.

    A run happens inside this process, so the file is adopted into the
    environment rather than consulted at call time — and never over a name that
    was already set, which would let a workbench file silently replace a key
    whoever started the API chose to export.
    """
    home = tmp_path / "hiveloom-home"
    home.mkdir()
    (home / ".env").write_text("ANTHROPIC_API_KEY=sk-workbench\n")
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])
    monkeypatch.setenv("HIVELOOM_DB", str(tmp_path / "ui-hive.db"))
    monkeypatch.setenv("HIVELOOM_HOME", str(home))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    client = TestClient(ui.build_app([str(harness_copy)]))
    body = client.get("/api/providers?harness=example-summarizer").json()
    claude = next(p for p in body["providers"] if p["name"] == "claude")

    assert (claude["api_key_set"], claude["api_key_from"]) == (True, "workbench")
    assert "sk-workbench" not in json.dumps(body)


def test_a_harness_extension_provider_is_scoped_to_its_own_harness(
    harness_copy: Path, monkeypatch
) -> None:
    """One harness's extension must not put a provider in everyone's picker.

    The provider registry is process-global and the catalog loads every spec to
    fill the rail, so routing-lab's offline demo provider is registered the
    moment the rail is drawn. It is unrunnable anywhere else — nothing
    registers that id when another harness's spec is built — so the directory
    has to say which harness it belongs to rather than offering it to all.
    """
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])
    monkeypatch.setenv("HIVELOOM_DB", str(harness_copy.parent / "ui-hive.db"))
    monkeypatch.setenv("HIVELOOM_HOME", str(harness_copy.parent / "hiveloom-home"))
    routing_lab = HARNESSES / "routing-lab"
    client = TestClient(ui.build_app([str(harness_copy), str(routing_lab)]))

    def demo(harness_id: str) -> dict:
        body = client.get(f"/api/providers?harness={harness_id}").json()
        return next(p for p in body["providers"] if p["name"] == "routing_lab")

    # Drawing the rail is what registers it, and it is registered for the whole
    # process — the directory is asked afterwards, exactly as the UI asks.
    assert client.get("/api/harnesses").status_code == 200

    assert demo("routing-lab")["available"] is True
    assert demo("example-summarizer")["available"] is False
    assert demo("example-summarizer")["scope"] == "harness"

    builtin = next(
        p for p in client.get("/api/providers").json()["providers"] if p["name"] == "claude"
    )
    assert (builtin["scope"], builtin["available"]) == ("global", True)


def test_set_model_moves_provider_and_id_together(client: TestClient, harness_copy: Path) -> None:
    """`model.provider` and `model.id` validate against each other, so a UI that
    wrote them one at a time would roll itself back every time."""
    before = client.get("/api/harnesses/example-summarizer").json()["spec"]["model"]

    response = client.put(
        "/api/harnesses/example-summarizer/model",
        json={"selector": "openai/gpt-4.1-mini"},
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["ok"], body["provider"], body["id"]) == (True, "openai", "gpt-4.1-mini")

    after = client.get("/api/harnesses/example-summarizer").json()["spec"]["model"]
    assert (after["provider"], after["id"]) == ("openai", "gpt-4.1-mini")
    assert after != before
    # Everything the selector does not name survives the move.
    assert after["max_tokens"] == before["max_tokens"]
    assert after["temperature"] == before["temperature"]


def test_set_model_refuses_a_selector_without_a_provider(client: TestClient) -> None:
    response = client.put(
        "/api/harnesses/example-summarizer/model", json={"selector": "gpt-4.1-mini"}
    )
    assert response.status_code == 400
    assert "provider/model-id" in response.json()["error"]["message"]


def test_a_forks_name_does_not_replace_its_parent(tmp_path: Path, monkeypatch) -> None:
    """A fork copies the harness, name included — two folders, one name.

    Keying the catalog on the name alone would let the fork take the parent's
    place in the list, which looks exactly like the fork having vanished.
    """
    import shutil

    parent = tmp_path / "summarizer"
    shutil.copytree(EXAMPLE, parent, ignore=shutil.ignore_patterns(".hiveloom"))
    fork = tmp_path / "summarizer-turn2"
    shutil.copytree(parent, fork)

    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])
    found = ui._catalog([str(parent), str(fork)])

    assert len(found) == 2, "the fork replaced its parent instead of joining it"
    by_folder = {entry["folder"]: entry for entry in found.values()}
    assert set(by_folder) == {"summarizer", "summarizer-turn2"}
    # Both keep the harness's real name; only the id disambiguates them.
    assert {entry["name"] for entry in found.values()} == {"example-summarizer"}
    assert all(entry["id"] == key for key, entry in found.items())


def test_fork_ids_do_not_depend_on_registry_order(tmp_path: Path, monkeypatch) -> None:
    """The parent keeps its plain id however the registry happens to be sorted."""
    import shutil

    parent = tmp_path / "example-summarizer"
    shutil.copytree(EXAMPLE, parent, ignore=shutil.ignore_patterns(".hiveloom"))
    fork = tmp_path / "run-abc-turn2"
    shutil.copytree(parent, fork)
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])

    for order in ([str(parent), str(fork)], [str(fork), str(parent)]):
        found = ui._catalog(order)
        assert set(found) == {"example-summarizer", "run-abc-turn2"}
        assert found["example-summarizer"]["folder"] == "example-summarizer"
        assert found["run-abc-turn2"]["folder"] == "run-abc-turn2"


def test_a_catalog_row_says_which_harness_contains_it(tmp_path: Path, monkeypatch) -> None:
    """The rail nests a fork under its harness, so the row has to carry that.

    Containment is a fact about the path, which is why it is reported instead
    of being re-derived in the browser from the name: a fork starts out sharing
    its parent's name, but renaming it is an ordinary spec edit and two
    unrelated harnesses may share a name without being one harness.
    """
    import shutil

    parent = tmp_path / "example-summarizer"
    shutil.copytree(EXAMPLE, parent, ignore=shutil.ignore_patterns(".hiveloom"))
    fork = parent / ".hiveloom" / "forks" / "probe"
    fork.parent.mkdir(parents=True)
    shutil.copytree(parent, fork, ignore=shutil.ignore_patterns(".hiveloom"))
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])

    found = ui._catalog([str(parent), str(fork)])
    rows = {entry["folder"]: entry for entry in found.values()}

    assert rows["example-summarizer"]["is_fork"] is False
    assert rows["example-summarizer"]["parent_id"] == ""
    assert rows["probe"]["is_fork"] is True
    assert rows["probe"]["root_path"] == str(parent.resolve())
    assert rows["probe"]["parent_id"] == found_id(found, parent)


def found_id(catalog: dict, path: Path) -> str:
    return next(e["id"] for e in catalog.values() if e["path"] == str(path.resolve()))


def test_a_scan_finds_forks_and_relates_them_to_their_harness(
    tmp_path: Path, monkeypatch
) -> None:
    """`.hiveloom/forks` is where forks go, so a scan has to look inside it."""
    import shutil

    root = tmp_path / "harnesses"
    parent = root / "example-summarizer"
    shutil.copytree(EXAMPLE, parent, ignore=shutil.ignore_patterns(".hiveloom"))
    fork = parent / ".hiveloom" / "forks" / "probe"
    fork.parent.mkdir(parents=True)
    shutil.copytree(parent, fork, ignore=shutil.ignore_patterns(".hiveloom"))
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])

    found = ui._catalog([], [str(root)])

    forks = [entry for entry in found.values() if entry["is_fork"]]
    assert [entry["folder"] for entry in forks] == ["probe"]
    assert forks[0]["parent_id"] == found_id(found, parent)


def test_a_fork_of_an_unregistered_harness_claims_no_parent(
    tmp_path: Path, monkeypatch
) -> None:
    """A row pointing at a parent nothing lists would be a dead link in the rail."""
    import shutil

    parent = tmp_path / "example-summarizer"
    shutil.copytree(EXAMPLE, parent, ignore=shutil.ignore_patterns(".hiveloom"))
    fork = parent / ".hiveloom" / "forks" / "probe"
    fork.parent.mkdir(parents=True)
    shutil.copytree(parent, fork, ignore=shutil.ignore_patterns(".hiveloom"))
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])

    found = ui._catalog([str(fork)])

    entry = next(iter(found.values()))
    assert entry["is_fork"] is True
    assert entry["parent_id"] == ""


def test_a_fork_that_no_longer_loads_is_still_that_harnesss_fork(
    tmp_path: Path, monkeypatch
) -> None:
    import shutil

    parent = tmp_path / "example-summarizer"
    shutil.copytree(EXAMPLE, parent, ignore=shutil.ignore_patterns(".hiveloom"))
    fork = parent / ".hiveloom" / "forks" / "probe"
    fork.mkdir(parents=True)
    (fork / "harness.yaml").write_text("name: [unclosed", encoding="utf-8")
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])

    found = ui._catalog([str(parent), str(fork)])
    broken = next(e for e in found.values() if not e["ok"])

    assert broken["is_fork"] is True
    assert broken["parent_id"] == found_id(found, parent)


# --------------------------------------------------------------------------- #
# Comparison, evolution, resume
# --------------------------------------------------------------------------- #
def test_sessions_api_was_removed(client: TestClient) -> None:
    assert client.get("/api/sessions").status_code == 404


def test_run_rejects_removed_grouping_field(client: TestClient) -> None:
    response = client.post(
        "/api/harnesses/example-summarizer/run",
        json={"input": "go", "session_id": "old-client"},
    )
    assert response.status_code == 400
    assert "unknown fields" in response.json()["error"]["message"]


def _recorded_run(harness_copy: Path, task: str) -> str:
    from hiveloom.models.fake import FakeModelProvider, text_response
    from hiveloom.runtime import runner

    (harness_copy / "notes.txt").write_text("The quick brown fox. " * 40)
    return runner.run_harness(
        harness_copy,
        task,
        provider=FakeModelProvider([text_response("not json")]),
        literal_input=True,
    ).run_id


def test_compare_requires_both_sides(client, harness_copy) -> None:
    response = client.get("/api/harnesses/example-summarizer/compare", params={"left": "a"})
    assert response.status_code == 400


def test_compare_returns_both_sides_and_a_delta(client, harness_copy) -> None:
    _recorded_run(harness_copy, "one")
    from hiveloom.logging.hive import Hive

    with Hive() as hive:
        version = hive.get_run(_recorded_run(harness_copy, "two"))[
            "harness_version_hash"
        ]

    report = client.get(
        "/api/harnesses/example-summarizer/compare",
        params={"left": version, "right": "does-not-exist"},
    ).json()

    assert report["left"]["version"] == version
    assert report["right"]["runs"] == 0
    assert "delta" in report and "underpowered" in report


def test_proposals_list_is_empty_before_anything_is_proposed(client) -> None:
    response = client.get("/api/harnesses/example-summarizer/proposals")
    assert response.status_code == 200
    assert response.json()["proposals"] == []


def test_proposals_are_read_by_the_harness_identity(client, harness_copy) -> None:
    """Evolve, research and executor lessons file a proposal under the harness's
    id, not its name; the Improve tab must list it, and not one filed under the
    name, which any same-named harness elsewhere could have written."""
    from hiveloom.logging.hive import Hive
    from hiveloom.spec.loader import load_spec

    identity = load_spec(harness_copy).identity
    assert identity != "example-summarizer"

    def row(proposal_id: str, owner: str) -> dict:
        return {
            "id": proposal_id, "harness_name": owner, "spec_version_hash": "v",
            "dedup_key": proposal_id, "status": "pending", "trigger": "research",
            "rationale": "", "proposal_json": "{}", "gate_json": "{}",
            "apply_result_json": None, "created_at": "2026-01-01T00:00:00+00:00",
            "resolved_at": None,
        }

    with Hive() as hive:
        hive.insert_proposal(row("prop_mine", identity))
        hive.insert_proposal(row("prop_namesake", "example-summarizer"))

    listed = client.get("/api/harnesses/example-summarizer/proposals").json()["proposals"]
    assert [p["id"] for p in listed] == ["prop_mine"]


def test_propose_reports_when_there_is_nothing_to_learn_from(client, harness_copy) -> None:
    """No failures means no proposal — and a reason, not an empty success."""
    response = client.post("/api/harnesses/example-summarizer/evolve/propose", json={})
    assert response.status_code == 200
    payload = response.json()
    assert payload["changed"] is False
    assert "no failures" in payload["reason"]


def test_propose_from_parent_needs_a_fork(client) -> None:
    """The scoping only has a parent to fall back to on a fork."""
    response = client.post(
        "/api/harnesses/example-summarizer/evolve/propose", json={"from_parent": True}
    )
    assert response.status_code == 400
    assert "not a fork directory" in response.json()["error"]["message"]


def test_propose_from_parent_analyses_the_parent_version(client, harness_copy) -> None:
    """The workbench is where forks are made, so it is where the version
    scoping bites: a fresh fork has no runs of its own, and its evidence is the
    parent's. Asserted through the analysis call, so this fails if the endpoint
    ever goes back to scoping a fork to its own hash."""
    from hiveloom.runtime import fork as fork_mod

    fork_dir = harness_copy.parent / "probe"
    fork_dir.mkdir()
    (fork_dir / "harness.yaml").write_text(
        (harness_copy / "harness.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (fork_dir / fork_mod.FORK_FILE).write_text(
        "parent_run_id: run_parent\nparent_harness_version_hash: cafef00dcafe\n"
        "at_seq: 4\nat_turn: 0\n",
        encoding="utf-8",
    )

    seen: dict[str, str] = {}

    def _spy(hive, name, *, version=None, **kwargs):
        seen["version"] = version
        return ui.evolve_mod.FailureReport(harness_name=name, total_runs=0, success_rate=0.0)

    app = TestClient(ui.build_app([str(harness_copy), str(fork_dir)]))
    original, ui.evolve_mod.analyze = ui.evolve_mod.analyze, _spy
    try:
        response = app.post("/api/harnesses/probe/evolve/propose", json={"from_parent": True})
    finally:
        ui.evolve_mod.analyze = original

    assert response.status_code == 200, response.text
    assert seen["version"] == "cafef00dcafe"
    assert "cafef00dcafe" in response.json()["reason"]


def test_an_unknown_proposal_is_a_clean_404(client) -> None:
    assert client.get("/api/proposals/prop_nope").status_code == 404


def test_resume_refuses_a_directory_that_is_not_a_fork(client) -> None:
    response = client.post("/api/harnesses/example-summarizer/resume", json={})
    assert response.status_code == 400
    assert "not a fork directory" in response.json()["error"]["message"]


def test_resume_streams_the_fork_context(
    harness_copy: Path, monkeypatch
) -> None:
    from hiveloom.logging.hive import Hive
    from hiveloom.runtime import fork as fork_mod

    parent_run_id = _real_run(harness_copy)
    with Hive() as hive:
        trace_path = Path(hive.get_run(parent_run_id)["trace_path"])
    forked = fork_mod.create_fork(trace_path, harness_copy.parent / "resume-probe")
    seen: dict = {}

    class _Result:
        status, output, turns = "success", "resumed", 1
        cost_usd, duration_seconds = 0.0, 0.1
        run_id, trace_path, reason = "run_resumed", "", ""
        artifacts: list = []
        verdicts: list = []

    def fake_run(_dir, _input=None, **kwargs):
        seen.update(kwargs)
        return _Result()

    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])
    monkeypatch.setattr(ui.trust_mod, "is_trusted", lambda _path: True)
    monkeypatch.setattr(ui.runner_mod, "run_harness", fake_run)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-placeholder")  # the run is faked
    fork_client = TestClient(ui.build_app([str(forked.directory)]))

    with fork_client.stream(
        "POST",
        "/api/harnesses/example-summarizer/resume",
        json={},
    ) as response:
        frames = [json.loads(line) for line in response.iter_lines() if line.strip()]

    assert response.status_code == 200
    assert frames[0]["type"] == "run_accepted"
    assert frames[-1]["type"] == "run_result"
    assert seen["resume_messages"] == fork_mod.load_fork_context(forked.directory)
    assert seen["lineage"]["parent_run_id"] == parent_run_id


def test_harness_reports_the_version_a_run_would_record(client: TestClient) -> None:
    """The UI must see the version a new run will record."""
    before = client.get("/api/harnesses/example-summarizer").json()
    assert len(before["version_hash"]) >= 8

    client.put(
        "/api/harnesses/example-summarizer/model", json={"selector": "openai/gpt-4.1-mini"}
    )
    after = client.get("/api/harnesses/example-summarizer").json()
    assert after["version_hash"] != before["version_hash"], (
        "changing the model must move the version the next run records"
    )


def test_a_fork_carries_its_lineage_so_the_ui_need_not_read_the_folder_name(
    tmp_path: Path, monkeypatch
) -> None:
    """A fork folder name says nothing; the fork record says where it came from."""
    import shutil

    parent = tmp_path / "example-summarizer"
    shutil.copytree(EXAMPLE, parent, ignore=shutil.ignore_patterns(".hiveloom"))
    fork = tmp_path / "some-fork"
    shutil.copytree(parent, fork)
    (fork / "fork.yaml").write_text(
        "parent_run_id: run_abc123\nat_turn: 2\nat_seq: 17\n"
        "created_at: '2026-08-25T20:26:57+00:00'\nharness_version_hash: deadbeefcafe\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])
    found = ui._catalog([str(parent), str(fork)])

    assert found["example-summarizer"]["fork"] is None
    record = found["some-fork"]["fork"]
    assert record["parent_run_id"] == "run_abc123"
    assert record["at_turn"] == 2


# --------------------------------------------------------------------- #
# Version labels
# --------------------------------------------------------------------- #
def test_version_tags_round_trip_on_disk(client: TestClient, harness_copy: Path) -> None:
    """A label is a fact about the harness, so it lives with the harness.

    In ``.hiveloom/`` specifically: that is the one directory ``safe_path``
    refuses, so a running harness can neither read the labels its operator uses
    nor rewrite them.
    """
    assert client.get("/api/harnesses/example-summarizer/tags").json()["tags"] == {}

    response = client.put(
        "/api/harnesses/example-summarizer/tags",
        json={"version": "9b2c04e1a77c", "label": "baseline"},
    )
    assert response.status_code == 200
    assert response.json()["tags"] == {"9b2c04e1a77c": "baseline"}

    stored = json.loads((harness_copy / ".hiveloom" / "version_tags.json").read_text())
    assert stored == {"9b2c04e1a77c": "baseline"}
    assert client.get("/api/harnesses/example-summarizer/tags").json()["tags"] == stored


def test_an_empty_label_clears_the_tag(client: TestClient) -> None:
    client.put(
        "/api/harnesses/example-summarizer/tags", json={"version": "abc123", "label": "keep"}
    )
    cleared = client.put(
        "/api/harnesses/example-summarizer/tags", json={"version": "abc123", "label": ""}
    )
    assert cleared.json()["tags"] == {}


def test_run_alias_round_trips_on_disk_and_joins_the_run_list(
    client: TestClient, harness_copy: Path
) -> None:
    """An alias is display metadata: it lives beside the harness (never in the
    Hive, which a re-ingest rewrites) and rides along on every run row."""
    from hiveloom.logging.trace import TraceWriter

    writer = TraceWriter(
        harness_copy / ".hiveloom" / "traces",
        run_id="run_alias_target",
        harness_name="example-summarizer",
        version_hash="abc123def456",
    )
    writer.emit("run_started", input="name me")
    writer.emit("run_finished", status="success", turns=1, cost_usd=0.0, duration_seconds=0.1)

    runs = client.get("/api/harnesses/example-summarizer/runs").json()["runs"]
    assert runs, "the seeded run must appear in the list"
    run_id = runs[0]["run_id"]
    assert runs[0]["alias"] is None

    response = client.put(
        f"/api/harnesses/example-summarizer/runs/{run_id}/alias",
        json={"alias": "the hallucination repro"},
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "run_id": run_id, "alias": "the hallucination repro"}

    stored = json.loads((harness_copy / ".hiveloom" / "run_aliases.json").read_text())
    assert stored == {run_id: "the hallucination repro"}
    listed = client.get("/api/harnesses/example-summarizer/runs").json()["runs"]
    assert listed[0]["alias"] == "the hallucination repro"

    cleared = client.put(
        f"/api/harnesses/example-summarizer/runs/{run_id}/alias", json={"alias": ""}
    )
    assert cleared.json()["alias"] is None
    listed = client.get("/api/harnesses/example-summarizer/runs").json()["runs"]
    assert listed[0]["alias"] is None


def test_runs_are_listed_newest_first(client: TestClient, harness_copy: Path) -> None:
    """Run ids are random hex, so ordering by trace file name shuffles the list."""
    from hiveloom.logging.trace import TraceWriter

    for run_id in ("run_zz_older", "run_aa_newer"):
        writer = TraceWriter(
            harness_copy / ".hiveloom" / "traces",
            run_id=run_id,
            harness_name="example-summarizer",
            version_hash="abc123def456",
        )
        writer.emit("run_started", input=run_id)
        writer.emit("run_finished", status="success", turns=1, cost_usd=0.0,
                    duration_seconds=0.1)

    runs = client.get("/api/harnesses/example-summarizer/runs").json()["runs"]
    assert [run["run_id"] for run in runs] == ["run_aa_newer", "run_zz_older"]


def test_tag_endpoint_refuses_a_missing_version(client: TestClient) -> None:
    response = client.put("/api/harnesses/example-summarizer/tags", json={"label": "x"})
    assert response.status_code == 400


def test_unreadable_tag_file_is_no_tags_rather_than_a_crash(harness_copy: Path) -> None:
    """Workbench metadata must never be able to break the harness's own screens."""
    state = harness_copy / ".hiveloom"
    state.mkdir(exist_ok=True)
    (state / "version_tags.json").write_text("{not json", encoding="utf-8")
    assert ui._read_tags(str(harness_copy)) == {}


# --------------------------------------------------------------------- #
# Attachments
# --------------------------------------------------------------------- #
def test_upload_lands_in_the_workspace_and_returns_a_path(
    client: TestClient, harness_copy: Path
) -> None:
    """The browser sends bytes; the harness gets a path it can open itself."""
    import base64

    response = client.post(
        "/api/harnesses/example-summarizer/files",
        json={"name": "q3-deck.md", "content_base64": base64.b64encode(b"# Q3").decode()},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["path"] == "uploads/q3-deck.md"
    assert body["bytes"] == 4
    assert (harness_copy / "uploads" / "q3-deck.md").read_bytes() == b"# Q3"


def test_upload_cannot_escape_the_harness_directory(
    client: TestClient, harness_copy: Path
) -> None:
    """A filename is untrusted input, so it never reaches the filesystem intact."""
    import base64

    response = client.post(
        "/api/harnesses/example-summarizer/files",
        json={
            "name": "../../../etc/passwd",
            "content_base64": base64.b64encode(b"nope").decode(),
        },
    )
    assert response.status_code == 201
    # Reduced to one segment under uploads/ rather than refused-and-forgotten:
    # the write is contained, which is the property that matters.
    assert response.json()["path"] == "uploads/passwd"
    assert (harness_copy / "uploads" / "passwd").exists()
    assert not (harness_copy.parent / "etc").exists()


def test_upload_refuses_a_file_over_the_ceiling(client: TestClient) -> None:
    import base64

    oversized = base64.b64encode(b"x" * (ui._MAX_UPLOAD_BYTES + 1)).decode()
    response = client.post(
        "/api/harnesses/example-summarizer/files",
        json={"name": "big.bin", "content_base64": oversized},
    )
    assert response.status_code == 400
    assert "ceiling" in response.json()["error"]["message"]


def test_upload_refuses_content_that_is_not_base64(client: TestClient) -> None:
    response = client.post(
        "/api/harnesses/example-summarizer/files",
        json={"name": "x.txt", "content_base64": "not base64!!"},
    )
    assert response.status_code == 400


# --------------------------------------------------------------------- #
# Per-run model
# --------------------------------------------------------------------- #
def test_a_run_model_is_queued_as_a_swap_not_written_to_the_spec(
    client: TestClient, harness_copy: Path, monkeypatch
) -> None:
    """Running once on another model must not move the harness.

    The loop consumes queued switches at the top of the turn, *before* the
    first model call, so a switch queued here takes effect from turn 1 and is
    journalled like any other — while ``harness.yaml`` is left alone.
    """
    before = (harness_copy / "harness.yaml").read_text(encoding="utf-8")
    seen: dict = {}

    class _Result:
        status, output, turns = "success", "done", 1
        cost_usd, duration_seconds = 0.01, 0.5
        run_id, trace_path, reason = "run_test", "", ""
        artifacts: list = []
        verdicts: list = []

    def fake_run(_dir, _input, **kwargs):
        seen.update(kwargs)
        return _Result()

    monkeypatch.setattr(ui.trust_mod, "is_trusted", lambda _path: True)
    monkeypatch.setattr(ui.runner_mod, "run_harness", fake_run)

    with client.stream(
        "POST",
        "/api/harnesses/example-summarizer/run",
        json={"input": "go", "model": "openai/gpt-4.1-mini"},
    ) as response:
        assert response.status_code == 200
        list(response.iter_lines())

    queued = seen["control"].drain_model_switches()
    assert queued == [
        {
            "model": "gpt-4.1-mini",
            "provider": "openai",
            "reason": "run model, set in the workbench",
        }
    ]
    assert (harness_copy / "harness.yaml").read_text(encoding="utf-8") == before


def test_a_run_model_without_a_provider_is_refused(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(ui.trust_mod, "is_trusted", lambda _path: True)
    response = client.post(
        "/api/harnesses/example-summarizer/run", json={"input": "go", "model": "gpt-4.1-mini"}
    )
    assert response.status_code == 400


# --------------------------------------------------------------------- #
# Model settings
# --------------------------------------------------------------------- #
def test_model_settings_write_temperature_and_context_budget(
    client: TestClient, harness_copy: Path
) -> None:
    response = client.put(
        "/api/harnesses/example-summarizer/model",
        json={"temperature": 0.4, "max_input_tokens": 12345},
    )
    assert response.status_code == 200
    assert response.json()["temperature"] == 0.4
    assert response.json()["max_input_tokens"] == 12345

    spec = client.get("/api/harnesses/example-summarizer").json()["spec"]
    assert spec["model"]["temperature"] == 0.4
    assert spec["context"]["max_input_tokens"] == 12345


def test_an_empty_temperature_omits_the_field(client: TestClient) -> None:
    """Some models deprecate the field, so None is a real value here."""
    client.put("/api/harnesses/example-summarizer/model", json={"temperature": 0.7})
    response = client.put("/api/harnesses/example-summarizer/model", json={"temperature": ""})
    assert response.json()["temperature"] is None
    spec = client.get("/api/harnesses/example-summarizer").json()["spec"]
    assert spec["model"]["temperature"] is None


def test_model_settings_refuse_a_value_the_schema_rejects(
    client: TestClient, harness_copy: Path
) -> None:
    """A refused write leaves the file as it was — the commit is transactional."""
    before = (harness_copy / "harness.yaml").read_text(encoding="utf-8")
    response = client.put("/api/harnesses/example-summarizer/model", json={"temperature": 9.0})
    assert response.status_code == 400
    assert (harness_copy / "harness.yaml").read_text(encoding="utf-8") == before


def test_model_endpoint_refuses_an_empty_body(client: TestClient) -> None:
    response = client.put("/api/harnesses/example-summarizer/model", json={})
    assert response.status_code == 400
    assert "nothing to set" in response.json()["error"]["message"]


# --------------------------------------------------------------------- #
# Chat-first copilot and generated harness interfaces
# --------------------------------------------------------------------- #
def test_copilot_info_names_the_bundled_expert(client: TestClient) -> None:
    response = client.get("/api/copilot")

    assert response.status_code == 200
    payload = response.json()
    assert payload["name"] == "hiveloom-copilot"
    assert payload["version_hash"]
    assert all("Create a harness" in starter["prompt"] for starter in payload["starters"])
    assert {suggestion["needs"] for suggestion in payload["suggestions"]} == {"harness", "run"}
    assert "git_branch" in payload


def test_git_branch_is_read_from_the_folder_harnesses_are_saved_in(tmp_path: Path) -> None:
    assert ui._git_branch(tmp_path) is None
    git = tmp_path / ".git"
    for name in ("objects", "refs"):
        (git / name).mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/feature/invoices\n", encoding="utf-8")
    folder = tmp_path / "harnesses"
    folder.mkdir()
    assert ui._git_branch(folder) == "feature/invoices"


def test_conversations_persist_thread_selection_and_artifacts(
    client: TestClient, harness_copy: Path
) -> None:
    created = client.post("/api/conversations", json={})
    assert created.status_code == 201
    conversation_id = created.json()["id"]

    messages = [
        {"role": "user", "content": "Why did this extraction fail?"},
        {
            "role": "assistant",
            "content": "The output failed its schema check.",
            "artifacts": [
                {"kind": "run_evidence", "data": {"run": {"run_id": "run_123"}}}
            ],
        },
    ]
    saved = client.put(
        f"/api/conversations/{conversation_id}",
        json={
            "messages": messages,
            "selection": {
                "harness_id": "example-summarizer",
                "run_id": "run_123",
            },
        },
    )

    assert saved.status_code == 200
    assert saved.json()["title"] == "Why did this extraction fail?"
    summary = client.get("/api/conversations").json()["conversations"][0]
    assert summary["id"] == conversation_id
    assert summary["message_count"] == 2
    assert summary["selection"]["harness_id"] == "example-summarizer"

    # Persistence belongs to the server-side workbench home, not one React
    # mount or TestClient instance.
    reloaded = TestClient(ui.build_app([str(harness_copy)]))
    record = reloaded.get(f"/api/conversations/{conversation_id}").json()
    assert record["messages"] == messages
    assert record["selection"]["run_id"] == "run_123"
    assert (harness_copy.parent / "workbench.db").read_bytes().startswith(
        b"SQLite format 3\x00"
    )


def test_conversation_delete_and_unknown_ids_are_typed(client: TestClient) -> None:
    conversation_id = client.post("/api/conversations", json={}).json()["id"]
    assert client.delete(f"/api/conversations/{conversation_id}").json() == {"ok": True}
    missing = client.get(f"/api/conversations/{conversation_id}")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"


def test_memories_persist_with_global_and_harness_scope(
    client: TestClient, harness_copy: Path
) -> None:
    global_memory = client.post(
        "/api/memories", json={"content": "Prefer concise explanations."}
    )
    harness_memory = client.post(
        "/api/memories",
        json={
            "content": "The summary must name its source URL.",
            "harness_id": "example-summarizer",
        },
    )
    assert global_memory.status_code == 201
    assert harness_memory.status_code == 201
    assert global_memory.json()["scope"] == "global"
    assert harness_memory.json()["scope"] == "harness"

    assert [row["id"] for row in client.get("/api/memories").json()["memories"]] == [
        global_memory.json()["id"]
    ]
    scoped = client.get("/api/memories?harness=example-summarizer").json()["memories"]
    assert {row["id"] for row in scoped} == {
        global_memory.json()["id"],
        harness_memory.json()["id"],
    }

    reloaded = TestClient(ui.build_app([str(harness_copy)]))
    assert len(reloaded.get("/api/memories?harness=example-summarizer").json()["memories"]) == 2
    assert client.delete(f"/api/memories/{harness_memory.json()['id']}").json() == {
        "ok": True
    }


def test_copilot_memory_tools_use_the_selected_harness_scope(
    harness_copy: Path, monkeypatch
) -> None:
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])
    store = ui._MemoryStore(harness_copy.parent / "memory.db")

    def catalog():
        return ui._catalog([str(harness_copy)])

    service = ui._CopilotWorkbench(
        catalog=catalog,
        resolve=lambda harness_id: catalog()[harness_id],
        creation_root=harness_copy.parent,
        memory=store,
        selected_harness="example-summarizer",
    )
    global_memory = service.remember_memory("Use short answers.", "global")
    local_memory = service.remember_memory("Always retain citations.", "harness")

    recalled = service.recall_memories()
    assert {row["id"] for row in recalled["memories"]} == {
        global_memory["id"],
        local_memory["id"],
    }
    assert local_memory["harness_id"] == "example-summarizer"
    assert service.forget_memory(local_memory["id"])["ok"] is True


def test_copilot_chat_runs_the_expert_with_caller_owned_selection(
    client: TestClient, monkeypatch
) -> None:
    seen: dict = {}

    class _Result:
        status, output, turns = "success", "I inspected the selected harness.", 1
        cost_usd, duration_seconds = 0.02, 0.4
        run_id, trace_path, reason = "run_copilot", "", ""
        verdicts: list = []
        artifacts = [
            {
                "kind": "harness_contract",
                "tool": "inspect_harness",
                "data": {"name": "example-summarizer"},
            }
        ]

    def fake_run(directory, input_value, **kwargs):
        seen["directory"] = Path(directory)
        seen["input_value"] = input_value
        seen.update(kwargs)
        return _Result()

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-only")
    monkeypatch.setattr(ui.runner_mod, "run_harness", fake_run)
    with client.stream(
        "POST",
        "/api/copilot/chat",
        json={
            "messages": [{"role": "user", "content": "Inspect this harness"}],
            "selection": {"harness_id": "example-summarizer"},
        },
    ) as response:
        frames = [json.loads(line) for line in response.iter_lines() if line.strip()]

    assert response.status_code == 200
    assert seen["directory"].resolve() == ui._copilot_dir().resolve()
    assert seen["input_value"] is None
    assert seen["conversation"][0]["content"] == "Inspect this harness"
    selection = seen["context"]["workbench"].selection()
    assert selection["harness"]["id"] == "example-summarizer"
    assert frames[0]["type"] == "run_accepted"
    assert frames[-1]["artifacts"][0]["kind"] == "harness_contract"


def test_copilot_creates_a_valid_harness_through_construct(
    tmp_path: Path, monkeypatch
) -> None:
    from hiveloom.spec.loader import load_spec

    root = tmp_path / "harnesses"
    root.mkdir()
    monkeypatch.setenv("HIVELOOM_HOME", str(tmp_path / "home"))

    def catalog():
        return ui._catalog([], [str(root)])

    def resolve(harness_id: str):
        entry = catalog().get(harness_id)
        if entry is None:
            raise LookupError(harness_id)
        return entry

    service = ui._CopilotWorkbench(
        catalog=catalog,
        resolve=resolve,
        creation_root=root,
    )
    created = service.create_harness(
        name="Document facts",
        task="Extract facts from one document.",
        system_prompt="Extract only facts supported by the task input.",
        builtin_tools=["file_read"],
        output_schema_json=json.dumps(
            {
                "type": "object",
                "properties": {"facts": {"type": "array", "items": {"type": "string"}}},
                "required": ["facts"],
            }
        ),
        max_turns=6,
    )

    directory = root / "document-facts"
    spec = load_spec(directory / "harness.yaml")
    assert created["id"] == "document-facts"
    assert spec.loop.max_turns == 6
    assert spec.loop.require_verification is True
    assert [tool.builtin for tool in spec.tools] == ["file_read"]
    assert spec.verify.validators[0].builtin == "output_schema"
    assert (directory / "schemas" / "output.json").is_file()
    assert ui.trust_mod.is_trusted(directory) is True


def test_copilot_reads_an_attached_file_through_safe_path(
    harness_copy: Path, monkeypatch
) -> None:
    attachment = harness_copy / "uploads" / "failure-case.md"
    attachment.parent.mkdir(exist_ok=True)
    attachment.write_text("# Failure case\nThe title was invented.\n", encoding="utf-8")
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])

    def catalog():
        return ui._catalog([str(harness_copy)])

    service = ui._CopilotWorkbench(
        catalog=catalog,
        resolve=lambda harness_id: catalog()[harness_id],
        creation_root=harness_copy.parent,
        selected_harness="example-summarizer",
    )

    result = service.read_harness_file("uploads/failure-case.md")
    assert result["content"].startswith("# Failure case")
    assert result["path"] == "uploads/failure-case.md"

    with pytest.raises(ValueError, match="protected harness state"):
        service.read_harness_file(".hiveloom/traces/private.jsonl")


def test_copilot_creation_rolls_back_if_registration_cannot_commit(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "harnesses"
    root.mkdir()
    monkeypatch.setenv("HIVELOOM_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(
        ui,
        "_remember_harness",
        lambda _directory: (_ for _ in ()).throw(OSError("home is read-only")),
    )
    service = ui._CopilotWorkbench(
        catalog=lambda: ui._catalog([], [str(root)]),
        resolve=lambda harness_id: ui._resolve([], harness_id, [str(root)]),
        creation_root=root,
    )

    with pytest.raises(OSError, match="home is read-only"):
        service.create_harness(
            name="Incomplete",
            task="This must not survive a partial commit.",
            system_prompt="Do the requested task.",
            builtin_tools=[],
            output_schema_json="",
            max_turns=4,
        )

    assert not (root / "incomplete").exists()


# --------------------------------------------------------------------- #
# Shipping the workbench: where an installed copy reads from and writes to
# --------------------------------------------------------------------- #
#
# The workbench is distributed as `hiveloom-workbench`, so the same module runs
# from two very different places: this checkout, and a read-only site-packages
# directory shared between virtualenvs. Everything below is a rule that only
# breaks in the second case, which is exactly the case a developer never
# exercises by hand.


@pytest.fixture
def installed(tmp_path: Path, monkeypatch) -> Path:
    """Make the module believe it is an installed copy, not this checkout.

    `vite.config.ts` is the signal, and an installed package has none. Pointing
    `_PACKAGE_DIR` at a directory without one is the whole disguise.
    """
    package = tmp_path / "site-packages" / "hiveloom_workbench"
    package.mkdir(parents=True)
    monkeypatch.setattr(ui, "_PACKAGE_DIR", package)
    monkeypatch.setenv("HIVELOOM_HOME", str(tmp_path / "home"))
    return package


def test_a_checkout_is_recognised_as_a_checkout() -> None:
    assert ui._is_source_checkout()
    assert ui._workbench_home() == ui._PACKAGE_DIR / ".hiveloom"
    assert ui._copilot_dir() == ui._PACKAGE_DIR / "copilot"


def test_an_installed_workbench_keeps_its_state_under_the_hiveloom_home(
    installed: Path, tmp_path: Path
) -> None:
    # Never beside the module: site-packages is read-only on plenty of systems,
    # and is shared between environments on the rest.
    assert not ui._is_source_checkout()
    assert ui._workbench_home() == tmp_path / "home" / "workbench"
    assert installed not in ui._workbench_home().parents


def test_an_installed_copilot_is_materialized_where_it_can_journal(
    installed: Path, tmp_path: Path
) -> None:
    bundled = installed / "copilot"
    (bundled / "tools").mkdir(parents=True)
    (bundled / "harness.yaml").write_text("name: copilot\n", encoding="utf-8")
    (bundled / "tools" / "workbench.py").write_text("# tools\n", encoding="utf-8")

    working = ui._copilot_dir()

    assert working == tmp_path / "home" / "workbench" / "copilot"
    assert (working / "harness.yaml").read_text(encoding="utf-8") == "name: copilot\n"
    assert (working / "tools" / "workbench.py").read_text(encoding="utf-8") == "# tools\n"


def test_upgrading_the_copilot_keeps_the_journal_and_the_env(installed: Path) -> None:
    """An upgrade must replace what shipped and nothing else.

    The working copy accumulates the two things the distribution has no claim
    on: the journals a copilot run writes, and the key it runs with.
    """
    bundled = installed / "copilot"
    bundled.mkdir()
    (bundled / "harness.yaml").write_text("version: 1\n", encoding="utf-8")
    working = ui._copilot_dir()

    (working / ".env").write_text("ANTHROPIC_API_KEY=sk-local\n", encoding="utf-8")
    (working / ".hiveloom" / "traces").mkdir(parents=True)
    (working / ".hiveloom" / "traces" / "run.jsonl").write_text("{}\n", encoding="utf-8")

    (bundled / "harness.yaml").write_text("version: 2\n", encoding="utf-8")
    assert ui._copilot_dir() == working

    assert (working / "harness.yaml").read_text(encoding="utf-8") == "version: 2\n"
    assert (working / ".env").read_text(encoding="utf-8") == "ANTHROPIC_API_KEY=sk-local\n"
    assert (working / ".hiveloom" / "traces" / "run.jsonl").is_file()


# --------------------------------------------------------------------- #
# Serving the built interface
# --------------------------------------------------------------------- #


@pytest.fixture
def bundled_client(harness_copy: Path, installed: Path, monkeypatch) -> TestClient:
    """A workbench that carries a built frontend, as an installed one does."""
    web = installed / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (web / "assets" / "index-abc123.js").write_text("console.log(1)", encoding="utf-8")
    # The copilot is validated at startup and has to be a real harness.
    import shutil

    shutil.copytree(REPO_ROOT / "devtools" / "ui" / "copilot", installed / "copilot")
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])
    monkeypatch.setenv("HIVELOOM_DB", str(harness_copy.parent / "ui-hive.db"))
    monkeypatch.setenv("HIVELOOM_UI_DB", str(harness_copy.parent / "workbench.db"))
    return TestClient(ui.build_app([str(harness_copy)]))


def test_the_built_interface_and_its_assets_are_served(bundled_client: TestClient) -> None:
    index = bundled_client.get("/")
    assert index.status_code == 200
    assert "<div id=root>" in index.text

    asset = bundled_client.get("/assets/index-abc123.js")
    assert asset.status_code == 200
    assert asset.text == "console.log(1)"


def test_a_client_route_falls_back_to_the_document(bundled_client: TestClient) -> None:
    # The app owns its own routing, so a deep link typed into the address bar
    # has no file behind it and must still load the page.
    deep = bundled_client.get("/harness/example-summarizer/runs")
    assert deep.status_code == 200
    assert "<div id=root>" in deep.text


def test_an_unknown_api_path_stays_a_json_404(bundled_client: TestClient) -> None:
    # The catch-all is declared last precisely so it cannot swallow the API. A
    # caller that mistypes a route must get an error, not a page.
    missing = bundled_client.get("/api/not-a-route")
    assert missing.status_code == 404
    assert missing.json() == {"ok": False, "error": "not found"}


def test_the_api_still_answers_alongside_the_interface(bundled_client: TestClient) -> None:
    response = bundled_client.get("/api/harnesses")
    assert response.status_code == 200
    assert [h["id"] for h in response.json()["harnesses"]] == ["example-summarizer"]


def test_a_path_outside_the_bundle_is_not_served(
    bundled_client: TestClient, installed: Path
) -> None:
    (installed / "secret.txt").write_text("not for the browser", encoding="utf-8")
    # Encoded as well as literal: an HTTP client collapses `..` before it ever
    # leaves, so the literal form alone would test the client, not the server.
    for attempt in ("/assets/../../secret.txt", "/assets/%2e%2e/%2e%2e/secret.txt"):
        escaped = bundled_client.get(attempt)
        assert "not for the browser" not in escaped.text


def test_a_workbench_without_a_bundle_says_so_instead_of_failing(
    harness_copy: Path, installed: Path, monkeypatch
) -> None:
    """The API is useful on its own; a missing frontend is a packaging fault.

    It has to be reported as one, because the two ways out — run the dev
    servers, or reinstall — differ by how the workbench was obtained.
    """
    import shutil

    shutil.copytree(REPO_ROOT / "devtools" / "ui" / "copilot", installed / "copilot")
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])
    monkeypatch.setenv("HIVELOOM_DB", str(harness_copy.parent / "ui-hive.db"))
    monkeypatch.setenv("HIVELOOM_UI_DB", str(harness_copy.parent / "workbench.db"))
    client = TestClient(ui.build_app([str(harness_copy)]))

    assert ui._web_root() is None
    page = client.get("/")
    assert page.status_code == 503
    assert "devtools/ui/dev.sh" in page.text
    assert "pip install --force-reinstall hiveloom-workbench" in page.text
    # The API is unaffected by the missing bundle.
    assert client.get("/api/harnesses").status_code == 200


def test_the_published_package_must_not_look_like_a_checkout(installed: Path) -> None:
    """The checkout signal has to be a file the npm package never ships.

    It cannot be `package.json`: the published package contains one, so every
    install would claim to be a working copy and write its database and its
    copilot into `node_modules` — disposable, and shared between projects.
    `vite.config.ts` is build-only and excluded from `files`, which the package
    build additionally refuses to ship.
    """
    (installed / "package.json").write_text('{"name": "hiveloom-workbench"}', encoding="utf-8")
    assert not ui._is_source_checkout()

    (installed / "vite.config.ts").write_text("export default {}", encoding="utf-8")
    assert ui._is_source_checkout()


def test_health_reports_identity_for_the_launcher(bundled_client: TestClient) -> None:
    # The Node launcher polls this to know the API is up, and compares `version`
    # with its own before opening a browser.
    body = bundled_client.get("/api/health").json()
    assert body == {
        "ok": True,
        "service": "hiveloom-workbench",
        "version": ui.__version__,
        "serves_web": True,
    }


def test_the_npm_package_manifest_ships_the_api_and_not_the_source() -> None:
    """`files` is what decides the tarball, so it is worth asserting directly.

    The package carries three things that must travel together — the compiled
    UI, the Python API, and the launcher — and must not carry the frontend
    source or the build config.
    """
    import json

    manifest = json.loads(
        (REPO_ROOT / "devtools" / "ui" / "package.json").read_text(encoding="utf-8")
    )
    assert manifest["name"] == "hiveloom-workbench"
    assert manifest["bin"] == {"hiveloom-workbench": "bin/cli.mjs"}
    assert not manifest.get("private"), "a published package cannot be private"
    shipped = set(manifest["files"])
    assert {"bin/", "web/", "server.py", "copilot/"} <= shipped
    assert "src/" not in shipped and "vite.config.ts" not in shipped
    # The launcher and the API are one release; the runtime warns when they
    # disagree, and a mismatch here would ship that warning to every user.
    assert manifest["version"] == ui.__version__


# --------------------------------------------------------------------------- #
# Research programs
# --------------------------------------------------------------------------- #
RESEARCH_LAB = HARNESSES / "research-lab"


@pytest.fixture
def research_client(tmp_path: Path, monkeypatch) -> Iterator[tuple[TestClient, Path]]:
    import shutil

    from hiveloom.runtime.safety import trust

    lab = tmp_path / "research-lab"
    shutil.copytree(RESEARCH_LAB, lab, ignore=shutil.ignore_patterns(".hiveloom"))
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])
    monkeypatch.setenv("HIVELOOM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HIVELOOM_DB", str(tmp_path / "home" / "hive.db"))
    monkeypatch.setenv("HIVELOOM_UI_DB", str(tmp_path / "workbench.db"))
    monkeypatch.delenv("HIVELOOM_TRUST", raising=False)
    trust.record_trust(lab)
    client = TestClient(ui.build_app([str(lab)]))
    try:
        yield client, lab
    finally:
        from hiveloom.evolve.research import service as research

        try:
            # Stop requests are asynchronous. Finish workers while this test's
            # environment and extension registry are still in place, including
            # when an assertion fails before its normal shutdown path.
            running = [row["name"] for row in research.programs(lab) if row["running"]]
            for name in running:
                research.stop(lab, name, "test fixture cleanup")
            for name in running:
                _wait_idle(client, name)
        finally:
            client.close()


def _wait_idle(client: TestClient, name: str, timeout: float = 120.0) -> dict:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/harnesses/research-lab/research/{name}").json()
        if not (detail["job"] or {}).get("running"):
            return detail
        time.sleep(0.2)
    raise AssertionError("the research job never finished")


def test_a_research_program_runs_from_the_workbench(research_client) -> None:
    client, lab = research_client
    listed = client.get("/api/harnesses/research-lab/research").json()
    assert listed["programs"] == []
    assert "levers:" in listed["charter_template"]  # the harness's own research.yaml

    created = client.post("/api/harnesses/research-lab/research",
                          json={"name": "quotes", "charter": listed["charter_template"]})
    assert created.status_code == 201, created.text
    assert created.json()["unit"] == "baseline"

    started = client.post("/api/harnesses/research-lab/research/quotes/run",
                          json={"until": "round"})
    assert started.status_code == 202
    after_round = _wait_idle(client, "quotes")
    assert after_round["job"]["error"] is None, after_round["job"]
    assert after_round["round"] == 1 and after_round["hypotheses"]

    client.post("/api/harnesses/research-lab/research/quotes/run", json={"until": "done"})
    done = _wait_idle(client, "quotes")
    assert done["status"] == "done" and done["stop_reason"]["condition"] == "ceiling"
    assert done["report"].startswith("# Research program: quotes")
    # Each experiment's cases pair a base run with a candidate run, and both open
    # in the Trace view like any run.
    rows = done["experiment_runs"]["e1"]
    assert len(rows) == 18 and all(row["before_run"] and row["after_run"] for row in rows)
    flipped = [row for row in rows if row["before_status"] != row["after_status"]]
    assert flipped and all(row["after_status"] == "success" for row in flipped)
    trace = client.get(f"/api/runs/{flipped[0]['after_run']}")
    assert trace.status_code == 200 and trace.json()["events"]
    assert any(event["kind"] == "sealed_read" for event in done["ledger_tail"])
    again = client.post("/api/harnesses/research-lab/research/quotes/run", json={})
    assert again.status_code == 400 and "has finished" in again.json()["error"]["message"]
    [row] = client.get("/api/harnesses/research-lab/research").json()["programs"]
    assert (row["name"], row["status"], row["running"]) == ("quotes", "done", False)


def test_research_refuses_a_bad_charter_and_an_untrusted_harness(research_client) -> None:
    from hiveloom.runtime.safety import trust

    client, lab = research_client
    bad = client.post("/api/harnesses/research-lab/research",
                      json={"name": "bad", "charter": "goal: x\nlevers: [guardrails]\n"})
    assert bad.status_code == 400
    trust.revoke_trust(lab)
    gated = client.post("/api/harnesses/research-lab/research",
                        json={"name": "q", "charter": (lab / "research.yaml").read_text()})
    assert gated.status_code == 403 and gated.json()["error"]["code"] == "trust_required"


def test_a_concepts_program_is_approved_and_answered_from_the_workbench(research_client) -> None:
    import json as _json

    client, lab = research_client
    templates = client.get("/api/harnesses/research-lab/research").json()["charter_templates"]
    assert set(templates) >= {"research.yaml", "research-concepts.yaml"}
    created = client.post("/api/harnesses/research-lab/research",
                          json={"name": "concepts", "charter": templates["research-concepts.yaml"]})
    assert created.status_code == 201, created.text
    client.post("/api/harnesses/research-lab/research/concepts/run", json={"until": "done"})
    waiting = _wait_idle(client, "concepts")
    assert waiting["awaiting"] == "contract" and waiting["draft_contract"]["criteria"]
    [row] = client.get("/api/harnesses").json()["harnesses"]
    assert row["research"] == {"running": 0, "awaiting": 1, "questions": 0, "blocked": 0}
    assert waiting["sample_cases"]

    approved = client.post("/api/harnesses/research-lab/research/concepts/approve", json={})
    assert approved.status_code == 200 and approved.json()["contract_version"] == 1
    for _ in range(2):  # examine, baseline
        client.post("/api/harnesses/research-lab/research/concepts/run", json={"until": "unit"})
        detail = _wait_idle(client, "concepts")
    open_questions = [q for q in detail["question_list"] if q["status"] == "open"]
    assert open_questions
    for question in open_questions:
        try:
            data = _json.loads(question["output"])
        except ValueError:
            data = None
        label = "pass" if isinstance(data, dict) and set(data) == {"zone", "weight_kg",
                                                                   "price"} else "fail"
        answered = client.post(
            f"/api/harnesses/research-lab/research/concepts/questions/{question['id']}",
            json={"answer": label})
        assert answered.status_code == 200, answered.text
    assert client.get("/api/harnesses").json()["harnesses"][0]["research"] is None or \
        client.get("/api/harnesses").json()["harnesses"][0]["research"]["questions"] == 0
    bad = client.post(
        f"/api/harnesses/research-lab/research/concepts/questions/{open_questions[0]['id']}",
        json={"answer": "pass"})
    assert bad.status_code == 400  # already answered


def test_a_research_program_busy_elsewhere_is_a_409_not_a_silent_failure(research_client):
    from hiveloom.evolve.research.program import Program

    client, lab = research_client
    client.post("/api/harnesses/research-lab/research",
                json={"name": "q", "charter": (lab / "research.yaml").read_text()})
    with Program(lab, "q").lock():  # a CLI `research run` in another terminal
        busy = client.post("/api/harnesses/research-lab/research/q/run", json={"until": "unit"})
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "busy"
    started = client.post("/api/harnesses/research-lab/research/q/run", json={"until": "unit"})
    assert started.status_code == 202
    assert _wait_idle(client, "q")["unit"] == "survey"


def _copilot_tools():
    spec = importlib.util.spec_from_file_location(
        "copilot_workbench_tools", REPO_ROOT / "devtools" / "ui" / "copilot" / "tools" /
        "workbench.py")
    module = importlib.util.module_from_spec(spec)
    import sys as _sys

    _sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_copilot_starts_follows_and_relays_research(research_client) -> None:
    import time

    from hiveloom.evolve.research import service as research

    _client, lab = research_client
    tools = _copilot_tools()

    def catalog():
        return ui._catalog([str(lab)])

    workbench = ui._CopilotWorkbench(
        catalog=catalog, resolve=lambda harness_id: catalog()[harness_id],
        creation_root=lab.parent, selected_harness="research-lab",
    )
    context = {"context": {"workbench": workbench}}

    empty = tools.research_status(run_context=context)
    assert "no research programs yet" in empty.content

    started = tools.start_research(program="auto", budget=1.0, run_context=context)
    [card] = started.artifacts
    assert card.kind == "research_program" and card.data["started"] == "auto"
    assert card.data["harness_id"] == "research-lab"
    deadline = time.monotonic() + 120
    while research.job(lab, "auto")["running"] and time.monotonic() < deadline:
        time.sleep(0.2)
    done = tools.research_status(run_context=context)
    assert "Stopped: ceiling" in done.content and "pending" in done.content

    # A concepts program: the copilot relays the gate and the user's answers.
    research.launch(lab, program="concepts", charter_path=lab / "research-concepts.yaml")
    while research.job(lab, "concepts")["running"]:
        time.sleep(0.2)
    waiting = tools.research_status(run_context=context)
    assert "waiting for the user to approve" in waiting.content
    assert waiting.artifacts[0].data["program"]["contract_to_approve"]["sample_cases"]
    tools.approve_research_contract(program="concepts", run_context=context)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        status = tools.research_status(run_context=context).artifacts[0].data["program"]
        if status["open_questions"] or status["status"] == "done":
            break
        time.sleep(0.3)
    question = status["open_questions"][0]
    answered = tools.answer_research_question(program="concepts", question_id=question["id"],
                                              answer="fail", run_context=context)
    assert question["id"] in answered.content
    tools.stop_research(program="concepts", run_context=context)
    stopped = _wait_idle(_client, "concepts")
    assert stopped["job"]["error"] is None, stopped["job"]


def test_the_copilot_starts_on_the_model_the_person_picked(client: TestClient, monkeypatch):
    seen: dict = {}

    class _Result:
        status, output, turns = "success", "ok", 1
        cost_usd, duration_seconds = 0.0, 0.1
        run_id, trace_path, reason = "run_c", "", ""
        verdicts: list = []
        artifacts: list = []

    def fake_run(directory, input_value, **kwargs):
        seen.update(kwargs)
        return _Result()

    monkeypatch.setattr(ui.runner_mod, "run_harness", fake_run)
    with client.stream("POST", "/api/copilot/chat", json={
        "messages": [{"role": "user", "content": "hi"}],
        "model": "openrouter/openai/gpt-5-mini",
    }) as response:
        list(response.iter_lines())
    # Started on it, not swapped to mid-run (which needs the default provider's key).
    assert (seen["provider_override"], seen["model_override"]) == ("openrouter",
                                                                   "openai/gpt-5-mini")


def test_a_program_the_workbench_was_running_resumes_when_it_starts_again(tmp_path, monkeypatch):
    import shutil

    from hiveloom.evolve.research import service as research
    from hiveloom.evolve.research.engine import Engine
    from hiveloom.evolve.research.program import Program, init_program
    from hiveloom.runtime.safety import trust

    lab = tmp_path / "research-lab"
    shutil.copytree(RESEARCH_LAB, lab, ignore=shutil.ignore_patterns(".hiveloom"))
    monkeypatch.setattr(ui, "_known_harnesses", lambda: [])
    monkeypatch.setenv("HIVELOOM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HIVELOOM_UI_DB", str(tmp_path / "workbench.db"))
    trust.record_trust(lab)
    init_program(lab, "quotes", lab / "research.yaml", approve_trust=lambda _p: True)
    Engine(Program(lab, "quotes")).run(until="unit")  # the old server got this far
    (Program(lab, "quotes").root / "job.json").write_text('{"until": "done"}')  # then died

    client = TestClient(ui.build_app([str(lab)], resume_research=True))
    detail = _wait_idle(client, "quotes")
    assert detail["status"] == "done" and detail["job"]["steps"][0]["unit"] == "survey"
    assert not (Program(lab, "quotes").root / "job.json").exists()
    # A marker on a finished program is cleared, not resumed.
    (Program(lab, "quotes").root / "job.json").write_text('{"until": "done"}')
    assert research.resume_interrupted([lab]) == []
    assert not (Program(lab, "quotes").root / "job.json").exists()


def test_a_running_program_reports_how_far_its_eval_has_got(research_client) -> None:
    import threading
    import time

    from hiveloom.evolve.research.engine import Engine

    client, lab = research_client
    client.post("/api/harnesses/research-lab/research",
                json={"name": "p", "charter": (lab / "research.yaml").read_text()})
    gate, seen = threading.Event(), []
    real = Engine._executor

    def slow(self, **kwargs):
        if len(seen) == 5:
            gate.wait(10)  # hold the baseline mid-way so its progress can be read
        seen.append(1)
        return real(self, **kwargs)

    Engine._executor = slow
    try:
        client.post("/api/harnesses/research-lab/research/p/run", json={"until": "unit"})
        deadline = time.monotonic() + 30
        progress = None
        while time.monotonic() < deadline:
            progress = client.get("/api/harnesses/research-lab/research/p").json()["progress"]
            if progress and progress["completed"] == 5:
                break
            time.sleep(0.1)
        assert progress == {"purpose": "baseline", "unit": "baseline", "completed": 5,
                            "total": 18}
    finally:
        gate.set()
        Engine._executor = real
    assert _wait_idle(client, "p")["progress"] is None


# ---------------- workbench providers ---------------- #
_PROVIDER_KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "ACME_API_KEY")


@pytest.fixture
def no_keys(monkeypatch):
    """Start keyless; whatever a test adopts into os.environ is undone after it."""
    for name in _PROVIDER_KEYS:
        # setenv first: delenv alone records nothing for an absent variable,
        # so a key a test adopts would outlive it.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def test_adding_a_provider_stores_its_key_privately_and_never_returns_it(
    client: TestClient, harness_copy: Path, no_keys
) -> None:
    assert client.get("/api/workbench/providers").json()["providers"] == []

    body = client.put("/api/workbench/providers/openai", json={"api_key": "sk-test-123"}).json()

    assert "sk-test-123" not in json.dumps(body)
    env_file = harness_copy.parent / "hiveloom-home" / ".env"
    assert "sk-test-123" in env_file.read_text()
    assert env_file.stat().st_mode & 0o777 == 0o600
    [openai] = body["providers"]
    assert openai["key_set"] and openai["key_from"] == "workbench"
    # The current lineup is offered; superseded models are not.
    ids = {model["id"] for model in openai["models"]}
    assert "gpt-6.1-sol" in ids and "gpt-4o" not in ids
    assert "openai/gpt-6.1-sol" in body["enabled_models"]


def test_a_provider_needs_a_key_to_be_added(client: TestClient, no_keys) -> None:
    response = client.put("/api/workbench/providers/claude", json={})
    assert response.status_code == 400


def test_openrouter_offers_only_the_ids_the_person_names(client: TestClient, no_keys) -> None:
    body = client.put(
        "/api/workbench/providers/openrouter",
        json={"api_key": "or-key", "models": ["deepseek/deepseek-v4-flash", " ", "bad id"]},
    )
    assert body.status_code == 400  # "bad id" is not a model id

    body = client.put(
        "/api/workbench/providers/openrouter",
        json={"api_key": "or-key", "models": ["deepseek/deepseek-v4-flash"]},
    ).json()
    assert body["enabled_models"] == ["openrouter/deepseek/deepseek-v4-flash"]


def test_a_custom_provider_reaches_the_registry_and_leaves_with_its_key(
    client: TestClient, harness_copy: Path, no_keys
) -> None:
    from hiveloom import ext

    home = harness_copy.parent / "hiveloom-home"
    try:
        body = client.put(
            "/api/workbench/providers/acme",
            json={
                "api_key": "acme-key",
                "label": "Acme",
                "base_url": "https://llm.acme.test/v1",
                "models": ["acme-large"],
            },
        ).json()
        assert "acme/acme-large" in body["enabled_models"]
        assert "llm.acme.test" in (home / "providers.yaml").read_text()
        info = ext.provider_info("acme")
        assert info is not None and info.api_key_env == "ACME_API_KEY"

        body = client.delete("/api/workbench/providers/acme").json()
        assert body["providers"] == []
        assert not (home / "providers.yaml").exists()
        assert ext.provider_info("acme") is None
        assert "acme-key" not in (home / ".env").read_text()
    finally:
        ext.reset()


def test_a_custom_provider_cannot_take_a_known_providers_name(client: TestClient, no_keys) -> None:
    response = client.put(
        "/api/workbench/providers/deepseek",
        json={"api_key": "k", "base_url": "https://x.test/v1", "models": ["m"]},
    )
    assert response.status_code == 400


def test_a_key_from_the_environment_shows_as_added_but_cannot_be_removed_here(
    client: TestClient, monkeypatch, no_keys
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-the-shell")
    body = client.get("/api/workbench/providers").json()
    [claude] = body["providers"]
    assert claude["key_from"] == "process" and not claude["removable"]
    assert client.delete("/api/workbench/providers/claude").status_code == 400


def test_the_default_model_must_be_one_that_can_run(client: TestClient, no_keys) -> None:
    client.put("/api/workbench/providers/openai", json={"api_key": "sk"})
    assert client.put(
        "/api/workbench/default-model", json={"model": "claude/claude-opus-5-5"}
    ).status_code == 400
    body = client.put("/api/workbench/default-model", json={"model": "openai/gpt-6-luna"}).json()
    assert body["default_model"] == body["effective_default"] == "openai/gpt-6-luna"


def test_a_harness_whose_provider_has_no_key_runs_on_the_default_model(
    client: TestClient, harness_copy: Path, no_keys
) -> None:
    keys: set[str] = set()
    # Nothing set up at all: a clear error, not a failed provider build.
    with pytest.raises(ValueError, match="Settings"):
        ui._run_model("claude", "claude-haiku-4-5", harness_copy, keys)

    client.put("/api/workbench/providers/openai", json={"api_key": "sk"})
    client.put("/api/workbench/default-model", json={"model": "openai/gpt-6-luna"})
    provider, model_id, fallback = ui._run_model("claude", "claude-haiku-4-5", harness_copy, keys)
    assert (provider, model_id) == ("openai", "gpt-6-luna")
    assert fallback == {
        "expected": "claude/claude-haiku-4-5",
        "used": "openai/gpt-6-luna",
        "missing_key": "ANTHROPIC_API_KEY",
    }

    # Its own key added: it is back on its own model, nothing to undo.
    client.put("/api/workbench/providers/claude", json={"api_key": "sk-ant"})
    assert ui._run_model("claude", "claude-haiku-4-5", harness_copy, keys) == (None, None, None)


def test_a_key_already_in_the_workbench_file_shows_its_provider_as_added(
    client: TestClient, harness_copy: Path, no_keys
) -> None:
    home = harness_copy.parent / "hiveloom-home"
    home.mkdir(parents=True, exist_ok=True)
    (home / ".env").write_text("ANTHROPIC_API_KEY=written-by-hand\n", encoding="utf-8")
    body = client.get("/api/workbench/providers").json()
    [claude] = body["providers"]
    assert claude["key_from"] == "workbench" and claude["removable"]
    assert "written-by-hand" not in json.dumps(body)


def test_a_harness_lists_the_runs_of_the_forks_it_contains(client, harness_copy) -> None:
    """A resumed fork's run lives in the fork's folder; it still belongs in the list."""
    from hiveloom.logging.hive import Hive
    from hiveloom.models.fake import FakeModelProvider, text_response
    from hiveloom.runtime import fork as fork_mod
    from hiveloom.runtime import runner

    parent_run_id = _real_run(harness_copy)
    with Hive() as hive:
        trace_path = Path(hive.get_run(parent_run_id)["trace_path"])
    forked = fork_mod.create_fork(
        trace_path, fork_mod.fork_target(harness_copy, "probe"), source_dir=harness_copy
    )
    resumed = runner.run_harness(
        forked.directory,
        resume_messages=fork_mod.load_fork_context(forked.directory),
        lineage={"parent_run_id": parent_run_id, "forked_at_seq": forked.at_seq},
        provider=FakeModelProvider([text_response("still not json")]),
    )

    rows = client.get("/api/harnesses/example-summarizer/runs").json()["runs"]
    by_id = {row["run_id"]: row for row in rows}
    assert parent_run_id in by_id and by_id[parent_run_id].get("fork_folder") is None
    assert by_id[resumed.run_id]["fork_folder"] == "probe"
    assert by_id[resumed.run_id]["parent_run_id"] == parent_run_id


# --------------------------------------------------------------------- #
# Autopilot, its test cases, and conversations kept by `hiveloom serve`
# --------------------------------------------------------------------- #
def test_autopilot_is_switched_through_the_spec(client: TestClient, harness_copy: Path) -> None:
    harness_id = client.get("/api/harnesses").json()["harnesses"][0]["id"]
    url = f"/api/harnesses/{harness_id}/autopilot"

    on = client.put(url, json={"mode": "auto_declarative"}).json()
    assert (on["config"]["enabled"], on["config"]["mode"]) == (True, "auto_declarative")
    assert ui.load_spec(harness_copy).evolution.autopilot.enabled is True

    off = client.put(url, json={"mode": "off"}).json()
    assert (off["config"]["enabled"], off["config"]["mode"]) == (False, "auto_declarative")

    before = (harness_copy / "harness.yaml").read_text(encoding="utf-8")
    assert client.put(url, json={"mode": "yolo"}).status_code == 400
    assert client.put(url, json={"mode": "manual", "budget": 9}).status_code == 400
    assert (harness_copy / "harness.yaml").read_text(encoding="utf-8") == before


def test_the_dataset_view_counts_sealed_cases_and_never_shows_them(
    client: TestClient, harness_copy: Path
) -> None:
    from hiveloom.evolve.autopilot.dataset import LivingCase, LivingDataset

    harness_id = client.get("/api/harnesses").json()["harnesses"][0]["id"]
    url = f"/api/harnesses/{harness_id}/dataset"
    assert client.get(url).json()["cases"] == []

    dataset = LivingDataset(harness_copy)
    dataset._write_cases(
        dataset.working_path,
        [
            LivingCase(id="w-1", input="an open case", provenance="harvest_failure"),
            LivingCase(id="w-2", input="a newer case", provenance="outcome_failure"),
        ],
    )
    dataset._write_cases(
        dataset.regression_path,
        [LivingCase(id="r-1", input="THE SEALED CASE", provenance="graduated")],
    )

    response = client.get(url)
    assert [case["id"] for case in response.json()["cases"]] == ["w-2", "w-1"]
    assert response.json()["summary"]["regression_cases"] == 1
    assert "THE SEALED CASE" not in response.text
    assert "r-1" not in response.text


def test_served_conversations_are_readable_while_the_server_runs(
    client: TestClient, harness_copy: Path
) -> None:
    from hiveloom.serve.stores import HarnessState

    harness_id = client.get("/api/harnesses").json()["harnesses"][0]["id"]
    url = f"/api/harnesses/{harness_id}/sessions"
    assert client.get(url).json() == {"ok": True, "sessions": []}
    root = harness_copy / ".hiveloom" / "serve"
    assert not root.exists()  # looking does not create a state directory

    state = HarnessState(root)
    try:
        session = state.sessions.create(external_id="cust-7", metadata={}, file_ids=[])
        with state.transaction() as db:
            turns = [("user", "Summarize this"), ("assistant", "Done")]
            for number, (role, text) in enumerate(turns):
                db.execute(
                    "INSERT INTO messages (message_id, session_id, role, content, input, text, "
                    "file_ids, status, run_id, artifacts, created_at) "
                    "VALUES (?, ?, ?, ?, NULL, ?, '[]', 'done', 'run_1', '[]', '2026-12-22')",
                    (f"msg_{number}", session["session_id"], role, text, text),
                )
        rows = client.get(url).json()["sessions"]
        assert [(row["external_id"], row["messages"]) for row in rows] == [("cust-7", 2)]
        assert rows[0]["first_message"] == "Summarize this"
    finally:
        state.close()

    # and after it stopped
    messages = client.get(f"{url}/{session['session_id']}").json()["messages"]
    assert [(item["role"], item["content"]) for item in messages] == [
        ("user", "Summarize this"),
        ("assistant", "Done"),
    ]
    assert client.get(f"{url}/ses_unknown").json()["messages"] == []
