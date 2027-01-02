"""Linked mode: pair a local harness folder with a server the user names.

Nothing else in hiveloom needs a server: building, running, serving and
improving a harness all work without one, and no address is built in.

The server mints a per-harness *link token* (``hl_link_…``). ``hiveloom
cloud link URL TOKEN`` stores it in ``<dir>/.hiveloom/cloud.json`` and pulls
the harness; from then on ``hiveloom cloud sync`` keeps the two sides
converged: it **pushes** the local run traces (so the web can evolve the
harness from them) and **pulls** the packaged harness whenever the remote
version hash moved (so local serving always runs what the web shows).

The web side is the source of truth for the artifact; the local side is the
source of truth for run traces. Pull therefore overwrites harness files but
never touches ``.hiveloom/`` (traces, this link config) or ``.env*`` —
exactly the paths the cloud's packaged zip excludes.

The link API is a small open protocol — any server implementing it can be
linked. The contract (endpoints, payloads, the
``protocol`` version field, and the trust model) lives in
``docs/sync-protocol.md``. Note the trust model: pulled harness files can
include extensions that execute locally, so only link servers you trust.

Only the standard library (urllib), mirroring the OpenAI-compat provider's
no-dependency stance.
"""

from __future__ import annotations

import base64
import io
import json
import os
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urljoin, urlsplit

import yaml

from hiveloom.errors import HiveloomError
from hiveloom.harness.package import is_sensitive_path
from hiveloom.paths import hiveloom_home

CONFIG_RELPATH = Path(".hiveloom") / "cloud.json"
AUTH_FILENAME = "cloud_auth.json"

# The link-API revision this client speaks. Servers advertise theirs in the
# `protocol` field of /api/link/status (absent means 1, the initial revision);
# see docs/sync-protocol.md for the full contract.
PROTOCOL_VERSION = 1

_DEFAULT_TRACE_DIR = "./.hiveloom/traces"
_TIMEOUT = 60
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class CloudError(HiveloomError):
    """A cloud link operation failed (bad token, unreachable host, …).

    ``status`` and ``payload`` hold the server's answer when there was one.
    """

    def __init__(
        self, message: str, *, status: int | None = None, payload: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload or {}


@dataclass
class Link:
    base_url: str
    token: str
    # The version hash of the last pull; lets sync decide without loading the
    # spec (which would import its extensions before a trust decision).
    version_hash: str | None = None


def _config_path(harness_dir: str | Path) -> Path:
    return Path(harness_dir) / CONFIG_RELPATH


def load_link(harness_dir: str | Path) -> Link:
    path = _config_path(harness_dir)
    if not path.exists():
        raise CloudError(
            f"{path.parent.parent} is not linked — run `hiveloom cloud link URL TOKEN` first"
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    return Link(
        base_url=data["base_url"],
        token=data["token"],
        version_hash=data.get("version_hash"),
    )


def save_link(harness_dir: str | Path, link: Link) -> None:
    path = _config_path(harness_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"base_url": link.base_url, "token": link.token}
    if link.version_hash:
        payload["version_hash"] = link.version_hash
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _named_server(url: str | None, how: str) -> str:
    """``url`` without its trailing slash. A token only goes where the user said."""
    cleaned = (url or "").strip().rstrip("/")
    if not cleaned:
        raise CloudError(f"which server? hiveloom has no default one: name it with {how}")
    return cleaned


def _auth_path() -> Path:
    return hiveloom_home() / AUTH_FILENAME


def save_auth(
    base_url: str,
    token: str,
    *,
    allow_insecure_http: bool = False,
) -> dict[str, Any]:
    """Persist the user's credentials for the server at ``base_url`` (mode 0600)."""
    clean_url = _named_server(base_url, "`hiveloom cloud login URL`")
    clean_token = (token or "").strip()
    if not clean_token:
        raise CloudError("cloud token must not be empty")
    _check_scheme(clean_url, allow_insecure_http)
    path = _auth_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"base_url": clean_url, "token": clean_token}, indent=2) + "\n",
        encoding="utf-8",
    )
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return {"base_url": clean_url, "auth_path": str(path)}


