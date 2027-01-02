"""Offline tests for Cloud Pro readiness in OSS hiveloom.

Covers:
1. ``execution_mode`` ('cloud_managed' & 'ephemeral' + ``HIVELOOM_EXECUTION_MODE``)
2. Universal ``HIVELOOM_LLM_PROXY_URL`` / ``HIVELOOM_LLM_PROXY_TOKEN`` routing +
   ``X-Hiveloom-Billed-Usd`` exact billed cost + ``hl_proxy_*`` egress redaction
3. Per-run isolated ``workdir`` across file tools, skills, verifiers, and confined helpers,
   plus ``HarnessServer`` base64 ``attachments`` & ``GET /traces/{run_id}`` (without TCP sockets)
4. ``package_harness`` third-party ``dependencies`` stamping in ``hiveloom.lock``
5. ``hiveloom cloud login|logout|deploy`` (with living dataset seed export/import) +
   ``outcomes`` sync and backward-compatible Protocol 1 ``404`` fallback
"""

from __future__ import annotations

import base64
import io
import json
import zipfile
from pathlib import Path
from typing import Any
from urllib import error as urlerror
from urllib.parse import urlsplit

import pytest
import yaml
from typer.testing import CliRunner

from hiveloom import cloud, ext
from hiveloom.cli import app
from hiveloom.errors import ExitCode, SpecError
from hiveloom.evolve.autopilot.dataset import LivingDataset
from hiveloom.harness import construct
from hiveloom.harness.package import package_harness
from hiveloom.logging.hive import Hive
from hiveloom.models.fake import FakeModelProvider, text_response, tool_response
from hiveloom.runtime import runner
from hiveloom.runtime.safety.egress import EgressFilter
from hiveloom.serve.simple import HarnessServer, _Handler
from hiveloom.spec.loader import load_spec
from hiveloom.spec.schema import EgressConfig

