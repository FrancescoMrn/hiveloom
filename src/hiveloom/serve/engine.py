"""Runs harness work for the HTTP server: capacity, queueing, sessions, results.

Every run, whether a one-shot call or one turn of a session, is a row in its
harness's ``runs`` table before it starts. That row is the queue (``async``
work survives a restart), the record a poller reads, and what makes the turns
of one session strictly sequential.

* Work a caller waits for starts now or is refused (429), except a message for
  a session that is busy, which waits for its turn.
* ``async`` work is queued and started whenever capacity frees up.
* A run found ``running`` when the server starts was cut off by a crash or a
  restart. It is reported as failed, never silently run again: it may already
  have spent tokens and called tools.
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import queue
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hiveloom import ext
from hiveloom.errors import SpecError
from hiveloom.harness.package import is_sensitive_path, resolve_trace_dir, trace_dir_relative_to
from hiveloom.logging.trace import spec_version_hash
from hiveloom.runtime.handback import HANDED_BACK, Peer
from hiveloom.runtime.safety import trust
from hiveloom.runtime.safety.private import env_files
from hiveloom.serve import webhooks
from hiveloom.serve.buckets import is_address
from hiveloom.serve.errors import ApiError
from hiveloom.serve.stores import (
    QUEUED,
    STEERED,
    HarnessState,
    dumps,
    iso,
    now,
)
from hiveloom.spec import io_contract
from hiveloom.spec.loader import harness_path, load_spec, resolve_hooks
from hiveloom.spec.schema import HarnessSpec

log = logging.getLogger(__name__)

#: Queued work one harness may hold before new work is refused.
MAX_QUEUED = 1000
#: What a session may keep between turns, on top of uploaded files and data.
MAX_WORKSPACE_BYTES = 100 * 1024 * 1024
#: Folders of a run's working directory the server fills in, never saved back.
_MOUNTED = frozenset({"files", "data"})
_HOUSEKEEPING_SECONDS = 3600


@dataclass(frozen=True)
class RunRecord:
    """One finished run, as handed to ``HarnessServer(on_run_finished=...)``."""

    slug: str
    run_id: str
    session_id: str | None
    message_id: str | None
    version_hash: str
    trigger: str
    result: dict[str, Any]
    trace_path: str
    started_at: str
    finished_at: str
    duration_ms: int


@dataclass(frozen=True)
class LoadedHarness:
    """One version of a harness, fixed for the runs that start on it."""

    slug: str
    base: Path
    spec: HarnessSpec
    trace_dir: Path

    @property
    def version_hash(self) -> str:
        return spec_version_hash(self.spec, self.base)

    @property
    def evolved(self) -> int:
        """How many evolutions were applied: the ``# evolved: N`` header."""
        from hiveloom.evolve.evolver import _COUNTER_RE

        match = _COUNTER_RE.search((self.base / "harness.yaml").read_text(encoding="utf-8"))
        return int(match.group(1)) if match else 0


class HarnessRuntime:
    """A served harness: its current version plus the state that outlives versions."""

    def __init__(self, slug: str, directory: str | Path, state_dir: Path | None) -> None:
        self.slug = slug
        self._own_traces = state_dir / "traces" if state_dir is not None else None
        self._stamp: tuple[int, int] | None = None
        self.loaded = self._load(Path(directory))
        self.state = HarnessState(state_dir or self.loaded.base / ".hiveloom" / "serve")

    def _load(self, directory: Path) -> LoadedHarness:
        path = harness_path(directory)
        # An untrusted or invalid harness must not come up half-alive.
        trust.ensure_trusted(path.parent)
        stamp = _stamp(path)
        spec = load_spec(path)
        resolve_hooks(spec, path.parent)
        io_contract.input_schema(spec, path.parent)
        loaded = LoadedHarness(
            slug=self.slug,
            base=path.parent.resolve(),
            spec=spec,
            trace_dir=self._own_traces or resolve_trace_dir(path.parent, spec.logging.trace_dir),
        )
        self._stamp = stamp
        return loaded

    def replace(self, directory: str | Path) -> None:
        """Move to another version. Runs in flight keep the one they started on.

        A version that cannot load leaves the current one serving.
        """
        previous = self.loaded.base
        try:
            self.loaded = self._load(Path(directory))
        except SpecError:
            if not self.loaded.spec.extensions:
                raise
            # The two versions may only disagree about an extension file, whose
            # names are registered once per process.
            ext.unload_harness_extensions(previous)
            try:
                self.loaded = self._load(Path(directory))
            except SpecError:
                ext.unload_harness_extensions(directory)
                self._load(previous)
                raise

    def current(self) -> LoadedHarness:
        """The version to run now, re-read if ``harness.yaml`` was edited.

        During development the folder changes under a running server, by hand
        or through ``evolve``; requests always see what is on disk.
        """
        if _stamp(self.loaded.base / "harness.yaml") != self._stamp:
            self.loaded = self._load(self.loaded.base)
        return self.loaded

    @property
    def trace_override(self) -> Path | None:
        return self._own_traces


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size