def load_auth(base_url: str | None = None) -> Link | None:
    """The user's credentials: environment variables, or ``~/.hiveloom/cloud_auth.json``.

    ``base_url`` is the server the caller named for this command, if any. It
    completes a ``HIVELOOM_CLOUD_TOKEN`` that has no ``HIVELOOM_CLOUD_URL``.
    """
    env_token = (os.environ.get("HIVELOOM_CLOUD_TOKEN") or "").strip()
    if env_token:
        env_url = _named_server(
            os.environ.get("HIVELOOM_CLOUD_URL") or base_url,
            "HIVELOOM_CLOUD_URL, next to HIVELOOM_CLOUD_TOKEN",
        )
        return Link(base_url=env_url, token=env_token)
    path = _auth_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("base_url") and data.get("token"):
            return Link(base_url=str(data["base_url"]), token=str(data["token"]))
    except (json.JSONDecodeError, OSError):
        return None
    return None


def clear_auth() -> bool:
    """Remove stored user-level cloud credentials."""
    path = _auth_path()
    if not path.exists():
        return False
    path.unlink()
    return True


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin(url: str) -> tuple[str, str, int | None]:
    """(scheme, host, port) with the scheme's default port filled in."""
    split = urlsplit(url)
    scheme = split.scheme.lower()
    port = split.port if split.port is not None else _DEFAULT_PORTS.get(scheme)
    return scheme, (split.hostname or "").lower(), port


