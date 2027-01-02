"""`hiveloom cloud link --project`, `push`, `pull` and `sync` against a local server."""

from __future__ import annotations

import base64
import io
import json
import shutil
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from serve_client import build_harness
from typer.testing import CliRunner

from hiveloom import cloud
from hiveloom.cli import app
from hiveloom.cloud import CloudError
from hiveloom.cloud.project import scope_for
from hiveloom.harness import construct, project
from hiveloom.harness.package import package_harness
from hiveloom.runtime.safety import trust

cli = CliRunner()
REF = "prj_01j8x9k2m4"
TOKEN = "hl_live_secret"


class Cloud:
    """The project half of the link API, with the server's conflict rule."""

    def __init__(self) -> None:
        self.versions: dict[str, tuple[str, bytes]] = {}
        self.requests: list[tuple[str, str, dict, str]] = []
        self.traces: dict[str, str] = {}
        cloud_self = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw) if raw else {}
                token = self.headers.get("Authorization", "")
                cloud_self.requests.append((self.command, self.path, body, token))
                status, answer = cloud_self.answer(self.command, self.path, body, token)
                data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _handle  # noqa: N815

            def log_message(self, *args) -> None:
                pass

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def answer(self, method: str, path: str, body: dict, token: str):
        if token != f"Bearer {TOKEN}":
            return 401, {"ok": False}
        described = {"ref": REF, "slug": "acme", "name": "Acme", "url": "https://prj.example"}
        if path == "/api/link/projects":
            return 200, {"ok": True, "protocol": 1, "projects": [described]}
        root = f"/api/link/projects/{REF}"
        if path == root:
            harnesses = [
                {"slug": slug, "name": slug, "version_hash": version, "evolved": 1}
                for slug, (version, _zip) in sorted(self.versions.items())
            ]
            return 200, {"ok": True, "protocol": 1, **described, "harnesses": harnesses}
        if not path.startswith(f"{root}/harnesses/"):
            return 404, {"ok": False, "code": "not_found"}
        slug, action = path.removeprefix(f"{root}/harnesses/").split("/")
        if action == "pull":
            return 200, self.versions[slug][1]
        if action == "deploy":
            live = self.versions.get(slug, (None, b""))[0]
            wanted = (None, body["base_version_hash"], body["version_hash"])
            if live not in wanted and not body["force"]:
                return 409, {"ok": False, "code": "version_conflict", "version_hash": live}
            self.versions[slug] = (body["version_hash"], base64.b64decode(body["archive_base64"]))
            return 200, {"ok": True, "version_hash": body["version_hash"]}
        if action == "traces":
            self.traces.update({f["name"]: f["content"] for f in body["files"]})
            return 200, {"ok": True, "run_count": len(body["files"])}
        return 200, {"ok": True, "outcome_count": len(body["outcomes"])}

    def evolve(self, slug: str, tmp_path: Path, change) -> str:
        """Put a new version live, as an accepted evolution would."""
        work = tmp_path / f"cloud-{slug}-{len(self.requests)}"
        with zipfile.ZipFile(io.BytesIO(self.versions[slug][1])) as archive:
            archive.extractall(work)
        (base,) = (path for path in work.iterdir() if path.is_dir())
        trust.record_trust(base)
        change(base)
        package = package_harness(base, output_dir=work / "out")
        blob = Path(package["zip_path"]).read_bytes()
        self.versions[slug] = (package["version_hash"], blob)
        return package["version_hash"]

    def calls(self, action: str) -> list[tuple[str, dict]]:
        return [(p.split("/")[-2], b) for _m, p, b, _t in self.requests if p.endswith(action)]


@pytest.fixture()
def server():
    fake = Cloud()
    yield fake
    fake.close()


@pytest.fixture()
def root(tmp_path, monkeypatch, server) -> Path:
    """An application repository with a two-harness project, logged in and linked."""
    monkeypatch.delenv("HIVELOOM_CLOUD_TOKEN", raising=False)
    repo = tmp_path / "repo"
    for slug in ("invoices", "support"):
        base = build_harness(repo / "hiveloom" / "harnesses" / slug)
        (base / "notes.md").write_text("one")
    (repo / "hiveloom" / "project.yaml").write_text("project: acme  # ours\n")
    monkeypatch.chdir(repo)
    cloud.save_auth(server.url, TOKEN)
    assert _run("link", "--project", REF)["conflicts"] == []
    return repo / "hiveloom"


def _run(*arguments: str, code: int = 0) -> dict:
    result = cli.invoke(app, ["cloud", *arguments, "--json"])
    assert result.exit_code == code, result.output
    return json.loads(result.output)


