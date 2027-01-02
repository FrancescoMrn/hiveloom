"""Link a whole project folder to a cloud project: deploy it, pull it back.

The single-harness link (:mod:`hiveloom.cloud`) pairs one folder with one
remote harness through a link token. A project pairs ``project.yaml`` with a
cloud project, uses the account from ``hiveloom cloud login``, and covers every
harness in it:

- ``push`` deploys the harnesses whose files changed;
- ``pull`` brings back the versions evolved in the cloud;
- ``sync`` uploads local journals and outcomes, then pulls.

**Nothing is overwritten silently, on either side.** The project's
``.hiveloom/cloud.json`` remembers, per harness, the version both sides last
agreed on and the digest of each file in it. A pull replaces a harness only
when its local files still match that record; a push names the version it was
based on and the server refuses it when another one went live meanwhile. Both
report a conflict, and ``force`` picks a side.

**The account token goes only where the user logged in.** ``project.yaml`` is
committed with the code, so a cloned repository could name any server in it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hiveloom.cloud.link import (
    CONFIG_RELPATH,
    CloudError,
    Link,
    _check_scheme,
    _extract_zip,
    _local_outcomes_for_runs,
    _named_server,
    _origin,
    _request,
    _trace_dir,
    check_protocol,
    load_auth,
)
from hiveloom.harness.package import is_sensitive_path, trace_dir_relative_to
from hiveloom.harness.project import (
    Project,
    find_project,
    init_project,
    is_project,
    load_project,
    set_cloud_ref,
)
from hiveloom.spec.loader import HARNESS_FILENAME, atomic_write_text

#: Rewritten with a timestamp by every ``package``; never a change of its own.
_GENERATED = {"hiveloom.lock"}
_TRACE_BATCH_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class ProjectScope:
    """The project a command acts on, and the harnesses it is limited to."""

    project: Project
    slugs: frozenset[str] | None = None

    def covers(self, slug: str) -> bool:
        return self.slugs is None or slug in self.slugs


def scope_for(path: str | Path) -> ProjectScope | None:
    """The project scope ``path`` stands for, or ``None`` for a harness on its own.

    A harness folder inside a linked project means that one harness, unless it
    carries a link of its own (``hiveloom cloud link URL TOKEN``).
    """
    if is_project(path):
        return ProjectScope(load_project(path))
    folder = Path(path)
    if not (folder / HARNESS_FILENAME).is_file() or (folder / CONFIG_RELPATH).is_file():
        return None
    project = find_project(folder)
    if project is None or project.config.cloud.project_ref is None:
        return None
    return ProjectScope(project, frozenset({folder.resolve().name}))


# --------------------------------------------------------------------------- #
# Credentials and state
# --------------------------------------------------------------------------- #
def _connect(
    url: str | None, *, base_url: str | None, token: str | None, allow_insecure_http: bool
) -> Link:
    """The account link for ``url``, refusing to send a token anywhere else."""
    account = load_auth(base_url)
    secret = (token or "").strip() or (account.token if account else "")
    if not secret:
        raise CloudError("not logged in — run `hiveloom cloud login URL --token hl_live_…` first")
    target = _named_server(base_url or url, "--url")
    if base_url is None and (account is None or _origin(target) != _origin(account.base_url)):
        known = "you are not logged in"
        if account is not None:
            known = f"your cloud login is for {account.base_url}"
        raise CloudError(
            f"this project points at {target}, but {known}. "
            f"If you trust that server, run `hiveloom cloud login {target}` or pass "
            f"--url {target}"
        )
    _check_scheme(target, allow_insecure_http)
    return Link(base_url=target, token=secret)


def _state_path(project: Project) -> Path:
    return project.root / CONFIG_RELPATH


def _load_state(project: Project) -> dict[str, dict[str, Any]]:
    """``{slug: {version_hash, files, traces}}`` for the linked cloud project."""
    try:
        data = json.loads(_state_path(project).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict) or data.get("project_ref") != project.config.cloud.project_ref:
        return {}  # linked to another cloud project since
    harnesses = data.get("harnesses")
    return harnesses if isinstance(harnesses, dict) else {}


def _save_state(project: Project, state: dict[str, dict[str, Any]]) -> None:
    path = _state_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    ignore = path.parent / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")  # machine-local, like every .hiveloom
    payload = {"project_ref": project.config.cloud.project_ref, "harnesses": state}
    atomic_write_text(path, json.dumps(payload, indent=2) + "\n")


def _file_digests(directory: Path) -> dict[str, str]:
    """``{relative path: sha256}`` of what ``package`` would ship from a harness.

    Compares two copies of a harness without loading either, so no harness
    code runs to find out whether something changed.
    """
    trace_dir = trace_dir_relative_to(directory, str(_trace_dir(directory)))
    digests: dict[str, str] = {}
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if (
            relative.as_posix() in _GENERATED
            or is_sensitive_path(relative, trace_dir=trace_dir)
            or not path.is_file()
        ):
            continue
        digests[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return digests


def _remote_project(link: Link, ref: str) -> dict[str, Any]:
    try:
        _, body = _request(link, f"/api/link/projects/{ref}")
    except CloudError as exc:
        if exc.status == 404:
            raise CloudError(
                f"no project {ref} for this account at {link.base_url}", status=404
            ) from exc
        raise
    remote = json.loads(body)
    check_protocol(link, remote)
    return remote


def _open(
    scope: ProjectScope, *, base_url: str | None, token: str | None, allow_insecure_http: bool
) -> tuple[Link, str]:
    cloud = scope.project.config.cloud
    if cloud.project_ref is None:
        raise CloudError(
            f"{scope.project.root} is not linked — run "
            "`hiveloom cloud link --project <project_ref>` first"
        )
    link = _connect(
        cloud.url, base_url=base_url, token=token, allow_insecure_http=allow_insecure_http
    )
    return link, cloud.project_ref


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def link_project(
    reference: str,
    directory: str | Path | None = None,
    *,
    base_url: str | None = None,
    token: str | None = None,
    allow_insecure_http: bool = False,
) -> dict[str, Any]:
    """Pair a project folder with a cloud project and pull what is missing here.

    ``reference`` is the ``prj_…`` reference or the project's slug. Without a
    ``directory`` this is the project at the current folder, or a new
    ``hiveloom/`` in it.
    """
    folder = Path(directory) if directory is not None else Path(".")
    project = load_project(folder) if is_project(folder) else None
    account = load_auth(base_url)
    url = base_url or (account.base_url if account else None)
    link = _connect(url, base_url=base_url, token=token, allow_insecure_http=allow_insecure_http)
    if not reference.startswith("prj_"):
        _, body = _request(link, "/api/link/projects")
        listed = json.loads(body).get("projects", [])
        matching = [item["ref"] for item in listed if item.get("slug") == reference]
        if len(matching) != 1:
            known = ", ".join(f"{item['ref']} ({item['slug']})" for item in listed) or "none"
            raise CloudError(f"no single project called {reference!r}; this account has: {known}")
        reference = matching[0]
    remote = _remote_project(link, reference)
    if project is None:
        project = init_project(
            folder if directory is not None else folder / "hiveloom",
            str(remote.get("slug") or remote.get("name") or reference),
            str(remote.get("description") or ""),
        )
    project = set_cloud_ref(project, url=link.base_url, project_ref=reference)
    pulled = _pull(ProjectScope(project), link, remote, force=False)
    return {
        "dir": str(project.root),
        "project_ref": reference,
        "slug": remote.get("slug"),
        "url": remote.get("url"),
        "base_url": link.base_url,
        **pulled,
    }


def pull_project(
    scope: ProjectScope,
    *,
    force: bool = False,
    base_url: str | None = None,
    token: str | None = None,
    allow_insecure_http: bool = False,
) -> dict[str, Any]:
    """Bring back every harness whose cloud version moved."""
    link, ref = _open(
        scope, base_url=base_url, token=token, allow_insecure_http=allow_insecure_http
    )
    remote = _remote_project(link, ref)
    return {"project_ref": ref, **_pull(scope, link, remote, force=force)}


def _pull(
    scope: ProjectScope, link: Link, remote: dict[str, Any], *, force: bool
) -> dict[str, Any]:
    project, state = scope.project, _load_state(scope.project)
    pulled: list[dict[str, Any]] = []
    unchanged: list[str] = []
    conflicts: list[dict[str, Any]] = []
    for entry in remote.get("harnesses", []):
        slug, version = str(entry["slug"]), entry.get("version_hash")
        if not scope.covers(slug) or not version:
            continue
        target = project.harness_dir(slug)  # checks the slug: it names a folder here
        known = state.get(slug, {})
        exists = (target / HARNESS_FILENAME).is_file()
        if exists and known.get("version_hash") == version:
            unchanged.append(slug)
            continue
        _, blob = _request(link, f"/api/link/projects/{remote['ref']}/harnesses/{slug}/pull")
        with _staging(project) as stage:
            _extract_zip(stage, blob)
            if not (stage / HARNESS_FILENAME).is_file():
                raise CloudError(f"the package of {slug} holds no {HARNESS_FILENAME}")
            incoming = _file_digests(stage)
            local = _file_digests(target) if exists else {}
            if exists and not force and local not in (known.get("files"), incoming):
                conflicts.append(
                    {
                        "slug": slug,
                        "version_hash": version,
                        "reason": "local files changed since the last sync"
                        if known
                        else "a different harness with this slug exists here",
                    }
                )
                continue
            if local != incoming:
                _replace(stage, target, stale=set(known.get("files", {})) - set(incoming))
                pulled.append(
                    {"slug": slug, "version_hash": version, "evolved": entry.get("evolved", 0)}
                )
            else:
                unchanged.append(slug)
        state[slug] = {**known, "version_hash": version, "files": incoming}
        _save_state(project, state)
    return {
        "changed": bool(pulled),
        "pulled": pulled,
        "unchanged": sorted(unchanged),
        "conflicts": conflicts,
    }


class _staging:
    """A folder next to the harnesses, so moving files into place is a rename."""

    def __init__(self, project: Project) -> None:
        self._parent = project.root / CONFIG_RELPATH.parent
        self._parent.mkdir(exist_ok=True)

    def __enter__(self) -> Path:
        self._path = Path(tempfile.mkdtemp(prefix="pull-", dir=self._parent))
        return self._path

    def __exit__(self, *_exc: object) -> None:
        shutil.rmtree(self._path, ignore_errors=True)


def _replace(stage: Path, target: Path, *, stale: Iterable[str]) -> None:
    """Move a checked version into place, dropping files only the old one had."""
    root = target.resolve()
    for path in sorted(stage.rglob("*")):
        if path.is_file():
            destination = target / path.relative_to(stage)
            if not destination.resolve().is_relative_to(root):
                raise CloudError(f"refusing to write through a link: {destination}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(path, destination)
    for name in stale:
        (target / name).unlink(missing_ok=True)


def push_project(
    scope: ProjectScope,
    *,
    force: bool = False,
    include_dataset: bool = True,
    base_url: str | None = None,
    token: str | None = None,
    allow_insecure_http: bool = False,
    approve_trust: Callable[[Path], bool] | None = None,
) -> dict[str, Any]:
    """Deploy every harness whose files changed since the last deploy or pull,
    and what ``project.yaml`` says the project is for."""
    from hiveloom.evolve.autopilot.dataset import LivingDataset
    from hiveloom.harness.package import package_harness
    from hiveloom.runtime.safety import trust

    link, ref = _open(
        scope, base_url=base_url, token=token, allow_insecure_http=allow_insecure_http
    )
    project, state = scope.project, _load_state(scope.project)
    remote = _remote_project(link, ref)
    live = {str(item["slug"]): item.get("version_hash") for item in remote.get("harnesses", [])}
    deployed: list[dict[str, Any]] = []
    unchanged: list[str] = []
    conflicts: list[dict[str, Any]] = []
    for slug, base in project.harnesses().items():
        if not scope.covers(slug):
            continue
        known, files = state.get(slug, {}), _file_digests(base)
        if known.get("files") == files and live.get(slug) == known.get("version_hash"):
            unchanged.append(slug)
            continue
        if known.get("files") == files and live.get(slug) and not force:
            # Nothing to deploy: the cloud moved on, and this copy is the old one.
            conflicts.append(
                {
                    "slug": slug,
                    "version_hash": live[slug],
                    "reason": "the cloud has a newer version; run `hiveloom cloud pull`",
                }
            )
            continue
        trust.ensure_trusted(base, approve_trust)
        with tempfile.TemporaryDirectory(prefix="hl_deploy_") as scratch:
            package = package_harness(base, output_dir=scratch)
            archive = Path(package["zip_path"]).read_bytes()
        payload: dict[str, Any] = {
            "name": package["name"],
            "slug": slug,
            "version_hash": package["version_hash"],
            "archive_base64": base64.b64encode(archive).decode("ascii"),
            "base_version_hash": known.get("version_hash"),
            "force": force,
        }
        dataset = (
            LivingDataset(base).export_seed_bundle(include_regression=True)
            if include_dataset
            else None
        )
        if dataset is not None:
            payload["dataset"] = dataset
        try:
            _, body = _request(
                link,
                f"/api/link/projects/{ref}/harnesses/{slug}/deploy",
                method="POST",
                payload=payload,
            )
        except CloudError as exc:
            if exc.status != 409:
                raise
            conflicts.append(
                {
                    "slug": slug,
                    "version_hash": exc.payload.get("version_hash") or live.get(slug),
                    "reason": "another version went live since the last sync",
                }
            )
            continue
        answer = json.loads(body) if body else {}
        version = str(answer.get("version_hash") or package["version_hash"])
        state[slug] = {**known, "version_hash": version, "files": files}
        _save_state(project, state)
        deployed.append(
            {"slug": slug, "version_hash": version, "dataset_included": dataset is not None}
        )
    # A server that does not route by it does not name it either.
    purpose = project.config.description
    describe = scope.slugs is None and purpose and "description" in remote
    if describe and remote["description"] != purpose:
        _request(
            link, f"/api/link/projects/{ref}", method="PATCH", payload={"description": purpose}
        )
    else:
        describe = False
    return {
        "project_ref": ref,
        "url": remote.get("url"),
        "deployed": deployed,
        "described": bool(describe),
        "unchanged": unchanged,
        "conflicts": conflicts,
    }


def sync_project(
    scope: ProjectScope,
    *,
    force: bool = False,
    hive_path: str | Path | None = None,
    base_url: str | None = None,
    token: str | None = None,
    allow_insecure_http: bool = False,
) -> dict[str, Any]:
    """Upload local journals and outcomes, then pull. Never deploys local edits."""
    link, ref = _open(
        scope, base_url=base_url, token=token, allow_insecure_http=allow_insecure_http
    )
    remote = _remote_project(link, ref)
    live = {str(item["slug"]) for item in remote.get("harnesses", [])}
    uploaded = outcomes = 0
    for slug, base in scope.project.harnesses().items():
        if scope.covers(slug) and slug in live:
            prefix = f"/api/link/projects/{ref}/harnesses/{slug}"
            sent, labels = _upload_evidence(scope.project, slug, base, link, prefix, hive_path)
            uploaded, outcomes = uploaded + sent, outcomes + labels
    return {
        "project_ref": ref,
        "uploaded": uploaded,
        "outcomes_uploaded": outcomes,
        **_pull(scope, link, remote, force=force),
    }


def _upload_evidence(
    project: Project,
    slug: str,
    base: Path,
    link: Link,
    prefix: str,
    hive_path: str | Path | None,
) -> tuple[int, int]:
    """Send the journals that are new or grew since last time, and all labels."""
    directory = _trace_dir(base)
    journals = [
        path
        for path in (sorted(directory.glob("*.jsonl")) if directory.is_dir() else [])
        if path.name != "construction.jsonl"  # how the harness was built, not a run
    ]
    state = _load_state(project)
    known = state.setdefault(slug, {})
    sent_before = known.get("traces", {})
    sizes = {path.name: path.stat().st_size for path in journals}
    pending = [path for path in journals if sent_before.get(path.name) != sizes[path.name]]
    batch: list[dict[str, str]] = []
    volume = 0
    for index, path in enumerate(pending):
        batch.append({"name": path.name, "content": path.read_text(encoding="utf-8")})
        volume += sizes[path.name]
        if volume >= _TRACE_BATCH_BYTES or index == len(pending) - 1:
            _request(link, f"{prefix}/traces", method="POST", payload={"files": batch})
            batch, volume = [], 0
    if known.get("traces") != sizes:
        known["traces"] = sizes
        _save_state(project, state)
    outcomes = _local_outcomes_for_runs([path.stem for path in journals], hive_path=hive_path)
    if outcomes:
        _request(link, f"{prefix}/outcomes", method="POST", payload={"outcomes": outcomes})
    return len(pending), len(outcomes)