@dataclass
class Work:
    """A validated request, ready to be queued or started."""

    mode: str  # sync | stream | async
    trigger: str
    content: str | None = None
    input_value: Any = None
    #: A whole thread the caller keeps itself (one-shot runs only).
    conversation: list[Any] | None = None
    file_ids: list[str] = field(default_factory=list)
    attachments: list[tuple[str, bytes]] = field(default_factory=list)
    callback_url: str | None = None
    session_id: str | None = None
    on_busy: str = "queue"
    #: "result": only what the harness declares; "any": also plain words.
    expect: str = io_contract.EXPECT_RESULT
    #: The harnesses this run may give the task back for, when a router asked.
    peers: list[Peer] | None = None

    def request(self, text: str, files: dict[str, str]) -> dict[str, Any]:
        """What the run needs once it starts, possibly in another process."""
        return {
            "text": text,
            "input": self.input_value,
            "conversation": self.conversation,
            "files": files,
            "attachments": [
                [name, base64.b64encode(content).decode()] for name, content in self.attachments
            ],
            "expect": self.expect,
            "peers": None
            if self.peers is None
            else [[peer.slug, peer.description] for peer in self.peers],
        }


@dataclass(frozen=True)
class Answer:
    """How a finished run is reported to the caller that waited for it."""

    payload: dict[str, Any]
    error: ApiError | None = None


class Ticket:
    """The waiting side of a run: its events while it goes, then its answer."""

    def __init__(self, run_id: str, *, events: bool) -> None:
        self.run_id = run_id
        self.message_id: str | None = None
        self.session_id: str | None = None
        #: Set when the message joined a running turn instead of starting one.
        self.steered = False
        self._events = events
        self._inbox: queue.SimpleQueue[Any] = queue.SimpleQueue()

    def push(self, event: Any) -> None:
        if self._events:
            self._inbox.put(event)

    def finish(self, answer: Answer) -> None:
        self._inbox.put(answer)

    def follow(self, *, idle_seconds: float | None = None) -> Iterator[Any]:
        """Every event, ``None`` for each idle interval, then the :class:`Answer`."""
        while True:
            try:
                item = self._inbox.get(timeout=idle_seconds)
            except queue.Empty:
                yield None
                continue
            yield item
            if isinstance(item, Answer):
                return

    def wait(self) -> Answer:
        return next(item for item in self.follow() if isinstance(item, Answer))


@dataclass
class _Active:
    """A run in progress."""

    runtime: HarnessRuntime
    run_id: str
    session_id: str | None
    control: Any
    shared: bool
    steerable: bool = True
    workdir: Path | None = None
    #: control message id -> our message id, for messages steered into it.
    steered: dict[str, str] = field(default_factory=dict)