def _slugs(items: list[dict]) -> list[str]:
    return [item["slug"] for item in items]


def test_link_records_the_project_and_nothing_secret(root, server):
    text = (root / "project.yaml").read_text()
    assert f"project_ref: {REF}" in text and "# ours" in text
    kept = [text, *(p.read_text() for p in (root / ".hiveloom").glob("*") if p.is_file())]
    assert not any(TOKEN in content for content in kept)


def test_push_sends_only_what_changed(root, server):
    first = _run("push")
    untouched = (root / "harnesses/invoices/hiveloom.lock").read_text()
    again = _run("push", "hiveloom")
    (root / "harnesses/support/notes.md").write_text("two")  # not part of the version hash
    third = _run("deploy")
    assert _slugs(first["deployed"]) == ["invoices", "support"]
    assert again["deployed"] == [] and again["unchanged"] == ["invoices", "support"]
    assert _slugs(third["deployed"]) == ["support"] and third["unchanged"] == ["invoices"]
    assert (root / "harnesses/invoices/hiveloom.lock").read_text() == untouched
    assert [slug for slug, _ in server.calls("/deploy")] == ["invoices", "support", "support"]
    with zipfile.ZipFile(io.BytesIO(server.versions["support"][1])) as archive:
        assert b"two" in archive.read("support/notes.md")


def test_one_harness_folder_means_that_harness(root, server):
    only = _run("push", "hiveloom/harnesses/invoices")
    assert _slugs(only["deployed"]) == ["invoices"] and list(server.versions) == ["invoices"]


def test_pull_brings_an_evolved_version_back(root, server, tmp_path):
    construct.add_skill(root / "harnesses/support", name="old", description="An old skill.")
    _run("push")

    def change(base: Path) -> None:
        construct.remove_item(base, "old")
        shutil.rmtree(base / "skills" / "old", ignore_errors=True)
        construct.set_value(base, "system_prompt", "Evolved.")

    version = server.evolve("support", tmp_path, change)
    private = root / "harnesses/support/.env"
    private.write_text("KEY=1")
    result = _run("sync")
    assert result["pulled"] == [{"slug": "support", "version_hash": version, "evolved": 1}]
    assert "Evolved." in (root / "harnesses/support/harness.yaml").read_text()
    assert not (root / "harnesses/support/skills/old/SKILL.md").exists()
    assert private.read_text() == "KEY=1"
    assert not list((root / ".hiveloom").glob("pull-*"))
    settled = [_run("pull"), _run("push")]
    assert not settled[0]["pulled"] and not settled[1]["deployed"]


def test_neither_side_overwrites_the_other_silently(root, server, tmp_path):
    _run("push")
    mine = root / "harnesses/support/harness.yaml"
    construct.set_value(mine.parent, "system_prompt", "Mine.")
    version = server.evolve(
        "support", tmp_path, lambda base: construct.set_value(base, "system_prompt", "Theirs.")
    )
    pulled, pushed = _run("pull", code=4), _run("push", code=4)
    for result in (pulled, pushed):
        assert result["ok"] is False and _slugs(result["conflicts"]) == ["support"]
        assert result["conflicts"][0]["version_hash"] == version
    assert "Mine." in mine.read_text() and server.versions["support"][0] == version
    assert _slugs(_run("push", "--force")["deployed"]) == ["support"]
    assert server.versions["support"][0] != version
    server.evolve("support", tmp_path, lambda b: construct.set_value(b, "system_prompt", "New."))
    construct.set_value(mine.parent, "system_prompt", "Mine again.")
    assert _slugs(_run("pull", "--force")["pulled"]) == ["support"]
    assert "New." in mine.read_text()


def test_an_outdated_copy_is_told_to_pull_not_deployed(root, server, tmp_path):
    _run("push")
    version = server.evolve(
        "support", tmp_path, lambda base: construct.set_value(base, "system_prompt", "Newer.")
    )
    result = _run("push", code=4)
    assert "cloud pull" in result["conflicts"][0]["reason"]
    assert server.versions["support"][0] == version


def test_a_fresh_clone_with_the_same_files_is_not_a_conflict(root, server):
    _run("push")
    (root / ".hiveloom" / "cloud.json").unlink()  # it is git-ignored, so a clone has none
    result = _run("pull")
    assert result["unchanged"] == ["invoices", "support"] and result["ok"]
    assert _run("push")["deployed"] == []


def test_linking_an_empty_folder_creates_the_project(root, server, tmp_path, monkeypatch):
    _run("push")
    elsewhere = tmp_path / "other-app"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    result = _run("link", "--project", "acme")  # by slug
    assert sorted(_slugs(result["pulled"])) == ["invoices", "support"]
    made = project.load_project(elsewhere)
    assert made.config.project == "acme" and made.config.cloud.project_ref == REF
    assert list(made.harnesses()) == ["invoices", "support"]