cli_runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "hl_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HIVELOOM_HOME", str(home))
    monkeypatch.setenv("HIVELOOM_DB", str(home / "hive.db"))
    monkeypatch.delenv("HIVELOOM_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("HIVELOOM_LLM_PROXY_URL", raising=False)
    monkeypatch.delenv("HIVELOOM_LLM_PROXY_TOKEN", raising=False)
    monkeypatch.delenv("HIVELOOM_CLOUD_TOKEN", raising=False)
    monkeypatch.delenv("HIVELOOM_CLOUD_URL", raising=False)
    return home


# --------------------------------------------------------------------------- #
# 1. execution_mode ('cloud_managed' & 'ephemeral')
# --------------------------------------------------------------------------- #
def test_execution_mode_skips_local_background_daemons_while_writing_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hdir = tmp_path / "h-exec-mode"
    construct.init_harness(hdir, "exec-mode", "Echo answer.")
    construct.set_value(hdir, "evolution.autopilot.enabled", True)
    construct.set_value(hdir, "evolution.autopilot.min_failures", 1)
    construct.add_validator(hdir, builtin="regex_match", pattern="^PASS$")

    tick_called: list[bool] = []
    monkeypatch.setattr(
        "hiveloom.evolve.autopilot.worker.maybe_autopilot_tick",
        lambda *a, **kw: tick_called.append(True),
    )

    # 'ephemeral' writes trace JSONL, skips local Hive ingest and skips autopilot tick.
    res_eph = runner.run_harness(
        hdir,
        "test",
        literal_input=True,
        provider=FakeModelProvider(
            [text_response("FAIL"), text_response("FAIL"), text_response("FAIL")]
        ),
        execution_mode="ephemeral",
    )
    assert res_eph.status == "verify_failed"
    assert Path(res_eph.trace_path).is_file()
    assert tick_called == []
    with Hive() as hive:
        assert hive.get_run(res_eph.run_id) is None

    # 'cloud_managed' via env var ingests into Machine-local Hive (for recall_runs)
    # while skipping local harvest/autopilot worker spawning!
    monkeypatch.setenv("HIVELOOM_EXECUTION_MODE", "cloud_managed")
    res_cm = runner.run_harness(
        hdir,
        "test2",
        literal_input=True,
        provider=FakeModelProvider(
            [text_response("FAIL"), text_response("FAIL"), text_response("FAIL")]
        ),
    )
    assert res_cm.status == "verify_failed"
    assert tick_called == []
    with Hive() as hive:
        assert hive.get_run(res_cm.run_id) is not None
    assert not LivingDataset(hdir).exists()

    with pytest.raises(SpecError, match="invalid execution_mode"):
        runner.run_harness(
            hdir,
            "x",
            literal_input=True,
            provider=FakeModelProvider([text_response("PASS")]),
            execution_mode="bogus",
        )


# --------------------------------------------------------------------------- #
# 2. Universal LLM Proxy & X-Hiveloom-Billed-Usd + Egress Redaction
# --------------------------------------------------------------------------- #
def test_llm_proxy_routes_providers_and_reads_billed_usd_header(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Missing proxy token raises SpecError cleanly.
    monkeypatch.setenv("HIVELOOM_LLM_PROXY_URL", "https://proxy.example.com/v1")
    with pytest.raises(SpecError, match="HIVELOOM_LLM_PROXY_TOKEN is missing"):
        ext.build_provider("openai", tmp_path)

    monkeypatch.setenv("HIVELOOM_LLM_PROXY_TOKEN", "hl_proxy_secretToken123456")

    # Verify egress filter redacts hl_proxy_*, hl_live_*, and hl_link_* tokens!
    ef = EgressFilter(EgressConfig(), None)
    verdict = ef.apply(
        "sys",
        [{"role": "user", "content": "leaked hl_proxy_secretToken123456 here"}],
    )
    assert not verdict.clean
    assert "hl_proxy_secretToken123456" not in verdict.messages[0]["content"]

    # OpenAI-compatible provider routes to <proxy>/openai/openai with Bearer proxy token
    # and parses X-Hiveloom-Billed-Usd into billed_cost_usd -> cost_source == "billed"!
    openai_prov = ext.build_provider("openai", tmp_path)
    assert openai_prov._base_url == "https://proxy.example.com/v1/openai/openai"
    assert openai_prov._api_key == "hl_proxy_secretToken123456"

    class _FakeHTTPResp:
        headers = {"X-Hiveloom-Billed-Usd": "0.004321"}

        def read(self) -> bytes:
            return json.dumps(
                {
                    "id": "chatcmpl-1",
                    "model": "gpt-6-luna",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "proxied answer"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 25, "completion_tokens": 10},
                }
            ).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    openai_prov._stream = False
    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=None: _FakeHTTPResp())

    hdir = tmp_path / "proxy-harness"
    construct.init_harness(hdir, "proxy-h", "Answer via proxy.")
    construct.set_value(hdir, "model", {"provider": "openai", "id": "gpt-6-luna"})
    run_res = runner.run_harness(
        hdir,
        "hello",
        literal_input=True,
        provider=openai_prov,
        execution_mode="ephemeral",
    )
    assert run_res.status == "success"
    assert run_res.output == "proxied answer"
    payload = runner.run_result_payload(run_res)
    assert payload["cost_source"] == "billed"
    assert payload["cost_usd"] == pytest.approx(0.004321)
    assert payload["execution"]["usage"]["input_tokens"] == 25
    assert payload["execution"]["usage"]["output_tokens"] == 10

    # Claude provider also routes to <proxy>/anthropic without ANTHROPIC_API_KEY!
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    claude_prov = ext.build_provider("claude", tmp_path)
    assert claude_prov._base_url == "https://proxy.example.com/v1/anthropic"


