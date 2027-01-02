"""End-to-end tests for agentic task bootstrap, usage-driven autopilot, and Workbench."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fixture_paths import REPO_ROOT
from starlette.testclient import TestClient
from typer.testing import CliRunner

import hiveloom
from hiveloom.cli import app
from hiveloom.errors import ExitCode
from hiveloom.evolve.autopilot import autopilot_status, run_autopilot_cycle
from hiveloom.evolve.autopilot.dataset import LivingDataset
from hiveloom.harness.bootstrap import bootstrap_harness
from hiveloom.models.provider import ModelConfig, ModelProvider, ModelResponse, ToolCall
from hiveloom.runtime import runner as runner_mod
from hiveloom.spec.loader import load_spec

cli_runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "hiveloom_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HIVELOOM_HOME", str(home))
    monkeypatch.setenv("HIVELOOM_DB", str(home / "hive.db"))
    return home


_V0_LOOKUP_TOOL = '''from hiveloom.tools import tool


@tool(description="Extract invoice ID token from text.", tags=["read"])
def extract_id(text: str) -> str:
    import re
    m = re.search(r"(INV-\\d+)", text.upper())
    return m.group(1) if m else "UNKNOWN"
'''

_V1_EURO_TOOL = '''from hiveloom.tools import tool


@tool(description="Parse US or European formatted currency amount into a float.", tags=["read"])
def parse_amount(raw_text: str) -> str:
    import re
    m = re.search(r"(?:USD|EUR)\\s*([0-9.,]+)", raw_text)
    if not m:
        return "0.0"
    token = m.group(1)
    if "," in token and "." in token and token.rfind(",") > token.rfind("."):
        token = token.replace(".", "").replace(",", ".")
    elif "," in token and "." not in token:
        token = token.replace(",", ".")
    else:
        token = token.replace(",", "")
    return str(round(float(token), 2))
'''


class ScriptedBootstrapBuilder(ModelProvider):
    """Drives the real packaged bootstrap-builder harness through its typed tools."""

    name = "fake-builder"

    def __init__(self, *, test_stub_refusal: bool = False) -> None:
        self.test_stub_refusal = test_stub_refusal
        self.turn = 0
        self.tool_results: list[str] = []

    def complete(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        config: ModelConfig,
    ) -> ModelResponse:
        del system, tools, config
        for msg in messages:
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        self.tool_results.append(str(block.get("content") or ""))

        self.turn += 1
        if self.turn == 1:
            return ModelResponse(
                text="",
                tool_calls=[ToolCall(id="b1", name="inspect_brief", input={})],
                stop_reason="tool_use",
            )
        if self.turn == 2:
            return ModelResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id="b2",
                        name="configure_harness",
                        input={
                            "name": "invoice-normalizer",
                            "description": "Normalize invoice lines into canonical JSON.",
                            "system_prompt": (
                                "Extract invoice_id and positive numeric amount into JSON "
                                '{"invoice_id": "...", "amount": 0.0}.'
                            ),
                            "output_schema": {
                                "type": "object",
                                "required": ["invoice_id", "amount"],
                                "properties": {
                                    "invoice_id": {
                                        "type": "string",
                                        "pattern": "^INV-[0-9]+$",
                                    },
                                    "amount": {
                                        "type": "number",
                                        "minimum": 0.01,
                                    },
                                },
                                "additionalProperties": False,
                            },
                            "max_turns": 6,
                        },
                    )
                ],
                stop_reason="tool_use",
            )
        if self.turn == 3 and self.test_stub_refusal:
            return ModelResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id="b3_stub",
                        name="write_confined_tool",
                        input={
                            "filename": "stub_helper.py",
                            "function_name": "stub_fn",
                            "description": "Unfinished stub.",
                            "source": (
                                "from hiveloom.tools import tool\n"
                                "@tool(description='stub')\n"
                                "def stub_fn(x: str) -> str:\n"
                                "    raise NotImplementedError('later')\n"
                            ),
                        },
                    )
                ],
                stop_reason="tool_use",
            )
        step = self.turn - (1 if self.test_stub_refusal else 0)
        if step == 3:
            return ModelResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id="b3",
                        name="write_confined_tool",
                        input={
                            "filename": "id_helper.py",
                            "function_name": "extract_id",
                            "description": "Extract INV-NNN token.",
                            "source": _V0_LOOKUP_TOOL,
                        },
                    ),
                    ToolCall(
                        id="b3_skill",
                        name="write_skill",
                        input={
                            "slug": "invoice-rules",
                            "description": "Canonical invoice JSON rules.",
                            "body": "Always emit strict JSON with invoice_id and numeric amount.",
                        },
                    ),
                ],
                stop_reason="tool_use",
            )
        if step == 4:
            return ModelResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id="b4",
                        name="seed_living_dataset",
                        input={
                            "criteria": [
                                {
                                    "id": "invoice-id",
                                    "says": "invoice_id matches the input invoice identifier",
                                    "check": {"kind": "json_field", "field": "invoice_id"},
                                },
                                {
                                    "id": "amount-val",
                                    "says": "amount matches the numeric total",
                                    "check": {"kind": "json_field", "field": "amount"},
                                },
                            ],
                            "working_cases": [
                                {
                                    "input": (
                                        "Standard billing notice INV-101 total USD 45.50 due Monday"
                                    ),
                                    "expected": {"invoice-id": "INV-101", "amount-val": 45.5},
                                },
                                {
                                    "input": "Urgent renewal memo INV-102 charge USD 120.00 net 30",
                                    "expected": {"invoice-id": "INV-102", "amount-val": 120.0},
                                },
                            ],
                            "regression_cases": [
                                {
                                    "input": (
                                        "Quarterly enterprise license settlement INV-909 "
                                        "settled for USD 880.25 via wire transfer"
                                    ),
                                    "expected": {"invoice-id": "INV-909", "amount-val": 880.25},
                                }
                            ],
                        },
                    )
                ],
                stop_reason="tool_use",
            )
        if step == 5:
            return ModelResponse(
                text="",
                tool_calls=[ToolCall(id="b5", name="verify_bootstrap", input={"run_smoke": True})],
                stop_reason="tool_use",
            )
        return ModelResponse(
            text="Bootstrapped self-improving invoice-normalizer harness.",
            tool_calls=[],
            stop_reason="end_turn",
        )


class InvoiceExecutorProvider(ModelProvider):
    """Small executor model: fails on European '1.250,50' unless confined parse_amount is active."""

    name = "fake-executor"

    def __init__(self, *, force_corrupt: bool = False) -> None:
        self.force_corrupt = force_corrupt

    def complete(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        config: ModelConfig,
    ) -> ModelResponse:
        del system, config
        if self.force_corrupt:
            return ModelResponse(
                text='{"invoice_id": "BROKEN", "amount": -1}',
                tool_calls=[],
                stop_reason="end_turn",
            )

        task_text = ""
        parsed_amount: float | None = None
        for msg in messages:
            content = msg.get("content")
            if msg.get("role") == "user" and isinstance(content, str) and not task_text:
                task_text = content
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        val = str(block.get("content") or "").strip()
                        try:
                            parsed_amount = float(val)
                        except ValueError:
                            pass

        tool_names = {t["name"] for t in tools}
        if "parse_amount" in tool_names and parsed_amount is None:
            return ModelResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id="call_parse",
                        name="parse_amount",
                        input={"raw_text": task_text},
                    )
                ],
                stop_reason="tool_use",
            )

        inv_match = re.search(r"(INV-\d+)", task_text.upper())
        inv_id = inv_match.group(1) if inv_match else "INV-000"

        if parsed_amount is not None:
            return ModelResponse(
                text=json.dumps({"invoice_id": inv_id, "amount": parsed_amount}),
                tool_calls=[],
                stop_reason="end_turn",
            )

        # Without the confined parse_amount helper, naive regex fails on "1.250,50" -> returns 0.0
        # (which violates output_schema minimum: 0.01 -> verify_failed!).
        us_match = re.search(r"USD\s*([0-9]+\.[0-9]{2})\b", task_text)
        if us_match:
            return ModelResponse(
                text=json.dumps({"invoice_id": inv_id, "amount": float(us_match.group(1))}),
                tool_calls=[],
                stop_reason="end_turn",
            )
        return ModelResponse(
            text=json.dumps({"invoice_id": inv_id, "amount": 0.0}),
            tool_calls=[],
            stop_reason="end_turn",
        )


class MetaHarnessDirectorProvider(ModelProvider):
    """Director that uses search_traces + read_run_turn and introduces a confined tool + steps."""

    name = "fake-director"

    def __init__(self) -> None:
        self.hypothesize_step = 0
        self.interpret_step = 0
        self.trace_hits: list[str] = []

    def complete(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        config: ModelConfig,
    ) -> ModelResponse:
        del system, tools, config
        first_msg = str(messages[0].get("content") or "") if messages else ""
        for msg in messages:
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        self.trace_hits.append(str(block.get("content") or ""))

        if "interpret phase" in first_msg:
            self.interpret_step += 1
            if self.interpret_step == 1:
                return ModelResponse(
                    text="",
                    tool_calls=[
                        ToolCall(
                            id="i1",
                            name="interpret",
                            input={
                                "findings": [
                                    "Confined parse_amount helper resolved EUR decimal failures."
                                ],
                                "next_focus": [],
                                "decision": "stop",
                                "stop_reason": "goal met",
                            },
                        )
                    ],
                    stop_reason="tool_use",
                )
            return ModelResponse(text="Done.", tool_calls=[], stop_reason="end_turn")

        self.hypothesize_step += 1
        if self.hypothesize_step == 1:
            return ModelResponse(
                text="",
                tool_calls=[
                    ToolCall(id="d1", name="brief", input={}),
                    ToolCall(
                        id="d2",
                        name="search_traces",
                        input={"query": "EUR", "status": "failed"},
                    ),
                ],
                stop_reason="tool_use",
            )
        if self.hypothesize_step == 2:
            return ModelResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id="d3",
                        name="read_candidate_file",
                        input={"path": "harness.yaml"},
                    ),
                    ToolCall(
                        id="d4",
                        name="register_hypothesis",
                        input={
                            "claim": (
                                "European formatted EUR amounts fail output_schema because no "
                                "deterministic currency parser normalizes 1.250,50 decimals."
                            ),
                            "levers": ["tools", "loop.steps", "loop.policy"],
                            "target": "success_rate",
                            "expect": "increase",
                            "falsifier": "Working split success_rate does not increase.",
                        },
                    ),
                ],
                stop_reason="tool_use",
            )
        if self.hypothesize_step == 3:
            return ModelResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id="d5",
                        name="design_experiment",
                        input={
                            "hypothesis_id": "h1",
                            "changes": [
                                {
                                    "path": "tools.+",
                                    "value": {
                                        "code": "tools/confined/euro_math.py:parse_amount",
                                        "description": "Parse US/EUR formatted amounts.",
                                        "confined": True,
                                    },
                                },
                                {
                                    "path": "loop.steps",
                                    "value": [
                                        {
                                            "id": "parse",
                                            "instruction": "Call parse_amount on the invoice text.",
                                            "tools": ["parse_amount", "extract_id"],
                                            "require_tool_calls": ["parse_amount"],
                                            "max_model_calls": 2,
                                            "max_tool_calls": 2,
                                        },
                                        {
                                            "id": "emit",
                                            "instruction": "Return the final JSON object.",
                                            "tools": [],
                                            "max_model_calls": 1,
                                        },
                                    ],
                                },
                                {
                                    "path": "loop.policy",
                                    "value": "sequential_steps",
                                },
                            ],
                            "code_changes": [
                                {
                                    "file": "tools/confined/euro_math.py",
                                    "source": _V1_EURO_TOOL,
                                }
                            ],
                        },
                    )
                ],
                stop_reason="tool_use",
            )
        return ModelResponse(
            text="Designed confined currency normalization experiment.",
            tool_calls=[],
            stop_reason="end_turn",
        )


def test_bootstrap_refuses_stubs_and_verifies_smoke_runs(tmp_path: Path) -> None:
    target = tmp_path / "bootstrapped"
    builder = ScriptedBootstrapBuilder(test_stub_refusal=True)
    executor = InvoiceExecutorProvider()

    receipt = hiveloom.bootstrap_harness(
        "Normalize messy invoice notices into canonical JSON with invoice_id and amount.",
        target,
        builder_provider=builder,
        executor_provider=executor,
        smoke=True,
        min_failures=2,
        min_runs=6,
    )

    assert receipt["ok"] is True
    assert receipt["dry_run_ok"] is True
    assert receipt["smoke_ran"] is True
    assert all(r["passed"] for r in receipt["smoke_results"])
    # Verify stub refusal was surfaced in-loop to the builder before it wrote the real helper.
    assert any("stub markers" in tr for tr in builder.tool_results)
    assert not (target / "tools" / "confined" / "stub_helper.py").exists()
    assert (target / "tools" / "confined" / "id_helper.py").is_file()
    assert (target / "skills" / "invoice-rules" / "SKILL.md").is_file()

    spec = load_spec(target)
    assert spec.evolution.autopilot.enabled is True
    assert spec.evolution.autopilot.mode == "auto_confirmed"
    assert "loop.steps" in spec.evolution.mutable
    assert "skills" in spec.evolution.mutable
    assert spec.memory.selection == "relevant"


def test_full_lifecycle_bootstrap_harvest_autopilot_promotion_and_live_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "self-improving-invoices"
    builder = ScriptedBootstrapBuilder()
    executor = InvoiceExecutorProvider()

    # Prevent background subprocess spawn during live runs so we trigger the cycle
    # deterministically.
    spawned_calls: list[str] = []
    monkeypatch.setattr(
        "hiveloom.evolve.autopilot.worker.spawn_autopilot_worker",
        lambda harness_dir, **_kw: (
            spawned_calls.append(str(harness_dir)) or {"spawned": True, "pid": 0}
        ),
    )

    receipt = bootstrap_harness(
        "Extract invoice_id and numeric amount from US and European invoices.",
        target,
        builder_provider=builder,
        executor_provider=executor,
        autopilot_mode="auto_confirmed",
        min_failures=2,
        min_runs=10,
        cooldown_minutes=1.0,
    )
    v0_hash = receipt["version_hash"]

    # 1. Live runs: US format passes; 6 distinct European decimal invoices fail output_schema
    # verification, giving enough discordant pairs (6) for statistical confirmation.
    us_samples = [
        "Invoice INV-301 settled for USD 99.95 thank you",
        "hosting renewal INV-302 charge USD 49.00 monthly",
        "consulting retainer INV-303 fee USD 750.25 paid",
        "hardware shipment INV-304 total USD 310.80 net 15",
        "cloud storage INV-305 balance USD 18.40 settled",
    ]
    for sample in us_samples:
        ok_run = runner_mod.run_harness(
            target,
            sample,
            literal_input=True,
            provider=executor,
            approve_trust=lambda _p: True,
        )
        assert ok_run.status == "success"

    eur_samples = [
        "European invoice INV-401 total EUR 1.250,50 payable within 14 days",
        "German supplier billing INV-402 amount EUR 3.400,75 wire transfer",
        "French logistics voucher INV-403 sum EUR 2.180,20 freight",
        "Italian design studio INV-404 due EUR 4.990,00 milestone two",
        "Spanish telecom statement INV-405 charge EUR 1.015,60 fiber",
        "Dutch customs brokerage INV-406 duty EUR 6.725,40 port clearance",
    ]
    for sample in eur_samples:
        fail_run = runner_mod.run_harness(
            target,
            sample,
            literal_input=True,
            provider=executor,
            approve_trust=lambda _p: True,
        )
        assert fail_run.status == "verify_failed"

    # All 6 failures were harvested into working.jsonl, and the milestone triggered the worker hook!
    dataset = LivingDataset(target)
    assert len(dataset.working()) == 8  # 2 seeds + 6 harvested EUR failures
    assert len(dataset.regression()) >= 3
    assert len(spawned_calls) >= 1

    # 2. Run the autopilot cycle with our Meta-Harness director + executor.
    director = MetaHarnessDirectorProvider()

    cycle = run_autopilot_cycle(
        target,
        director_provider=director,
        executor_provider=executor,
        rounds=2,
    )
    assert cycle["ok"] is True
    assert cycle["promotion"]["promoted"] is True
    assert cycle["promotion"]["action"] == "auto_promoted_auto_confirmed"
    v1_hash = cycle["promotion"]["to_version"]
    assert v1_hash != v0_hash
    # Confirm director actually searched working traces and saw the EUR failure!
    assert any("EUR" in hit for hit in director.trace_hits)
    assert (target / "tools" / "confined" / "euro_math.py").is_file()

    # 3. Previously failing European invoice now succeeds on live v1!
    fixed_run = runner_mod.run_harness(
        target,
        "European invoice INV-401 total EUR 1.250,50 payable within 14 days",
        literal_input=True,
        provider=executor,
        approve_trust=lambda _p: True,
    )
    assert fixed_run.status == "success"
    assert json.loads(fixed_run.output) == {"invoice_id": "INV-401", "amount": 1250.5}

    # 4. Simulate severe post-promotion live regression (reaching rollback_window_runs=10)
    # -> automatic rollback to v0!
    corrupt_executor = InvoiceExecutorProvider(force_corrupt=True)
    for idx in range(9):
        bad = runner_mod.run_harness(
            target,
            f"Live traffic regression sample INV-70{idx} USD 55.00",
            literal_input=True,
            provider=corrupt_executor,
            approve_trust=lambda _p: True,
        )
        assert bad.status != "success"

    st = autopilot_status(target)
    assert st["rollbacks"] == 1
    assert st["active_promotion"] is None
    assert st["version_hash"] == v0_hash
    assert not (target / "tools" / "confined" / "euro_math.py").exists()


def test_cli_bootstrap_and_guide_autopilot_topic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    topics_res = cli_runner.invoke(app, ["guide", "--list", "--json"])
    assert topics_res.exit_code == ExitCode.OK
    names = {t["name"] for t in json.loads(topics_res.stdout)["topics"]}
    assert "improving" in names

    doc_res = cli_runner.invoke(app, ["guide", "improving"])
    assert doc_res.exit_code == ExitCode.OK
    assert "## Autopilot" in doc_res.stdout

    bad_mode = cli_runner.invoke(
        app,
        ["bootstrap", "some task", "-o", str(tmp_path / "bad"), "--mode", "yolo", "--json"],
    )
    assert bad_mode.exit_code == ExitCode.SPEC_ERROR

    real_bootstrap = hiveloom.harness.bootstrap.service.bootstrap_harness

    def _patched_bootstrap(task_desc: str, out_dir: str | Path, **kwargs: Any) -> dict[str, Any]:
        kwargs["builder_provider"] = ScriptedBootstrapBuilder()
        return real_bootstrap(task_desc, out_dir, **kwargs)

    monkeypatch.setattr("hiveloom.harness.bootstrap.bootstrap_harness", _patched_bootstrap)
    out = tmp_path / "cli-boot"
    ok_res = cli_runner.invoke(
        app,
        ["bootstrap", "Normalize invoices into JSON.", "-o", str(out), "--json"],
    )
    assert ok_res.exit_code == ExitCode.OK, ok_res.stdout
    payload = json.loads(ok_res.stdout)
    assert payload["ok"] is True
    assert payload["dataset"]["working_cases"] == 2
    assert payload["dataset"]["regression_cases"] == 1


def _load_workbench_modules():
    server_spec = importlib.util.spec_from_file_location(
        "workbench_server_test", REPO_ROOT / "devtools" / "ui" / "server.py"
    )
    assert server_spec and server_spec.loader
    ui_mod = importlib.util.module_from_spec(server_spec)
    import sys

    sys.modules[server_spec.name] = ui_mod
    server_spec.loader.exec_module(ui_mod)

    tools_spec = importlib.util.spec_from_file_location(
        "workbench_copilot_tools_test",
        REPO_ROOT / "devtools" / "ui" / "copilot" / "tools" / "workbench.py",
    )
    assert tools_spec and tools_spec.loader
    tools_mod = importlib.util.module_from_spec(tools_spec)
    sys.modules[tools_spec.name] = tools_mod
    tools_spec.loader.exec_module(tools_mod)
    return ui_mod, tools_mod


def test_workbench_http_routes_and_copilot_autopilot_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ui_mod, tools_mod = _load_workbench_modules()
    real_bootstrap = hiveloom.harness.bootstrap.service.bootstrap_harness

    def _patched_bootstrap(task_desc: str, out_dir: str | Path, **kwargs: Any) -> dict[str, Any]:
        kwargs["builder_provider"] = ScriptedBootstrapBuilder()
        return real_bootstrap(task_desc, out_dir, **kwargs)

    monkeypatch.setattr("hiveloom.harness.bootstrap.bootstrap_harness", _patched_bootstrap)

    monkeypatch.setattr(ui_mod, "_known_harnesses", lambda: [])
    monkeypatch.setenv("HIVELOOM_UI_DB", str(tmp_path / "workbench.db"))

    harnesses_root = tmp_path / "harnesses"
    harnesses_root.mkdir()
    asgi_app = ui_mod.build_app([], scan_dirs=[str(harnesses_root)])
    client = TestClient(asgi_app)

    # 1. Bootstrap a new self-improving harness over HTTP!
    boot_resp = client.post(
        "/api/harnesses/bootstrap",
        json={"name": "invoice-bot", "task": "Normalize invoices.", "mode": "auto_confirmed"},
    )
    assert boot_resp.status_code == 201, boot_resp.text
    created = boot_resp.json()
    hid = created["id"]
    assert created["autopilot"]["enabled"] is True
    assert created["dataset"]["working_cases"] == 2

    # 2. Query autopilot status, pause, and resume over HTTP.
    status_resp = client.get(f"/api/harnesses/{hid}/autopilot")
    assert status_resp.status_code == 200
    assert status_resp.json()["paused"] is False

    pause_resp = client.post(f"/api/harnesses/{hid}/autopilot/pause")
    assert pause_resp.status_code == 200 and pause_resp.json()["paused"] is True

    resume_resp = client.post(f"/api/harnesses/{hid}/autopilot/resume")
    assert resume_resp.status_code == 200 and resume_resp.json()["paused"] is False

    # 3. Verify Copilot workbench tools as well!
    def catalog():
        return ui_mod._catalog([], [str(harnesses_root)])

    workbench = ui_mod._CopilotWorkbench(
        catalog=catalog,
        resolve=lambda harness_id: catalog()[harness_id],
        creation_root=harnesses_root,
        selected_harness=hid,
    )
    ctx = {"context": {"workbench": workbench}}

    tool_status = tools_mod.autopilot_status(run_context=ctx)
    assert "mode=auto_confirmed" in tool_status.content
    tool_paused = tools_mod.pause_autopilot(paused=True, run_context=ctx)
    assert "Paused autopilot triggers" in tool_paused.content

    tool_boot = tools_mod.bootstrap_self_improving_harness(
        name="second-bot",
        task="Normalize receipts.",
        run_context=ctx,
    )
    assert tool_boot.artifacts[0].kind == "harness"
    assert tool_boot.artifacts[0].data["dataset"]["working_cases"] == 2