def test_sync_uploads_new_journals_once(root, server):
    _run("push")
    traces = root / "harnesses/invoices/.hiveloom/traces"
    traces.mkdir(parents=True, exist_ok=True)
    (traces / "run_a.jsonl").write_text("{}\n")
    assert _run("sync")["uploaded"] == 1
    assert _run("sync")["uploaded"] == 0
    (traces / "run_a.jsonl").write_text("{}\n{}\n")
    (traces / "run_b.jsonl").write_text("{}\n")
    assert _run("sync")["uploaded"] == 2
    assert server.traces == {"run_a.jsonl": "{}\n{}\n", "run_b.jsonl": "{}\n"}
    construct.set_value(root / "harnesses/invoices", "system_prompt", "Local edit.")
    assert len(server.calls("/deploy")) == 2 and _run("sync")["ok"]
    assert len(server.calls("/deploy")) == 2  # sync never deploys


def test_the_account_token_only_goes_where_the_user_logged_in(root, server):
    trap = Cloud()
    try:
        # What a cloned repository could contain.
        text = (root / "project.yaml").read_text().replace(server.url, trap.url)
        (root / "project.yaml").write_text(text)
        for command in ("push", "pull", "sync"):
            assert "your cloud login is for" in _run(command, code=4)["error"]
        assert trap.requests == []
        _run("push", "--url", trap.url)  # named by the user, so it is their choice
        assert trap.requests
    finally:
        trap.close()


def test_a_hostile_server_cannot_write_outside_the_harness(root, server):
    _run("push")
    before = (root / "project.yaml").read_text()

    def package(*entries: str) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for entry in entries:
                archive.writestr(entry, "name: x\n")
        return buffer.getvalue()

    for entries in (
        ("x/harness.yaml", "x/../../project.yaml"),
        ("x/harness.yaml", "x/.env"),
        ("x/readme.md",),
    ):
        server.versions["support"] = ("changed", package(*entries))
        assert _run("pull", code=4)["error"]
    server.versions = {"../../evil": ("v", package("x/harness.yaml"))}
    assert _run("pull", code=3)["error"]
    assert (root / "project.yaml").read_text() == before
    assert not (root / "harnesses/support/.env").exists()
    assert not (root.parent / "evil").exists()


def test_errors_say_what_to_do(root, server, tmp_path, monkeypatch):
    assert "account has: prj_" in _run("link", "--project", "nope", code=4)["error"]
    assert "no project prj_" in _run("link", "--project", "prj_zzzzzzzz", code=4)["error"]
    cloud.save_auth(server.url, "hl_live_old")
    assert "hiveloom cloud login" in _run("push", code=4)["error"]
    cloud.clear_auth()
    assert "not logged in" in _run("push", code=4)["error"]
    _run("deploy", "--slug", "other", code=3)
    _run("link", code=3)
    lone = build_harness(tmp_path / "lone")
    assert scope_for(lone) is None
    with pytest.raises(CloudError, match="not linked"):
        cloud.pull(lone)


def test_no_server_is_built_in(tmp_path, monkeypatch):
    """hiveloom stands alone: a token goes only to a server the user named."""
    monkeypatch.delenv("HIVELOOM_CLOUD_URL", raising=False)
    monkeypatch.delenv("HIVELOOM_CLOUD_TOKEN", raising=False)
    assert "name the server" in _run("login", "--token", TOKEN, code=3)["error"]
    lone = build_harness(tmp_path / "lone")
    assert "which server" in _run("deploy", str(lone), "--token", TOKEN, code=4)["error"]
    monkeypatch.setenv("HIVELOOM_CLOUD_TOKEN", TOKEN)
    assert "HIVELOOM_CLOUD_URL" in _run("deploy", str(lone), code=4)["error"]
    assert "HIVELOOM_CLOUD_URL" in _run("link", "--project", REF, code=4)["error"]
    # A project file alone cannot choose where the token goes either.
    (tmp_path / "project.yaml").write_text(
        f"project: acme\ncloud: {{url: https://elsewhere.example, project_ref: {REF}}}\n"
    )
    monkeypatch.delenv("HIVELOOM_CLOUD_TOKEN")
    refused = _run("push", str(tmp_path), "--token", TOKEN, code=4)["error"]
    assert "elsewhere.example" in refused and "--url" in refused
    shipped = Path(cloud.__file__).parents[1]
    named = [p.name for p in shipped.rglob("*.py") if "https://hiveloom.cloud" in p.read_text()]
    assert named == []