class Engine:
    """Owns the harnesses a server answers for and everything running on them."""

    def __init__(
        self,
        *,
        concurrency: int | None,
        provider_factory: Callable[[], Any] | None = None,
        isolate_runs: bool = False,
        execution_mode: str | None = None,
        webhook_secret: str | None = None,
        on_run_finished: Callable[[RunRecord], None] | None = None,
    ) -> None:
        #: Without an explicit limit, runs that share the harness folder as
        #: their working directory go one at a time, so two never write to it
        #: at once; isolated runs and session turns go four at a time.
        self.capacity = 4 if concurrency is None else concurrency
        self._serialize_shared = concurrency is None
        self._provider_factory = provider_factory
        self._isolate_runs = isolate_runs
        self._execution_mode = execution_mode
        mode = execution_mode or os.environ.get("HIVELOOM_EXECUTION_MODE") or "local"
        self.managed = mode.strip().lower() == "cloud_managed"
        self.webhook_secret = webhook_secret
        self._on_run_finished = on_run_finished
        #: The project's own state: files and data for every harness, and what
        #: its router remembers.
        self.shared: HarnessState | None = None
        self.runtimes: dict[str, HarnessRuntime] = {}
        self._lock = threading.RLock()
        self._active: dict[str, _Active] = {}
        self._tickets: dict[str, tuple[Ticket, Callable[[Answer], None] | None]] = {}
        self._turn = 0  # round-robin position over harnesses
        self._closing = False
        # Controls registered by an embedding caller for runs it executes itself.
        self._controls: dict[str, Any] = {}
        self._wake = threading.Condition()
        self._background = threading.Thread(
            target=self._keep_house, name="hiveloom-serve-background", daemon=True
        )
        self._background_started = False

    # -- harnesses --------------------------------------------------------- #

    def add(self, slug: str, directory: str | Path, state_dir: Path | None) -> HarnessRuntime:
        with self._lock:
            existing = self.runtimes.get(slug)
        if existing is not None:
            existing.replace(directory)
            self._dispatch()
            return existing
        runtime = HarnessRuntime(slug, directory, state_dir)
        if self.shared is not None:
            runtime.state.share(self.shared)
        try:
            self._recover(runtime)
        except BaseException:
            runtime.state.close()
            raise
        with self._lock:
            self.runtimes[slug] = runtime
        self._dispatch()
        return runtime

    def remove(self, slug: str) -> None:
        """Stop serving a harness. A run in flight finishes; its state stays on disk."""
        with self._lock:
            runtime = self.runtimes.pop(slug, None)
            if runtime is None:
                return
            idle = not any(active.runtime is runtime for active in self._active.values())
        if idle:
            runtime.state.close()

    def runtime(self, slug: str) -> HarnessRuntime:
        with self._lock:
            runtime = self.runtimes.get(slug)
        if runtime is None:
            raise ApiError(404, "harness_not_found", f"no harness named {slug!r} is served here")
        return runtime

    def start(self) -> None:
        """Begin queued work and background delivery. Safe to call twice."""
        with self._lock:
            if self._background_started or self._closing:
                return
            self._background_started = True
        self._background.start()
        self._dispatch()

    def close(self) -> None:
        with self._lock:
            self._closing = True
            in_use = {id(active.runtime) for active in self._active.values()}
            runtimes = [r for r in self.runtimes.values() if id(r) not in in_use]
        with self._wake:
            self._wake.notify_all()
        if self._background_started:
            self._background.join(timeout=webhooks.TIMEOUT_SECONDS + 1)
        for runtime in runtimes:
            runtime.state.close()

    # -- controls ---------------------------------------------------------- #

    def register_control(self, run_id: str, control: Any) -> None:
        with self._lock:
            self._controls[run_id] = control

    def release_control(self, run_id: str) -> None:
        with self._lock:
            self._controls.pop(run_id, None)

    def control(self, run_id: str, runtime: HarnessRuntime | None = None) -> Any | None:
        """The control channel of a running run, scoped to one harness if given."""
        with self._lock:
            active = self._active.get(run_id)
            if active is None:
                return self._controls.get(run_id)
            return active.control if runtime in (None, active.runtime) else None

    def stop_run(self, runtime: HarnessRuntime, run_id: str, reason: str) -> bool:
        """Stop a running run at its next turn, or drop a queued one now."""
        with self._lock:
            control = self.control(run_id, runtime)
            if control is not None:
                control.request_stop(reason)
                return True
            row = runtime.state.sessions.run(run_id)
            if row is None or row["status"] != QUEUED:
                return False
            payload = _failed(run_id, reason or "stopped before it started", "")
            payload.update(status="stopped", duration_ms=0)
            if row["session_id"] is not None:
                payload = _as_message(payload, dict(row), reply=False)
            stub = _Active(runtime, run_id, row["session_id"], _NoControl(), shared=False)
            ticket, on_answer = self._tickets.pop(run_id, (None, None))
            self._finish(stub, {**dict(row), "started_at": iso(now())}, _Done(payload))
        answer = Answer(payload)
        if on_answer is not None:
            on_answer(answer)
        if ticket is not None:
            ticket.finish(answer)
        self._dispatch()
        return True

    def steer_run(self, runtime: HarnessRuntime, run_id: str, content: str) -> bool:
        """Give a running run a further instruction. False when it is not running."""
        with self._lock:
            active = self._active.get(run_id)
            if active is not None and active.runtime is runtime and active.session_id is not None:
                # Part of the conversation, so later turns have to see it too.
                work = Work(
                    mode="async", trigger="api", content=content, session_id=active.session_id
                )
                return self._steer(runtime, work, Ticket(run_id, events=False))
            control = self.control(run_id, runtime)
            if control is None:
                return False
            control.send_message(content)
            return True

    def drain(self, seconds: float) -> bool:
        """Wait for running work to finish. True when nothing is left running."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            with self._lock:
                if not self._active:
                    return True
            time.sleep(0.05)
        return False

    # -- accepting work ---------------------------------------------------- #

    def submit(
        self,
        runtime: HarnessRuntime,
        work: Work,
        *,
        on_answer: Callable[[Answer], None] | None = None,
        watch: bool = False,
    ) -> Ticket:
        """Queue or start ``work``. Raises :class:`ApiError` when it is refused.

        ``watch`` gives the ticket of ``async`` work its answer too.
        """
        from hiveloom.runtime import runner

        self.start()
        waits = work.mode != "async"
        ticket = Ticket(runner.new_run_id(), events=work.mode == "stream")
        store = runtime.state.sessions
        with self._lock:
            if self._closing:
                raise ApiError(503, "shutting_down", "the server is shutting down", retry_after=5)
            busy = False
            if work.session_id is not None:
                store.get(work.session_id)
                busy = store.session_busy(work.session_id)
                if busy and work.on_busy == "reject":
                    raise ApiError(
                        409, "session_busy", "this session is still working on a message"
                    )
                # A bucket's file has to be fetched, and a running turn cannot
                # wait for that: such a message becomes a turn of its own.
                steers = work.on_busy == "steer" and not any(map(is_address, work.file_ids))
                if busy and steers and self._steer(runtime, work, ticket):
                    return ticket
            start_now = waits and not busy
            shared = self._shares_folder(
                runtime, work.session_id, work.file_ids, work.attachments
            )
            if start_now and not self._has_room(runtime, shared):
                raise ApiError(429, "at_capacity", "server is at capacity", retry_after=5)
            if not start_now and store.pending_count() >= MAX_QUEUED:
                raise ApiError(429, "queue_full", "too much work is queued", retry_after=30)
            with runtime.state.transaction():
                text, files = self._compose(runtime, work)
                if work.session_id is not None:
                    ticket.session_id = work.session_id
                    ticket.message_id = store.add_user_message(
                        session_id=work.session_id,
                        content=work.content or "",
                        input_value=work.input_value,
                        text=text,
                        file_ids=work.file_ids,
                        status=QUEUED,
                        run_id=ticket.run_id,
                    )
                store.add_run(
                    run_id=ticket.run_id,
                    request=work.request(text, files),
                    mode=work.mode,
                    trigger=work.trigger,
                    session_id=work.session_id,
                    message_id=ticket.message_id,
                )
                if work.callback_url is not None:
                    store.add_callback(
                        run_id=ticket.run_id,
                        message_id=ticket.message_id,
                        url=work.callback_url,
                    )
            if waits or watch:
                self._tickets[ticket.run_id] = (ticket, on_answer)
            if start_now:
                self._start(runtime, ticket.run_id)
            else:
                self._dispatch()
        return ticket

    def _steer(self, runtime: HarnessRuntime, work: Work, ticket: Ticket) -> bool:
        """Join the session's running turn. False when there is none to join."""
        active = next(
            (a for a in self._active.values() if a.session_id == work.session_id and a.steerable),
            None,
        )
        if active is None or active.runtime is not runtime:
            return False
        store, state = runtime.state.sessions, runtime.state
        with state.transaction():
            text, files = self._compose(runtime, work)
            message_id = store.add_user_message(
                session_id=work.session_id or "",
                content=work.content or "",
                input_value=work.input_value,
                text=text,
                file_ids=work.file_ids,
                status=STEERED,
                run_id=active.run_id,
            )
            if work.callback_url is not None:
                store.add_callback(
                    run_id=active.run_id, message_id=message_id, url=work.callback_url
                )
        # After the message is stored: a run that has not listed its files yet
        # finds these there, and one that has already is given them here.
        if active.workdir is not None:
            state.files.mount(files, active.workdir)
        active.steered[active.control.send_message(text)] = message_id
        ticket.run_id, ticket.message_id = active.run_id, message_id
        ticket.session_id, ticket.steered = work.session_id, True
        return True

    @staticmethod
    def _compose(runtime: HarnessRuntime, work: Work) -> tuple[str, dict[str, str]]:
        """The task text of ``work`` and where the files it names will be."""
        store = runtime.state.sessions
        if work.session_id is None:
            files = runtime.state.files.paths(work.file_ids, taken={})
        else:
            ids = work.file_ids
            if not store.has_messages(work.session_id):
                # The first message also introduces the session's own files.
                ids = [*store.get(work.session_id)["file_ids"], *ids]
            files = store.add_mounts(work.session_id, list(dict.fromkeys(ids)))
        return io_contract.task_text(work.content, work.input_value, list(files.values())), files

    def _shares_folder(
        self, runtime: HarnessRuntime, session_id: str | None, files: Any, attachments: Any
    ) -> bool:
        """Whether a run uses the harness folder itself as its working directory:
        a plain one-shot run, with nothing that has to be put beside it."""
        return not (
            self._isolate_runs
            or session_id
            or files
            or attachments
            or runtime.state.data.any_within_reach()
        )

    def _has_room(self, runtime: HarnessRuntime, shared: bool) -> bool:
        if len(self._active) >= self.capacity:
            return False
        return not (
            shared
            and self._serialize_shared
            and any(a.shared and a.runtime is runtime for a in self._active.values())
        )

    # -- starting work ----------------------------------------------------- #

    def _dispatch(self) -> None:
        """Start queued runs while there is room, one harness after another."""
        with self._lock:
            idle_harnesses = 0
            while (
                self._background_started
                and not self._closing
                and len(self._active) < self.capacity
                and self.runtimes
            ):
                runtimes = list(self.runtimes.values())
                if idle_harnesses >= len(runtimes):
                    return
                self._turn = (self._turn + 1) % len(runtimes)
                runtime = runtimes[self._turn]
                started = False
                for row in runtime.state.sessions.next_queued(limit=20):
                    request = json.loads(row["request"] or "{}")
                    shared = self._shares_folder(
                        runtime, row["session_id"], request["files"], request["attachments"]
                    )
                    if self._has_room(runtime, shared):
                        self._start(runtime, row["run_id"])
                        started = True
                        break
                idle_harnesses = 0 if started else idle_harnesses + 1

    def _start(self, runtime: HarnessRuntime, run_id: str) -> None:
        from hiveloom.runtime.loop.control import RunControl

        started_at = iso(now())
        runtime.state.sessions.start_run(run_id, started_at=started_at)
        row = runtime.state.sessions.run(run_id)
        if row is None:  # pragma: no cover - the row was just written
            return
        request = json.loads(row["request"])
        active = _Active(
            runtime=runtime,
            run_id=run_id,
            session_id=row["session_id"],
            control=RunControl(),
            shared=self._shares_folder(
                runtime, row["session_id"], request["files"], request["attachments"]
            ),
        )
        self._active[run_id] = active
        threading.Thread(
            target=self._work,
            args=(active, dict(row), request),
            name=f"hiveloom-{run_id}",
            daemon=True,
        ).start()

    # -- doing the work ---------------------------------------------------- #

    def _work(self, active: _Active, row: dict[str, Any], request: dict[str, Any]) -> None:
        began = time.monotonic()
        ticket, on_answer = self._tickets.get(active.run_id, (None, None))
        error: ApiError | None = None
        done = _Done(payload={})
        try:
            done = self._execute(active, row, request, ticket.push if ticket else None)
        except ApiError as exc:
            error = exc
        except SpecError as exc:
            error = ApiError(500, "harness_error", str(exc))
        except Exception as exc:  # noqa: BLE001 - one run must not take the server down
            log.exception("run %s failed", active.run_id)
            error = ApiError(500, "run_failed", f"{type(exc).__name__}: {exc}")
        if error is not None:
            done = _Done(payload=_failed(active.run_id, error.message, error.code))
        done.payload["duration_ms"] = int((time.monotonic() - began) * 1000)
        if active.session_id is not None:
            done.payload = _as_message(done.payload, row, reply=error is None)
        answer = Answer(done.payload, error)
        try:
            self._finish(active, row, done)
        except Exception:  # noqa: BLE001 - e.g. a full disk: the caller still gets its answer
            log.exception("could not record run %s", active.run_id)
        if on_answer is not None:
            try:
                on_answer(answer)
            except Exception:  # noqa: BLE001
                log.exception("could not settle the request of run %s", active.run_id)
        try:
            self._release(active)
        finally:
            if ticket is not None:
                ticket.finish(answer)

    def _execute(
        self,
        active: _Active,
        row: dict[str, Any],
        request: dict[str, Any],
        on_event: Callable[[Any], None] | None,
    ) -> _Done:
        from hiveloom.runtime import runner

        runtime, run_id = active.runtime, active.run_id
        store, session_id = runtime.state.sessions, active.session_id
        loaded = runtime.current()
        history: list[dict[str, Any]] = []
        context: dict[str, Any] = {}
        if request["input"] is not None:
            context["input"] = request["input"]
        if session_id is not None:
            session = store.get(session_id)
            history = store.thread(session_id, run_id=run_id)
            context.update(
                session_id=session_id,
                external_id=session["external_id"],
                metadata=session["metadata"],
            )
        text = request["text"]
        if request["conversation"] is not None:
            *history, last = request["conversation"]
            text = last["content"]
        kwargs: dict[str, Any] = (
            {"conversation": [*history, {"role": "user", "content": text}]}
            if history
            # Literal, always: a caller's text that happens to name a file
            # must never read that file off the server.
            else {"input_value": text, "literal_input": True}
        )
        # A message in words, to a harness that takes fields: the run fills them in.
        kwargs["fill_input"] = session_id is not None and request["input"] is None
        # Rows queued by an earlier version have neither key.
        kwargs["expect"] = request.get("expect") or io_contract.EXPECT_RESULT
        if request.get("peers") is not None:
            kwargs["hand_back_to"] = [Peer(*peer) for peer in request["peers"]]
        if self._execution_mode is not None:
            kwargs["execution_mode"] = self._execution_mode
        if runtime.trace_override is not None:
            kwargs["trace_dir"] = runtime.trace_override

        with self._workdir(active, loaded, request) as folder:
            case_input = io_contract.conversation_task(history, text)
            if folder is not None:
                kwargs["workdir"] = folder.path
                if folder.files or request["attachments"]:
                    context["files"] = folder.files
                    if folder.fetched:
                        context["file_sources"] = folder.fetched
                    # Nothing can replay this run later without its files.
                    case_input = ""
            result = runner.run_harness(
                loaded.base,
                provider=self.new_provider(),
                run_id=run_id,
                control=active.control,
                on_event=on_event,
                context=context,
                case_input=case_input,
                private_paths=self._private_paths(),
                **kwargs,
            )
            payload = runner.run_result_payload(result)
            if folder is not None and session_id is not None and payload["ok"]:
                note = folder.save(store.workspace(session_id))
                if note:
                    payload["warnings"] = [*payload["warnings"], note]
        envelope = payload.get("execution") or {}
        payload["version_hash"] = envelope.get("behavior_hash") or loaded.version_hash
        payload["parsed_output"] = (
            io_contract.parse_output(payload["output"])
            if payload["kind"] == io_contract.RESULT
            and io_contract.output_schema(loaded.spec, loaded.base) is not None
            else None
        )
        return _Done(payload, trace_path=str(payload.get("trace_path") or ""), case=case_input)

    def new_provider(self) -> Any | None:
        """The embedding process's model provider, or ``None`` for the spec's."""
        return self._provider_factory() if self._provider_factory else None

    def _private_paths(self) -> list[Path]:
        """Every served harness's private state and the project's, hidden from
        every run: one harness's tools must not read another's sessions, or its
        own store."""
        with self._lock:
            runtimes = list(self.runtimes.values())
        paths = [] if self.shared is None else [self.shared.root]
        for runtime in runtimes:
            base = runtime.loaded.base
            paths += [runtime.state.root, base / ".hiveloom", *env_files(base)]
        return paths

    @contextlib.contextmanager
    def _workdir(
        self, active: _Active, loaded: LoadedHarness, request: dict[str, Any]
    ) -> Iterator[_Workdir | None]:
        """A private working directory for one run, or ``None`` to use the
        harness folder itself (a plain one-shot run on a developer's machine)."""
        if active.shared:
            yield None
            return
        state, session_id = active.runtime.state, active.session_id
        path = Path(tempfile.mkdtemp(prefix=f"hl_{active.run_id}_")).resolve()
        try:
            folder = _Workdir(path)
            folder.seed(loaded.base, loaded.spec)
            if session_id is not None:
                folder.restore(state.sessions.workspace(session_id))
            folder.attach(request["attachments"])
            state.data.mount(path)
            active.workdir = path  # before listing the files; see `_steer`
            files = (
                request["files"]
                if session_id is None
                else state.sessions.session_files(session_id, run_id=active.run_id)
            )
            folder.files = state.files.mount(
                files, path, required=request["files"], fetched=folder.fetched
            )
            yield folder
        finally:
            active.workdir = None
            _remove_tree(path)

    # -- after the work ---------------------------------------------------- #

    def _finish(self, active: _Active, row: dict[str, Any], done: _Done) -> None:
        payload, runtime, run_id = done.payload, active.runtime, active.run_id
        store, finished_at = runtime.state.sessions, iso(now())
        with self._lock, runtime.state.transaction():
            # From here on a new message cannot join this run. Anything steered
            # into it that it never read becomes a turn of its own.
            active.steerable = False
            unread = [
                active.steered[message["id"]]
                for message in active.control.pending_messages()
                if message["id"] in active.steered
            ]
            for message_id in unread:
                self._requeue(runtime, message_id, row)
            store.finish_run(
                run_id,
                status=payload["status"],
                result=payload,
                finished_at=finished_at,
                version_hash=payload.get("version_hash", ""),
                trace_path=done.trace_path,
                case_input=done.case,
                reply=payload.get("reply"),
            )
            for waiting in store.waiting_callbacks(run_id):
                body = {
                    "type": "message.completed" if active.session_id else "run.completed",
                    "event_id": waiting["event_id"],
                    "created_at": finished_at,
                    "harness": runtime.slug,
                    **(message_payload if active.session_id else run_payload)(payload),
                }
                if waiting["message_id"]:
                    body["message_id"] = waiting["message_id"]
                store.release_callback(waiting["event_id"], dumps(body))
            if payload["status"] == HANDED_BACK and active.session_id is not None:
                if store.drop_given_back(active.session_id, run_id):
                    row = {**row, "session_id": None, "message_id": None}
        self._report(active, row, done, finished_at)
        with self._wake:
            self._wake.notify_all()

    def _requeue(self, runtime: HarnessRuntime, message_id: str, row: dict[str, Any]) -> None:
        from hiveloom.runtime import runner

        store = runtime.state.sessions
        message, run_id = store.message(message_id), runner.new_run_id()
        store.move_message(message_id, run_id=run_id)
        store.move_callback(message_id, run_id=run_id)
        work = Work(
            mode="async",
            trigger=row["trigger"],
            input_value=None if message["input"] is None else json.loads(message["input"]),
            expect=json.loads(row["request"]).get("expect") or io_contract.EXPECT_RESULT,
        )
        store.add_run(
            run_id=run_id,
            request=work.request(message["text"], {}),
            mode="async",
            trigger=row["trigger"],
            session_id=message["session_id"],
            message_id=message_id,
        )

    def _report(
        self, active: _Active, row: dict[str, Any], done: _Done, finished_at: str
    ) -> None:
        if self._on_run_finished is None:
            return
        record = RunRecord(
            slug=active.runtime.slug,
            run_id=active.run_id,
            session_id=row["session_id"],
            message_id=row["message_id"],
            version_hash=done.payload.get("version_hash", ""),
            trigger=row["trigger"],
            result=done.payload,
            trace_path=done.trace_path,
            started_at=row["started_at"],
            finished_at=finished_at,
            duration_ms=done.payload["duration_ms"],
        )
        try:
            self._on_run_finished(record)
        except Exception:  # noqa: BLE001 - reporting must never cost the caller its answer
            log.exception("on_run_finished failed for run %s", active.run_id)

    def _release(self, active: _Active) -> None:
        runtime = active.runtime
        with self._lock:
            self._active.pop(active.run_id, None)
            self._tickets.pop(active.run_id, None)
            still_used = any(a.runtime is runtime for a in self._active.values())
            retired = self._closing or self.runtimes.get(runtime.slug) is not runtime
        try:
            if active.session_id in runtime.state.sessions.deleting():
                self._erase(runtime, active.session_id or "")
        except Exception:  # noqa: BLE001 - retried when the server next starts
            log.exception("could not erase session %s", active.session_id)
        if retired and not still_used:
            runtime.state.close()
            return
        self._dispatch()

    # -- sessions ---------------------------------------------------------- #

    def delete_session(self, runtime: HarnessRuntime, session_id: str) -> bool:
        """Erase a session. False when a running turn has to stop first."""
        store = runtime.state.sessions
        with self._lock:
            store.get(session_id)
            queued = [
                run_id for run_id in store.queued_run_ids(session_id) if run_id in self._tickets
            ]
            store.mark_deleting(session_id)
            for run_id in queued:
                ticket, on_answer = self._tickets.pop(run_id)
                error = ApiError(404, "session_not_found", "the session was deleted")
                answer = Answer(_failed(run_id, error.message, error.code), error)
                if on_answer is not None:
                    on_answer(answer)
                ticket.finish(answer)
            active = next((a for a in self._active.values() if a.session_id == session_id), None)
            if active is not None:
                active.control.request_stop("the session was deleted")
                return False
        self._erase(runtime, session_id)
        return True

    def _erase(self, runtime: HarnessRuntime, session_id: str) -> None:
        from hiveloom.serve.erase import erase_runs

        runs = runtime.state.sessions.erase(session_id)
        erase_runs(runtime.loaded.base, runtime.loaded.trace_dir, runs)

    # -- start-up and background ------------------------------------------- #

    def _recover(self, runtime: HarnessRuntime) -> None:
        """Settle what a previous process left behind."""
        store = runtime.state.sessions
        store.drop_unsettled_keys()
        for row in store.interrupted_runs():
            payload = _failed(
                row["run_id"], "the server stopped while this run was in progress", "interrupted"
            )
            if row["session_id"] is not None:
                payload = _as_message(payload, dict(row), reply=False)
            stub = _Active(runtime, row["run_id"], row["session_id"], _NoControl(), shared=False)
            payload["duration_ms"] = 0
            journal = runtime.loaded.trace_dir / f"{row['run_id']}.jsonl"
            self._finish(
                stub,
                dict(row),
                _Done(payload, trace_path=str(journal) if journal.is_file() else ""),
            )
        for session_id in store.deleting():
            self._erase(runtime, session_id)
        runtime.state.purge_expired()

    def _keep_house(self) -> None:
        """Deliver due webhooks, and purge what expired, until the server closes."""
        next_purge = time.time() + _HOUSEKEEPING_SECONDS
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="hiveloom-webhook") as pool:
            while not self._closing:
                with self._lock:
                    runtimes = list(self.runtimes.values())
                due = []
                with contextlib.suppress(Exception):  # a harness removed meanwhile
                    due = [
                        (runtime, row)
                        for runtime in runtimes
                        for row in runtime.state.sessions.due_callbacks(limit=20)
                    ]
                list(pool.map(lambda item: self._deliver(*item), due))
                if time.time() >= next_purge:
                    next_purge = time.time() + _HOUSEKEEPING_SECONDS
                    for state in (*(r.state for r in runtimes), self.shared):
                        if state is not None:
                            with contextlib.suppress(Exception):
                                state.purge_expired()
                with self._wake:
                    if self._closing:
                        return
                    self._wake.wait(timeout=self._idle_for(runtimes, next_purge))

    def _idle_for(self, runtimes: list[HarnessRuntime], next_purge: float) -> float:
        moments = [next_purge]
        with contextlib.suppress(Exception):
            moments += [
                at
                for runtime in runtimes
                if (at := runtime.state.sessions.next_callback_at()) is not None
            ]
        return max(0.05, min(moments) - time.time())

    def _deliver(self, runtime: HarnessRuntime, row: Any) -> None:
        delivered, error = webhooks.deliver(
            row["url"],
            row["body"].encode(),
            secret=self.webhook_secret or "",
            event_id=row["event_id"],
            public_only=self.managed,
        )
        left = webhooks.RETRY_DELAYS[row["attempts"] :]
        with contextlib.suppress(Exception):  # the harness was removed meanwhile
            runtime.state.sessions.record_delivery(
                row["event_id"],
                delivered=delivered,
                error=error,
                retry_in=left[0] if left and not delivered else None,
            )