# --------------------------------------------------------------------------- #
# 3. Per-run isolated workdir + HarnessServer attachments & GET /traces/{id}
# --------------------------------------------------------------------------- #
def test_per_run_workdir_isolates_files_skills_verifiers_and_confined_tools(
    tmp_path: Path,
) -> None:
    hdir = tmp_path / "isolated-h"
    construct.init_harness(hdir, "iso-h", "Read attachment and write report.txt.")
    construct.add_tool(hdir, builtin="file_read")
    construct.add_tool(hdir, builtin="file_write")
    construct.add_skill(hdir, "style-guide", "Formatting rules.")
    (hdir / "tools" / "confined").mkdir(parents=True, exist_ok=True)
    (hdir / "tools" / "confined" / "cwd_check.py").write_text(
        "from pathlib import Path\n"
        "from hiveloom.tools import tool\n\n"
        "@tool(description='Read local attachment in cwd.')\n"
        "def read_local(filename: str) -> str:\n"
        "    return Path(filename).read_text(encoding='utf-8').strip()\n",
        encoding="utf-8",
    )
    construct.add_tool(
        hdir,
        code="tools/confined/cwd_check.py:read_local",
        description="Read local attachment.",
        confined=True,
    )
    construct.add_validator(hdir, builtin="file_exists", path="report.txt")

    wd1 = tmp_path / "wd1"
    wd1.mkdir()
    (wd1 / "invoice.txt").write_text("TENANT_A_SECRET", encoding="utf-8")

    prov1 = FakeModelProvider(
        [
            tool_response("file_read", {"path": "skills/style-guide/SKILL.md"}, call_id="c1"),
            tool_response("read_local", {"filename": "invoice.txt"}, call_id="c2"),
            tool_response(
                "file_write", {"path": "report.txt", "content": "Report for A"}, call_id="c3"
            ),
            text_response("done A"),
        ]
    )
    r1 = runner.run_harness(
        hdir, "process invoice.txt", literal_input=True, provider=prov1, workdir=wd1
    )
    assert r1.status == "success"
    assert (wd1 / "report.txt").is_file()
    # Immutable harness base_dir was NEVER dirtied!
    assert not (hdir / "report.txt").exists()
    assert not (hdir / "invoice.txt").exists()

    # Second tenant run in wd2 cannot see invoice.txt or report.txt from wd1!
    wd2 = tmp_path / "wd2"
    wd2.mkdir()
    prov2 = FakeModelProvider(
        [
            tool_response("file_read", {"path": "invoice.txt"}, call_id="c1"),
            text_response("missing"),
            text_response("missing"),
            text_response("missing"),
        ]
    )
    r2 = runner.run_harness(
        hdir, "try reading tenant A file", literal_input=True, provider=prov2, workdir=wd2
    )
    assert r2.status == "verify_failed"  # report.txt does not exist in wd2!


def _dispatch_handler_in_memory(
    server_stub: Any,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    api_key: str | None = None,
) -> tuple[int, bytes]:
    """Invoke ``_Handler`` over in-memory byte streams (no TCP socket required in sandbox)."""
    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    headers = {}
    if body is not None:
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(raw_body))
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    wfile = io.BytesIO()
    handler = _Handler.__new__(_Handler)
    handler.server = server_stub
    handler.path = path
    handler.command = method
    handler.headers = headers
    handler.rfile = io.BytesIO(raw_body)
    handler.wfile = wfile
    status_holder: list[int] = []
    handler.send_response = lambda code, _msg=None: status_holder.append(code)
    handler.send_header = lambda _k, _v: None
    handler.end_headers = lambda: None

    if method == "GET":
        handler.do_GET()
    else:
        handler.do_POST()
    return (status_holder[0] if status_holder else 500), wfile.getvalue()


