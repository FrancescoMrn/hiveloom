"""Projects: `project.yaml`, creating one, typed input from the CLI, packaging."""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import pytest
import yaml
from serve_client import build_harness
from typer.testing import CliRunner

from hiveloom.cli import app
from hiveloom.errors import SpecError
from hiveloom.evolve.autopilot.corrections import synthesize_expected
from hiveloom.evolve.autopilot.dataset import LivingDataset
from hiveloom.harness import construct
from hiveloom.harness import project as project_mod
from hiveloom.harness.package import package_project
from hiveloom.spec.loader import load_spec

cli = CliRunner()


def _json(*arguments: str, code: int = 0) -> dict:
    result = cli.invoke(app, [*arguments, "--json"])
    assert result.exit_code == code, result.output
    return json.loads(result.output)


def test_the_conventional_path_creates_the_project_around_it(tmp_path, monkeypatch):
    app_dir = tmp_path / "Acme Billing"
    app_dir.mkdir()
    monkeypatch.chdir(app_dir)
    made = _json("init", "hiveloom/harnesses/invoices", "--name", "Invoices", "--task", "T")
    again = _json("init", "hiveloom/harnesses/support", "--name", "Support", "--task", "T")
    alone = _json("init", "harnesses/other", "--name", "Other", "--task", "T")
    assert made["project"] == again["project"] == "acme-billing" and "project" not in alone
    assert not (app_dir / "project.yaml").exists()  # a plain harnesses/ folder asks for nothing
    project = project_mod.load_project(".")  # the repository root finds its hiveloom/
    assert list(project.harnesses()) == ["invoices", "support"]
    assert yaml.safe_load(project.path.read_text()) == {
        "schema_version": "1",
        "project": "acme-billing",
        "harnesses_dir": "./harnesses",
        "serve": {"port": 8080, "cors_origins": []},
    }
    refused = _json("init", "hiveloom/harnesses/Not_A_Slug", "--name", "x", "--task", "T", code=3)
    assert "not-a-slug" in refused["error"]
    assert not (app_dir / "hiveloom/harnesses/Not_A_Slug").exists()


def test_an_empty_project_and_its_errors(tmp_path):
    made = _json("init", str(tmp_path / "p"), "--project", "My App")
    assert made["project"] == "my-app"
    _json("init", str(tmp_path / "p"), "--project", "again", code=3)
    _json("init", str(tmp_path / "q"), "--project", "x", "--name", "y", code=3)
    _json("init", str(tmp_path / "q"), code=3)
    assert "no harness in" in _json("serve", str(tmp_path / "p"), code=3)["error"]
    file = tmp_path / "p" / "project.yaml"
    for text, said in (
        ("project: a\nharneses_dir: x\n", "harneses_dir"),
        ("schema_version: 2\nproject: a\n", "schema_version"),
        ("project: Not Ok\n", "slug"),
        ("- a\n", "mapping"),
        ("project: a\ncloud: {project_ref: nope}\n", "prj_"),
    ):
        file.write_text(text)
        with pytest.raises(SpecError, match=said):
            project_mod.load_project(tmp_path / "p")
    file.write_text("project: a\nharnesses_dir: ../outside\n")
    with pytest.raises(SpecError, match="must stay inside"):
        project_mod.load_project(tmp_path / "p").harnesses()


def test_linking_keeps_the_comments_of_a_hand_written_file(tmp_path):
    text = (
        "# our agents\nproject: acme   # keep\ncloud:\n  # production\n"
        "  url: https://old.example  # moved\nserve:\n  port: 9000\n"
    )
    (tmp_path / "project.yaml").write_text(text)
    project = project_mod.set_cloud_ref(
        project_mod.load_project(tmp_path), url="https://new.example", project_ref="prj_abc123"
    )
    assert project.path.read_text() == text.replace(
        "https://old.example  # moved", "https://new.example  # moved\n  project_ref: prj_abc123"
    )
    # Flow style cannot be edited line by line; the values still have to be right.
    project.path.write_text("project: acme\ncloud: {url: https://old.example}\n")
    project = project_mod.set_cloud_ref(
        project_mod.load_project(tmp_path), url="https://new.example", project_ref="prj_abc123"
    )
    assert project.config.cloud.project_ref == "prj_abc123"
    assert project.config.cloud.url == "https://new.example"


# -- input schema ------------------------------------------------------------- #


def _typed(directory: Path) -> Path:
    build_harness(directory, output_schema=True)
    schema = {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}
    (directory / "schemas" / "input.json").write_text(json.dumps(schema))
    construct.set_value(directory, "input_schema", "./schemas/input.json")
    return directory


def test_the_cli_checks_typed_input_and_the_spec_checks_the_schema(tmp_path):
    harness = _typed(tmp_path / "h")
    ok = _json("run", str(harness), "--dry-run", "--input-text", '{"id": "A"}')
    assert ok["messages"][0]["content"] == '{"id": "A"}'
    for text in ('{"id": 1}', "free text"):
        assert _json("run", str(harness), "--dry-run", "--input-text", text, code=3)["error"]
    for body in ('{"type": "nonsense"}', "not json"):
        (harness / "schemas" / "input.json").write_text(body)
        _json("validate", str(harness), code=3)
    (harness / "schemas" / "input.json").unlink()
    _json("validate", str(harness), code=3)
    with pytest.raises(SpecError):
        construct.set_value(harness, "input_schema", "../outside.json")