class _NoControl:
    """Stands in for the control channel of a run that is already over."""

    @staticmethod
    def pending_messages() -> list[dict[str, str]]:
        return []


@dataclass
class _Done:
    """What a run left behind for the store and for the caller."""

    payload: dict[str, Any]
    trace_path: str = ""
    #: Text a future eval can replay this run from; "" when nothing can.
    case: str | None = None


def _failed(run_id: str, reason: str, kind: str) -> dict[str, Any]:
    """The result of a run that ended before the harness could report one."""
    return {
        "ok": False,
        "run_id": run_id,
        "status": "error",
        "kind": None,
        "hand_back": None,
        "input": None,
        "missing": [],
        "output": "",
        "parsed_output": None,
        "artifacts": [],
        "reason": reason,
        "failure_kind": kind,
        "turns": 0,
        "cost_usd": 0.0,
        "cost_source": "none",
        "usage": dict.fromkeys(
            ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"), 0
        ),
        "warnings": [],
        "version_hash": "",
    }


def _as_message(payload: dict[str, Any], row: dict[str, Any], *, reply: bool) -> dict[str, Any]:
    """A run's result as the answer to a message.

    ``reply`` is set only when the run succeeded, so a caller that forwards it
    never forwards an answer the harness itself rejected; the raw text stays in
    ``output``. ``kind`` says whether it is a checked result or plain words.
    """
    return {
        "ok": payload["ok"],
        "session_id": row["session_id"],
        "message_id": row["message_id"],
        "reply": {
            "role": "assistant",
            "content": payload["output"],
            "parsed_output": payload["parsed_output"],
            "artifacts": payload["artifacts"],
        }
        if reply and payload["ok"]
        else None,
        **payload,
    }