def test_harness_server_attachments_isolation_and_trace_pull(tmp_path: Path, request) -> None:
    hdir = tmp_path / "served-h"
    construct.init_harness(hdir, "served-h", "Read uploaded attachment.")
    construct.add_tool(hdir, builtin="file_read")
    server = HarnessServer(
        hdir,
        port=0,
        api_key="secret_key",
        isolate_runs=True,
        execution_mode="cloud_managed",
        provider_factory=lambda: FakeModelProvider(
            [
                tool_response("file_read", {"path": "input/note.txt"}, call_id="t1"),
                text_response("read attachment ok"),
            ]
        ),
    )
    request.addfinalizer(server.server_close)
    server.engine.start()

    # Path traversal attachment is rejected with 400!
    bad_code, bad_raw = _dispatch_handler_in_memory(
        server,
        "POST",
        "/runs",
        api_key="secret_key",
        body={
            "input": "go",
            "attachments": [
                {
                    "name": "../escape.txt",
                    "content_base64": base64.b64encode(b"x").decode("ascii"),
                }
            ],
        },
    )
    assert bad_code == 400
    assert "invalid attachment path" in json.loads(bad_raw)["error"]

    # Valid attachment stages into isolated temp workdir, runs, and cleans up!
    code, raw = _dispatch_handler_in_memory(
        server,
        "POST",
        "/runs",
        api_key="secret_key",
        body={
            "input": "read input/note.txt",
            "attachments": [
                {
                    "name": "input/note.txt",
                    "content_base64": base64.b64encode(b"EUR 1250.50").decode("ascii"),
                }
            ],
        },
    )
    assert code == 200
    res_json = json.loads(raw)
    assert res_json["ok"] is True
    assert not (hdir / "input").exists()
    run_id = res_json["run_id"]

    # Unauthenticated GET /traces/{run_id} -> 401; authenticated -> returns JSONL journal!
    unauth_code, _ = _dispatch_handler_in_memory(server, "GET", f"/traces/{run_id}")
    assert unauth_code == 401

    tr_code, tr_bytes = _dispatch_handler_in_memory(
        server, "GET", f"/traces/{run_id}", api_key="secret_key"
    )
    assert tr_code == 200
    events = [json.loads(line) for line in tr_bytes.decode("utf-8").splitlines() if line.strip()]
    assert events[0]["type"] == "run_started"
    assert events[-1]["type"] == "run_finished"


