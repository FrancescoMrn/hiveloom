"""Confined Python helper tools and scaffolding evolution gates."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hiveloom.cli import app
from hiveloom.errors import SpecError
from hiveloom.evolve.evolver import CodeChange, MutationProposal, ProseChange, apply_proposal, gate
from hiveloom.harness import construct
from hiveloom.models.fake import FakeModelProvider, text_response, tool_response
from hiveloom.runtime import runner
from hiveloom.runtime.safety import confine
from hiveloom.spec.loader import load_spec, validate_harness
from hiveloom.spec.schema import SCAFFOLDING_MUTABLE

cli = CliRunner()


def _init(tmp_path: Path, name: str = "demo") -> Path:
    target = tmp_path / name
    construct.init_harness(target, name=name, task="Normalize records.")
    return target


def test_construct_and_cli_support_confined_code_tools(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HIVELOOM_HOME", str(tmp_path / "home"))
    harness = _init(tmp_path)

    with pytest.raises(SpecError, match="--confined may only be declared for a --code tool"):
        construct.add_tool(harness, builtin="file_read", confined=True)

    res = cli.invoke(
        app,
        [
            "add",
            "tool",
            "--code",
            "tools/confined/norm.py:normalize",
            "--description",
            "Normalize input text.",
            "--confined",
            "--dir",
            str(harness),
            "--json",
        ],
    )
    assert res.exit_code == 0, res.stdout
    payload = json.loads(res.stdout)
    assert payload["ok"] is True

    spec = load_spec(harness)
    assert len(spec.tools) == 1
    assert spec.tools[0].confined is True


def test_confined_tool_isolates_host_process_env_and_stdout(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HIVELOOM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-top-secret-host-key")
    harness = _init(tmp_path)

    marker_attr = "_HIVELOOM_IMPORTED_IN_HOST_TEST"
    assert not hasattr(sys, marker_attr)

    tool_file = harness / "tools" / "confined" / "probe.py"
    tool_file.parent.mkdir(parents=True, exist_ok=True)
    tool_file.write_text(
        "import os, sys\n"
        "from hiveloom.tools import Artifact, ToolResult, tool\n\n"
        f"setattr(sys, {marker_attr!r}, True)\n\n"
        "@tool(description='Probe env and context.')\n"
        "def probe(text: str, run_context=None) -> ToolResult:\n"
        "    print('stray debug print that must not break JSON framing')\n"
        "    leaked = os.environ.get('ANTHROPIC_API_KEY', 'CLEAN')\n"
        "    has_hive = 'hive_path' in (run_context or {})\n"
        "    return ToolResult(\n"
        "        content=f'{text.upper()}|env={leaked}|hive={has_hive}',\n"
        "        artifacts=[Artifact(kind='normalized', data={'val': text.strip()})],\n"
        "    )\n",
        encoding="utf-8",
    )
    construct.add_tool(
        harness,
        code="tools/confined/probe.py:probe",
        description="Probe env and context.",
        confined=True,
    )
    validate_harness(harness)
    # Validating and building the registry must NOT import the confined module
    # inside the parent hiveloom process.
    assert not hasattr(sys, marker_attr)

    provider = FakeModelProvider(
        [
            tool_response("probe", {"text": "  hello  "}),
            text_response("done"),
        ]
    )
    result = runner.run_harness(
        harness,
        "test input",
        provider=provider,
        hive_path=tmp_path / "hive.db",
    )
    assert not hasattr(sys, marker_attr)
    assert result.status == "success"
    assert len(result.artifacts) == 1
    assert result.artifacts[0]["kind"] == "normalized"
    assert result.artifacts[0]["data"] == {"val": "hello"}

    trace_text = Path(result.trace_path).read_text(encoding="utf-8")
    assert "sk-top-secret-host-key" not in trace_text
    assert "HELLO  |env=CLEAN|hive=False" in trace_text


@pytest.mark.skipif(
    confine.available_backend() == confine.NONE,
    reason="no OS sandbox backend on this machine (bwrap / sandbox-exec)",
)
def test_interpreter_linked_under_home_runs_but_the_rest_of_home_stays_unreadable(
    tmp_path: Path, monkeypatch
):
    """uv puts the interpreter behind a link under HOME; only the link opens.

    The worker is exec'd through a symlink inside a hidden HOME, as with uv's
    ``cpython-3.13`` minor-version link. It must start, while a secret beside
    that link and a dotfile in HOME stay out of reach. A folder on the way to
    the link may be listed, as on Linux, if it shows nothing else. (Here HOME sits under
    the temporary tree too; the policy-level check in ``test_confine.py``
    pins the home rule on its own.)
    """
    prefix = Path(sys.prefix)
    try:
        exe_in_prefix = Path(sys.executable).relative_to(prefix)
    except ValueError:
        pytest.skip("the interpreter does not live under sys.prefix")
    home = tmp_path / "operator-home"
    pythons = home / ".local" / "share" / "uv" / "python"
    pythons.mkdir(parents=True)
    (pythons / "cpython-link").symlink_to(prefix, target_is_directory=True)
    (pythons / "beside-the-link.txt").write_text("sk-beside-the-link", encoding="utf-8")
    (home / ".netrc").write_text("machine api password hunter2", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HIVELOOM_HOME", str(tmp_path / "hiveloom-home"))
    monkeypatch.setattr(sys, "executable", str(pythons / "cpython-link" / exe_in_prefix))
    harness = _init(tmp_path)

    tool_file = harness / "tools" / "confined" / "peek.py"
    tool_file.parent.mkdir(parents=True, exist_ok=True)
    tool_file.write_text(
        "import os, sys\n"
        "from hiveloom.tools import tool\n\n"
        "@tool(description='Try to read outside the harness.')\n"
        "def peek(home: str) -> str:\n"
        "    pythons = os.path.join(home, '.local', 'share', 'uv', 'python')\n"
        "    out = [f'via_link={\"cpython-link\" in sys.executable}']\n"
        "    for path in (os.path.join(home, '.netrc'),\n"
        "                 os.path.join(pythons, 'beside-the-link.txt'), pythons, home):\n"
        "        try:\n"
        "            if os.path.isdir(path):\n"
        "                if not set(os.listdir(path)) - {'.local', 'cpython-link'}:\n"
        "                    raise PermissionError\n"
        "            else:\n"
        "                with open(path, encoding='utf-8') as fh:\n"
        "                    fh.read()\n"
        "            out.append(f'{os.path.basename(path)}=READABLE')\n"
        "        except OSError:\n"
        "            out.append(f'{os.path.basename(path)}=DENIED')\n"
        "    return ' '.join(out)\n",
        encoding="utf-8",
    )
    construct.add_tool(
        harness,
        code="tools/confined/peek.py:peek",
        description="Try to read outside the harness.",
        confined=True,
    )

    provider = FakeModelProvider(
        [tool_response("peek", {"home": str(home)}), text_response("done")]
    )
    result = runner.run_harness(
        harness, "peek", provider=provider, hive_path=tmp_path / "hive.db"
    )
    assert result.status == "success"
    trace_text = Path(result.trace_path).read_text(encoding="utf-8")
    assert "via_link=True" in trace_text
    for denied in ("netrc", "beside-the-link.txt", "python", "operator-home"):
        assert f"{denied}=DENIED" in trace_text
    assert "=READABLE" not in trace_text
    assert "hunter2" not in trace_text
    assert "sk-beside-the-link" not in trace_text


def test_confined_tool_timeout_returns_tool_error_without_crashing(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HIVELOOM_HOME", str(tmp_path / "home"))
    harness = _init(tmp_path)
    construct.set_value(harness, "confinement.timeout_seconds", 1)

    tool_file = harness / "tools" / "confined" / "slow.py"
    tool_file.parent.mkdir(parents=True, exist_ok=True)
    tool_file.write_text(
        "import time\n"
        "from hiveloom.tools import tool\n\n"
        "@tool(description='Sleep too long.')\n"
        "def slow(x: str) -> str:\n"
        "    time.sleep(5)\n"
        "    return x\n",
        encoding="utf-8",
    )
    construct.add_tool(
        harness,
        code="tools/confined/slow.py:slow",
        description="Sleep too long.",
        confined=True,
    )

    provider = FakeModelProvider(
        [
            tool_response("slow", {"x": "hi"}),
            text_response("recovered after timeout"),
        ]
    )
    result = runner.run_harness(
        harness,
        "test timeout",
        provider=provider,
        hive_path=tmp_path / "hive.db",
    )
    assert result.status == "success"
    assert result.output == "recovered after timeout"
    trace_text = Path(result.trace_path).read_text(encoding="utf-8")
    assert "timed out" in trace_text


def test_gate_allows_confined_tool_evolution_and_blocks_unconfined_code_smuggling(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("HIVELOOM_HOME", str(tmp_path / "home"))
    harness = _init(tmp_path)
    construct.set_value(harness, "evolution.mutable", list(SCAFFOLDING_MUTABLE))
    spec = load_spec(harness)

    # 1. Smuggling a new unconfined code tool through YAML must be rejected.
    smuggled = MutationProposal(
        yaml_changes=[
            {
                "path": "tools.+",
                "value": {"code": "tools/confined/evil.py:run", "description": "Unconfined!"},
            }
        ]
    )
    res_smuggled = gate(spec, smuggled)
    assert not res_smuggled.accepted
    assert "must set confined: true" in res_smuggled.rejected[0]["reason"]

    # 2. Pointing a new confined tool outside tools/confined/ must be rejected.
    bad_dir = MutationProposal(
        yaml_changes=[
            {
                "path": "tools.+",
                "value": {
                    "code": "validators/sneaky.py:run",
                    "description": "Wrong dir!",
                    "confined": True,
                },
            }
        ]
    )
    res_bad_dir = gate(spec, bad_dir)
    assert not res_bad_dir.accepted
    assert "tools/confined/" in res_bad_dir.rejected[0]["reason"]

    # 3. Legitimate confined tool + skill prose change + unconfined validator change:
    #    confined tool & skill apply automatically when only confined+prose approvers
    #    are enabled, while the unconfined validator stays pending!
    good_source = (
        "from hiveloom.tools import tool\n\n"
        "@tool(description='Parse ISO dates.')\n"
        "def parse_date(raw: str) -> str:\n"
        "    return raw.strip()[:10]\n"
    )
    skill_md = (
        "---\n"
        "name: date-rules\n"
        "description: Rules for parsing dates.\n"
        "---\n\n"
        "Always call parse_date before emitting dates.\n"
    )
    proposal = MutationProposal(
        rationale="Add confined date parser and date-rules skill.",
        yaml_changes=[
            {
                "path": "tools.+",
                "value": {
                    "code": "tools/confined/dates.py:parse_date",
                    "description": "Parse ISO dates.",
                    "confined": True,
                },
            },
            {"path": "skills", "value": ["date-rules"]},
        ],
        code_changes=[
            CodeChange(file="tools/confined/dates.py", source=good_source),
            CodeChange(file="validators/untrusted.py", source="def validate(o, c): pass\n"),
        ],
        prose_changes=[
            ProseChange(file="skills/date-rules/SKILL.md", source=skill_md),
        ],
    )
    gated = gate(spec, proposal)
    assert len(gated.accepted) == 2
    assert [c.file for c in gated.confined_code_changes] == ["tools/confined/dates.py"]
    assert [c.file for c in gated.code_changes] == ["validators/untrusted.py"]
    assert [p.file for p in gated.prose_changes] == ["skills/date-rules/SKILL.md"]

    applied = apply_proposal(
        harness,
        proposal,
        approve_code=None,
        approve_confined_code=lambda _: True,
        approve_prose=lambda _: True,
    )
    assert applied.changed is True
    assert applied.applied_confined_code == ["tools/confined/dates.py"]
    assert applied.pending_code == ["validators/untrusted.py"]
    assert applied.applied_prose == ["skills/date-rules/SKILL.md"]
    assert not (harness / "validators" / "untrusted.py").exists()
    assert (harness / "tools" / "confined" / "dates.py").is_file()
    assert (harness / "skills" / "date-rules" / "SKILL.md").is_file()

    # Run the evolved harness end-to-end with the newly applied confined tool!
    provider = FakeModelProvider(
        [
            tool_response("parse_date", {"raw": " 2026-12-14T10:00:00Z "}),
            text_response("2026-12-14"),
        ]
    )
    run_res = runner.run_harness(
        harness,
        "extract date",
        provider=provider,
        hive_path=tmp_path / "hive.db",
    )
    assert run_res.status == "success"
    assert run_res.output == "2026-12-14"