class _OriginPinningRedirectHandler(urlrequest.HTTPRedirectHandler):
    """Follow a redirect only within the link's origin.

    urllib re-sends the ``Authorization`` header on a followed redirect, so an
    off-origin ``Location`` would hand the link token to another host (or
    downgrade it to plain HTTP). Same-origin redirects are followed as usual.
    """

    def __init__(self, origin_url: str):
        self._origin = _origin(origin_url)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A target whose origin can't be parsed is treated as off-origin.
        try:
            target = _origin(urljoin(req.full_url, newurl))
            where = "{}://{}:{}".format(*target)
        except Exception:
            target, where = None, f"an unparseable location {newurl!r}"
        if target != self._origin:
            fp.close()
            raise CloudError(
                f"refusing to follow a redirect to {where} from the link "
                "server — the link token is only sent to the configured host"
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _request(
    link: Link,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    opener=None,
) -> tuple[int, bytes]:
    url = f"{link.base_url.rstrip('/')}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urlrequest.Request(url, data=data, method=method)
    request.add_header("Authorization", f"Bearer {link.token}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    # build_opener drops its default HTTPRedirectHandler when given a subclass.
    open_fn = opener or urlrequest.build_opener(_OriginPinningRedirectHandler(url)).open
    try:
        with open_fn(request, timeout=_TIMEOUT) as response:
            return response.status, response.read()
    except urlerror.HTTPError as exc:
        if exc.code == 401:
            if link.token.startswith("hl_live_"):
                raise CloudError(
                    "the account token was rejected (revoked or expired?) — "
                    "run `hiveloom cloud login` with a new one",
                    status=401,
                ) from exc
            raise CloudError(
                "the link token was rejected (revoked or regenerated?) — "
                "mint a new one from the harness page and re-run `hiveloom cloud link`",
                status=401,
            ) from exc
        text = exc.read().decode("utf-8", errors="replace")
        try:
            answer = json.loads(text)
        except json.JSONDecodeError:
            answer = None
        raise CloudError(
            f"cloud request {method} {path} failed ({exc.code}): {text[:300]}",
            status=exc.code,
            payload=answer if isinstance(answer, dict) else None,
        ) from exc
    except urlerror.URLError as exc:
        raise CloudError(f"cannot reach {link.base_url}: {exc.reason}") from exc


def remote_status(link: Link, *, opener=None) -> dict[str, Any]:
    _, body = _request(link, "/api/link/status", opener=opener)
    status = json.loads(body)
    check_protocol(link, status)
    return status


def check_protocol(link: Link, answer: dict[str, Any]) -> None:
    """Refuse a server that speaks another revision of the link protocol."""
    protocol = answer.get("protocol", 1)
    if protocol != PROTOCOL_VERSION:
        raise CloudError(
            f"the server at {link.base_url} speaks link protocol {protocol}, "
            f"but this client speaks {PROTOCOL_VERSION} — upgrade "
            + ("hiveloom" if protocol > PROTOCOL_VERSION else "the server")
        )


def _trace_dir(harness_dir: Path) -> Path:
    """The spec's trace dir via plain YAML — no spec load, no extension imports."""
    configured = _DEFAULT_TRACE_DIR
    yaml_path = harness_dir / "harness.yaml"
    if yaml_path.exists():
        try:
            doc = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
            configured = (doc.get("logging") or {}).get("trace_dir") or configured
        except yaml.YAMLError:
            pass
    path = Path(configured)
    return path if path.is_absolute() else harness_dir / path


def _extract_zip(harness_dir: Path, blob: bytes) -> int:
    """Unpack the packaged harness (top-level folder stripped) into the dir."""
    resolved_root = harness_dir.resolve()
    written = 0
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            parts = Path(info.filename).parts
            if len(parts) < 2:
                continue  # everything lives under "<name>/"
            rel = Path(*parts[1:])
            target = (harness_dir / rel).resolve()
            if not target.is_relative_to(resolved_root):
                raise CloudError(f"refusing zip entry escaping the harness dir: {info.filename}")
            # The module promises pull never touches .hiveloom/ or .env*; enforce
            # it here rather than trust the (open-protocol) server excluded them.
            # Reuse the one canonical "never leaves the harness" predicate that
            # packaging itself uses to build the zip, so the two sides agree —
            # .env* except the shipped .env.example/.env.template templates, and
            # .hiveloom/** (case-insensitive). Judging both the logical entry and
            # the resolved one means neither a symlink nor a "sub/../.env" entry can
            # route around the check.
            if is_sensitive_path(rel) or is_sensitive_path(target.relative_to(resolved_root)):
                raise CloudError(
                    f"refusing zip entry for a protected local path: {info.filename}"
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(info))
            written += 1
    return written


def _check_scheme(base_url: str, allow_insecure_http: bool) -> None:
    """Refuse to send the link token over plain HTTP to a non-local host."""
    split = urlsplit(base_url)
    if split.scheme == "https":
        return
    if split.scheme != "http":
        raise CloudError(f"unsupported URL scheme {split.scheme!r} — use https://")
    if split.hostname in _LOCAL_HOSTS or allow_insecure_http:
        return
    raise CloudError(
        f"refusing to send the link token over plain HTTP to {split.hostname} — "
        "use https://, or pass --allow-insecure-http if you accept the risk"
    )


def link_harness(
    base_url: str,
    token: str,
    directory: str | Path | None = None,
    *,
    allow_insecure_http: bool = False,
    opener=None,
) -> dict[str, Any]:
    """Pair a directory with the remote harness and pull it. Returns a summary."""
    _check_scheme(base_url, allow_insecure_http)
    probe = Link(base_url=base_url, token=token)
    status = remote_status(probe, opener=opener)
    target = Path(directory) if directory is not None else Path(status["slug"])
    target.mkdir(parents=True, exist_ok=True)
    save_link(target, probe)
    result = pull(target, opener=opener)
    return {"dir": str(target), "slug": status["slug"], **result}


def pull(harness_dir: str | Path, *, opener=None) -> dict[str, Any]:
    """Fetch the packaged harness when the remote version differs."""
    base = Path(harness_dir)
    link = load_link(base)
    status = remote_status(link, opener=opener)
    remote_hash = status["version_hash"]
    if link.version_hash == remote_hash and (base / "harness.yaml").exists():
        return {"changed": False, "version_hash": remote_hash}
    _, blob = _request(link, "/api/link/pull", opener=opener)
    files = _extract_zip(base, blob)
    save_link(base, Link(link.base_url, link.token, version_hash=remote_hash))
    return {"changed": True, "version_hash": remote_hash, "files": files}


def _local_outcomes_for_runs(
    run_ids: list[str], *, hive_path: str | Path | None = None
) -> list[dict[str, Any]]:
    """Read local ``run_outcomes`` rows for ``run_ids`` without failing when no Hive exists."""
    if not run_ids:
        return []
    from hiveloom.logging.hive import Hive, default_db_path

    db_file = Path(hive_path) if hive_path is not None else default_db_path()
    if not db_file.is_file():
        return []
    placeholders = ",".join("?" for _ in run_ids)
    try:
        with Hive(db_file) as hive:
            rows = hive._conn.execute(
                f"SELECT run_id, outcome, source, detail, recorded_at "
                f"FROM run_outcomes WHERE run_id IN ({placeholders}) ORDER BY run_id",
                tuple(run_ids),
            ).fetchall()
    except Exception:  # noqa: BLE001 - outcome lookup is best-effort
        return []
    return [
        {
            "run_id": row["run_id"],
            "outcome": row["outcome"],
            "source": row["source"],
            "detail": row["detail"],
            "recorded_at": row["recorded_at"],
        }
        for row in rows
    ]


def push_outcomes(
    harness_dir: str | Path,
    *,
    hive_path: str | Path | None = None,
    opener=None,
) -> dict[str, Any]:
    """Upload local ``run_outcomes`` labels (gracefully skipped on v1-only servers)."""
    base = Path(harness_dir)
    link = load_link(base)
    directory = _trace_dir(base)
    trace_files = sorted(directory.glob("*.jsonl")) if directory.exists() else []
    run_ids = [p.stem for p in trace_files]
    outcomes = _local_outcomes_for_runs(run_ids, hive_path=hive_path)
    if not outcomes:
        return {"outcomes_uploaded": 0, "outcomes_supported": True}
    try:
        _, body = _request(
            link,
            "/api/link/outcomes",
            method="POST",
            payload={"outcomes": outcomes},
            opener=opener,
        )
        resp = json.loads(body) if body else {}
        return {
            "outcomes_uploaded": int(resp.get("outcome_count", len(outcomes))),
            "outcomes_supported": True,
        }
    except CloudError as exc:
        if exc.status in (404, 405):
            return {"outcomes_uploaded": 0, "outcomes_supported": False}
        raise


def push(
    harness_dir: str | Path,
    *,
    hive_path: str | Path | None = None,
    opener=None,
) -> dict[str, Any]:
    """Upload the local run traces and any recorded outcome labels."""
    base = Path(harness_dir)
    link = load_link(base)
    directory = _trace_dir(base)
    trace_files = sorted(directory.glob("*.jsonl")) if directory.exists() else []
    if not trace_files:
        return {"uploaded": 0, "run_count": 0}
    payload = {
        "files": [
            {"name": path.name, "content": path.read_text(encoding="utf-8")}
            for path in trace_files
        ]
    }
    _, body = _request(link, "/api/link/traces", method="POST", payload=payload, opener=opener)
    response = json.loads(body)
    result: dict[str, Any] = {
        "uploaded": len(trace_files),
        "run_count": response.get("run_count", 0),
    }
    out_res = push_outcomes(base, hive_path=hive_path, opener=opener)
    if out_res["outcomes_uploaded"]:
        result["outcomes_uploaded"] = out_res["outcomes_uploaded"]
    return result


def sync(
    harness_dir: str | Path,
    *,
    hive_path: str | Path | None = None,
    opener=None,
) -> dict[str, Any]:
    """Push local traces + outcomes, then pull the latest version — the everyday command."""
    pushed = push(harness_dir, hive_path=hive_path, opener=opener)
    pulled = pull(harness_dir, opener=opener)
    out = {**pulled, "uploaded": pushed["uploaded"], "run_count": pushed["run_count"]}
    if "outcomes_uploaded" in pushed:
        out["outcomes_uploaded"] = pushed["outcomes_uploaded"]
    return out


def deploy_harness(
    harness_dir: str | Path = ".",
    *,
    base_url: str | None = None,
    token: str | None = None,
    slug: str | None = None,
    include_dataset: bool = True,
    allow_insecure_http: bool = False,
    approve_trust=None,
    opener=None,
) -> dict[str, Any]:
    """Package and deploy a local harness (plus seed living dataset) to a linked server.

    Resolves credentials in order:
    1. Explicit ``base_url`` + ``token`` arguments,
    2. Existing ``<dir>/.hiveloom/cloud.json`` link,
    3. User-level login from ``hiveloom cloud login`` or ``HIVELOOM_CLOUD_TOKEN``.

    When the server mints or echoes a ``link_token``, ``<dir>/.hiveloom/cloud.json``
    is written automatically so subsequent ``hiveloom cloud sync`` calls work at once.
    """
    from hiveloom.evolve.autopilot.dataset import LivingDataset
    from hiveloom.harness.package import package_harness
    from hiveloom.runtime.safety import trust
    from hiveloom.spec.loader import harness_path, load_spec

    yaml_path = harness_path(harness_dir)
    base = yaml_path.parent
    trust.ensure_trusted(base, approve_trust)
    spec = load_spec(yaml_path)

    resolved_link: Link | None = None
    if token:
        url = _named_server(base_url, "--url")
        _check_scheme(url, allow_insecure_http)
        resolved_link = Link(base_url=url, token=token.strip())
    elif _config_path(base).is_file():
        existing = load_link(base)
        url = (base_url or existing.base_url).strip().rstrip("/")
        _check_scheme(url, allow_insecure_http)
        resolved_link = Link(base_url=url, token=existing.token, version_hash=existing.version_hash)
    else:
        auth = load_auth(base_url)
        if auth is not None:
            url = (base_url or auth.base_url).strip().rstrip("/")
            _check_scheme(url, allow_insecure_http)
            resolved_link = Link(base_url=url, token=auth.token)

    if resolved_link is None:
        raise CloudError(
            "no cloud credentials found — run `hiveloom cloud login URL`, link the folder with "
            "`hiveloom cloud link`, or pass --token / HIVELOOM_CLOUD_TOKEN"
        )

    with tempfile.TemporaryDirectory(prefix="hl_deploy_") as tmp_dir:
        pkg = package_harness(base, output_dir=tmp_dir)
        zip_bytes = Path(pkg["zip_path"]).read_bytes()

    dataset_bundle = (
        LivingDataset(base).export_seed_bundle(include_regression=True)
        if include_dataset
        else None
    )

    deploy_payload: dict[str, Any] = {
        "name": spec.name,
        "slug": (slug or spec.name).strip(),
        "version_hash": pkg["version_hash"],
        "archive_base64": base64.b64encode(zip_bytes).decode("ascii"),
    }
    if dataset_bundle is not None:
        deploy_payload["dataset"] = dataset_bundle

    _, resp_bytes = _request(
        resolved_link,
        "/api/link/deploy",
        method="POST",
        payload=deploy_payload,
        opener=opener,
    )
    resp = json.loads(resp_bytes) if resp_bytes else {}
    remote_version = str(resp.get("version_hash") or pkg["version_hash"])
    link_token = str(resp.get("link_token") or resolved_link.token)
    save_link(
        base,
        Link(
            base_url=resolved_link.base_url,
            token=link_token,
            version_hash=remote_version,
        ),
    )

    return {
        "name": spec.name,
        "slug": str(resp.get("slug") or deploy_payload["slug"]),
        "version_hash": remote_version,
        "base_url": resolved_link.base_url,
        "files": pkg["files"],
        "dataset_included": dataset_bundle is not None,
        "linked": True,
        **{k: resp[k] for k in ("url", "app_url", "machine_state") if k in resp},
    }
