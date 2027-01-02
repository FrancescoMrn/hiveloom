"""What ``hiveloom serve`` remembers: sessions, queued work, files and data.

Everything for one harness lives under one state directory (by default
``<harness>/.hiveloom/serve``, which packaging, the file tools and the process
sandbox already treat as private)::

    sessions.db          sessions, messages, runs (the work queue),
                         idempotency keys, webhook deliveries, file and
                         collection metadata
    files/<file_id>      uploaded bytes
    data/<name>.db       one collection as an indexed SQLite table ``records``
    data/<name>.jsonl    the same records, one JSON object per line
    workspaces/<ses_id>/ files a session's runs left behind for its next turn

SQLite, one connection per store guarded by a lock: a single server process
owns a state directory (:class:`StateLock`), so there is no second writer.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from hiveloom.errors import SpecError
from hiveloom.serve import buckets
from hiveloom.serve.errors import ApiError

#: How long an ``Idempotency-Key`` is remembered, and how long the result of a
#: one-shot run stays readable at ``GET /runs/{id}`` before only its journal is.
RESULT_WINDOW = timedelta(hours=24)

#: Statuses of work that has not produced a result yet.
QUEUED, RUNNING, STEERED = "queued", "running", "steered"
UNFINISHED = (QUEUED, RUNNING, STEERED)

_COLLECTION_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}\Z")
_MAX_COLUMNS = 500

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL UNIQUE,
    external_id TEXT,
    metadata TEXT NOT NULL,
    file_ids TEXT NOT NULL,
    mounts TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleting INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS sessions_external ON sessions (external_id);
CREATE TABLE IF NOT EXISTS messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    input TEXT,
    text TEXT NOT NULL,
    file_ids TEXT NOT NULL,
    status TEXT NOT NULL,
    run_id TEXT,
    reply_to TEXT,
    parsed_output TEXT,
    artifacts TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_session ON messages (session_id, seq);
CREATE INDEX IF NOT EXISTS messages_run ON messages (run_id);
CREATE TABLE IF NOT EXISTS runs (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL UNIQUE,
    session_id TEXT,
    message_id TEXT,
    status TEXT NOT NULL,
    mode TEXT NOT NULL,
    trigger TEXT NOT NULL,
    request TEXT,
    case_input TEXT,
    result TEXT,
    version_hash TEXT,
    trace_path TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS runs_status ON runs (status, seq);
CREATE INDEX IF NOT EXISTS runs_session ON runs (session_id, seq);
CREATE TABLE IF NOT EXISTS idempotency (
    route TEXT NOT NULL,
    key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    http_status INTEGER,
    response TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (route, key)
);
CREATE TABLE IF NOT EXISTS callbacks (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    message_id TEXT,
    url TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_at REAL NOT NULL,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS callbacks_due ON callbacks (status, next_at);
CREATE TABLE IF NOT EXISTS files (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT
);
CREATE TABLE IF NOT EXISTS collections (
    name TEXT PRIMARY KEY,
    primary_key TEXT,
    count INTEGER NOT NULL,
    fields TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def now() -> datetime:
    return datetime.now(UTC)


def iso(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    """An unguessable id that sorts by creation time."""
    return f"{prefix}_{int(time.time() * 1000):011x}{secrets.token_hex(8)}"


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _loads(value: str | None) -> Any:
    return None if value is None else json.loads(value)


def _tree_bytes(root: Path) -> int:
    total = 0
    for folder, _dirs, names in os.walk(root):
        for name in names:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(folder, name)).st_size
    return total


class StateLock:
    """Exclusive ownership of a state directory by one server process.

    A second server on the same directory would treat the first one's running
    work as interrupted, so it is refused with a way out instead.
    """

    def __init__(self, directory: Path) -> None:
        self._path = directory / "server.lock"
        self._handle: Any = None

    def acquire(self) -> None:
        try:
            import fcntl
        except ImportError:  # pragma: no cover - Windows has no flock
            return
        handle = self._path.open("a+")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise SpecError(
                f"another `hiveloom serve` or `ask` is already using {self._path.parent}; "
                "stop it, or give this one its own --state-dir (a running server takes the "
                "same requests at POST /v1/messages)"
            ) from exc
        self._handle = handle

    def release(self) -> None:
        if self._handle is not None:
            self._handle.close()  # closing the descriptor drops the lock
            self._handle = None


class HarnessState:
    """The state directory of one harness: opens it, locks it, owns its stores."""

    def __init__(self, directory: str | Path) -> None:
        self.root = Path(directory)
        self.root.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):  # e.g. a mounted volume with fixed modes
            self.root.chmod(0o700)
        self._lock_file = StateLock(self.root)
        self._lock_file.acquire()
        try:
            self._mutex = threading.RLock()
            self._db = sqlite3.connect(
                self.root / "sessions.db", check_same_thread=False, isolation_level=None
            )
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            # Deleting a session is how a tenant's data is erased: the pages
            # must not keep it.
            self._db.execute("PRAGMA secure_delete=ON")
            self._db.executescript(_SCHEMA)
        except BaseException as exc:
            self._lock_file.release()
            if isinstance(exc, sqlite3.DatabaseError):
                raise SpecError(
                    f"cannot open the server state in {self.root / 'sessions.db'}: {exc}"
                ) from exc
            raise
        self.sessions = SessionStore(self)
        self.files = FileStore(self)
        self.data = DataStore(self)

    def share(self, project: HarnessState) -> None:
        """Give this harness the files and data of its project, to read."""
        self.files.shared, self.data.shared = project.files, project.data

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._mutex:
            nested = self._db.in_transaction
            if not nested:
                self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                if not nested:
                    self._db.execute("ROLLBACK")
                raise
            if not nested:
                self._db.execute("COMMIT")

    def rows(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._mutex:
            return self._db.execute(sql, tuple(params)).fetchall()

    def row(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        with self._mutex:
            return self._db.execute(sql, tuple(params)).fetchone()

    def usage(self) -> dict[str, Any]:
        """What this harness stores: how much, how many, and which collections."""
        workspaces = _tree_bytes(self.root / "workspaces")
        database = sum(
            path.stat().st_size for path in self.root.glob("sessions.db*") if path.is_file()
        )
        return {
            "files": self.files.count(),
            "files_bytes": _tree_bytes(self.files.root),
            "collections": self.data.list(),
            "data_bytes": _tree_bytes(self.data.root),
            "sessions_bytes": workspaces + database,
        }

    def purge_expired(self) -> None:
        """Drop expired files, old idempotency keys and old one-shot results."""
        cutoff = iso(now() - RESULT_WINDOW)
        with self.transaction() as db:
            db.execute(
                "DELETE FROM idempotency WHERE created_at < ? AND response IS NOT NULL", (cutoff,)
            )
            db.execute(
                "DELETE FROM callbacks WHERE status IN ('delivered', 'failed') "
                "AND created_at < ?",
                (cutoff,),
            )
            db.execute(
                "DELETE FROM runs WHERE session_id IS NULL AND finished_at < ? AND run_id NOT IN "
                "(SELECT run_id FROM callbacks WHERE status = 'pending')",
                (cutoff,),
            )
        self.files.purge_expired()

    def close(self) -> None:
        with self._mutex:
            self._db.close()
        self._lock_file.release()


class SessionStore:
    """Sessions, their messages, and every run as a row of the work queue."""

    def __init__(self, state: HarnessState) -> None:
        self._state = state
        self._workspaces = state.root / "workspaces"

    # -- sessions ---------------------------------------------------------- #

    def create(
        self, *, external_id: str | None, metadata: dict[str, Any], file_ids: list[str]
    ) -> dict[str, Any]:
        session_id, created = new_id("ses"), iso(now())
        with self._state.transaction() as db:
            db.execute(
                "INSERT INTO sessions (session_id, external_id, metadata, file_ids, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, external_id, dumps(metadata), dumps(file_ids), created, created),
            )
        return self.get(session_id)

    def get(self, session_id: str) -> dict[str, Any]:
        row = self._state.row(
            "SELECT * FROM sessions WHERE session_id = ? AND deleting = 0", (session_id,)
        )
        if row is None:
            raise ApiError(404, "session_not_found", f"no session with id {session_id!r}")
        return self._session(row)

    def _session(self, row: sqlite3.Row) -> dict[str, Any]:
        busy = self._state.row(
            "SELECT 1 FROM runs WHERE session_id = ? AND status IN ('queued', 'running') LIMIT 1",
            (row["session_id"],),
        )
        return {
            "session_id": row["session_id"],
            "external_id": row["external_id"],
            "metadata": _loads(row["metadata"]),
            "file_ids": _loads(row["file_ids"]),
            "busy": busy is not None,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list(
        self, *, external_id: str | None, limit: int, after: str | None
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Newest first, with the cursor of the next page."""
        where, params = ["deleting = 0"], []
        if external_id is not None:
            where.append("external_id = ?")
            params.append(external_id)
        if after is not None:
            where.append("seq < (SELECT seq FROM sessions WHERE session_id = ?)")
            params.append(after)
        rows = self._state.rows(
            f"SELECT * FROM sessions WHERE {' AND '.join(where)} ORDER BY seq DESC LIMIT ?",
            [*params, limit + 1],
        )
        page = [self._session(row) for row in rows[:limit]]
        return page, page[-1]["session_id"] if len(rows) > limit else None

    def mark_deleting(self, session_id: str) -> None:
        """Hide a session now; its running turn is stopped, then it is erased."""
        with self._state.transaction() as db:
            db.execute("UPDATE sessions SET deleting = 1 WHERE session_id = ?", (session_id,))
            db.execute(
                "DELETE FROM runs WHERE session_id = ? AND status = 'queued'", (session_id,)
            )

    def deleting(self) -> list[str]:
        rows = self._state.rows("SELECT session_id FROM sessions WHERE deleting = 1")
        return [row["session_id"] for row in rows]

    def erase(self, session_id: str) -> list[dict[str, Any]]:
        """Delete everything stored for a session; returns its runs' journals."""
        runs = [
            {"run_id": row["run_id"], "trace_path": row["trace_path"]}
            for row in self._state.rows(
                "SELECT run_id, trace_path FROM runs WHERE session_id = ?", (session_id,)
            )
        ]
        with self._state.transaction() as db:
            db.execute(
                "DELETE FROM callbacks WHERE run_id IN "
                "(SELECT run_id FROM runs WHERE session_id = ?)",
                (session_id,),
            )
            db.execute(
                "DELETE FROM idempotency WHERE route LIKE ? OR response LIKE ?",
                (f"%/{session_id}/%", f"%{session_id}%"),
            )
            for table in ("messages", "runs", "sessions"):
                db.execute(f"DELETE FROM {table} WHERE session_id = ?", (session_id,))
        shutil.rmtree(self.workspace(session_id), ignore_errors=True)
        return runs

    def workspace(self, session_id: str) -> Path:
        return self._workspaces / session_id

    # -- messages ---------------------------------------------------------- #

    def add_user_message(
        self,
        *,
        session_id: str,
        content: str,
        input_value: Any,
        text: str,
        file_ids: list[str],
        status: str,
        run_id: str,
    ) -> str:
        message_id, created = new_id("msg"), iso(now())
        with self._state.transaction() as db:
            db.execute(
                "INSERT INTO messages (message_id, session_id, role, content, input, text, "
                "file_ids, status, run_id, created_at) VALUES (?, ?, 'user', ?, ?, ?, ?, ?, ?, ?)",
                (
                    message_id,
                    session_id,
                    content,
                    None if input_value is None else dumps(input_value),
                    text,
                    dumps(file_ids),
                    status,
                    run_id,
                    created,
                ),
            )
            db.execute(
                "UPDATE sessions SET updated_at = ? WHERE session_id = ?", (created, session_id)
            )
        return message_id

    def message(self, message_id: str) -> sqlite3.Row:
        row = self._state.row("SELECT * FROM messages WHERE message_id = ?", (message_id,))
        if row is None:
            raise ApiError(404, "message_not_found", f"no message with id {message_id!r}")
        return row

    def move_message(self, message_id: str, *, run_id: str) -> None:
        """Give a steering message the run never read a turn of its own."""
        with self._state.transaction() as db:
            db.execute(
                "UPDATE messages SET status = 'queued', run_id = ? WHERE message_id = ?",
                (run_id, message_id),
            )

    def messages(
        self, session_id: str, *, limit: int, after: str | None
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Oldest first, with the cursor of the next page."""
        cursor = 0
        if after is not None:
            row = self._state.row(
                "SELECT seq FROM messages WHERE message_id = ? AND session_id = ?",
                (after, session_id),
            )
            if row is None:
                raise ApiError(404, "message_not_found", f"no message {after!r} in this session")
            cursor = row["seq"]
        rows = self._state.rows(
            "SELECT * FROM messages WHERE session_id = ? AND seq > ? ORDER BY seq LIMIT ?",
            (session_id, cursor, limit + 1),
        )
        page = [self._message(row) for row in rows[:limit]]
        return page, page[-1]["message_id"] if len(rows) > limit else None

    @staticmethod
    def _message(row: sqlite3.Row) -> dict[str, Any]:
        entry = {
            "message_id": row["message_id"],
            "role": row["role"],
            "content": row["content"],
            "status": row["status"],
            "run_id": row["run_id"],
            "created_at": row["created_at"],
        }
        if row["role"] == "user":
            entry["input"] = _loads(row["input"])
            entry["file_ids"] = _loads(row["file_ids"])
        else:
            entry["reply_to"] = row["reply_to"]
            entry["parsed_output"] = _loads(row["parsed_output"])
            entry["artifacts"] = _loads(row["artifacts"]) or []
        return entry

    def add_mounts(self, session_id: str, file_ids: list[str]) -> dict[str, str]:
        """Fix where each file appears in this session's working directory.

        Decided once, when a file is attached: the conversation names the path,
        so it must not move when another file is added or one expires.
        """
        with self._state.transaction() as db:
            row = db.execute(
                "SELECT mounts FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            mounts = self._state.files.paths(file_ids, taken=_loads(row["mounts"]))
            db.execute(
                "UPDATE sessions SET mounts = ? WHERE session_id = ?", (dumps(mounts), session_id)
            )
        return {file_id: mounts[file_id] for file_id in file_ids}

    def has_messages(self, session_id: str) -> bool:
        row = self._state.row("SELECT 1 FROM messages WHERE session_id = ? LIMIT 1", (session_id,))
        return row is not None

    def _seen_by(self, session_id: str, run_id: str) -> list[sqlite3.Row]:
        """The session's messages as turn ``run_id`` sees them, in turn order.

        Turns of a session run one after another, so everything finished came
        before this one. Order is by turn, not by arrival: a message queued
        while an earlier turn was running arrived before that turn's reply.
        """
        return self._state.rows(
            "SELECT m.* FROM messages AS m JOIN runs AS r ON r.run_id = m.run_id "
            "WHERE m.session_id = ? AND (m.run_id = ? OR r.status NOT IN ('queued', 'running')) "
            "ORDER BY r.seq, m.seq",
            (session_id, run_id),
        )

    def thread(self, session_id: str, *, run_id: str) -> list[dict[str, str]]:
        """The conversation turn ``run_id`` continues, as strictly alternating turns.

        Messages of one turn (the message plus what was steered into its run)
        are joined. A turn that ended without a verified answer keeps its user
        message, followed by a line saying so, because what the user said is
        still true. A turn a guardrail stopped is left out: replaying the text
        that tripped it would stop every later turn as well.
        """
        turns: dict[str, list[sqlite3.Row]] = {}
        for row in self._seen_by(session_id, run_id):
            if row["run_id"] != run_id:
                turns.setdefault(row["run_id"], []).append(row)
        thread: list[dict[str, str]] = []
        for rows in turns.values():
            asked = [row for row in rows if row["role"] == "user"]
            answer = next((row for row in rows if row["role"] == "assistant"), None)
            status = asked[0]["status"] if asked else ""
            if not asked or (answer is None and status == "guardrail_halt"):
                continue
            thread.append({"role": "user", "content": "\n\n".join(row["text"] for row in asked)})
            thread.append(
                {
                    "role": "assistant",
                    "content": answer["content"]
                    if answer is not None
                    else f"(No answer was sent to this message: the run ended as {status}.)",
                }
            )
        return thread

    def session_files(self, session_id: str, *, run_id: str) -> dict[str, str]:
        """``{file_id: path}`` of every file turn ``run_id`` can see: the
        session's own, then each message's."""
        session = self._state.row(
            "SELECT file_ids, mounts FROM sessions WHERE session_id = ?", (session_id,)
        )
        if session is None:
            return {}
        ids: list[str] = list(_loads(session["file_ids"]))
        for row in self._seen_by(session_id, run_id):
            ids.extend(_loads(row["file_ids"]))
        mounts = _loads(session["mounts"])
        return {file_id: mounts[file_id] for file_id in dict.fromkeys(ids) if file_id in mounts}

    # -- runs (the work queue) --------------------------------------------- #

    def add_run(
        self,
        *,
        run_id: str,
        request: dict[str, Any],
        mode: str,
        trigger: str,
        session_id: str | None = None,
        message_id: str | None = None,
    ) -> None:
        with self._state.transaction() as db:
            db.execute(
                "INSERT INTO runs (run_id, session_id, message_id, status, mode, trigger, "
                "request, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    session_id,
                    message_id,
                    QUEUED,
                    mode,
                    trigger,
                    dumps(request),
                    iso(now()),
                ),
            )

    def run(self, run_id: str) -> sqlite3.Row | None:
        return self._state.row("SELECT * FROM runs WHERE run_id = ?", (run_id,))

    def pending_count(self) -> int:
        row = self._state.row("SELECT COUNT(*) AS n FROM runs WHERE status = 'queued'")
        return int(row["n"]) if row is not None else 0

    def queued_run_ids(self, session_id: str) -> list[str]:
        rows = self._state.rows(
            "SELECT run_id FROM runs WHERE session_id = ? AND status = 'queued'", (session_id,)
        )
        return [row["run_id"] for row in rows]

    def session_busy(self, session_id: str) -> bool:
        return (
            self._state.row(
                "SELECT 1 FROM runs WHERE session_id = ? AND status IN ('queued', 'running') "
                "LIMIT 1",
                (session_id,),
            )
            is not None
        )

    def next_queued(self, *, limit: int) -> list[sqlite3.Row]:
        """Queued runs that may start now: one-shot runs, and the oldest queued
        turn of each session that has nothing running."""
        return self._state.rows(
            "SELECT * FROM runs AS r WHERE status = 'queued' AND (session_id IS NULL OR NOT EXISTS "
            "(SELECT 1 FROM runs AS o WHERE o.session_id = r.session_id AND o.seq != r.seq AND "
            "(o.status = 'running' OR (o.status = 'queued' AND o.seq < r.seq)))) "
            "ORDER BY seq LIMIT ?",
            (limit,),
        )

    def start_run(self, run_id: str, *, started_at: str) -> None:
        with self._state.transaction() as db:
            db.execute(
                "UPDATE runs SET status = 'running', started_at = ? WHERE run_id = ?",
                (started_at, run_id),
            )
            db.execute(
                "UPDATE messages SET status = 'running' WHERE run_id = ? AND status = 'queued'",
                (run_id,),
            )

    def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        result: dict[str, Any],
        finished_at: str,
        version_hash: str = "",
        trace_path: str = "",
        case_input: str | None = None,
        reply: dict[str, Any] | None = None,
    ) -> None:
        """Record a finished run: its messages, the assistant's reply, the result.

        The request is dropped with it. It can carry a whole attachment, and
        nothing reads it again.
        """
        with self._state.transaction() as db:
            row = db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                return
            db.execute(
                "UPDATE runs SET status = ?, result = ?, finished_at = ?, version_hash = ?, "
                "trace_path = ?, case_input = ?, request = NULL WHERE run_id = ?",
                (status, dumps(result), finished_at, version_hash, trace_path, case_input, run_id),
            )
            db.execute(
                "UPDATE messages SET status = ? WHERE run_id = ? AND role = 'user'",
                (status, run_id),
            )
            if row["session_id"] is None:
                return
            if reply is not None:
                db.execute(
                    "INSERT INTO messages (message_id, session_id, role, content, text, file_ids, "
                    "status, run_id, reply_to, parsed_output, artifacts, created_at) "
                    "VALUES (?, ?, 'assistant', ?, ?, '[]', ?, ?, ?, ?, ?, ?)",
                    (
                        new_id("msg"),
                        row["session_id"],
                        reply["content"],
                        reply["content"],
                        status,
                        run_id,
                        row["message_id"],
                        None
                        if reply.get("parsed_output") is None
                        else dumps(reply["parsed_output"]),
                        dumps(reply.get("artifacts") or []),
                        finished_at,
                    ),
                )
            db.execute(
                "UPDATE sessions SET updated_at = ? WHERE session_id = ?",
                (finished_at, row["session_id"]),
            )

    def drop_given_back(self, session_id: str, run_id: str) -> bool:
        """Forget a conversation whose only message was given back unanswered: it
        goes on, or starts, with another harness. The run itself stays."""
        with self._state.transaction() as db:
            others = db.execute(
                "SELECT 1 FROM runs WHERE session_id = ? AND run_id != ? LIMIT 1",
                (session_id, run_id),
            ).fetchone()
            if others is not None:
                return False
            row = db.execute("SELECT result FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            result = _loads(row["result"])
            for key in ("session_id", "message_id", "reply"):
                result.pop(key, None)
            db.execute(
                "UPDATE runs SET session_id = NULL, message_id = NULL, result = ? "
                "WHERE run_id = ?",
                (dumps(result), run_id),
            )
            for table in ("messages", "sessions"):
                db.execute(f"DELETE FROM {table} WHERE session_id = ?", (session_id,))
        shutil.rmtree(self.workspace(session_id), ignore_errors=True)
        return True

    def interrupted_runs(self) -> list[sqlite3.Row]:
        """Runs a previous process left running when it stopped."""
        return self._state.rows("SELECT * FROM runs WHERE status = 'running' ORDER BY seq")

    # -- idempotency ------------------------------------------------------- #

    def claim_key(self, route: str, key: str, fingerprint: str) -> tuple[int, Any] | None:
        """Reserve a key, or return the answer it already produced.

        Raises when the key belongs to a different request, or to one that is
        still being worked on.
        """
        with self._state.transaction() as db:
            db.execute(
                "DELETE FROM idempotency WHERE route = ? AND key = ? AND created_at < ? "
                "AND response IS NOT NULL",
                (route, key, iso(now() - RESULT_WINDOW)),
            )
            row = db.execute(
                "SELECT * FROM idempotency WHERE route = ? AND key = ?", (route, key)
            ).fetchone()
            if row is None:
                db.execute(
                    "INSERT INTO idempotency (route, key, fingerprint, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (route, key, fingerprint, iso(now())),
                )
                return None
        if row["fingerprint"] != fingerprint:
            raise ApiError(
                422,
                "idempotency_key_reused",
                "this Idempotency-Key was already used for a different request",
            )
        if row["response"] is None:
            raise ApiError(
                409,
                "idempotency_in_progress",
                "the first request with this Idempotency-Key is still running",
                retry_after=2,
            )
        return int(row["http_status"]), _loads(row["response"])

    def settle_key(self, route: str, key: str, answer: tuple[int, Any] | None) -> None:
        """Store the answer for a reserved key, or free the key when ``None``."""
        with self._state.transaction() as db:
            if answer is None:
                db.execute(
                    "DELETE FROM idempotency WHERE route = ? AND key = ? AND response IS NULL",
                    (route, key),
                )
            else:
                db.execute(
                    "UPDATE idempotency SET http_status = ?, response = ? "
                    "WHERE route = ? AND key = ?",
                    (answer[0], dumps(answer[1]), route, key),
                )

    def drop_unsettled_keys(self) -> None:
        with self._state.transaction() as db:
            db.execute("DELETE FROM idempotency WHERE response IS NULL")

    # -- webhook deliveries ------------------------------------------------ #

    def add_callback(self, *, run_id: str, message_id: str | None, url: str) -> None:
        """Remember to call ``url`` once ``run_id`` has a result."""
        with self._state.transaction() as db:
            db.execute(
                "INSERT INTO callbacks (event_id, run_id, message_id, url, body, status, next_at, "
                "created_at) VALUES (?, ?, ?, ?, '', 'waiting', 0, ?)",
                (new_id("evt"), run_id, message_id, url, iso(now())),
            )

    def waiting_callbacks(self, run_id: str) -> list[sqlite3.Row]:
        return self._state.rows(
            "SELECT * FROM callbacks WHERE run_id = ? AND status = 'waiting'", (run_id,)
        )

    def move_callback(self, message_id: str, *, run_id: str) -> None:
        with self._state.transaction() as db:
            db.execute(
                "UPDATE callbacks SET run_id = ? WHERE message_id = ? AND status = 'waiting'",
                (run_id, message_id),
            )

    def release_callback(self, event_id: str, body: str) -> None:
        """The result is in: deliver ``body`` now."""
        with self._state.transaction() as db:
            db.execute(
                "UPDATE callbacks SET status = 'pending', body = ?, next_at = ? "
                "WHERE event_id = ?",
                (body, time.time(), event_id),
            )

    def due_callbacks(self, *, limit: int) -> list[sqlite3.Row]:
        return self._state.rows(
            "SELECT * FROM callbacks WHERE status = 'pending' AND next_at <= ? "
            "ORDER BY next_at LIMIT ?",
            (time.time(), limit),
        )

    def next_callback_at(self) -> float | None:
        row = self._state.row("SELECT MIN(next_at) AS at FROM callbacks WHERE status = 'pending'")
        return row["at"] if row is not None else None

    def record_delivery(
        self, event_id: str, *, delivered: bool, error: str, retry_in: float | None
    ) -> None:
        status = "delivered" if delivered else ("pending" if retry_in is not None else "failed")
        with self._state.transaction() as db:
            db.execute(
                "UPDATE callbacks SET status = ?, attempts = attempts + 1, last_error = ?, "
                "next_at = ? WHERE event_id = ?",
                (status, error[:500], time.time() + (retry_in or 0), event_id),
            )

    def callback_state(self, run_id: str, message_id: str | None) -> dict[str, Any] | None:
        row = self._state.row(
            "SELECT status, attempts, last_error FROM callbacks WHERE run_id = ? "
            "AND message_id IS ? ORDER BY created_at DESC LIMIT 1",
            (run_id, message_id),
        )
        return dict(row) if row is not None else None


class RequestStore:
    """Requests to the project address (see :mod:`hiveloom.serve.router`): the
    answer of each for a day, and those no harness took until someone looked."""

    _KEPT_UNROUTED = 500

    def __init__(self, state: HarnessState) -> None:
        self._state = state
        with state.transaction() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS requests ("
                "seq INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL UNIQUE, "
                "status TEXT NOT NULL, session_id TEXT, content TEXT, route TEXT NOT NULL, "
                "answer TEXT, created_at TEXT NOT NULL, finished_at TEXT)"
            )
        for row in state.rows("SELECT request_id, route FROM requests WHERE answer IS NULL"):
            self.finish(
                row["request_id"],
                {
                    "ok": False,
                    "request_id": row["request_id"],
                    "status": "error",
                    "reason": "the server stopped while this request was in progress",
                    "failure_kind": "interrupted",
                    "route": _loads(row["route"]),
                },
            )

    def add(self) -> str:
        request_id = new_id("req")
        with self._state.transaction() as db:
            db.execute(
                "INSERT INTO requests (request_id, status, route, created_at) "
                "VALUES (?, 'running', '[]', ?)",
                (request_id, iso(now())),
            )
        return request_id

    def unfinished(self) -> int:
        row = self._state.row("SELECT COUNT(*) AS n FROM requests WHERE answer IS NULL")
        return int(row["n"]) if row is not None else 0

    def update(self, request_id: str, route: list[dict[str, Any]]) -> None:
        with self._state.transaction() as db:
            db.execute(
                "UPDATE requests SET route = ? WHERE request_id = ?", (dumps(route), request_id)
            )

    def keep(self, request_id: str, content: str) -> None:
        """Remember what a request asked for: only of one that nobody took."""
        with self._state.transaction() as db:
            db.execute(
                "UPDATE requests SET content = ? WHERE request_id = ?", (content, request_id)
            )

    def finish(self, request_id: str, answer: dict[str, Any]) -> None:
        with self._state.transaction() as db:
            db.execute(
                "UPDATE requests SET status = ?, session_id = ?, route = ?, answer = ?, "
                "finished_at = ? WHERE request_id = ?",
                (
                    answer["status"],
                    answer.get("session_id"),
                    dumps(answer["route"]),
                    dumps(answer),
                    iso(now()),
                    request_id,
                ),
            )
            db.execute(
                "DELETE FROM requests WHERE status != 'unrouted' AND finished_at < ?",
                (iso(now() - RESULT_WINDOW),),
            )
            db.execute(
                "DELETE FROM requests WHERE status = 'unrouted' AND seq NOT IN (SELECT seq "
                "FROM requests WHERE status = 'unrouted' ORDER BY seq DESC LIMIT ?)",
                (self._KEPT_UNROUTED,),
            )

    def get(self, request_id: str) -> dict[str, Any]:
        row = self._state.row("SELECT * FROM requests WHERE request_id = ?", (request_id,))
        if row is None:
            raise ApiError(404, "request_not_found", f"no request with id {request_id!r}")
        return self._request(row)

    @staticmethod
    def _request(row: sqlite3.Row) -> dict[str, Any]:
        answer = _loads(row["answer"]) or {
            "ok": True,
            "request_id": row["request_id"],
            "status": row["status"],
            "route": _loads(row["route"]),
        }
        return {
            **answer,
            **({"content": row["content"]} if row["content"] is not None else {}),
            "created_at": row["created_at"],
            "finished_at": row["finished_at"],
        }

    def list(
        self, *, status: str | None, limit: int, after: str | None
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Newest first, with the cursor of the next page."""
        where, params = ["1 = 1"], []
        if status is not None:
            where.append("status = ?")
            params.append(status)
        if after is not None:
            where.append("seq < (SELECT seq FROM requests WHERE request_id = ?)")
            params.append(after)
        rows = self._state.rows(
            f"SELECT * FROM requests WHERE {' AND '.join(where)} ORDER BY seq DESC LIMIT ?",
            [*params, limit + 1],
        )
        page = [self._request(row) for row in rows[:limit]]
        return page, page[-1]["request_id"] if len(rows) > limit else None

    def delete(self, request_id: str) -> None:
        self.get(request_id)
        with self._state.transaction() as db:
            db.execute("DELETE FROM requests WHERE request_id = ?", (request_id,))
            db.execute("DELETE FROM idempotency WHERE response LIKE ?", (f"%{request_id}%",))

    def forget_session(self, session_id: str) -> None:
        """Erasing a conversation erases the copy of its answers here."""
        with self._state.transaction() as db:
            db.execute("DELETE FROM requests WHERE session_id = ?", (session_id,))
            db.execute("DELETE FROM idempotency WHERE response LIKE ?", (f"%{session_id}%",))


class FileStore:
    """Uploaded files, addressed by ``fil_…``."""

    #: The project's own files, which every harness of it can be given.
    shared: FileStore | None = None
    #: On the project's own store: how to reach the buckets it connects.
    bucket_access: buckets.Access | None = None

    def __init__(self, state: HarnessState) -> None:
        self._state = state
        self.root = state.root / "files"
        self.root.mkdir(exist_ok=True)

    @staticmethod
    def clean_name(name: Any) -> str:
        """The base name of a caller's file name: never a path, never hidden."""
        if not isinstance(name, str):
            raise ApiError(400, "invalid_file", '"name" must be a string')
        base = re.split(r"[/\\]", name.strip())[-1]
        base = "".join(char for char in base if char.isprintable()).strip().lstrip(".")
        if not base:
            raise ApiError(400, "invalid_file", f"{name!r} is not a usable file name")
        stem, dot, suffix = base.rpartition(".")
        if len(base.encode()) > 200:
            keep = (stem or suffix).encode()[:150].decode(errors="ignore")
            base = f"{keep}{dot}{suffix[:20]}" if stem else keep
        return base

    def add(self, name: str, content: bytes, *, ttl_seconds: int | None) -> dict[str, Any]:
        file_id, created = new_id("fil"), now()
        expires = iso(created + timedelta(seconds=ttl_seconds)) if ttl_seconds else None
        path = self.root / file_id
        path.write_bytes(content)
        path.chmod(0o600)
        with self._state.transaction() as db:
            db.execute(
                "INSERT INTO files (file_id, name, bytes, sha256, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    file_id,
                    self.clean_name(name),
                    len(content),
                    hashlib.sha256(content).hexdigest(),
                    iso(created),
                    expires,
                ),
            )
        return self.get(file_id)

    def get(self, file_id: str) -> dict[str, Any]:
        row = self._state.row(
            "SELECT * FROM files WHERE file_id = ? AND (expires_at IS NULL OR expires_at > ?)",
            (file_id, iso(now())),
        )
        if row is None:
            raise ApiError(404, "file_not_found", f"no file with id {file_id!r} (or it expired)")
        return {key: row[key] for key in row.keys() if key != "seq"}  # noqa: SIM118

    def within_reach(self, file_id: str) -> tuple[dict[str, Any], Path]:
        """A file a run here can be given, this harness's or the project's, and
        where its bytes are. Of one in a connected bucket only the name is known:
        whether it exists shows when the run fetches it."""
        if buckets.is_address(file_id):
            _bucket, path = buckets.parse(file_id)
            self._access()
            return {"file_id": file_id, "name": self.clean_name(path)}, Path()
        try:
            return self.get(file_id), self.root / file_id
        except ApiError:
            if self.shared is None:
                raise
            return self.shared.within_reach(file_id)

    def _access(self) -> buckets.Access:
        access = (self.shared or self).bucket_access
        if access is None:
            raise ApiError(404, "bucket_not_found", "no bucket is connected to this server")
        return access

    def count(self) -> int:
        row = self._state.row(
            "SELECT COUNT(*) AS n FROM files WHERE expires_at IS NULL OR expires_at > ?",
            (iso(now()),),
        )
        return int(row["n"]) if row is not None else 0

    def list(self, *, limit: int, after: str | None) -> tuple[list[dict[str, Any]], str | None]:
        where, params = ["(expires_at IS NULL OR expires_at > ?)"], [iso(now())]
        if after is not None:
            where.append("seq < (SELECT seq FROM files WHERE file_id = ?)")
            params.append(after)
        rows = self._state.rows(
            f"SELECT * FROM files WHERE {' AND '.join(where)} ORDER BY seq DESC LIMIT ?",
            [*params, limit + 1],
        )
        page = [{k: row[k] for k in row.keys() if k != "seq"} for row in rows[:limit]]  # noqa: SIM118
        return page, page[-1]["file_id"] if len(rows) > limit else None

    def delete(self, file_id: str) -> None:
        self.get(file_id)
        self._remove([file_id])

    def purge_expired(self) -> None:
        rows = self._state.rows(
            "SELECT file_id FROM files WHERE expires_at IS NOT NULL AND expires_at <= ?",
            (iso(now()),),
        )
        self._remove([row["file_id"] for row in rows])

    def _remove(self, file_ids: list[str]) -> None:
        with self._state.transaction() as db:
            for file_id in file_ids:
                db.execute("DELETE FROM files WHERE file_id = ?", (file_id,))
                (self.root / file_id).unlink(missing_ok=True)

    def paths(self, file_ids: list[str], *, taken: dict[str, str]) -> dict[str, str]:
        """``taken`` plus a path under ``files/`` for each new file. Two files
        with the same name both get one, the later with its id in the name."""
        assigned = dict(taken)
        used = {path.casefold() for path in assigned.values()}
        for file_id in file_ids:
            if file_id in assigned:
                continue
            path = f"files/{self.within_reach(file_id)[0]['name']}"
            if path.casefold() in used:
                tail = buckets.short_id(file_id) if buckets.is_address(file_id) else file_id
                stem, dot, suffix = path.rpartition(".")
                path = f"{stem}-{tail}.{suffix}" if dot else f"{path}-{tail}"
            assigned[file_id] = path
            used.add(path.casefold())
        return assigned

    def mount(
        self,
        paths: dict[str, str],
        workdir: Path,
        *,
        required: Iterable[str] = (),
        fetched: list[dict[str, Any]] | None = None,
    ) -> list[str]:
        """Copy files read-only to their paths; returns the paths that exist.

        Copies, not links: a run can never reach the stored original. A file
        that expired or was deleted since it was attached is left out, except one
        of ``required`` that its bucket does not give: that is an error.
        ``fetched`` is told which version of each bucket file it was.
        """
        needed = set(required)
        mounted: list[str] = []
        for file_id, path in paths.items():
            target = workdir / path
            target.parent.mkdir(exist_ok=True)
            if not target.exists():
                try:
                    if buckets.is_address(file_id):
                        stored = self._access()(*buckets.parse(file_id))
                        version = buckets.download(stored, target, what=file_id)
                        if fetched is not None:
                            fetched.append({"path": path, "source": file_id, **version})
                    else:
                        shutil.copyfile(self.within_reach(file_id)[1], target)
                except (ApiError, FileNotFoundError):
                    if buckets.is_address(file_id) and file_id in needed:
                        raise
                    continue
                target.chmod(0o444)
            mounted.append(path)
        return mounted