def test_the_input_schema_is_versioned_and_out_of_evolutions_reach(tmp_path):
    from hiveloom.evolve.evolver import gate
    from hiveloom.evolve.proposals import MutationProposal, YamlChange
    from hiveloom.logging.trace import spec_version_hash

    plain = build_harness(tmp_path / "plain")
    before = spec_version_hash(load_spec(plain), plain)
    assert "input_schema" not in (plain / "harness.yaml").read_text()
    harness = _typed(tmp_path / "h")
    first = spec_version_hash(load_spec(harness), harness)
    (harness / "schemas" / "input.json").write_text('{"type": "object"}')
    assert spec_version_hash(load_spec(harness), harness) != first
    assert spec_version_hash(load_spec(plain), plain) == before
    change = YamlChange(path="input_schema", value="./schemas/any.json")
    result = gate(load_spec(harness), MutationProposal(rationale="r", yaml_changes=[change]))
    assert not result.accepted and result.rejected[0]["path"] == "input_schema"


# -- corrections -------------------------------------------------------------- #


def test_a_correction_only_pins_what_can_be_graded(tmp_path):
    harness = build_harness(tmp_path / "h", output_schema=True)
    spec, dataset = load_spec(harness), LivingDataset(harness)
    contract = dataset.load_contract()
    expected, extended = synthesize_expected(
        spec, harness, contract, {"total": 7, "currency": "EUR", "lines": [1, 2], "x": "y"}
    )
    assert expected == {"total": 7, "currency": "EUR"}  # required fields; nothing invented
    assert {c.id for c in extended.criteria} >= {"total", "currency"}
    assert synthesize_expected(spec, harness, contract, "just prose")[0] == {}
    assert synthesize_expected(spec, harness, contract, None)[0] == {}


# -- packaging ---------------------------------------------------------------- #


def _project(root: Path) -> Path:
    for slug in ("invoices", "support"):
        base = build_harness(root / "harnesses" / slug)
        (base / ".env").write_text("SECRET=1")
        (base / ".hiveloom" / "serve").mkdir(parents=True, exist_ok=True)
        (base / ".hiveloom" / "serve" / "private.txt").write_text("private")
    (root / "harnesses" / "support" / "pyproject.toml").write_text(
        '[project]\nname="x"\nversion="0"\ndependencies=["hiveloom>=1", "rapidfuzz>=3,<4"]\n'
    )
    (root / "project.yaml").write_text("project: acme\n")
    (root / ".env").write_text("SECRET=2")
    (root / "unrelated.txt").write_text("not part of the project")
    return root


def test_a_project_packages_into_one_serving_image(tmp_path):
    root = _project(tmp_path / "hiveloom")
    result = _json("package", str(root), "--docker", "--serve", "-o", str(tmp_path / "out"))
    with zipfile.ZipFile(result["zip_path"]) as archive:
        names = set(archive.namelist())
        archive.extractall(tmp_path / "unpacked")
    dockerfile = (root / "Dockerfile").read_text()
    ignored = (root / ".dockerignore").read_text().splitlines()
    assert [h["slug"] for h in result["harnesses"]] == ["invoices", "support"]
    assert {"acme/project.yaml", "acme/Dockerfile", "acme/harnesses/invoices/harness.yaml"} <= names
    assert not [n for n in names if ".hiveloom/" in n or n.endswith(".env") or "unrelated" in n]
    assert "COPY project.yaml /project/\nCOPY harnesses /project/harnesses" in dockerfile
    assert "RUN pip install --no-cache-dir 'rapidfuzz>=3,<4'" in dockerfile
    assert "/v1/harnesses/invoices/runs" in dockerfile and "{{" not in dockerfile
    assert "**/.env*" in ignored and "!**/.env.example" in ignored and "**/.hiveloom/" in ignored
    assert list(project_mod.load_project(tmp_path / "unpacked" / "acme").harnesses()) == [
        "invoices",
        "support",
    ]
    # Packaging what was packaged gives the same version.
    assert (
        _json("package", str(root), "-o", str(tmp_path / "o2"))["version_hash"]
        == (result["version_hash"])
    )
    assert "together" in _json("package", str(root), "--docker", code=3)["error"]
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty" / "project.yaml").write_text("project: e\n")
    with pytest.raises(SpecError, match="no harness"):
        package_project(tmp_path / "empty")


# -- the command itself ------------------------------------------------------- #


def test_serve_runs_as_a_process_and_stops_on_sigterm(tmp_path):
    root = _project(tmp_path / "hiveloom")
    (root / "project.yaml").write_text("project: acme\nserve: {port: 0}\n")
    process = subprocess.Popen(
        [sys.executable, "-m", "hiveloom.cli", "serve", str(tmp_path), "--approve", "--json"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        text, info = "", None
        while info is None:
            line = process.stdout.readline()
            assert line, "serve exited early"
            text += line
            with contextlib.suppress(json.JSONDecodeError):
                info = json.loads(text)
        assert info["ok"], info
        with urllib.request.urlopen(f"http://127.0.0.1:{info['port']}/healthz", timeout=10) as r:
            health = json.loads(r.read())
        started = time.monotonic()
        process.terminate()
        assert process.wait(timeout=15) == 0
        assert time.monotonic() - started < 8
    finally:
        process.kill()
    assert info["project"] == "acme" and info["harnesses"] == ["invoices", "support"]
    assert info["concurrency"] == 4 and health["harnesses"] == 2
