"""Serve harnesses over HTTP: the backend API, on a laptop, in a container, or
on a linked server.

``hiveloom run`` is one-shot; ``hiveloom serve`` keeps one harness, or every
harness of a project, up and answering requests. Standard library only, so the
core install stays small.

Under ``/v1/harnesses/{slug}``:

- ``files``, ``files/{id}``: upload documents a run can read under ``files/``.
- ``data/{collection}``, ``data/{collection}/upsert|records``: load records a
  run can query under ``data/``, and read them back.
- ``sessions``, ``sessions/{id}``, ``sessions/{id}/messages``: conversations the
  server keeps, one turn at a time.
- ``messages``, ``messages/{id}``: post a message in a new session, poll one.
- ``runs``, ``runs/{id}``, ``runs/{id}/stop|messages|model``: one-shot runs.
- ``traces/{id}``: a run's journal. ``outcomes``: what really happened.
- ``openapi.json``: the typed contract of this harness.

plus ``GET /v1/harnesses`` and an unauthenticated ``GET /healthz``. A server
started on a single harness answers the same routes at ``/v1/...`` too, and
keeps the original ``/runs`` and ``/traces``. A server with several harnesses
has one address for all of them instead: ``POST /v1/messages`` picks the
harness (:mod:`hiveloom.serve.router`), and ``GET /v1/requests`` lists what it
was asked, with those no harness took.

``mode`` chooses how an answer is delivered: ``sync`` (the response), ``stream``
(NDJSON, or SSE with ``Accept: text/event-stream``) or ``async`` (202 now, then
poll or receive a signed ``callback_url``).

Auth: when ``HIVELOOM_API_KEY`` is set (or ``api_key`` passed), everything but
``/healthz`` requires ``Authorization: Bearer <key>`` or ``X-API-Key: <key>``.
The key is env-only on the CLI so it never appears in process listings.

Run input over HTTP is always literal text: the local convenience of
``--input FILE`` must not let a remote caller read files off the server.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import email
import hashlib
import hmac
import json
import logging
import os
import shutil
import signal
import socket
import tempfile
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from hiveloom import __version__
from hiveloom.errors import SpecError
from hiveloom.harness.project import (
    Project,
    check_slug,
    find_project,
    resolve_target,
    slugify,
)
from hiveloom.runtime.safety import trust
from hiveloom.serve import openapi, webhooks
from hiveloom.serve.buckets import MAX_FILES, Access, is_address, project_access
from hiveloom.serve.engine import (
    Answer,
    Engine,
    HarnessRuntime,
    RunRecord,
    Ticket,
    Work,
    message_payload,
    run_payload,
)
from hiveloom.serve.errors import ApiError
from hiveloom.serve.router import PROJECT_SLUG, Ask, ProjectRouter
from hiveloom.serve.stores import UNFINISHED
from hiveloom.spec import io_contract
from hiveloom.spec.loader import harness_path, load_spec

log = logging.getLogger(__name__)

MAX_BODY_BYTES = 10 * 1024 * 1024  # a run input is text, not an upload
MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # one file, or one batch of data records

#: How long a stopping server lets running work finish before it exits. A
#: container platform kills the process about ten seconds after asking.
_DRAIN_SECONDS = 8
_MODES = ("sync", "stream", "async")


class HarnessServer(ThreadingHTTPServer):
    """The HTTP server for one harness, a project, or a changing set of harnesses.

    ``target`` is a harness directory, a project directory, or a mapping of slug
    to harness directory (possibly empty, filled later with
    :meth:`load_harness`). ``provider_factory`` is the test seam: it is called
    once per run and must return a ``ModelProvider`` (``None`` means the spec's
    own provider). ``on_run_finished`` receives a :class:`RunRecord` for every
    run before its caller gets the answer, ``on_storage_changed`` the slug of a
    harness whose files or data a caller changed, and ``on_unrouted(answer)``
    after a request to the project address that no harness took: the answer, with
    what was asked as ``content``. ``internal_handler`` answers
    ``/internal/*`` for an embedding process, after the API key check.
    ``description`` says what the project is for, instead of ``project.yaml``, and
    ``bucket_access(name, path)`` says how to read a file of a connected bucket
    (:class:`hiveloom.serve.buckets.StoredFile`), instead of its ``buckets``.
    ``listen=False`` opens everything but the port, for :func:`hiveloom.serve.ask`.

    Where a harness is named by its slug (``storage_usage``,
    ``on_storage_changed``), the project's own files and data go by
    ``_project``.
    """

    daemon_threads = True

    def __init__(
        self,
        target: str | Path | Mapping[str, str | Path],
        *,
        host: str = "127.0.0.1",
        port: int = 8080,
        api_key: str | None = None,
        concurrency: int | None = None,
        provider_factory: Callable[[], Any] | None = None,
        isolate_runs: bool | None = None,
        execution_mode: str | None = None,
        state_dir: str | Path | None = None,
        webhook_secret: str | None = None,
        on_run_finished: Callable[[RunRecord], None] | None = None,
        on_storage_changed: Callable[[str], None] | None = None,
        on_unrouted: Callable[[dict[str, Any]], None] | None = None,
        internal_handler: Callable[[str, str, dict[str, Any]], tuple[int, dict[str, Any]]]
        | None = None,
        cors_origins: Sequence[str] | None = None,
        description: str | None = None,
        bucket_access: Access | None = None,
        listen: bool = True,
    ) -> None:
        if concurrency is not None and concurrency < 1:
            raise SpecError(f"serve concurrency must be >= 1 (got {concurrency})")
        self.api_key = api_key if api_key is not None else os.environ.get("HIVELOOM_API_KEY")
        self.internal_handler = internal_handler
        self.on_storage_changed = on_storage_changed
        self._on_unrouted = on_unrouted
        self._bucket_access = bucket_access
        self._state_dir = Path(state_dir).resolve() if state_dir is not None else None
        #: The slug root-level routes stand for, when one harness is served.
        self.single: str | None = None
        self.project_name: str | None = None
        self.cors_origins = frozenset(cors_origins or ())
        self.engine = Engine(
            concurrency=concurrency,
            provider_factory=provider_factory,
            isolate_runs=(
                bool(isolate_runs)
                if isolate_runs is not None
                else os.environ.get("HIVELOOM_ISOLATE_RUNS", "").strip().lower()
                in {"1", "true", "yes"}
            ),
            execution_mode=execution_mode,
            webhook_secret=webhook_secret
            or os.environ.get("HIVELOOM_WEBHOOK_SECRET")
            or self.api_key,
            on_run_finished=on_run_finished,
        )
        self.router: ProjectRouter | None = None
        self._scratch: Path | None = None
        try:
            self._load_target(target, description)
            # An IPv6 host (``::`` dual stack, ``::1``, ``[::1]``) binds
            # AF_INET6; some private networks are IPv6 only.
            host = host.strip("[]")
            if ":" in host:
                self.address_family = socket.AF_INET6
            super().__init__((host, port), _Handler, bind_and_activate=listen)
        except BaseException:
            self._close_state()
            raise

    def _close_state(self) -> None:
        self.engine.close()
        if self.router is not None:
            self.router.close()
        if self._scratch is not None:
            shutil.rmtree(self._scratch, ignore_errors=True)

    def _load_target(
        self, target: str | Path | Mapping[str, str | Path], description: str | None
    ) -> None:
        project: Project | None = None
        if isinstance(target, Mapping):
            harnesses: dict[str, Path] = {slug: Path(path) for slug, path in target.items()}
        else:
            found = resolve_target(target)
            harnesses, project = dict(found.harnesses), found.project
            if project is not None:
                self.project_name = project.config.project
                self.cors_origins |= set(project.config.serve.cors_origins)
                if not harnesses:
                    raise SpecError(
                        f"no harness in {project.harnesses_dir}; create one with "
                        f"`hiveloom init {project.harnesses_dir}/<slug>`"
                    )
            else:
                ((slug, base),) = harnesses.items()
                if find_project(base) is None:
                    # On its own a folder's name is incidental (`/harness` in an
                    # image); inside a project it is the slug.
                    trust.ensure_trusted(base)
                    slug = slugify(load_spec(base).name)
                self.single, harnesses = slug, {slug: base}
        if self.single is None:
            # First: the harnesses are given the project's files and data.
            self._open_router(project, description)
        for slug, base in harnesses.items():
            self.load_harness(slug, base)

    def _open_router(self, project: Project | None, description: str | None) -> None:
        """The project address: several harnesses, or one that will not stay alone."""
        if self._state_dir is not None:
            directory = self._state_dir / PROJECT_SLUG
        elif project is not None:
            directory = project.state_dir
            directory.mkdir(parents=True, exist_ok=True)
            ignore = directory.parent / ".gitignore"
            if not ignore.exists():
                ignore.write_text("*\n", encoding="utf-8")
        else:
            directory = self._scratch = Path(tempfile.mkdtemp(prefix="hiveloom-project-"))
        chosen = project.config.router if project is not None else None
        if description is None:
            description = project.config.description if project is not None else ""
        self.router = ProjectRouter(
            self.engine,
            directory,
            description=description,
            model=chosen.model if chosen else None,
            provider=chosen.provider if chosen else None,
            on_unrouted=self._on_unrouted,
            bucket_access=self._bucket_access
            or project_access(project.config.buckets if project is not None else {}),
        )

    # -- harnesses --------------------------------------------------------- #

    def load_harness(self, slug: str, directory: str | Path) -> None:
        """Add a harness, or replace its version. Runs in flight finish on the
        version they started on; sessions, files and data carry over."""
        state = self._state_dir / check_slug(slug) if self._state_dir is not None else None
        try:
            self.engine.add(check_slug(slug), harness_path(directory).parent, state)
        except SpecError as exc:
            if self.single is not None:
                raise
            raise SpecError(f"harness {slug!r} cannot be served: {exc}") from exc

    def remove_harness(self, slug: str) -> None:
        self.engine.remove(slug)

    def harness_slugs(self) -> list[str]:
        return sorted(self.engine.runtimes)

    def storage_usage(self) -> dict[str, dict[str, Any]]:
        """What each harness and the project itself store: bytes of files, data
        and sessions, how many files, and the data collections as ``GET /data``
        lists them."""
        stored = {slug: runtime.state.usage() for slug, runtime in self.engine.runtimes.items()}
        if self.router is not None:
            stored[PROJECT_SLUG] = self.router.state.usage()
        return stored

    # The single harness's identity, for callers that serve just one.
    @property
    def base_dir(self) -> Path:
        return self._only().loaded.base

    @property
    def harness_name(self) -> str:
        return self._only().loaded.spec.name

    @property
    def version_hash(self) -> str:
        return self._only().loaded.version_hash

    @property
    def trace_dir(self) -> Path:
        return self._only().loaded.trace_dir

    def _only(self) -> HarnessRuntime:
        if self.single is None:
            raise AttributeError("this server was not started on a single harness")
        return self.engine.runtime(self.single)

    # -- server ------------------------------------------------------------ #

    def server_bind(self) -> None:
        if self.address_family == socket.AF_INET6 and self.server_address[0] == "::":
            # Dual stack: IPv4 clients reach "::" too, where the OS allows it.
            with contextlib.suppress(AttributeError, OSError):
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        self.engine.start()
        super().serve_forever(poll_interval)

    def server_close(self) -> None:
        super().server_close()
        self._close_state()

    def register_control(self, run_id: str, control: Any) -> None:
        self.engine.register_control(run_id, control)

    def release_control(self, run_id: str) -> None:
        self.engine.release_control(run_id)

    def get_control(self, run_id: str) -> Any | None:
        return self.engine.control(run_id)


#: ``(path under a harness) -> {method: handler}``; ``*`` is one id or name.
_ROUTES: dict[tuple[str, ...], dict[str, str]] = {
    ("files",): {"POST": "upload_file", "GET": "list_files"},
    ("files", "*"): {"GET": "get_file", "DELETE": "delete_file"},
    ("data",): {"GET": "list_data"},
    ("data", "*"): {"PUT": "replace_data", "GET": "get_data", "DELETE": "delete_data"},
    ("data", "*", "records"): {"GET": "list_records"},
    ("data", "*", "upsert"): {"POST": "upsert_data"},
    ("sessions",): {"POST": "create_session", "GET": "list_sessions"},
    ("sessions", "*"): {"GET": "get_session", "DELETE": "delete_session"},
    ("sessions", "*", "messages"): {"POST": "post_session_message", "GET": "list_messages"},
    ("messages",): {"POST": "post_message"},
    ("messages", "*"): {"GET": "get_message"},
    ("runs",): {"POST": "create_run"},
    ("runs", "*"): {"GET": "get_run"},
    ("runs", "*", "stop"): {"POST": "stop_run"},
    ("runs", "*", "messages"): {"POST": "steer_run"},
    ("runs", "*", "model"): {"POST": "switch_model"},
    ("traces", "*"): {"GET": "get_trace"},
    ("outcomes",): {"POST": "record_outcome"},
    ("openapi.json",): {"GET": "get_openapi"},
}


#: The same for a server with several harnesses, under ``/v1`` itself.
_PROJECT_ROUTES: dict[tuple[str, ...], dict[str, str]] = {
    # The same files and data routes: these are for every harness of the project.
    **{path: methods for path, methods in _ROUTES.items() if path[0] in ("files", "data")},
    ("messages",): {"POST": "post_request"},
    ("requests",): {"GET": "list_requests"},
    ("requests", "*"): {"GET": "get_request", "DELETE": "delete_request"},
}


def _match(
    rest: tuple[str, ...], routes: dict[tuple[str, ...], dict[str, str]] = _ROUTES
) -> tuple[dict[str, str], list[str]] | None:
    for pattern, methods in routes.items():
        if len(pattern) == len(rest) and all(
            want in ("*", have) for want, have in zip(pattern, rest, strict=True)
        ):
            return methods, [have for want, have in zip(pattern, rest, strict=True) if want == "*"]
    return None


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hiveloom"
    sys_version = ""
    server: HarnessServer  # narrowed for type checkers
    _responding = False  # whether the status line of the current answer is out

    # -- plumbing ---------------------------------------------------------- #

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass  # request logging is the gateway's job; traces cover the runs

    def parse_request(self) -> bool:
        self._body_read = False  # per request: the connection may be kept alive
        self._responding = False
        return super().parse_request()

    def _release_body(self) -> None:
        """Consume a request body no handler read (an early 401/404/400), so
        the next request on a kept-alive connection starts clean. A body past
        ``MAX_BODY_BYTES``, chunked or of unknown length closes the connection
        instead of being read."""
        if getattr(self, "_body_read", True):
            return
        self._body_read = True
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return
        try:
            remaining = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            return
        if remaining > MAX_BODY_BYTES:
            self.close_connection = True
            return
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 64 * 1024))
            if not chunk:
                self.close_connection = True
                return
            remaining -= len(chunk)

    def end_headers(self) -> None:
        origin = self._allowed_origin()
        if origin is not None:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        super().end_headers()

    def _allowed_origin(self) -> str | None:
        headers = getattr(self, "headers", None)
        origin = headers.get("Origin") if headers is not None else None
        allowed = self.server.cors_origins
        return origin if origin and (origin in allowed or "*" in allowed) else None

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        retry_after: int = 0,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self._release_body()
        body = json.dumps(payload).encode("utf-8")
        self._responding = True
        self.send_response(status)
        # ``close_connection`` is set by the base handle loop; a handler driven
        # directly (tests, embedders) may never have had it assigned.
        if getattr(self, "close_connection", False):
            self.send_header("Connection", "close")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if retry_after:
            self.send_header("Retry-After", str(retry_after))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _check_access(self) -> None:
        key = self.server.api_key
        if not key:
            # Without a key the server trusts whoever can reach it, which on a
            # developer's machine includes any web page open in the browser.
            if self.headers.get("Origin") and self._allowed_origin() is None:
                raise ApiError(
                    403,
                    "origin_not_allowed",
                    "requests from a web page need an API key, or its origin in cors_origins",
                )
            return
        supplied = self.headers.get("X-API-Key", "")
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            supplied = supplied or auth[len("Bearer ") :]
        if not supplied or not hmac.compare_digest(supplied.encode(), key.encode()):
            raise ApiError(401, "unauthorized", "missing or invalid API key")

    # -- request bodies ---------------------------------------------------- #

    def _read(self, limit: int) -> bytes:
        """The raw body; empty when there is none."""
        if self.headers.get("Transfer-Encoding"):
            raise ApiError(411, "length_required", "send the body with a Content-Length")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise ApiError(400, "invalid_body", "Content-Length must be a number") from exc
        if length > limit:
            # Left unread: the error answer closes the connection.
            raise ApiError(
                413 if self._versioned else 400,
                "too_large",
                f"the request body may be {limit} bytes at most",
            )
        self._body_read = True
        return self.rfile.read(length) if length > 0 else b""

    def _json(
        self, allowed: Sequence[str], *, limit: int | None = None, optional: bool = False
    ) -> dict[str, Any]:
        """The JSON object in the body, holding only ``allowed`` fields."""
        raw = self._read(MAX_BODY_BYTES if limit is None else limit)
        if not raw.strip() and optional:
            return {}
        try:
            body = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ApiError(400, "invalid_body", "body must be a JSON object") from exc
        if not isinstance(body, dict):
            raise ApiError(400, "invalid_body", "body must be a JSON object")
        unknown = sorted(set(body) - set(allowed))
        if unknown:
            raise ApiError(400, "unknown_field", f"unknown fields: {unknown}")
        return body

    def _query(self, name: str) -> str | None:
        values = parse_qs(urlsplit(self.path).query).get(name)
        return values[-1] if values else None

    def _page(self) -> tuple[int, str | None]:
        raw = self._query("limit") or "50"
        if not raw.isdecimal() or not 1 <= int(raw) <= 200:
            raise ApiError(400, "invalid_limit", '"limit" must be between 1 and 200')
        return int(raw), self._query("after")

    # -- routing ----------------------------------------------------------- #

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        self._answer(self._route)

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        self._answer(self._route)

    def do_PUT(self) -> None:  # noqa: N802 - http.server API
        self._answer(self._route)

    def do_DELETE(self) -> None:  # noqa: N802 - http.server API
        self._answer(self._route)

    def do_OPTIONS(self) -> None:  # noqa: N802 - http.server API
        """A browser's CORS preflight, which never carries credentials."""
        self._release_body()
        self.send_response(204)
        if self._allowed_origin() is not None:
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Authorization, Content-Type, Idempotency-Key, X-API-Key",
            )
            self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def _answer(self, handle: Callable[[], None]) -> None:
        self._versioned = self.path.startswith("/v1/")
        try:
            handle()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True  # the caller left; its run goes on
        except ApiError as exc:
            self._fail(exc)
        except SpecError as exc:
            self._fail(ApiError(500, "harness_error", str(exc)))
        except Exception as exc:  # noqa: BLE001 - one request must not kill the server
            log.exception("%s %s failed", self.command, urlsplit(self.path).path)
            self._fail(ApiError(500, "internal_error", f"{type(exc).__name__}: {exc}"))

    def _fail(self, error: ApiError) -> None:
        if self._responding:
            self.close_connection = True  # too late to say so: cut the answer short
            return
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self._send_json(error.status, error.payload(), retry_after=error.retry_after)

    def _route(self) -> None:
        path = urlsplit(self.path).path
        parts = tuple(unquote(part) for part in path.split("/") if part)
        unknown = ApiError(404, "not_found", f"unknown path {path}")
        if parts == ("healthz",) and self.command == "GET":
            self._send_json(200, self._health())
            return
        if parts[:1] == ("internal",) and self.server.internal_handler is not None:
            self._check_access()
            raw = self._read(MAX_BODY_BYTES)
            body = json.loads(raw) if raw.strip() else {}
            self._send_json(*self.server.internal_handler(self.command, path, body))
            return
        if parts == ("v1", "harnesses") and self.command == "GET":
            self._check_access()
            self._send_json(200, self._harnesses())
            return
        slug, rest = self.server.single, parts
        router = self.server.router
        if parts[:2] == ("v1", "harnesses") and len(parts) > 3:
            slug, rest = parts[2], parts[3:]
        elif parts[:1] == ("v1",):
            rest = parts[1:]
            if router is not None and (found := _match(rest, _PROJECT_ROUTES)) is not None:
                self._check_access()
                self._call(found, router, rest)
                return
        elif parts[:1] not in (("runs",), ("traces",)):
            raise unknown
        matched = _match(rest)
        if matched is None:
            raise unknown
        self._check_access()
        if slug is None:
            raise ApiError(
                404,
                "harness_required",
                "this server has several harnesses: use /v1/harnesses/{slug}/..., or "
                "POST /v1/messages to have one picked. Files and data for all of them go to "
                "/v1/files and /v1/data",
            )
        self._call(matched, self.server.engine.runtime(slug), rest)

    def _call(
        self,
        matched: tuple[dict[str, str], list[str]],
        owner: HarnessRuntime | ProjectRouter,
        rest: tuple[str, ...],
    ) -> None:
        methods, arguments = matched
        if self.command not in methods:
            raise ApiError(405, "method_not_allowed", f"use {' or '.join(sorted(methods))}")
        self._resource = "/".join(rest)
        getattr(self, methods[self.command])(owner, *arguments)

    def _health(self) -> dict[str, Any]:
        health: dict[str, Any] = {"ok": True, "hiveloom_version": __version__}
        if self.server.single is not None:
            health["name"] = self.server.harness_name
            health["version_hash"] = self.server.version_hash
        else:
            health["harnesses"] = len(self.server.engine.runtimes)
        return health

    def _harnesses(self) -> dict[str, Any]:
        from hiveloom.evolve.autopilot.worker import is_worker_running, load_autopilot_state

        entries = []
        for slug, runtime in sorted(self.server.engine.runtimes.items()):
            loaded = runtime.current()
            state = load_autopilot_state(loaded.base)
            entries.append(
                {
                    "slug": slug,
                    "name": loaded.spec.name,
                    "description": loaded.spec.description,
                    "version_hash": loaded.version_hash,
                    "evolved": loaded.evolved,
                    "input_schema": bool(loaded.spec.input_schema),
                    "autopilot": {
                        "enabled": loaded.spec.evolution.autopilot.enabled,
                        "paused": bool(state.get("paused")),
                        "running": is_worker_running(loaded.base),
                        "cycles": int(state.get("cycles") or 0),
                        "rollbacks": int(state.get("rollbacks") or 0),
                        "last_outcome": state.get("last_outcome"),
                    },
                }
            )
        router = self.server.router
        return {
            "ok": True,
            "project": self.server.project_name,
            "description": router.description if router is not None else "",
            "harnesses": entries,
        }

    # -- idempotency ------------------------------------------------------- #

    def _claim(self, runtime: HarnessRuntime, request: Any) -> _Claim:
        """Reserve this request's ``Idempotency-Key``, if it has one."""
        key = self.headers.get("Idempotency-Key")
        if key is None:
            return _Claim()
        if not 0 < len(key) <= 255:
            raise ApiError(
                400, "invalid_idempotency_key", "an Idempotency-Key has 1-255 characters"
            )
        canonical = json.dumps(request, sort_keys=True, ensure_ascii=False).encode("utf-8")
        route = f"{self.command} /{self._resource}/"
        store = runtime.state.sessions
        replay = store.claim_key(route, key, hashlib.sha256(canonical).hexdigest())
        return _Claim(replay, lambda answer: store.settle_key(route, key, answer))

    def _once(
        self, runtime: HarnessRuntime, request: Any, act: Callable[[], tuple[int, dict[str, Any]]]
    ) -> None:
        """Answer with ``act()``, or with its first answer for a repeated key."""
        claim = self._claim(runtime, request)
        if claim.replay is not None:
            self._send_json(*claim.replay, headers=_REPLAYED)
            return
        try:
            answer = act()
        except BaseException:
            claim.settle(None)
            raise
        claim.settle(answer)
        self._send_json(*answer)

    # -- files ------------------------------------------------------------- #

    def upload_file(self, runtime: HarnessRuntime) -> None:
        content_type = self.headers.get("Content-Type", "")
        if content_type.lower().startswith("multipart/form-data"):
            fields, uploads = _parse_multipart(
                self._read(MAX_UPLOAD_BYTES + 64 * 1024), content_type
            )
            if len(uploads) != 1:
                raise ApiError(400, "invalid_file", "send exactly one file part")
            ((name, content),) = uploads
            ttl: Any = fields.get("ttl_seconds")
            if isinstance(ttl, str):
                ttl = int(ttl) if ttl.strip().isdecimal() else ttl
        else:
            body = self._json(
                ("name", "content_base64", "ttl_seconds"),
                limit=MAX_UPLOAD_BYTES * 4 // 3 + 64 * 1024,
            )
            name, ttl = body.get("name"), body.get("ttl_seconds")
            content = _decode_base64(body.get("content_base64"), "content_base64")
        if len(content) > MAX_UPLOAD_BYTES:
            raise ApiError(413, "too_large", f"a file may be {MAX_UPLOAD_BYTES} bytes at most")
        if ttl is not None and (
            isinstance(ttl, bool) or not isinstance(ttl, int) or not 0 < ttl <= 10 * 365 * 86400
        ):
            raise ApiError(400, "invalid_ttl", '"ttl_seconds" must be a positive whole number')
        clean = runtime.state.files.clean_name(name)
        request = {"name": clean, "sha256": hashlib.sha256(content).hexdigest(), "ttl": ttl}

        def store() -> tuple[int, dict[str, Any]]:
            stored = runtime.state.files.add(clean, content, ttl_seconds=ttl)
            self._storage_changed(runtime)
            return 201, {"ok": True, **stored}

        self._once(runtime, request, store)

    def _storage_changed(self, runtime: HarnessRuntime) -> None:
        if self.server.on_storage_changed is None:
            return
        try:
            self.server.on_storage_changed(runtime.slug)
        except Exception:  # noqa: BLE001 - the write itself succeeded
            log.exception("on_storage_changed failed for %s", runtime.slug)

    def list_files(self, runtime: HarnessRuntime) -> None:
        limit, after = self._page()
        files, following = runtime.state.files.list(limit=limit, after=after)
        self._send_json(200, {"ok": True, "files": files, "next": following})

    def get_file(self, runtime: HarnessRuntime, file_id: str) -> None:
        self._send_json(200, {"ok": True, **runtime.state.files.get(file_id)})

    def delete_file(self, runtime: HarnessRuntime, file_id: str) -> None:
        runtime.state.files.delete(file_id)
        self._storage_changed(runtime)
        self._send_json(200, {"ok": True, "file_id": file_id, "deleted": True})

    # -- data -------------------------------------------------------------- #

    def _records(self) -> tuple[list[dict[str, Any]], str | None]:
        body = self._json(("primary_key", "records"), limit=MAX_UPLOAD_BYTES)
        records, key = body.get("records"), body.get("primary_key")
        if not isinstance(records, list):
            raise ApiError(400, "invalid_body", '"records" must be a list')
        for index, record in enumerate(records):
            if not isinstance(record, dict):
                raise ApiError(422, "invalid_record", f"records[{index}] must be an object")
        if key is not None and (not isinstance(key, str) or not key):
            raise ApiError(400, "invalid_body", '"primary_key" must be a field name')
        return records, key

    def replace_data(self, runtime: HarnessRuntime, name: str) -> None:
        records, key = self._records()
        stored = runtime.state.data.replace(name, records, primary_key=key)
        self._storage_changed(runtime)
        self._send_json(200, {"ok": True, **stored})

    def upsert_data(self, runtime: HarnessRuntime, name: str) -> None:
        records, key = self._records()
        stored = runtime.state.data.upsert(name, records, primary_key=key)
        self._storage_changed(runtime)
        self._send_json(200, {"ok": True, **stored})

    def list_data(self, runtime: HarnessRuntime) -> None:
        self._send_json(200, {"ok": True, "collections": runtime.state.data.list()})

    def get_data(self, runtime: HarnessRuntime, name: str) -> None:
        self._send_json(200, {"ok": True, **runtime.state.data.get(name)})

    def list_records(self, runtime: HarnessRuntime, name: str) -> None:
        limit, after = self._page()
        if after is not None and not (after.isascii() and after.isdigit() and len(after) < 16):
            raise ApiError(400, "invalid_page", '"after" must be the "next" of an earlier page')
        records, matching, following = runtime.state.data.page(
            name, limit=limit, offset=int(after or 0), search=self._query("search")
        )
        self._send_json(
            200,
            {
                "ok": True,
                "collection": name,
                "records": records,
                "matching": matching,
                "next": None if following is None else str(following),
            },
        )

    def delete_data(self, runtime: HarnessRuntime, name: str) -> None:
        runtime.state.data.delete(name)
        self._storage_changed(runtime)
        self._send_json(200, {"ok": True, "collection": name, "deleted": True})

    # -- sessions ---------------------------------------------------------- #

    def _new_session(self, runtime: HarnessRuntime, body: dict[str, Any]) -> dict[str, Any]:
        external_id, metadata = _session_labels(body)
        return runtime.state.sessions.create(
            external_id=external_id,
            metadata=metadata,
            file_ids=_file_ids(runtime, body) if "content" not in body else [],
        )

    def create_session(self, runtime: HarnessRuntime) -> None:
        body = self._json(("external_id", "file_ids", "metadata"), optional=True)
        self._once(runtime, body, lambda: (201, {"ok": True, **self._new_session(runtime, body)}))

    def list_sessions(self, runtime: HarnessRuntime) -> None:
        limit, after = self._page()
        sessions, following = runtime.state.sessions.list(
            external_id=self._query("external_id"), limit=limit, after=after
        )
        self._send_json(200, {"ok": True, "sessions": sessions, "next": following})

    def get_session(self, runtime: HarnessRuntime, session_id: str) -> None:
        self._send_json(200, {"ok": True, **runtime.state.sessions.get(session_id)})

    def delete_session(self, runtime: HarnessRuntime, session_id: str) -> None:
        erased = self.server.engine.delete_session(runtime, session_id)
        if self.server.router is not None:
            self.server.router.requests.forget_session(session_id)
        self._send_json(
            200 if erased else 202, {"ok": True, "session_id": session_id, "deleted": erased}
        )

    def list_messages(self, runtime: HarnessRuntime, session_id: str) -> None:
        limit, after = self._page()
        runtime.state.sessions.get(session_id)
        messages, following = runtime.state.sessions.messages(session_id, limit=limit, after=after)
        self._send_json(
            200,
            {"ok": True, "session_id": session_id, "messages": messages, "next": following},
        )

    # -- the project address ------------------------------------------------ #

    def post_request(self, router: ProjectRouter) -> None:
        """A message for whichever harness of the project it belongs to."""
        body = self._json(
            (
                "content", "input", "file_ids", "session_id", "expect", "mode", "external_id",
                "metadata",
            )
        )
        content, value = _content(body)
        session_id, delivery = body.get("session_id"), self._delivery(body)
        if session_id is not None and not isinstance(session_id, str):
            raise ApiError(400, "invalid_session_id", '"session_id" must be a string')
        external_id, metadata = _session_labels(body)
        ask = Ask(
            mode=delivery["mode"],
            trigger=delivery["trigger"],
            expect=_expect(body, io_contract.EXPECT_ANY),
            content=content,
            input_value=value,
            file_ids=_file_ids(router, body),
            session_id=session_id,
            external_id=external_id,
            metadata=metadata,
        )
        claim = self._claim(router, body)
        if claim.replay is not None:
            status, payload = claim.replay
            if ask.mode == "stream" and status == 200:
                self._stream(iter([("completed", payload)]), payload)
            else:
                self._send_json(status, payload, headers=_REPLAYED)
            return
        try:
            router.open(ask)
        except BaseException:
            claim.settle(None)
            raise
        accepted = {"ok": True, "status": "queued", "request_id": ask.request_id}
        if ask.mode == "async":
            claim.settle((202, accepted))
            router.later(ask)
            self._send_json(202, accepted)
            return

        def steps() -> Iterator[tuple[str, Any]]:
            """What to write, settling the key before the caller has the answer."""
            settled = False
            try:
                for kind, item in router.handle(ask):
                    if kind == "completed":
                        claim.settle(_settled(item, dict))
                        settled = True
                        error = item.error.payload() if item.error else {}
                        item = {**item.payload, **error} if ask.mode == "stream" else item
                    yield kind, item
            finally:
                if not settled:
                    claim.settle(None)

        if ask.mode == "stream":
            self._stream(steps(), accepted)
            return
        answer = [item for kind, item in steps() if kind == "completed"][-1]
        if answer.error is None:
            self._send_json(200, answer.payload)
        else:
            known = {key: answer.payload[key] for key in ("request_id", "run_id", "harness")
                     if answer.payload.get(key)}
            self._send_json(
                answer.error.status,
                {**answer.error.payload(), **known},
                retry_after=answer.error.retry_after,
            )

    def list_requests(self, router: ProjectRouter) -> None:
        limit, after = self._page()
        requests, following = router.requests.list(
            status=self._query("status"), limit=limit, after=after
        )
        self._send_json(200, {"ok": True, "requests": requests, "next": following})

    def get_request(self, router: ProjectRouter, request_id: str) -> None:
        self._send_json(200, router.requests.get(request_id))

    def delete_request(self, router: ProjectRouter, request_id: str) -> None:
        router.requests.delete(request_id)
        self._send_json(200, {"ok": True, "request_id": request_id, "deleted": True})

    # -- messages ---------------------------------------------------------- #

    _MESSAGE = ("content", "input", "file_ids", "mode", "callback_url", "expect")

    def post_session_message(self, runtime: HarnessRuntime, session_id: str) -> None:
        body = self._json((*self._MESSAGE, "on_busy"))
        runtime.state.sessions.get(session_id)
        work = self._message_work(runtime, body)
        work.session_id = session_id
        work.on_busy = body.get("on_busy") or "queue"
        if work.on_busy not in ("queue", "steer", "reject"):
            raise ApiError(400, "invalid_on_busy", '"on_busy" must be queue, steer or reject')
        self._perform(runtime, body, work)

    def post_message(self, runtime: HarnessRuntime) -> None:
        body = self._json((*self._MESSAGE, "external_id", "metadata"))
        work = self._message_work(runtime, body)

        def open_session() -> None:
            session = {key: body.get(key) for key in ("external_id", "metadata")}
            work.session_id = self._new_session(runtime, session)["session_id"]

        self._perform(runtime, body, work, before=open_session)

    def _message_work(self, runtime: HarnessRuntime, body: dict[str, Any]) -> Work:
        content, value = _content(body)
        if value is not None:
            self._check_input(runtime, value)
        return Work(
            content=content,
            input_value=value,
            file_ids=_file_ids(runtime, body),
            expect=_expect(body, io_contract.EXPECT_ANY),
            **self._delivery(body),
        )

    def _delivery(self, body: dict[str, Any]) -> dict[str, Any]:
        """``mode``, ``callback_url`` and trigger, shared by messages and runs."""
        mode = body.get("mode") or ("stream" if body.get("stream") else "sync")
        if mode not in _MODES:
            raise ApiError(400, "invalid_mode", '"mode" must be sync, stream or async')
        url = body.get("callback_url")
        if url is not None:
            webhooks.check_callback_url(url, public_only=self.server.engine.managed)
            if not self.server.engine.webhook_secret:
                raise ApiError(
                    422,
                    "webhook_secret_missing",
                    "callbacks are signed: set HIVELOOM_WEBHOOK_SECRET (or HIVELOOM_API_KEY) "
                    "on the server first",
                )
        trigger = self.headers.get("X-Hiveloom-Trigger", "api")[:40] or "api"
        return {"mode": mode, "callback_url": url, "trigger": trigger}

    @staticmethod
    def _check_input(runtime: HarnessRuntime, value: Any) -> None:
        loaded = runtime.current()
        try:
            io_contract.validate_input(value, io_contract.input_schema(loaded.spec, loaded.base))
        except io_contract.InputSchemaError as exc:
            raise ApiError(422, "invalid_input", str(exc)) from exc

    def get_message(self, runtime: HarnessRuntime, message_id: str) -> None:
        store = runtime.state.sessions
        message = store.message(message_id)
        store.get(message["session_id"])  # a session being deleted is already gone
        payload: dict[str, Any] = {
            "ok": True,
            "session_id": message["session_id"],
            "message_id": message_id,
            "run_id": message["run_id"],
            "status": message["status"],
        }
        run = store.run(message["run_id"])
        if message["status"] not in UNFINISHED and run is not None and run["result"]:
            payload = {**message_payload(json.loads(run["result"])), "message_id": message_id}
        callback = store.callback_state(message["run_id"], message_id)
        self._send_json(200, {**payload, **({"callback": callback} if callback else {})})

    # -- runs -------------------------------------------------------------- #

    def create_run(self, runtime: HarnessRuntime) -> None:
        from hiveloom.runtime import runner

        body = self._json(
            (
                "input",
                "messages",
                "attachments",
                "file_ids",
                "mode",
                "stream",
                "callback_url",
                "expect",
            )
        )
        value, thread = body.get("input"), body.get("messages")
        # bool() matters: comparing the raw values would make `"x" == [...]`
        # and `False == []` both False, letting "both" and "neither" through.
        has_input = value is not None and value != ""
        has_messages = bool(isinstance(thread, list) and thread)
        if has_input == has_messages:
            raise ApiError(
                400,
                "invalid_body",
                'body must carry exactly one of a non-empty "input" or a non-empty '
                '"messages" conversation',
            )
        if has_messages:
            try:
                if not all(isinstance(message, dict) for message in thread):
                    raise ValueError("every message must be an object with role and content")
                runner.split_conversation(thread)
            except ValueError as exc:
                raise ApiError(422, "invalid_input", str(exc)) from exc
        else:
            loaded = runtime.current()
            schema = io_contract.input_schema(loaded.spec, loaded.base)
            if schema is not None and isinstance(value, str):
                # A caller that already serialized its JSON sent the same input.
                parsed = io_contract.parse_output(value)
                self._check_input(runtime, value if parsed is None else parsed)
            else:
                self._check_input(runtime, value)
        work = Work(
            input_value=value if has_input else None,
            conversation=thread if has_messages else None,
            file_ids=_file_ids(runtime, body),
            attachments=_attachments(body.get("attachments")),
            expect=_expect(body, io_contract.EXPECT_RESULT),
            **self._delivery(body),
        )
        self._perform(runtime, body, work)

    def get_run(self, runtime: HarnessRuntime, run_id: str) -> None:
        store = runtime.state.sessions
        run = store.run(_run_id(run_id))
        if run is None:
            self._send_json(200, self._run_from_journal(runtime, run_id))
            return
        if run["result"] is None:
            payload = {
                "ok": True,
                "run_id": run_id,
                "status": run["status"],
                "created_at": run["created_at"],
                "started_at": run["started_at"],
            }
            if run["session_id"] is not None:
                payload.update(session_id=run["session_id"], message_id=run["message_id"])
        else:
            payload = run_payload(json.loads(run["result"]))
        callback = store.callback_state(run_id, run["message_id"])
        self._send_json(200, {**payload, **({"callback": callback} if callback else {})})

    def _run_from_journal(self, runtime: HarnessRuntime, run_id: str) -> dict[str, Any]:
        """A run this server no longer (or never) had in its store, such as one
        from ``hiveloom run``: what its journal recorded, redactions included."""
        finished: dict[str, Any] | None = None
        with self._journal(runtime, run_id).open(encoding="utf-8") as lines:
            for line in lines:
                with contextlib.suppress(json.JSONDecodeError):
                    event = json.loads(line)
                    if event.get("type") == "run_finished":
                        finished = event.get("payload") or {}
        if finished is None:
            return {"ok": True, "run_id": run_id, "status": "running"}
        execution = finished.get("execution") or {}
        loaded = runtime.current()
        ok = finished.get("status") == "success"
        declared = io_contract.output_schema(loaded.spec, loaded.base) is not None
        output = str(finished.get("output") or "")
        kind = (finished.get("kind") or io_contract.RESULT) if ok else None
        checked = declared and kind == io_contract.RESULT
        return {
            "ok": ok,
            "run_id": run_id,
            "status": finished.get("status"),
            "kind": kind,
            "output": output,
            "parsed_output": io_contract.parse_output(output) if checked else None,
            "artifacts": finished.get("artifacts") or [],
            "reason": finished.get("reason") or "",
            "failure_kind": finished.get("failure_kind") or "",
            "turns": finished.get("turns") or 0,
            "cost_usd": finished.get("cost_usd") or 0.0,
            "cost_source": execution.get("cost_source") or "none",
            "usage": execution.get("usage") or {},
            "duration_ms": execution.get("duration_ms") or 0,
            "version_hash": execution.get("behavior_hash") or "",
        }

    def _running(self, runtime: HarnessRuntime, run_id: str) -> Any:
        control = self.server.engine.control(run_id, runtime)
        if control is None:
            raise ApiError(404, "run_not_running", f"no running run with id {run_id!r}")
        return control

    def stop_run(self, runtime: HarnessRuntime, run_id: str) -> None:
        body = self._json(("reason",), optional=True)
        if not self.server.engine.stop_run(runtime, run_id, str(body.get("reason") or "")):
            raise ApiError(404, "run_not_running", f"no running run with id {run_id!r}")
        self._send_json(200, {"ok": True, "run_id": run_id, "stopping": True})

    def steer_run(self, runtime: HarnessRuntime, run_id: str) -> None:
        self._running(runtime, run_id)
        content = self._json(("content",), optional=True).get("content")
        if not isinstance(content, str) or not content.strip():
            raise ApiError(
                400, "invalid_content", 'body must carry a non-empty "content" string'
            )
        if not self.server.engine.steer_run(runtime, run_id, content.strip()):
            raise ApiError(404, "run_not_running", f"no running run with id {run_id!r}")
        self._send_json(200, {"ok": True, "run_id": run_id, "queued_for_next_turn": True})

    def switch_model(self, runtime: HarnessRuntime, run_id: str) -> None:
        control = self._running(runtime, run_id)
        body = self._json(("model", "provider", "reason"), optional=True)
        model, provider = body.get("model"), body.get("provider")
        if not isinstance(model, str | None) or not isinstance(provider, str | None):
            raise ApiError(400, "invalid_model", '"model" and "provider" must be strings')
        if not model and not provider:
            raise ApiError(400, "invalid_model", 'body must carry "model" and/or "provider"')
        control.switch_model(
            model or None, provider=provider or None, reason=str(body.get("reason") or "")
        )
        self._send_json(200, {"ok": True, "run_id": run_id, "queued_for_next_turn": True})

    # -- performing work --------------------------------------------------- #

    def _perform(
        self,
        runtime: HarnessRuntime,
        request: dict[str, Any],
        work: Work,
        *,
        before: Callable[[], None] | None = None,
    ) -> None:
        """Run ``work`` and answer in the mode the caller chose."""
        claim = self._claim(runtime, request)
        if claim.replay is not None:
            status, payload = claim.replay
            if work.mode == "stream" and status == 200:
                self._stream(iter([("completed", payload)]), payload)
            else:
                self._send_json(status, payload, headers=_REPLAYED)
            return
        engine = self.server.engine
        shape = self._shape(work)
        try:
            if before is not None:
                before()
            ticket = engine.submit(
                runtime, work, on_answer=lambda answer: claim.settle(_settled(answer, shape))
            )
        except BaseException:
            claim.settle(None)
            if before is not None and work.session_id is not None:
                engine.delete_session(runtime, work.session_id)
            raise
        accepted: dict[str, Any] = {"ok": True, "status": "queued", "run_id": ticket.run_id}
        if ticket.session_id is not None:
            accepted.update(session_id=ticket.session_id, message_id=ticket.message_id)
        if ticket.steered or work.mode == "async":
            if ticket.steered:
                accepted["status"] = "steered"
            claim.settle((202, accepted))
            self._send_json(202, accepted)
        elif work.mode == "stream":
            self._stream(self._follow(ticket, shape), accepted)
        else:
            answer = ticket.wait()
            if answer.error is None:
                self._send_json(200, shape(answer.payload))
                return
            known = {key: accepted[key] for key in accepted if key not in ("ok", "status")}
            self._send_json(answer.error.status, {**answer.error.payload(), **known})

    def _shape(self, work: Work) -> Callable[[dict[str, Any]], dict[str, Any]]:
        if work.session_id is not None or work.content is not None:
            return message_payload
        # The original route also names the journal file, for local callers.
        return run_payload if self._versioned else dict

    def _follow(
        self, ticket: Ticket, shape: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> Iterator[tuple[str, Any]]:
        """``(kind, value)`` for each thing to write: an event, a pause, the end."""
        for item in ticket.follow(idle_seconds=15):
            if item is None:
                yield "idle", None
            elif isinstance(item, Answer):
                final = shape(item.payload)
                yield "completed", {**final, **item.error.payload()} if item.error else final
            else:
                yield "event", item

    def _stream(
        self, items: Iterator[tuple[str, Any]], accepted: dict[str, Any]
    ) -> None:
        """NDJSON lines, or server-sent events when the caller asks for them."""
        sse = "text/event-stream" in self.headers.get("Accept", "")
        first, last = (
            ("message_accepted", "message_completed")
            if "message_id" in accepted or "request_id" in accepted
            else ("run_accepted", "run_result")
        )
        ids = ("request_id", "run_id", "session_id", "message_id")
        known = {key: accepted.get(key) for key in ids}
        self._release_body()
        self._responding = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if sse else "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")  # a proxy must not hold events back
        self.end_headers()

        def write(kind: str, text: str) -> None:
            data = (f"event: {kind}\ndata: {text}\n\n" if sse else f"{text}\n").encode()
            self._chunk(data)

        write(first, json.dumps({"type": first, **{k: v for k, v in known.items() if v}}))
        for kind, value in items:
            if kind == "event":
                write(str(value.type), value.model_dump_json())
            elif kind == "routed":
                write(kind, json.dumps({"type": kind, **value}))
            elif kind == "completed":
                write(last, json.dumps({"type": last, **value}))
            elif sse:
                self._chunk(b": keep-alive\n\n")
        self.wfile.write(b"0\r\n\r\n")

    def _chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n")
        self.wfile.flush()

    # -- journals and outcomes --------------------------------------------- #

    def _journal(self, runtime: HarnessRuntime, run_id: str) -> Path:
        _run_id(run_id)
        run = runtime.state.sessions.run(run_id)
        recorded = Path(run["trace_path"]) if run is not None and run["trace_path"] else None
        if recorded is not None and recorded.is_file():
            return recorded  # a version replaced since: its journal stayed with it
        root = runtime.loaded.trace_dir.resolve()
        path = (root / f"{run_id}.jsonl").resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ApiError(404, "run_not_found", f"no trace found for run {run_id!r}")
        return path

    def get_trace(self, runtime: HarnessRuntime, run_id: str) -> None:
        """The run's journal, byte for byte, so its hash chain still verifies."""
        data = self._journal(runtime, run_id).read_bytes()
        self._responding = True
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def record_outcome(self, runtime: HarnessRuntime) -> None:
        body = self._json(("run_id", "outcome", "detail", "corrected_output", "source"))
        run_id, outcome = body.get("run_id"), body.get("outcome")
        if not isinstance(run_id, str):
            raise ApiError(400, "invalid_body", '"run_id" must be a string')
        if outcome not in ("success", "failure"):
            raise ApiError(400, "invalid_outcome", '"outcome" must be success or failure')
        detail, source = body.get("detail") or "", body.get("source") or "api"
        if not isinstance(detail, str) or not isinstance(source, str):
            raise ApiError(400, "invalid_body", '"detail" and "source" must be strings')
        self._once(
            runtime,
            body,
            lambda: (
                200,
                self._record_outcome(
                    runtime,
                    _run_id(run_id),
                    outcome,
                    detail=detail[:2000],
                    source=source[:80],
                    corrected_output=body.get("corrected_output"),
                ),
            ),
        )

    def _record_outcome(
        self,
        runtime: HarnessRuntime,
        run_id: str,
        outcome: str,
        *,
        detail: str,
        source: str,
        corrected_output: Any,
    ) -> dict[str, Any]:
        from hiveloom.evolve.autopilot.harvest import harvest_outcome
        from hiveloom.evolve.autopilot.worker import maybe_autopilot_tick
        from hiveloom.logging.hive import Hive

        loaded, run = runtime.current(), runtime.state.sessions.run(run_id)
        if run is not None and run["result"] is None:
            raise ApiError(409, "run_not_finished", "this run has not finished yet")
        with Hive() as hive:
            row = hive.get_run(run_id)
            # Several harnesses can share one Hive; answer only for this one's runs.
            if row is None or (row["harness_id"] or row["harness_name"]) not in (
                loaded.spec.id,
                loaded.spec.name,
            ):
                raise ApiError(404, "run_not_found", f"this harness has no run {run_id!r}")
            recorded = hive.record_outcome(run_id, outcome, source=source, detail=detail)
            if self.server.engine.managed:
                harvest = {"harvested": False, "reason": "managed_by_the_control_plane"}
            else:
                harvest = harvest_outcome(
                    hive,
                    run_id,
                    outcome,
                    detail=detail,
                    harness_dir=loaded.base,
                    corrected_output=corrected_output,
                    case_input=run["case_input"] if run is not None else None,
                )
        if harvest.get("harvested"):
            maybe_autopilot_tick(loaded.spec, loaded.base)
        return {"ok": True, **recorded, "harvest": harvest}

    def get_openapi(self, runtime: HarnessRuntime) -> None:
        loaded = runtime.current()
        self._send_json(
            200,
            openapi.build(
                slug=runtime.slug,
                name=loaded.spec.name,
                description=loaded.spec.description,
                version_hash=loaded.version_hash,
                input_schema=io_contract.input_schema(loaded.spec, loaded.base),
                output_schema=io_contract.output_schema(loaded.spec, loaded.base),
            ),
        )


_REPLAYED = {"Idempotent-Replayed": "true"}


class _Claim:
    """A reserved ``Idempotency-Key``, or nothing when the caller sent none."""

    def __init__(
        self,
        replay: tuple[int, Any] | None = None,
        settle: Callable[[tuple[int, Any] | None], None] | None = None,
    ) -> None:
        self.replay = replay
        self._settle = settle

    def settle(self, answer: tuple[int, Any] | None) -> None:
        """Keep ``answer`` for repeats of the key, or free the key with ``None``."""
        if self._settle is not None:
            self._settle(answer)


def _settled(
    answer: Answer, shape: Callable[[dict[str, Any]], dict[str, Any]]
) -> tuple[int, Any] | None:
    """What a repeated key gets. A run that ended as ``error`` (a provider was
    unreachable, say) is not kept: retrying it is the reason to repeat a key."""
    if answer.error is not None or answer.payload["status"] == "error":
        return None
    return 200, shape(answer.payload)


def _expect(body: dict[str, Any], default: str) -> str:
    """What the caller takes as an answer. A message may be a question, so words
    are fine unless the caller says otherwise; a run is asked for its result."""
    expect = body.get("expect") or default
    if expect not in io_contract.EXPECTS:
        raise ApiError(400, "invalid_expect", '"expect" must be any or result')
    return expect


def _content(body: dict[str, Any]) -> tuple[str | None, Any]:
    """The ``content`` and/or ``input`` of a message."""
    content, value = body.get("content"), body.get("input")
    if content is not None and (not isinstance(content, str) or not content.strip()):
        raise ApiError(400, "invalid_content", '"content" must be a non-empty string')
    if content is None and value is None:
        raise ApiError(
            400, "invalid_body", 'body must carry a non-empty "content" string or an "input"'
        )
    return content, value


def _session_labels(body: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
    """The caller's own ``external_id`` and ``metadata`` for a conversation."""
    external_id, metadata = body.get("external_id"), body.get("metadata") or {}
    if external_id is not None and not (
        isinstance(external_id, str) and 0 < len(external_id) <= 255
    ):
        raise ApiError(400, "invalid_external_id", '"external_id" must be 1-255 characters')
    if not isinstance(metadata, dict) or len(json.dumps(metadata)) > 16 * 1024:
        raise ApiError(400, "invalid_metadata", '"metadata" must be an object of 16 KB at most')
    return external_id, metadata


def _run_id(value: str) -> str:
    from hiveloom.runtime import runner

    try:
        return runner.validate_run_id(value)
    except ValueError as exc:
        raise ApiError(400, "invalid_run_id", str(exc)) from exc


def _file_ids(runtime: HarnessRuntime | ProjectRouter, body: dict[str, Any]) -> list[str]:
    ids = body.get("file_ids") or []
    if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
        raise ApiError(400, "invalid_file_ids", '"file_ids" must be a list of file ids')
    if sum(map(is_address, set(ids))) > MAX_FILES:
        raise ApiError(400, "invalid_file_ids", f"name at most {MAX_FILES} files of a bucket")
    for file_id in ids:
        runtime.state.files.within_reach(file_id)
    return list(dict.fromkeys(ids))


def _decode_base64(value: Any, where: str) -> bytes:
    if not isinstance(value, str):
        raise ApiError(400, "invalid_base64", f'"{where}" must be a base64 string')
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ApiError(400, "invalid_base64", f"{where}: invalid base64: {exc}") from exc


def _attachments(raw: Any) -> list[tuple[str, bytes]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ApiError(400, "invalid_attachment", '"attachments" must be a list')
    decoded: list[tuple[str, bytes]] = []
    for index, item in enumerate(raw):
        name = item.get("name") if isinstance(item, dict) else None
        encoded = item.get("content_base64") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name.strip() or not isinstance(encoded, str):
            raise ApiError(
                400,
                "invalid_attachment",
                f"attachments[{index}] requires string 'name' and 'content_base64'",
            )
        decoded.append((name.strip(), _decode_base64(encoded, f"attachments[{index}]")))
    return decoded


def _parse_multipart(
    body: bytes, content_type: str
) -> tuple[dict[str, str], list[tuple[str, bytes]]]:
    """``(text fields, [(file name, content)])`` of a ``multipart/form-data`` body."""
    header = email.message_from_string(f"Content-Type: {content_type}\n\n")
    boundary = header.get_param("boundary")
    if not isinstance(boundary, str) or not boundary:
        raise ApiError(400, "invalid_multipart", "the multipart body has no boundary")
    fields: dict[str, str] = {}
    files: list[tuple[str, bytes]] = []
    closed = False
    for part in (b"\r\n" + body).split(b"\r\n--" + boundary.encode())[1:]:
        if part.startswith(b"--"):
            closed = True
            break
        head, separator, content = part.partition(b"\r\n\r\n")
        if not separator:
            break
        headers = email.message_from_string(head.decode("utf-8", "replace").lstrip() + "\n\n")
        name = headers.get_param("name", header="content-disposition")
        filename = headers.get_filename()
        if filename is not None:
            files.append((filename, content))
        elif isinstance(name, str):
            fields[name] = content.decode("utf-8", "replace")
    if not closed:
        raise ApiError(400, "invalid_multipart", "the multipart body is incomplete")
    return fields, files


def result_payload(result: Any) -> dict[str, Any]:
    """The same shape ``hiveloom run --json`` emits, so clients need one parser."""
    from hiveloom.runtime import runner

    return runner.run_result_payload(result)


def serve_forever(server: HarnessServer) -> None:
    """Serve until Ctrl-C or SIGTERM, then let running work finish briefly.

    Work still running after that is reported as interrupted when the server
    next starts; queued work simply continues then.
    """
    if threading.current_thread() is threading.main_thread():

        def stop(_signum: int, _frame: Any) -> None:
            # shutdown() waits for the accept loop, which this handler interrupts.
            threading.Thread(target=server.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        ThreadingHTTPServer.server_close(server)
        server.engine.drain(_DRAIN_SECONDS)
        server.server_close()