class DataStore:
    """Named collections of JSON records a harness can query locally."""

    #: The project's own collections, which every harness of it can query.
    shared: DataStore | None = None

    def __init__(self, state: HarnessState) -> None:
        self._state = state
        self.root = state.root / "data"
        self.root.mkdir(exist_ok=True)
        # Rebuilding and mounting read or replace two files; never interleave.
        self._files = threading.RLock()

    @staticmethod
    def check_name(name: str) -> str:
        if not _COLLECTION_RE.match(name):
            raise ApiError(
                400,
                "invalid_collection",
                "a collection name starts with a letter and holds letters, digits, '_' and '-' "
                "(64 characters at most)",
            )
        return name

    def get(self, name: str) -> dict[str, Any]:
        row = self._state.row("SELECT * FROM collections WHERE name = ?", (self.check_name(name),))
        if row is None:
            raise ApiError(404, "collection_not_found", f"no data collection named {name!r}")
        return self._describe(row)

    @staticmethod
    def _describe(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "collection": row["name"],
            "primary_key": row["primary_key"],
            "count": row["count"],
            "fields": _loads(row["fields"]),
            "bytes": row["bytes"],
            "updated_at": row["updated_at"],
        }

    def list(self) -> list[dict[str, Any]]:
        return [
            self._describe(row)
            for row in self._state.rows("SELECT * FROM collections ORDER BY name")
        ]

    def any_within_reach(self) -> bool:
        return bool(self.list()) or (self.shared is not None and self.shared.any_within_reach())

    def replace(
        self, name: str, records: list[dict[str, Any]], *, primary_key: str | None
    ) -> dict[str, Any]:
        self.check_name(name)
        if primary_key is not None:
            keyed = self._by_key(records, primary_key)
            if len(keyed) != len(records):
                raise ApiError(
                    422, "duplicate_key", f"two records share the same {primary_key!r}"
                )
        with self._files:
            return self._write(name, records, primary_key)

    def upsert(
        self, name: str, records: list[dict[str, Any]], *, primary_key: str | None
    ) -> dict[str, Any]:
        """Insert new records and replace the ones whose key already exists."""
        self.check_name(name)
        with self._files:
            try:
                current = self.get(name)
            except ApiError:
                current = None
            stored_key = current["primary_key"] if current else None
            key = primary_key or stored_key
            if key is None:
                raise ApiError(
                    422, "primary_key_required", 'an upsert needs "primary_key" to match records'
                )
            if current is not None and stored_key != key:
                raise ApiError(
                    422,
                    "primary_key_mismatch",
                    f"collection {name!r} is keyed by {stored_key!r}, not {key!r}; "
                    "PUT it again to change the key",
                )
            merged = self._by_key(self.records(name), key) if current is not None else {}
            merged.update(self._by_key(records, key))
            return self._write(name, list(merged.values()), key)

    def records(self, name: str) -> list[dict[str, Any]]:
        path = self.root / f"{name}.jsonl"
        with path.open(encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def page(
        self, name: str, *, limit: int, offset: int, search: str | None
    ) -> tuple[list[dict[str, Any]], int, int | None]:
        """``limit`` records from ``offset`` on, how many match ``search`` in
        all, and the next offset. ``search`` is text any value may hold."""
        self.get(name)
        where, params = "", []
        if search:
            wanted = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where, params = " WHERE _record LIKE ? ESCAPE '\\'", [f"%{wanted}%"]
        with self._files, contextlib.closing(
            sqlite3.connect(f"{(self.root / f'{name}.db').as_uri()}?mode=ro", uri=True)
        ) as db:
            matching = int(db.execute(f"SELECT COUNT(*) FROM records{where}", params).fetchone()[0])
            rows = db.execute(
                f"SELECT _record FROM records{where} ORDER BY rowid LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        following = offset + len(rows)
        return (
            [json.loads(row[0]) for row in rows],
            matching,
            following if rows and following < matching else None,
        )

    def delete(self, name: str) -> None:
        self.get(name)
        with self._files, self._state.transaction() as db:
            db.execute("DELETE FROM collections WHERE name = ?", (name,))
            for suffix in ("db", "jsonl"):
                (self.root / f"{name}.{suffix}").unlink(missing_ok=True)

    def mount(self, workdir: Path) -> list[str]:
        """Copy every collection read-only into ``<workdir>/data``: the
        project's, then this harness's, which replaces one of the same name."""
        names = self.shared.mount(workdir) if self.shared is not None else []
        with self._files:
            own = [entry["collection"] for entry in self.list()]
            for name in own:
                (workdir / "data").mkdir(exist_ok=True)
                for suffix in ("db", "jsonl"):
                    target = workdir / "data" / f"{name}.{suffix}"
                    target.unlink(missing_ok=True)
                    shutil.copyfile(self.root / f"{name}.{suffix}", target)
                    target.chmod(0o444)
        return [*(name for name in names if name not in own), *own]

    @staticmethod
    def _by_key(records: list[dict[str, Any]], key: str) -> dict[Any, dict[str, Any]]:
        keyed: dict[Any, dict[str, Any]] = {}
        for index, record in enumerate(records):
            value = record.get(key)
            if isinstance(value, bool) or not isinstance(value, str | int | float):
                raise ApiError(
                    422,
                    "invalid_record",
                    f"records[{index}] needs a string or number in {key!r}",
                )
            keyed[value] = record
        return keyed

    def _write(
        self, name: str, records: list[dict[str, Any]], primary_key: str | None
    ) -> dict[str, Any]:
        token = secrets.token_hex(4)
        lines, database = self.root / f".{name}.{token}.jsonl", self.root / f".{name}.{token}.db"
        try:
            with lines.open("w", encoding="utf-8") as handle:
                for record in records:
                    handle.write(dumps(record) + "\n")
            fields = _build_table(database, records, primary_key)
            size = lines.stat().st_size + database.stat().st_size
            with self._state.transaction() as db:
                db.execute(
                    "INSERT INTO collections (name, primary_key, count, fields, bytes, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET "
                    "primary_key = excluded.primary_key, count = excluded.count, "
                    "fields = excluded.fields, bytes = excluded.bytes, "
                    "updated_at = excluded.updated_at",
                    (name, primary_key, len(records), dumps(fields), size, iso(now())),
                )
                os.replace(lines, self.root / f"{name}.jsonl")
                os.replace(database, self.root / f"{name}.db")
        finally:
            lines.unlink(missing_ok=True)
            database.unlink(missing_ok=True)
        return self.get(name)


def _json_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    return "array" if isinstance(value, list) else "object"


_AFFINITY = {"boolean": "INTEGER", "integer": "INTEGER", "number": "REAL", "string": "TEXT"}


def _build_table(
    path: Path, records: list[dict[str, Any]], primary_key: str | None
) -> list[dict[str, str]]:
    """Write ``records`` as one SQLite table and describe its columns.

    One column per top-level field: scalars as themselves, arrays and objects
    as JSON text, plus ``_record`` with the whole record. A field whose name
    only differs from another by case (SQLite cannot hold both) and anything
    past the column limit stays readable in ``_record``.
    """
    types: dict[str, set[str]] = {}
    for record in records:
        for field, value in record.items():
            seen = types.setdefault(field, set())
            if value is not None:
                seen.add(_json_type(value))
    columns: dict[str, str] = {}
    taken = {"_record"}
    # The key first, so the column limit can never drop it.
    for field in sorted(types, key=lambda name: name != primary_key):
        if field.casefold() in taken or "\x00" in field or len(columns) >= _MAX_COLUMNS:
            continue
        taken.add(field.casefold())
        kinds = types[field]
        if kinds == {"integer", "number"}:
            columns[field] = "number"
        elif len(kinds) == 1:
            columns[field] = next(iter(kinds))
        else:
            columns[field] = "mixed" if kinds else "null"

    def quoted(field: str) -> str:
        return '"' + field.replace('"', '""') + '"'

    def cell(value: Any) -> Any:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int) and not -(2**63) <= value < 2**63:
            return str(value)
        return dumps(value) if isinstance(value, dict | list) else value

    db = sqlite3.connect(path)
    try:
        declared = [f"{quoted(f)} {_AFFINITY.get(kind, '')}".strip() for f, kind in columns.items()]
        db.execute(f"CREATE TABLE records ({', '.join([*declared, '_record TEXT NOT NULL'])})")
        marks = ", ".join("?" for _ in range(len(columns) + 1))
        db.executemany(
            f"INSERT INTO records VALUES ({marks})",
            ([*(cell(record.get(f)) for f in columns), dumps(record)] for record in records),
        )
        if primary_key is not None and primary_key in columns:
            db.execute(f"CREATE UNIQUE INDEX records_key ON records ({quoted(primary_key)})")
        db.commit()
    finally:
        db.close()
    return [{"name": field, "type": kind} for field, kind in columns.items()]


# -- reading a state directory from outside its server ------------------------ #


def _peek(root: str | Path, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
    """Query ``sessions.db`` read-only and without the server's lock."""
    path = Path(root) / "sessions.db"
    if not path.is_file():
        return []
    with contextlib.closing(
        sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    ) as db:
        db.row_factory = sqlite3.Row
        return db.execute(sql, tuple(params)).fetchall()


def peek_sessions(root: str | Path, *, limit: int = 50) -> list[dict[str, Any]]:
    """The latest conversations of a harness, for the workbench to show.

    ``root`` is the state directory of one harness (``<harness>/.hiveloom/serve``
    unless ``serve`` got ``--state-dir``). Works while the server runs.
    """
    rows = _peek(
        root,
        "SELECT s.session_id, s.external_id, s.created_at, s.updated_at, "
        "(SELECT COUNT(*) FROM messages m WHERE m.session_id = s.session_id) AS messages, "
        "(SELECT m.text FROM messages m WHERE m.session_id = s.session_id "
        " AND m.role = 'user' ORDER BY m.seq LIMIT 1) AS first_message "
        "FROM sessions s WHERE s.deleting = 0 ORDER BY s.updated_at DESC, s.seq DESC LIMIT ?",
        (limit,),
    )
    return [{**dict(row), "first_message": (row["first_message"] or "")[:200]} for row in rows]


def peek_requests(
    root: str | Path, *, status: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    """The latest requests to a project's own address, newest first.

    ``root`` is the project's state directory (``<project>/.hiveloom/serve``, or
    ``_project`` inside a ``--state-dir``). Works while the server runs.
    """
    if not _peek(root, "SELECT 1 FROM sqlite_master WHERE name = 'requests'"):
        return []
    rows = _peek(
        root,
        "SELECT * FROM requests WHERE ? IS NULL OR status = ? ORDER BY seq DESC LIMIT ?",
        (status, status, limit),
    )
    return [RequestStore._request(row) for row in rows]


def peek_messages(root: str | Path, session_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
    """The latest messages of one conversation, oldest first."""
    rows = _peek(
        root,
        "SELECT m.* FROM messages m JOIN sessions s ON s.session_id = m.session_id "
        "WHERE s.session_id = ? AND s.deleting = 0 ORDER BY m.seq DESC LIMIT ?",
        (session_id, limit),
    )
    return [SessionStore._message(row) for row in reversed(rows)]