# --------------------------------------------------------------------------- #
# 4. package_harness dependency stamping + 5. cloud login/deploy/outcomes sync
# --------------------------------------------------------------------------- #
def test_package_stamps_extra_dependencies_and_cloud_deploy_syncs_dataset_and_outcomes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hdir = tmp_path / "cloud-ready-h"
    construct.init_harness(hdir, "cloud-ready", "Normalize invoices.")
    # Add extra third-party dependencies to pyproject.toml
    pyproject = hdir / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace(
            'dependencies = [\n',
            'dependencies = [\n    "beautifulsoup4>=4.12",\n    "pypdf>=5.0",\n',
        ),
        encoding="utf-8",
    )

    pkg = package_harness(hdir, output_dir=tmp_path / "dist")
    assert Path(pkg["zip_path"]).is_file()
    lock = yaml.safe_load((hdir / "hiveloom.lock").read_text(encoding="utf-8"))
    assert lock["dependencies"] == ["beautifulsoup4>=4.12", "pypdf>=5.0"]

    # Seed living dataset + run 1 local run + record a failure outcome!
    spec = load_spec(hdir)
    ds = LivingDataset(hdir)
    ds.save_contract(
        {
            "criteria": [
                {
                    "id": "has-inv",
                    "says": "Output contains INV-",
                    "check": {"kind": "contains"},
                }
            ]
        }
    )
    ds.add_working_case(
        spec,
        input_text="Sample working case INV-10",
        provenance="seed",
        expected={"has-inv": "INV-10"},
    )
    ds.add_regression_case(
        spec,
        input_text="Distinct enterprise holdout settlement INV-999 wire",
        provenance="seed",
        expected={"has-inv": "INV-999"},
    )

    local_run = runner.run_harness(
        hdir,
        "Run before deploy INV-55",
        literal_input=True,
        provider=FakeModelProvider([text_response("INV-55")]),
    )
    with Hive() as hive:
        hive.record_outcome(local_run.run_id, "failure", source="cli", detail="bad VAT")

    # Test CLI `hiveloom cloud login` & `logout`
    login_res = cli_runner.invoke(
        app,
        ["cloud", "login", "https://cloud.example.com"]
        + ["--token", "hl_live_userToken12345", "--json"],
    )
    assert login_res.exit_code == ExitCode.OK
    assert cloud.load_auth() is not None

    # Fake server supporting /api/link/deploy, /traces, /outcomes, /status, /pull
    deployed_payloads: list[dict[str, Any]] = []
    outcome_uploads: list[dict[str, Any]] = []
    support_outcomes = True

    class _CloudResp:
        def __init__(self, payload: dict[str, Any], status: int = 200) -> None:
            self.status = status
            self._raw = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    def cloud_opener(request, timeout=None):
        del timeout
        path = urlsplit(request.full_url).path
        auth = request.get_header("Authorization")
        if path == "/api/link/deploy":
            assert auth == "Bearer hl_live_userToken12345"
            body = json.loads(request.data.decode("utf-8"))
            deployed_payloads.append(body)
            return _CloudResp(
                {
                    "slug": body["slug"],
                    "version_hash": body["version_hash"],
                    "link_token": "hl_link_mintedToken99999",
                    "app_url": f"https://cloud.example.com/app/acme/{body['slug']}",
                    "machine_state": "started",
                }
            )
        assert auth == "Bearer hl_link_mintedToken99999"
        if path == "/api/link/traces":
            body = json.loads(request.data.decode("utf-8"))
            return _CloudResp({"run_count": len(body["files"])})
        if path == "/api/link/outcomes":
            if not support_outcomes:
                raise urlerror.HTTPError(
                    request.full_url, 404, "Not Found", {}, io.BytesIO(b"not implemented")
                )
            body = json.loads(request.data.decode("utf-8"))
            outcome_uploads.append(body)
            return _CloudResp({"outcome_count": len(body["outcomes"])})
        if path == "/api/link/status":
            return _CloudResp(
                {
                    "slug": "cloud-ready",
                    "version_hash": deployed_payloads[-1]["version_hash"],
                    "protocol": 1,
                }
            )
        raise AssertionError(f"unexpected path: {path}")

    dep = cloud.deploy_harness(
        hdir,
        opener=cloud_opener,
    )
    assert dep["linked"] is True
    assert dep["dataset_included"] is True
    assert dep["machine_state"] == "started"
    assert len(deployed_payloads) == 1

    # Verify deployed zip is valid and excludes .hiveloom/ while dataset bundle carries seeds!
    sent = deployed_payloads[0]
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(sent["archive_base64"]))) as zf:
        names = zf.namelist()
        assert any(n.endswith("/harness.yaml") for n in names)
        assert any(n.endswith("/hiveloom.lock") for n in names)
        assert not any(".hiveloom" in n for n in names)

    # Server-side import_seed_bundle reconstructs contract + working + sealed regression!
    server_copy = tmp_path / "server-side-harness"
    construct.init_harness(server_copy, "server-copy", "Server copy.")
    imported = LivingDataset(server_copy).import_seed_bundle(
        load_spec(server_copy), sent["dataset"]
    )
    assert imported == {"working_added": 1, "regression_added": 2}
    assert LivingDataset(server_copy).load_contract() is not None

    # Sync now uses the auto-saved hl_link_mintedToken99999 and uploads both traces AND outcomes!
    synced = cloud.sync(hdir, opener=cloud_opener)
    assert synced["uploaded"] == 2  # construction.jsonl + run_<id>.jsonl
    assert synced["outcomes_uploaded"] == 1
    assert outcome_uploads[0]["outcomes"][0]["detail"] == "bad VAT"

    # Legacy v1 server returning 404 on /api/link/outcomes degrades gracefully without error!
    support_outcomes = False
    pushed_legacy = cloud.push(hdir, opener=cloud_opener)
    assert pushed_legacy["uploaded"] == 2
    assert "outcomes_uploaded" not in pushed_legacy

    logout_res = cli_runner.invoke(app, ["cloud", "logout", "--json"])
    assert logout_res.exit_code == ExitCode.OK
    assert cloud.load_auth() is None