#: What a message's answer carries; ``GET /runs/{run_id}`` has the rest.
_MESSAGE_FIELDS = (
    "ok",
    "session_id",
    "message_id",
    "run_id",
    "status",
    "kind",
    "reply",
    "input",
    "missing",
    "output",
    "reason",
    "failure_kind",
    "turns",
    "cost_usd",
    "cost_source",
    "usage",
    "duration_ms",
    "version_hash",
    "warnings",
)


def message_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """A session turn's result as the caller of ``messages`` sees it."""
    return {key: payload[key] for key in _MESSAGE_FIELDS if key in payload}


def run_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """A run's full result, without the paths of the machine that produced it."""
    public = {key: value for key, value in payload.items() if key != "trace_path"}
    if isinstance(public.get("execution"), dict):
        public["execution"] = {
            key: value for key, value in public["execution"].items() if key != "trace_path"
        }
    return public


class _Workdir:
    """The working directory of one isolated run.

    It starts as a copy of the harness folder's own files (the ones ``package``
    ships), so a relative path means the same thing whether or not the run is
    isolated.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.files: list[str] = []
        #: The files that came from a bucket, and which version each one was.
        self.fetched: list[dict[str, Any]] = []
        self._seeded: dict[str, tuple[int, int]] = {}

    def seed(self, base: Path, spec: HarnessSpec) -> None:
        trace_dir = trace_dir_relative_to(base, spec.logging.trace_dir)
        for folder, names, files in os.walk(base):
            here = Path(folder).relative_to(base)
            names[:] = [
                name for name in names if not is_sensitive_path(here / name, trace_dir=trace_dir)
            ]
            for name in files:
                relative = here / name
                source = base / relative
                if source.is_symlink() or is_sensitive_path(relative, trace_dir=trace_dir):
                    continue
                self._put(source, relative)
                info = (self.path / relative).stat()
                self._seeded[relative.as_posix()] = (info.st_size, info.st_mtime_ns)

    def restore(self, workspace: Path) -> None:
        """Bring back what this session's earlier turns left behind."""
        for source, relative in _files_in(workspace):
            self._put(source, relative)

    def attach(self, attachments: list[list[str]]) -> None:
        from hiveloom.tools.builtin import safe_path
        from hiveloom.tools.registry import ToolError

        for name, encoded in attachments:
            try:
                target = safe_path(self.path, name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(base64.b64decode(encoded))
            except (ToolError, OSError) as exc:
                raise ApiError(
                    400, "invalid_attachment", f"invalid attachment path: {exc}"
                ) from exc

    def save(self, workspace: Path) -> str:
        """Keep what the run created or changed. Returns a warning, or ``""``."""
        kept = []
        for source, relative in _files_in(self.path):
            if relative.parts[0] in _MOUNTED or is_sensitive_path(relative):
                continue
            info = source.stat()
            if self._seeded.get(relative.as_posix()) != (info.st_size, info.st_mtime_ns):
                kept.append((source, relative, info.st_size))
        if sum(size for _source, _relative, size in kept) > MAX_WORKSPACE_BYTES:
            return (
                "the files this turn wrote exceed the session workspace limit of "
                f"{MAX_WORKSPACE_BYTES // (1024 * 1024)} MB and were not kept"
            )
        fresh = workspace.with_name(f"{workspace.name}.new")
        shutil.rmtree(fresh, ignore_errors=True)
        fresh.mkdir(parents=True)
        for source, relative, _size in kept:
            (fresh / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, fresh / relative)
        shutil.rmtree(workspace, ignore_errors=True)
        fresh.rename(workspace)
        return ""

    def _put(self, source: Path, relative: Path) -> None:
        target = self.path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _remove_tree(path: Path) -> None:
    """Delete a working directory, including folders a tool made read-only."""

    def retry(function: Callable[..., Any], target: str, _error: Any) -> None:
        with contextlib.suppress(OSError):
            os.chmod(os.path.dirname(target), 0o700)
            os.chmod(target, 0o700)
            function(target)

    shutil.rmtree(path, onerror=retry)


def _files_in(root: Path) -> Iterator[tuple[Path, Path]]:
    """Regular files under ``root``; links are never followed or copied."""
    for folder, _names, files in os.walk(root):
        for name in files:
            source = Path(folder) / name
            if source.is_file() and not source.is_symlink():
                yield source, source.relative_to(root)


__all__ = [
    "Answer",
    "Engine",
    "HarnessRuntime",
    "RunRecord",
    "Ticket",
    "Work",
]
