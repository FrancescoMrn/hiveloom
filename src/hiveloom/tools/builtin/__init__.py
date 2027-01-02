"""Builtin tools: file_read, file_write, list_dir, glob, grep, shell, http_get.

All builtins are sandboxed to the harness working directory (files) or an
allowlist (shell). ``shell`` is disabled unless the spec provides an allowlist.
``file_read``/``file_write`` are further refused the runtime-private path set
(``.hiveloom/``, ``.env*``, the trace dir, the Hive and user-level state) via
``safe_path``: a model cannot read its own harness's runtime state or
credentials through a tool call.
"""

from __future__ import annotations

import fnmatch
import hashlib
import ipaddress
import logging
import os
import re
import shlex
import shutil
import socket
import sys
import threading
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlsplit

from pydantic import ValidationError

from hiveloom import ext
from hiveloom.harness.catalog import (
    BLOCKED_SHELL_ARGUMENTS,
    BLOCKED_SHELL_BINARIES,
    BUILTIN_TOOLS,
    EXTRA_ARGS_SAFE_BINARIES,
    parse_shell_rule,
)
from hiveloom.harness.package import is_sensitive_path
from hiveloom.runtime.context.notes import DEFAULT_MAX_NOTES, NotesTool
from hiveloom.runtime.context.spill import TRANSFORM_MAX_PATTERN_CHARS, SpillError, compile_pattern
from hiveloom.runtime.safety.confine import (
    NONE,
    PORTABLE_VARIABLE_ARGV,
    ConfinementUnavailable,
    resolve_backend,
    run_confined,
)
from hiveloom.runtime.safety.private import RunBoundary, env_files, is_private
from hiveloom.spec.schema import (
    BuiltinToolRef,
    ConfinementConfig,
    HarnessSpec,
    MemoryConfig,
    MemoryEntry,
)
from hiveloom.tools.registry import Artifact, Tool, ToolError, ToolResult

log = logging.getLogger(__name__)

_MAX_HTTP_BYTES = 200_000
#: Entry names ``file_read`` names when asked to read a directory: enough to
#: pick the file that was meant, not a listing tool.
_DIRECTORY_ENTRIES_SHOWN = 20

#: Ceilings on one ``recall_runs`` call. Prior runs compete with the task for
#: context, so the spec's `limit` is itself capped and each field is clipped.
_RECALL_MAX_LIMIT = 10
_RECALL_FIELD_CHARS = 1200

#: The one tool through which the executor may reach durable memory — and only
#: as a queued suggestion. Named here because the agent loop binds it.
PROPOSE_MEMORY_TOOL = "propose_memory"
_PROPOSE_MEMORY_PER_RUN_DEFAULT = 3
#: Ceiling on `max_per_run`. Every queued row costs a human a review decision,
#: so the spec's own limit is itself capped, like `recall_runs`'s.
_PROPOSE_MEMORY_MAX_PER_RUN = 10

# One lock per resolved target path (never dropped: paths per process are few
# and bounded by the working directory's file count).
_WRITE_LOCKS: dict[str, threading.Lock] = {}
_WRITE_LOCKS_GUARD = threading.Lock()


def _path_write_lock(target: Path) -> threading.Lock:
    key = str(target)
    with _WRITE_LOCKS_GUARD:
        return _WRITE_LOCKS.setdefault(key, threading.Lock())
#: Defined in :mod:`hiveloom.harness.catalog` so spec validation refuses a rule the
#: runtime would refuse to build or to run, rather than letting it fail at run
#: time; the run-time checks stay as the second line.
_BLOCKED_SHELL_BINARIES = BLOCKED_SHELL_BINARIES
_BLOCKED_SHELL_ARGUMENTS = BLOCKED_SHELL_ARGUMENTS
_EXTRA_ARGS_SAFE_BINARIES = EXTRA_ARGS_SAFE_BINARIES


def safe_path(
    base: Path,
    path: str,
    *,
    trace_dir: Path | None = None,
    private_paths: list[Path] | None = None,
) -> Path:
    """Resolve ``path``, ensure it stays within ``base`` (no traversal), and
    refuse anything ``package.py`` would never ship or the runtime-private path
    resolver names (``.hiveloom/``, ``.env*`` except checked-in templates,
    VCS/cache noise, the configured trace directory, the Hive and user-level
    runtime state).

    Staying inside the harness directory is necessary but not sufficient:
    ``.hiveloom/`` (the trust store, construction log, and — for a served
    harness — its own auth store and every run's trace) and ``.env`` (a
    live ``ANTHROPIC_API_KEY`` in any real deployment) both live INSIDE it.
    This check is default-on here — the one chokepoint every caller
    (``file_read``/``file_write`` below, the evolver's code-change
    containment) already goes through for containment — so nothing has to remember a second check.
    ``trace_dir`` is optional only because a caller without a loaded spec
    (there is none today, but ``safe_path`` doesn't require one) has
    nothing to pass; every current caller resolves and supplies it, so a
    reconfigured (non-default) trace directory is covered everywhere, not
    just the default location under ``.hiveloom/``.
    """
    candidate = (base / path).resolve()
    base_resolved = base.resolve()
    if candidate != base_resolved and base_resolved not in candidate.parents:
        raise ToolError(f"path '{path}' escapes the working directory")
    rel = candidate.relative_to(base_resolved)
    if is_sensitive_path(rel, trace_dir=trace_dir) or (
        private_paths is not None
        and is_private(candidate, private_paths, base=base_resolved)
    ):
        raise ToolError(f"path '{path}' is protected harness state, not accessible here")
    return candidate


class FileReadTool(Tool):
    """Read a UTF-8 text file from the working directory."""

    def __init__(
        self,
        base: Path,
        *,
        trace_dir: Path | None = None,
        private_paths: list[Path] | None = None,
        run_boundary: RunBoundary | None = None,
    ):
        self._base = base
        self._trace_dir = trace_dir
        self._private_paths = private_paths
        self._run_boundary = run_boundary
        entry = BUILTIN_TOOLS["file_read"]
        self.name = "file_read"
        self.description = entry.description
        self.tags = list(entry.tags)
        self.input_schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {"path": {"type": "string", "description": "Relative file path."}},
            "required": ["path"],
        }

    def _resolve(self, path: str) -> Path:
        return safe_path(
            self._base,
            path,
            trace_dir=self._trace_dir,
            private_paths=(
                self._run_boundary.private_paths()
                if self._run_boundary is not None
                else self._private_paths
            ),
        )

    def run(self, path: str = "", **_: Any) -> str:
        target = self._resolve(path)
        if not target.exists():
            # ``safe_path`` resolved the link away; the unresolved path still
            # knows it was one. "file not found" on a name the model just saw
            # in a listing sends it looking for a typo that is not there.
            if (self._base / path).is_symlink():
                raise ToolError(f"broken symlink: {path} (its target does not exist)")
            raise ToolError(f"file not found: {path}")
        if target.is_dir():
            raise ToolError(
                f"'{path}' is a directory, not a file. Entries: {self._entries(target)}"
            )
        return target.read_text(encoding="utf-8")

    def _entries(self, directory: Path) -> str:
        """The directory's entries a read would be allowed, sorted and bounded.

        Resolution stops once the shown names are collected, so a huge
        directory costs its listing and not a stat per entry; the remainder
        is counted unfiltered.
        """
        base = self._base.resolve()
        try:
            entries = sorted(directory.iterdir())
        except OSError as exc:
            return f"unreadable ({exc.strerror or exc})"
        names: list[str] = []
        consumed = 0
        for entry in entries:
            if len(names) == _DIRECTORY_ENTRIES_SHOWN:
                break
            consumed += 1
            try:
                self._resolve(str(entry.relative_to(base)))
            except ToolError:
                continue  # protected harness state is not listed either
            except (OSError, RuntimeError):
                # A symlink loop or an unreadable entry still has a name; only
                # Python 3.12 and older raise here, 3.13 resolves it quietly.
                pass
            names.append(f"{entry.name}/" if entry.is_dir() else entry.name)
        if not names:
            return "none"
        extra = len(entries) - consumed
        shown = ", ".join(names)
        return f"{shown} (+{extra} more)" if extra > 0 else shown


def _file_state(target: Path) -> dict[str, Any] | None:
    """Size and sha256 of a file, or None when it does not exist yet."""
    try:
        raw = target.read_bytes()
    except OSError:
        return None
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


class FileWriteTool(Tool):
    """Write a UTF-8 text file within the working directory."""

    def __init__(
        self,
        base: Path,
        *,
        trace_dir: Path | None = None,
        private_paths: list[Path] | None = None,
        run_boundary: RunBoundary | None = None,
    ):
        self._base = base
        self._trace_dir = trace_dir
        self._private_paths = private_paths
        self._run_boundary = run_boundary
        entry = BUILTIN_TOOLS["file_write"]
        self.name = "file_write"
        # A large result the model wants written out should not have to be
        # re-emitted token by token: `content` may instead be the handle of a
        # spilled result, which the registry expands from private storage at
        # dispatch (see ``Tool.handle_params``).
        self.handle_params = ("content",)
        self.description = entry.description
        self.tags = list(entry.tags)
        self.input_schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "path": {"type": "string", "description": "Relative file path."},
                "content": {
                    "type": "string",
                    "description": "File contents to write, or the handle of a stored "
                    "tool result (tr_…) to write that result's full text.",
                },
            },
            "required": ["path", "content"],
        }

    def run(self, path: str = "", content: str = "", **_: Any) -> ToolResult:
        target = safe_path(
            self._base,
            path,
            trace_dir=self._trace_dir,
            private_paths=(
                self._run_boundary.private_paths()
                if self._run_boundary is not None
                else self._private_paths
            ),
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        # Serialize writes per resolved path: with loop.tool_execution set to
        # parallel, two calls in one batch may target the same file.
        with _path_write_lock(target):
            previous = _file_state(target)
            target.write_text(content, encoding="utf-8")
            after = _file_state(target)

        # The model reads the string; the caller reads the artifact. A write is
        # both a deliverable ("here is the file this run produced") and a
        # mutation ("this path changed, from this content to that"), and
        # neither is recoverable from the result string.
        #
        # Hashes and sizes, not the content itself: a journal that inlined
        # every version of every written file would grow without bound, and the
        # new content is already in the call's `input`. What the before-hash
        # buys is the one thing the journal genuinely could not otherwise say —
        # whether this write changed anything, and what it replaced.
        return ToolResult(
            content=f"wrote {len(content)} chars to {path}",
            artifacts=[
                Artifact(
                    kind="file",
                    data={
                        "path": path,
                        "action": "created" if previous is None else "modified",
                        "unchanged": previous is not None and previous == after,
                        "bytes": after["bytes"],
                        "sha256": after["sha256"],
                        "previous": previous,
                    },
                )
            ],
        )


# --------------------------------------------------------------------------- #
# Read-only discovery: list_dir, glob, grep
# --------------------------------------------------------------------------- #
#: Directories the discovery tools prune everywhere: dependency and build trees
#: dominate a repository's file count and never hold the executor's own work.
SKIPPED_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        "target",
        ".tox",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
    }
)
_DISCOVERY_MAX_ENTRIES = 500
#: Entries one call may visit, output or not: a pattern that matches nothing
#: must not turn into a walk of the whole repository.
_DISCOVERY_MAX_VISITED = 20_000
_LIST_DIR_MAX_DEPTH = 4
_GREP_DEFAULT_MATCHES = 100
_GREP_MAX_MATCHES = 500
_GREP_MAX_FILE_BYTES = 1_048_576
_GREP_MAX_LINE_CHARS = 300
_SCAN_LIMIT_NOTE = f"... scan stopped after {_DISCOVERY_MAX_VISITED} entries; narrow path"


def _arg_int(value: Any, name: str, default: int, *, low: int, high: int) -> int:
    if value in (None, ""):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"{name} must be a number (got {value!r})") from exc
    return max(low, min(number, high))


class _ScanLimit(Exception):
    """A walk visited more entries than one call may scan."""


def _glob_pattern(pattern: str) -> list[str]:
    """A glob's segments, with the same length cap as a grep pattern.

    The forms a model writes by habit mean what it intends: a leading ``./``,
    a trailing ``/`` and ``.`` segments are dropped rather than matching
    nothing. A leading ``/`` is refused, since every pattern is relative.
    """
    if not pattern or len(pattern) > TRANSFORM_MAX_PATTERN_CHARS:
        raise ToolError(
            f"glob needs a pattern of 1 to {TRANSFORM_MAX_PATTERN_CHARS} characters"
        )
    if pattern.startswith("/"):
        raise ToolError("glob patterns are relative to the harness directory; drop the leading /")
    segments = [segment for segment in pattern.split("/") if segment not in ("", ".")]
    if not segments:
        raise ToolError(f"glob pattern {pattern!r} names no file")
    return segments


def _glob_match(pattern: str | list[str], path: str) -> bool:
    """Match a relative path segment by segment.

    ``**`` spans zero or more directories; every other segment matches exactly
    one path segment under ``fnmatch`` rules, so ``*`` and ``?`` never cross a
    ``/`` (the gitignore and pathlib convention). The greedy walk keeps one
    backtrack point, the last ``**``, which makes the cost the product of the
    two lengths: a regex over the whole path backtracked exponentially on
    patterns such as ``**/*`` repeated.
    """
    wanted = pattern.split("/") if isinstance(pattern, str) else pattern
    parts = path.split("/")
    p = s = 0
    star = star_s = -1
    while s < len(parts):
        if p < len(wanted) and wanted[p] == "**":
            star, star_s = p, s
            p += 1
        elif p < len(wanted) and fnmatch.fnmatchcase(parts[s], wanted[p]):
            p += 1
            s += 1
        elif star >= 0:
            star_s += 1
            p, s = star + 1, star_s
        else:
            return False
    while p < len(wanted) and wanted[p] == "**":
        p += 1
    return p == len(wanted)


class _DiscoveryTool(Tool):
    """Shared confinement for the read-only discovery tools.

    Every path a tool resolves or lists goes through :func:`safe_path`, so a
    listing, a glob or a match can never name what ``file_read`` could not
    open: runtime-private state, credential files, the trace directory, or a
    symlink that escapes the harness. :data:`SKIPPED_DIRS` prunes dependency
    and build trees on top of that, and every result is bounded.
    """

    def __init__(
        self,
        base: Path,
        *,
        trace_dir: Path | None = None,
        private_paths: list[Path] | None = None,
        run_boundary: RunBoundary | None = None,
    ):
        self._base = base
        self._root = base.resolve()
        self._trace_dir = trace_dir
        self._private_paths = private_paths
        self._run_boundary = run_boundary
        entry = BUILTIN_TOOLS[self.name]
        self.description = entry.description
        self.tags = list(entry.tags)

    def _private(self) -> list[Path] | None:
        if self._run_boundary is not None:
            return self._run_boundary.private_paths()
        return self._private_paths

    def _resolve(self, path: str, private: list[Path] | None) -> Path:
        target = safe_path(
            self._base, path or ".", trace_dir=self._trace_dir, private_paths=private
        )
        if not target.exists():
            raise ToolError(f"file not found: {path}")
        return target

    def _rel(self, candidate: Path) -> str:
        return candidate.relative_to(self._root).as_posix()

    def _visible(self, candidate: Path, private: list[Path] | None, *, is_dir: bool) -> bool:
        if is_dir and candidate.name in SKIPPED_DIRS:
            return False
        try:
            safe_path(
                self._base, self._rel(candidate), trace_dir=self._trace_dir, private_paths=private
            )
        except (ToolError, ValueError):
            return False
        return True

    def _walk(self, start: Path, private: list[Path] | None, *, max_depth: int | None):
        """Yield ``(path, is_dir)`` breadth-first, names sorted, hidden paths pruned.

        Breadth-first so that a bounded listing keeps the shallow overview
        rather than the first subtree's leaves. A symlinked directory is
        reported but never descended, so a link cycle cannot loop. Raises
        :class:`_ScanLimit` past :data:`_DISCOVERY_MAX_VISITED` entries.
        """
        visited = 0
        queue = deque([(start, 0)])
        while queue:
            directory, depth = queue.popleft()
            entries: list[os.DirEntry[str]] = []
            exhausted = False
            try:
                with os.scandir(directory) as it:
                    for entry in it:
                        # Counted while reading, so one huge directory is not
                        # loaded whole before the cap can stop the walk; what
                        # was read is still reported, then the note.
                        if visited == _DISCOVERY_MAX_VISITED:
                            exhausted = True
                            break
                        visited += 1
                        entries.append(entry)
            except OSError:
                continue
            for entry in sorted(entries, key=lambda e: e.name):
                candidate = Path(entry.path)
                is_dir = entry.is_dir()
                if not self._visible(candidate, private, is_dir=is_dir):
                    continue
                yield candidate, is_dir
                if is_dir and not entry.is_symlink() and (
                    max_depth is None or depth + 1 < max_depth
                ):
                    queue.append((candidate, depth + 1))
            if exhausted:
                raise _ScanLimit

    def _files(self, start: Path, private: list[Path] | None):
        """Regular files only: a named pipe or a socket would block the read."""
        if start.is_file():
            yield start
            return
        for candidate, is_dir in self._walk(start, private, max_depth=None):
            if not is_dir and candidate.is_file():
                yield candidate


class ListDirTool(_DiscoveryTool):
    """List a directory inside the working directory, bounded and confined."""

    name = "list_dir"
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Relative directory path (default '.')."},
            "depth": {
                "type": "integer",
                "description": f"Levels to descend, 1 to {_LIST_DIR_MAX_DEPTH} (default 1).",
            },
        },
        "required": [],
    }

    def run(self, path: str = ".", depth: Any = None, **_: Any) -> str:
        levels = _arg_int(depth, "depth", 1, low=1, high=_LIST_DIR_MAX_DEPTH)
        private = self._private()
        target = self._resolve(path, private)
        if not target.is_dir():
            raise ToolError(f"'{path}' is not a directory")
        lines: list[str] = []
        try:
            for candidate, is_dir in self._walk(target, private, max_depth=levels):
                if len(lines) == _DISCOVERY_MAX_ENTRIES:
                    lines.append(
                        f"... stopped at {_DISCOVERY_MAX_ENTRIES} entries; narrow path or depth"
                    )
                    break
                lines.append(self._rel(candidate) + ("/" if is_dir else ""))
        except _ScanLimit:
            lines.append(_SCAN_LIMIT_NOTE)
        return "\n".join(lines) if lines else "no entries"


class GlobTool(_DiscoveryTool):
    """Find files by a wildcard pattern over relative paths, bounded and confined."""

    name = "glob"
    input_schema = {
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": "Wildcard pattern matched against each file's path relative "
                "to `path`, segment by segment: `**` spans directories, `*` and `?` stay "
                "within one (`**/*.py` finds every Python file below `path`, `*.py` only "
                "those directly in it). A leading `./` or a trailing `/` is accepted.",
            },
            "path": {
                "type": "string",
                "description": "Relative directory to search (default '.').",
            },
        },
        "required": ["pattern"],
    }

    def run(self, pattern: str = "", path: str = ".", **_: Any) -> str:
        wanted = _glob_pattern(pattern)
        private = self._private()
        target = self._resolve(path, private)
        root = target if target.is_dir() else target.parent
        lines: list[str] = []
        try:
            for candidate in self._files(target, private):
                if not _glob_match(wanted, candidate.relative_to(root).as_posix()):
                    continue
                if len(lines) == _DISCOVERY_MAX_ENTRIES:
                    lines.append(
                        f"... stopped at {_DISCOVERY_MAX_ENTRIES} matches; narrow pattern or path"
                    )
                    break
                lines.append(self._rel(candidate))
        except _ScanLimit:
            lines.append(_SCAN_LIMIT_NOTE)
        return "\n".join(lines) if lines else "no matches"


class GrepTool(_DiscoveryTool):
    """Search text files for a regular expression, bounded and confined."""

    name = "grep"
    input_schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Regular expression (Python syntax)."},
            "path": {
                "type": "string",
                "description": "Relative file or directory to search (default '.').",
            },
            "glob": {
                "type": "string",
                "description": "Only search files whose path relative to `path` matches this "
                "wildcard (same rules as the glob tool: `**/*.ts` for every TypeScript "
                "file, `*.ts` for those directly in `path`).",
            },
            "max_matches": {
                "type": "integer",
                "description": f"Stop after this many matches (default {_GREP_DEFAULT_MATCHES}, "
                f"at most {_GREP_MAX_MATCHES}).",
            },
            "ignore_case": {"type": "boolean", "description": "Case-insensitive match."},
        },
        "required": ["pattern"],
    }

    def run(
        self,
        pattern: str = "",
        path: str = ".",
        glob: str = "",
        max_matches: Any = None,
        ignore_case: bool = False,
        **_: Any,
    ) -> str:
        # The same guard transform_result's grep op applies: a length cap and
        # a refusal of the nested-quantifier shape that backtracks catastrophically.
        try:
            regex = compile_pattern(pattern, re.IGNORECASE if ignore_case else 0)
        except SpillError as exc:
            raise ToolError(str(exc)) from exc
        limit = _arg_int(
            max_matches, "max_matches", _GREP_DEFAULT_MATCHES, low=1, high=_GREP_MAX_MATCHES
        )
        wanted = _glob_pattern(glob) if glob else None
        private = self._private()
        target = self._resolve(path, private)
        root = target if target.is_dir() else target.parent
        lines: list[str] = []
        try:
            for candidate in self._files(target, private):
                if wanted and not _glob_match(wanted, candidate.relative_to(root).as_posix()):
                    continue
                text = _text_file(candidate)
                if text is None:
                    continue
                rel = self._rel(candidate)
                # Split on newlines only, so a reported line number is the one
                # file_read and an editor would count.
                for number, line in enumerate(text.split("\n"), start=1):
                    if regex.search(line) is None:
                        continue
                    if len(lines) == limit:
                        lines.append(
                            f"... stopped at {limit} matches (max_matches); narrow the "
                            "pattern, path or glob"
                        )
                        return "\n".join(lines)
                    lines.append(f"{rel}:{number}: {_clip(line.rstrip(), _GREP_MAX_LINE_CHARS)}")
        except _ScanLimit:
            lines.append(_SCAN_LIMIT_NOTE)
        return "\n".join(lines) if lines else "no matches"


def _text_file(candidate: Path) -> str | None:
    """The file's text, or None when it is too large, binary or unreadable."""
    try:
        if candidate.stat().st_size > _GREP_MAX_FILE_BYTES:
            return None
        with candidate.open("rb") as handle:
            # Bounded read rather than trusting the size just measured.
            data = handle.read(_GREP_MAX_FILE_BYTES + 1)
    except OSError:
        return None
    if len(data) > _GREP_MAX_FILE_BYTES or b"\x00" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


class LoadSkillTool(Tool):
    """Read one of the harness's declared skills in full.

    Progressive disclosure for harnesses that must not ship ``file_read``: a
    guardrailed agent — say one whose only data access is a constrained SQL
    tool — still gets pay-on-demand playbooks, but the reachable set is exactly
    the spec's ``skills:`` list rather than the working directory.
    """

    def __init__(self, base: Path, skills: list[str]):
        self._base = base
        self._skills = list(skills)
        entry = BUILTIN_TOOLS["load_skill"]
        self.name = "load_skill"
        self.description = entry.description + (
            f" Available: {', '.join(self._skills)}." if self._skills else ""
        )
        self.tags = list(entry.tags)
        self.input_schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Skill name exactly as listed in the system prompt.",
                    # Enumerated so a cheap executor cannot invent a name.
                    **({"enum": self._skills} if self._skills else {}),
                }
            },
            "required": ["name"],
        }

    def run(self, name: str = "", **_: Any) -> str:
        from hiveloom.errors import SpecError
        from hiveloom.runtime.skills import skill_body

        wanted = (name or "").strip()
        if wanted not in self._skills:
            available = ", ".join(self._skills) or "(none declared)"
            raise ToolError(f"unknown skill '{name}'. Available: {available}")
        try:
            return skill_body(self._base, wanted)
        except SpecError as exc:  # declared, but missing or malformed on disk
            raise ToolError(str(exc)) from exc


class ShellTool(Tool):
    """Run an allowlisted shell command (disabled without an allowlist).

    The allowlist answers *which* command may run; ``spec.confinement`` answers
    what it may do once it runs. Both are checked here, in that order, and the
    spawn itself goes through :func:`hiveloom.runtime.safety.confine.run_confined`.
    """

    def __init__(
        self,
        base: Path,
        allowed: list[Any],
        confinement: Any = None,
        *,
        trace_root: Path | None = None,
        trace_dir: Path | None = None,
        private_paths: list[Path] | None = None,
        run_boundary: RunBoundary | None = None,
    ):
        self._base = base
        self._allowed = [_parse_shell_rule(rule) for rule in allowed]
        # A rule naming a program this machine cannot start fails only when the
        # model calls it, as "command could not be started". Say so when the
        # harness loads instead, where the operator can still fix the image.
        missing = _missing_binaries(base, self._allowed)
        if missing:
            log.warning(
                "shell allowlist names commands this machine cannot start: %s",
                ", ".join(missing),
            )
        self._confinement = confinement or ConfinementConfig()
        self._trace_dir = trace_dir
        # The runtime's own state is not part of the machine a spawned command
        # gets to see: the journal records every tool result in full, the spill
        # store beside it holds the ones too large to inline, and the Hive holds
        # every earlier run. One resolver decides what that set is — see
        # :mod:`hiveloom.runtime.safety.private`.
        self._masked = private_paths or [base / ".hiveloom"]
        self._run_boundary = run_boundary
        if trace_root is not None and trace_root not in self._masked:
            self._masked.append(trace_root)
        entry = BUILTIN_TOOLS["shell"]
        self.name = "shell"
        # The allowlist is part of the tool's contract, so the model reads it
        # where it reads the tool: a refusal then corrects a guess rather than
        # teaching the model that the command does not exist.
        self.description = entry.description + _describe_allowlist(self._allowed)
        self.tags = list(entry.tags)
        self.input_schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {"command": {"type": "string", "description": "Command to run."}},
            "required": ["command"],
        }

    def _refuse_runtime_state(self, parts: list[str], masked: list[Path]) -> None:
        _refuse_runtime_state_impl(
            parts,
            self._base,
            masked,
            self._trace_dir,
            protect_ancestors=resolve_backend(self._confinement) == NONE,
        )

    def run(self, command: str = "", **_: Any) -> str:
        if not self._allowed:
            raise ToolError("shell is disabled: no command allowlist configured")
        parts = shlex.split(command)
        if not parts:
            raise ToolError("empty command")
        if parts[0] in _BLOCKED_SHELL_BINARIES:
            raise ToolError(f"command '{parts[0]}' is not permitted in the shell tool")
        if any(arg in _BLOCKED_SHELL_ARGUMENTS for arg in parts[1:]):
            raise ToolError("command includes a dangerous shell argument")
        matched = next(
            (
                (argv, allow_extra)
                for argv, allow_extra in self._allowed
                if _matches_shell_rule(parts, argv, allow_extra)
            ),
            None,
        )
        if matched is None:
            raise ToolError(_allowlist_refusal(command, parts, self._allowed))
        if (
            matched[1]
            and parts[0] not in PORTABLE_VARIABLE_ARGV
            and resolve_backend(self._confinement) == NONE
        ):
            raise ToolError(
                f"variable arguments for '{parts[0]}' require an OS sandbox; "
                "without one, declare each permitted argv exactly"
            )
        # Re-globbed per call: a `.env` written during the run is private from
        # the moment it exists, not from the next process start.
        masked = (
            self._run_boundary.private_paths()
            if self._run_boundary is not None
            else [
                *self._masked,
                *(p for p in env_files(self._base) if p not in self._masked),
            ]
        )
        self._refuse_runtime_state(parts, masked)
        try:
            result = run_confined(
                parts,
                cwd=self._base,
                config=self._confinement,
                mask=masked,
            )
        except ConfinementUnavailable as exc:
            raise ToolError(str(exc)) from exc
        except OSError as exc:
            raise ToolError(f"command could not be started: {exc}") from exc

        notes = []
        if result.timed_out:
            notes.append(
                f"the command was killed after {self._confinement.timeout_seconds}s"
            )
        if result.truncated:
            notes.append(
                f"{result.discarded_bytes} bytes of output were dropped; the head "
                "and tail shown fit the configured budget"
            )
        if (
            result.returncode != 0
            and _MEMORY_LIMIT_APPLIES
            and self._confinement.max_memory_mb
            and _ALLOCATION_FAILURE.search(result.stderr)
        ):
            # Name the knob: the model cannot raise it, but the trace then says
            # why vitest or a JVM died, and the operator knows what to change.
            notes.append(
                "stderr reports an allocation failure; confinement.max_memory_mb "
                f"is {self._confinement.max_memory_mb} MiB (0 = unlimited)"
            )
        suffix = f"\n[{'; '.join(notes)}]" if notes else ""
        body = result.stdout
        if result.stderr.strip():
            # stderr first, labelled: a test runner's summary is the last thing
            # on stdout, and a bounded preview keeps the tail of the whole
            # result. With stderr appended after it, that tail showed log noise.
            stderr = result.stderr.rstrip("\n")
            body = f"[stderr]\n{stderr}\n" + (f"[stdout]\n{result.stdout}" if result.stdout else "")
        return f"exit={result.returncode}\n{body}{suffix}"


def _refuse_runtime_state_impl(
    parts: list[str],
    base: Path,
    masked: list[Path],
    trace_dir: Path | None,
    *,
    protect_ancestors: bool = False,
) -> None:
    """Refuse a command that *names* a path holding the runtime's own state.

    The kernel mask is the real control, and it holds wherever a sandbox
    backend exists. This is the portable half: it catches the direct form
    (``grep secret .hiveloom/traces``) on a machine with no backend, using the
    same predicate ``file_read`` refuses paths with. It cannot catch a
    recursive walk that never names the directory — which is what
    ``confinement.mode: require`` is for.
    """
    root = base.resolve()
    hidden = [path.resolve() for path in masked]
    recursive_reader = _is_recursive_reader(parts)
    for argument in parts[1:]:
        if not argument or argument.startswith("-"):
            continue
        candidate = Path(argument)
        candidate = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
        if any(candidate == path or path in candidate.parents for path in hidden):
            raise ToolError(
                f"'{argument}' is inside the harness's runtime state "
                "(.hiveloom / the trace directory), which the shell tool cannot read"
            )
        traverses_private = any(
            candidate == path or candidate in path.parents for path in hidden
        )
        if protect_ancestors and recursive_reader and traverses_private:
            raise ToolError(
                f"'{argument}' would recursively traverse the harness's runtime state"
            )
        try:
            relative = candidate.relative_to(root)
        except ValueError:
            continue
        if relative.parts and is_sensitive_path(relative, trace_dir=trace_dir):
            raise ToolError(f"'{argument}' is a protected path in this harness")


def _is_recursive_reader(parts: list[str]) -> bool:
    """Recognize builtin commands whose path arguments walk descendants."""
    command = Path(parts[0]).name
    flags = set(parts[1:])
    if command in {"find", "rg", "ripgrep", "tree"}:
        return True
    if command == "grep":
        return bool(flags & {"-r", "-R", "--recursive"}) or any(
            flag.startswith("-") and "r" in flag.casefold().lstrip("-")
            for flag in flags
        )
    if command == "ls":
        return bool(flags & {"-R", "--recursive"}) or any(
            flag.startswith("-") and "R" in flag.lstrip("-") for flag in flags
        )
    return False


def _parse_shell_rule(rule: Any) -> tuple[list[str], bool]:
    """Normalize a strict legacy command or a structured argv rule.

    The rules live in :func:`hiveloom.harness.catalog.parse_shell_rule` so that
    ``hiveloom validate`` rejects the same specs this constructor would.
    """
    try:
        return parse_shell_rule(rule)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


def _matches_shell_rule(parts: list[str], argv: list[str], allow_extra: bool) -> bool:
    return parts[: len(argv)] == argv and (allow_extra or len(parts) == len(argv))


#: Rules spelled out in the tool description and in a refusal. A longer list
#: is counted, not dumped: the point is to correct the model's next call.
_RULES_SHOWN = 12
#: Most characters of the model's command echoed back in a refusal.
_REFUSED_COMMAND_SHOWN = 200
_SHELL_OPERATORS = ("|", ">", "<", ";", "&&")
#: What an allocator says on stderr when it hits the memory limit: V8, glibc,
#: the JVM, Python, Rust and the kernel's ENOMEM. Best effort: a process the
#: limit kills with a signal says nothing, and only stderr is read, so a test
#: suite that prints the phrase on stdout earns no note.
_ALLOCATION_FAILURE = re.compile(
    r"cannot allocate|could not allocate|unable to grow|out of memory|ENOMEM|"
    r"allocation failed|bad_alloc|OutOfMemoryError|MemoryError|memory allocation of",
    re.IGNORECASE,
)
#: Linux enforces ``RLIMIT_DATA``; macOS refuses the ``setrlimit`` call
#: outright (EINVAL). Elsewhere the setting cannot be what killed a command,
#: and the note would point the operator at a knob that does nothing.
_MEMORY_LIMIT_APPLIES = sys.platform.startswith("linux")


def _render_shell_rule(argv: list[str], allow_extra: bool) -> str:
    joined = shlex.join(argv)
    return f"`{joined} ...` (extra arguments allowed)" if allow_extra else f"`{joined}`"


def _render_shell_rules(rules: list[tuple[list[str], bool]]) -> str:
    shown = ", ".join(_render_shell_rule(argv, extra) for argv, extra in rules[:_RULES_SHOWN])
    more = len(rules) - _RULES_SHOWN
    return f"{shown}, and {more} more" if more > 0 else shown


def _describe_allowlist(rules: list[tuple[list[str], bool]]) -> str:
    if not rules:
        return " Disabled: no command allowlist is configured, so every command is refused."
    return (
        " Allowed commands, matched as the exact argv unless noted: "
        f"{_render_shell_rules(rules)}. Pipes and redirections are never interpreted; "
        "flags or arguments outside these rules are refused."
    )


def _bounded(text: str) -> str:
    """The model's own command, echoed back no longer than the cap."""
    return text if len(text) <= _REFUSED_COMMAND_SHOWN else text[:_REFUSED_COMMAND_SHOWN] + "..."


def _allowlist_refusal(command: str, parts: list[str], rules: list[tuple[list[str], bool]]) -> str:
    same = [(argv, extra) for argv, extra in rules if argv[0] == parts[0]]
    if same:
        head = (
            f"command '{_bounded(command.strip())}' is not in the allowlist; the allowed "
            f"forms of '{parts[0]}': {_render_shell_rules(same)}."
        )
    else:
        head = (
            f"command '{_bounded(parts[0])}' is not in the allowlist; allowed: "
            f"{_render_shell_rules(rules)}."
        )
    tail = (
        " Rules match the exact argv unless marked as allowing extra arguments; pipes "
        "and shell operators are never interpreted."
    )
    # Inside a key=value argument (``--format=a;b``) the character is data.
    if any(op in token for token in parts if "=" not in token for op in _SHELL_OPERATORS):
        tail += " A pipe or another shell operator is not a command: run the first command alone."
    return head + tail


def _missing_binaries(base: Path, rules: list[tuple[list[str], bool]]) -> list[str]:
    """Programs the allowlist names that this machine cannot start, in rule order.

    A path (``./check``, ``/usr/bin/git``) is checked relative to the harness
    directory; a bare name against this process's PATH, which is what the
    scrubbed child environment inherits. Both must also be executable.
    """
    missing: list[str] = []
    for argv, _ in rules:
        name = argv[0]
        if name in missing:
            continue
        if shutil.which(str(base / name) if "/" in name else name) is None:
            missing.append(name)
    return missing


class HttpGetTool(Tool):
    """Perform an HTTP GET and return the (truncated) response body."""

    def __init__(self, base: Path, hosts: list[str] | None = None):
        del base
        self._hosts = _normalize_http_hosts(hosts or [])
        self._approved_hosts: set[str] = set()
        entry = BUILTIN_TOOLS["http_get"]
        self.name = "http_get"
        declared = ", ".join(self._hosts) or "none"
        self.description = (
            f"{entry.description} Pre-approved hosts: {declared}; any other host "
            "requires an operator decision for this run."
        )
        self.tags = list(entry.tags)
        self.input_schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {"url": {"type": "string", "description": "URL to fetch."}},
            "required": ["url"],
        }

    def run(self, url: str = "", **_: Any) -> str:
        _validate_public_http_url(url, self.allowed_hosts)
        # Identify ourselves: many APIs (e.g. Wikipedia) 403 urllib's default UA.
        from hiveloom import __version__

        request = urlrequest.Request(
            url, headers={"User-Agent": f"hiveloom/{__version__} (+https://pypi.org/project/hiveloom)"}
        )
        try:
            opener = urlrequest.build_opener(_SafeRedirectHandler(self.allowed_hosts))
            with opener.open(request, timeout=30) as resp:  # noqa: S310 - validated URL and redirects
                body = resp.read(_MAX_HTTP_BYTES)
        except urlerror.HTTPError as exc:
            transient = exc.code == 429 or exc.code >= 500
            raise ToolError(f"http_get failed: {exc}", retryable=transient) from exc
        except (urlerror.URLError, TimeoutError, ConnectionError, HTTPException) as exc:
            # HTTPException covers IncompleteRead and RemoteDisconnected: a body
            # cut off mid-read, which is as transient as a refused connection.
            raise ToolError(f"http_get failed: {exc}", retryable=True) from exc
        except ValueError as exc:
            raise ToolError(f"http_get failed: {exc}") from exc
        return body.decode("utf-8", errors="replace")

    @property
    def allowed_hosts(self) -> tuple[str, ...]:
        """Static and operator-approved destinations for this run."""
        return (*self._hosts, *sorted(self._approved_hosts))

    def network_destination(self, tool_input: dict[str, Any]) -> str:
        """Return the hostname whose authority this call requests."""
        parsed = urlsplit(str(tool_input.get("url", "")))
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ToolError("url must be an absolute http:// or https:// URL")
        return parsed.hostname.rstrip(".").casefold()

    def destination_allowed(self, hostname: str) -> bool:
        return _host_allowed(hostname, self.allowed_hosts)

    def approve_destination(self, hostname: str) -> None:
        self._approved_hosts.add(hostname.rstrip(".").casefold())


def _normalize_http_hosts(hosts: list[str]) -> tuple[str, ...]:
    """Validate and normalize an HTTP destination allowlist."""
    normalized: list[str] = []
    for raw in hosts:
        host = str(raw).strip().rstrip(".").casefold()
        bare = host[2:] if host.startswith("*.") else host
        if not bare or ":" in bare or "/" in bare or bare.startswith("."):
            raise ToolError(f"invalid http_get host allowlist entry: {raw!r}")
        normalized.append(host)
    return tuple(dict.fromkeys(normalized))


def _host_allowed(host: str, allowed: tuple[str, ...]) -> bool:
    hostname = host.rstrip(".").casefold()
    return any(
        hostname == rule
        or (rule.startswith("*.") and hostname.endswith(rule[1:]) and hostname != rule[2:])
        for rule in allowed
    )


def _validate_public_http_url(
    url: str, allowed_hosts: tuple[str, ...] | None = None
) -> None:
    """Reject non-HTTP URLs and destinations outside the public internet."""
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ToolError("url must be an absolute http:// or https:// URL")
    if allowed_hosts is not None and not _host_allowed(parsed.hostname, allowed_hosts):
        raise ToolError(f"url host '{parsed.hostname}' is not declared by this harness")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 80, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ToolError(f"could not resolve host '{parsed.hostname}'") from exc
    if not addresses:
        raise ToolError(f"could not resolve host '{parsed.hostname}'")
    for _family, _socktype, _proto, _canonname, sockaddr in addresses:
        address = ipaddress.ip_address(sockaddr[0])
        if not address.is_global:
            raise ToolError(f"url host '{parsed.hostname}' resolves to a non-public address")


class _SafeRedirectHandler(urlrequest.HTTPRedirectHandler):
    """Limit and validate each redirect before urllib follows it."""

    max_repeats = 3
    max_redirections = 3

    def __init__(self, allowed_hosts: tuple[str, ...]):
        super().__init__()
        self._allowed_hosts = allowed_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_public_http_url(newurl, self._allowed_hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)



class RecallRunsTool(Tool):
    """Look up this harness's own prior runs in the Hive (opt-in).

    The evolver already reads run history *between* runs; this makes the same
    evidence available *during* one, on request. A small executor benefits
    disproportionately: a worked example of the same task from the same harness
    is worth more than another paragraph of instruction, and a past failure
    carries the verifier feedback that rejected it.

    Two boundaries make that safe to hand a model:

    * **Own history only.** Every query is keyed on the running harness's own
      key, taken from the run context rather than from tool input, so a model
      cannot name another harness — or another harness's customer data.
    * **Already redacted.** The Hive is ingested from journals, and
      ``logging.redact`` is applied before a journal is written, so recall can
      only return what the record already kept.

    Recall is disabled for a run whose Hive is unreachable rather than being an
    error the model has to reason about: history is an aid, never a dependency.
    """

    def __init__(
        self,
        *,
        limit: int = 3,
        include_output: bool = True,
        scope: str = "harness",
    ):
        entry = BUILTIN_TOOLS["recall_runs"]
        self.name = "recall_runs"
        self.description = entry.description
        self.tags = list(entry.tags)
        self.guidelines = (
            "recall_runs returns this harness's own earlier runs. Prefer it over "
            "guessing at house style or output shape: a past success shows what "
            "was accepted, a past failure shows what the validators rejected and "
            "why. It never returns another harness's runs."
        )
        self._limit = max(1, min(int(limit), _RECALL_MAX_LIMIT))
        self._include_output = bool(include_output)
        if scope not in ("harness", "version"):
            raise ToolError(
                f"recall_runs scope must be 'harness' or 'version' (got {scope!r})"
            )
        self._scope = scope
        self.wants_run_context = True
        self.input_schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["success", "failed", "any"],
                    "description": (
                        "'success' for worked examples (default), 'failed' for runs "
                        "the validators rejected and why, 'any' for both."
                    ),
                },
                "query": {
                    "type": "string",
                    "description": "Only runs whose task or output contains this text.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "description": f"Runs to return (at most {self._limit}).",
                },
            },
        }

    def run(
        self,
        status: str = "success",
        query: str = "",
        limit: Any = None,
        run_context: dict[str, Any] | None = None,
        **_: Any,
    ) -> str:
        context = run_context or {}
        harness_key = context.get("harness_id") or context.get("harness_name") or ""
        if not harness_key:
            raise ToolError("recall_runs has no harness identity to scope the lookup to")
        if status not in ("success", "failed", "any"):
            raise ToolError(
                f"status must be 'success', 'failed' or 'any' (got {status!r})"
            )
        try:
            wanted = self._limit if limit in (None, "") else int(limit)
        except (TypeError, ValueError) as exc:
            raise ToolError(f"limit must be a number (got {limit!r})") from exc

        from hiveloom.logging.hive import Hive  # local import: sqlite only when used

        try:
            with Hive(context.get("hive_path")) as hive:
                runs = hive.recall(
                    harness_key,
                    status=status,
                    query=query or None,
                    version=(
                        context.get("harness_version_hash")
                        if self._scope == "version"
                        else None
                    ),
                    limit=max(1, min(wanted, self._limit)),
                    exclude_run_id=context.get("run_id"),
                )
        except Exception as exc:  # noqa: BLE001 - history is an aid, not a dependency
            raise ToolError(f"the run history is unavailable: {exc}") from exc

        if not runs:
            scope = "this harness version" if self._scope == "version" else "this harness"
            hint = f" matching '{query}'" if query else ""
            return f"no earlier {status} runs of {scope}{hint} are recorded yet"
        return "\n\n".join(self._render(run) for run in runs)

    def _render(self, run: dict[str, Any]) -> str:
        lines = [
            f"{run.get('run_id', '?')} · {run.get('status', '?')} · "
            f"{run.get('finished_at') or 'unfinished'} · "
            f"v{run.get('harness_version_hash', '?')}"
        ]
        task = (run.get("task") or "").strip()
        if task:
            lines.append(f"task: {_clip(task, _RECALL_FIELD_CHARS)}")
        if run.get("status") == "success":
            if self._include_output:
                output = (run.get("output") or "").strip()
                lines.append(
                    f"output: {_clip(output, _RECALL_FIELD_CHARS)}"
                    if output
                    else "output: (not recorded)"
                )
        else:
            reason = (run.get("reason") or "").strip()
            if reason:
                lines.append(f"reason: {_clip(reason, _RECALL_FIELD_CHARS)}")
            for verdict in run.get("failed_verifications", []):
                lines.append(
                    f"rejected by {verdict.get('verifier', '?')}: "
                    f"{_clip((verdict.get('feedback') or '').strip(), _RECALL_FIELD_CHARS)}"
                )
            for trigger in run.get("guardrail_triggers", []):
                lines.append(
                    f"guardrail {trigger.get('guardrail', '?')} "
                    f"({trigger.get('kind', '?')}): {trigger.get('reason', '')}"
                )
        return "\n".join(lines)


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}… [+{len(text) - limit} chars]"


class ProposeMemoryTool(Tool):
    """Let the executor offer a durable lesson — to a review queue, never to the spec.

    ``recall_runs`` reads history and ``memory`` renders what the harness has
    already concluded; this is the one path by which the *model* can suggest a
    new conclusion. It writes nothing: the lesson becomes an ordinary queued
    evolution proposal appending to ``memory.entries``, and reaches
    ``harness.yaml`` only if an operator later runs ``proposals apply``, which
    re-gates, re-validates, and rolls back like every other mutation.

    What keeps handing this to a small model safe:

    * **No spec write, ever.** The executor's most privileged action here is an
      `INSERT` into a review queue.
    * **Own harness only.** Identity, version and Hive path come from the run
      context, never from tool input, exactly as ``recall_runs`` does.
    * **Already redacted.** ``logging.redact`` is applied to the entry before
      it is queued or journaled, so a lesson cannot carry a secret out of a run
      and into the system prompt of every run that follows.
    * **Bounded.** ``max_per_run`` caps queue pressure from one run, and the
      spec's memory budgets are validated before anything is queued.

    A harness with memory turned off, an unreachable Hive, a run that has spent
    its cap, or a lesson already pending gets a plain explanatory result rather
    than a tool error: proposing is an aside, never something the run has to
    recover from.
    """

    tags = ["write", "memory"]
    wants_run_context = True

    def __init__(self, *, max_per_run: int = _PROPOSE_MEMORY_PER_RUN_DEFAULT):
        entry = BUILTIN_TOOLS[PROPOSE_MEMORY_TOOL]
        self.name = PROPOSE_MEMORY_TOOL
        self.description = entry.description
        self.tags = list(entry.tags)
        self.max_per_run = max(1, min(int(max_per_run), _PROPOSE_MEMORY_MAX_PER_RUN))
        self.guidelines = (
            f"Use {PROPOSE_MEMORY_TOOL} only for a lesson that will be true of "
            "every future run of this harness — a constraint you had to "
            "discover, a shape the verifier insists on. It does not change "
            "anything now: it queues a suggestion a human reviews later, so it "
            "is never a substitute for doing the current task correctly. At "
            f"most {self.max_per_run} per run."
        )
        self._spec: HarnessSpec | None = None
        self._redact: Callable[[str], str] | None = None
        self._journal: Callable[..., Any] | None = None
        self._run_id = ""
        self._queued: set[str] = set()
        # The cap is a check-then-act on a set two parallel tool calls in one
        # turn share (`loop.tool_execution`), so the check, the slot it claims
        # and the run-id reset that empties it are taken under this lock.
        self._lock = threading.Lock()
        self._reserved = 0
        self.input_schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["fact", "rule", "example"],
                    "description": (
                        "'fact' for something true of the domain or the data, "
                        "'rule' for something every run must obey, 'example' "
                        "for the shape the work is expected to take."
                    ),
                },
                "title": {
                    "type": "string",
                    "description": "Short label for the lesson, for whoever reviews it.",
                },
                "content": {
                    "type": "string",
                    "description": (
                        "The lesson itself, in the imperative, standing on its "
                        "own without this run's context."
                    ),
                },
                "evidence": {
                    "type": "string",
                    "description": (
                        "What happened in this run that taught you this. Shown "
                        "to the reviewer; never rendered into a later prompt."
                    ),
                },
            },
            "required": ["kind", "title", "content"],
        }

    def bind(
        self,
        spec: HarnessSpec,
        *,
        redact: Callable[[str], str],
        journal: Callable[..., Any],
    ) -> None:
        """Hand the tool the running spec, the run's redaction, and its journal.

        Bound by the agent loop for the same reason the notes store is: the
        loop is what knows which spec is executing, which patterns this run
        redacts, and where its journal is. Unbound (``run --dry-run``, an SDK
        caller with no run) the tool fails as a tool error rather than
        inventing a harness to propose against.
        """
        self._spec = spec
        self._redact = redact
        self._journal = journal

    def run(
        self,
        kind: str = "",
        title: str = "",
        content: str = "",
        evidence: str = "",
        run_context: dict[str, Any] | None = None,
        **_: Any,
    ) -> str:
        if self._spec is None:
            raise ToolError(f"{self.name} is not available in this context")
        context = run_context or {}
        run_id = str(context.get("run_id") or "")
        with self._lock:
            if run_id != self._run_id:
                # The registry builds one tool per run, but the cap is a
                # statement about a run, so it is keyed on the run id rather
                # than on the object's lifetime.
                self._run_id = run_id
                self._queued = set()
                self._reserved = 0

        memory = self._spec.memory
        entry = self._entry(kind, title, content, evidence, memory, run_id)

        if not memory.enabled:
            return self._record(
                entry,
                "memory_disabled",
                "this harness has memory turned off, so the lesson was recorded "
                "in the trace but not queued. Nothing else to do — carry on with "
                "the task.",
            )
        caller = context.get("context")
        eval_run_id = caller.get("eval_run_id") if isinstance(caller, dict) else None
        if eval_run_id:
            return self._record(
                entry,
                "eval_run",
                f"this run is part of eval batch {eval_run_id}, so the lesson was "
                "recorded in the trace but not queued: a batch would fill the "
                "review queue with one lesson per case.",
            )
        with self._lock:
            # Reserve the slot here, before the insert that will fill it: two
            # calls in flight at once must not both read the same free slot
            # and both queue against it.
            spent = len(self._queued) + self._reserved
            if spent < self.max_per_run:
                self._reserved += 1
        if spent >= self.max_per_run:
            return self._record(
                entry,
                "cap_reached",
                f"this run has already queued {spent} lessons, its "
                f"limit of {self.max_per_run}. The lesson was recorded in the "
                "trace but not queued.",
            )
        try:
            known = {" ".join(e.content.split()).casefold() for e in memory.entries}
            if " ".join(entry.content.split()).casefold() in known:
                return self._record(
                    entry,
                    "already_known",
                    "this harness already remembers that lesson — it is in the "
                    "memory section of your system prompt. Nothing was queued.",
                )
            return self._queue(entry, context, run_id)
        finally:
            # A call that did not queue gives its slot back; one that did has
            # left its proposal id in ``_queued``, which is what the cap counts.
            with self._lock:
                self._reserved -= 1

    # -- internals --------------------------------------------------------- #
    def _entry(
        self,
        kind: str,
        title: str,
        content: str,
        evidence: str,
        memory: MemoryConfig,
        run_id: str,
    ) -> MemoryEntry:
        """Validate and redact one proposed lesson into a ``MemoryEntry``.

        Redaction runs *before* validation so what is measured against the
        budgets is what would actually be stored — a pattern that expands when
        it is replaced must not slip past ``max_entry_chars``.
        """
        redact = self._redact or (lambda value: value)
        kind = (kind or "").strip().lower()
        title = redact((title or "").strip())
        content = redact((content or "").strip())
        evidence = redact((evidence or "").strip())
        if kind not in ("fact", "rule", "example"):
            raise ToolError(f"kind must be 'fact', 'rule' or 'example' (got {kind!r})")
        if not title or not content:
            raise ToolError("a proposed lesson needs a non-empty title and content")
        if len(content) > memory.max_entry_chars:
            raise ToolError(
                f"the lesson is {len(content)} characters; this harness allows "
                f"{memory.max_entry_chars}. State it more briefly."
            )
        try:
            return MemoryEntry(
                id=self._entry_id(title, content, memory),
                kind=kind,
                title=title,
                content=content,
                source=f"executor:{run_id}" if run_id else "executor",
                evidence=evidence or None,
                created_at=datetime.now(UTC).isoformat(),
            )
        except ValidationError as exc:
            raise ToolError(f"the proposed lesson is not a valid memory entry: {exc}") from exc

    def _entry_id(self, title: str, content: str, memory: MemoryConfig) -> str:
        """A slug from the title, disambiguated against what is already stored.

        A collision is a near-duplicate, not the same lesson (identical content
        is caught before this), so it gets its own id rather than silently
        replacing an entry a reviewer already accepted.
        """
        from hiveloom.errors import SpecError
        from hiveloom.harness.construct import memory_slug

        try:
            slug = memory_slug(title)
        except SpecError as exc:
            raise ToolError(f"{exc} Give the lesson a title with letters or digits.") from exc
        if slug not in {entry.id for entry in memory.entries}:
            return slug
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:6]
        return f"{slug[:57].rstrip('-')}-{digest}"

    def _queue(self, entry: MemoryEntry, context: dict[str, Any], run_id: str) -> str:
        from hiveloom.errors import ProposalQueueError
        from hiveloom.evolve.proposals import create_memory_proposal
        from hiveloom.logging.hive import Hive  # local import: sqlite only when used

        try:
            with Hive(context.get("hive_path")) as hive:
                record = create_memory_proposal(
                    hive,
                    self._spec,
                    str(context.get("harness_dir") or ""),
                    entry,
                    run_id=run_id,
                )
        except ProposalQueueError as exc:
            return self._record(entry, "refused", f"the lesson was not queued: {exc}")
        except Exception as exc:  # noqa: BLE001 - proposing is an aside, not a dependency
            return self._record(
                entry,
                "queue_unavailable",
                f"the review queue is unavailable, so the lesson was recorded in "
                f"the trace but not queued ({exc}).",
            )
        # The queue dedups on the lesson's content, so what comes back may be a
        # row this run — or an earlier one — already filed. The receipt names
        # the run that filed it, which is the honest way to tell the model
        # whether it just added something or found its own suggestion waiting.
        with self._lock:
            duplicate = (
                record.id in self._queued
                or (record.evidence or {}).get("run_id") != run_id
            )
            self._queued.add(record.id)
        if duplicate:
            return self._record(
                entry,
                "already_pending",
                f"an identical lesson is already queued as proposal {record.id}, "
                "awaiting review. Nothing new was queued.",
                proposal_id=record.id,
            )
        return self._record(
            entry,
            "queued",
            f"queued as proposal {record.id} for review as memory entry "
            f"'{entry.id}'. It changes nothing in this run: finish the task on "
            "what you know now.",
            proposal_id=record.id,
        )

    def _record(
        self, entry: MemoryEntry, outcome: str, message: str, proposal_id: str = ""
    ) -> str:
        """Journal what was proposed and what became of it, then answer the model.

        One event carrying the outcome rather than an event per stage: the
        record a fold or a reviewer wants is "the model proposed this, and it
        was/wasn't queued", and an eval run — which never queues — must still
        leave the first half of that behind.
        """
        if self._journal is not None:
            self._journal(
                "memory_proposed",
                id=entry.id,
                kind=entry.kind,
                title=entry.title,
                content=entry.content,
                evidence=entry.evidence or "",
                outcome=outcome,
                proposal_id=proposal_id,
            )
        return message


def make_builtin_tool(
    ref: BuiltinToolRef,
    base: Path,
    *,
    trace_dir: Path | None = None,
    skills: list[str] | None = None,
    confinement: Any = None,
    trace_root: Path | None = None,
    private_paths: list[Path] | None = None,
    run_boundary: RunBoundary | None = None,
) -> Tool:
    """Instantiate the catalog tool named by ``ref`` (builtin or extension)."""
    return ext.build(
        "tools",
        ref.builtin,
        ref.params(),
        ext.BuildContext(
            base=base,
            trace_dir=trace_dir,
            skills=list(skills or []),
            confinement=confinement,
            trace_root=trace_root,
            private_paths=list(private_paths or []),
            run_boundary=run_boundary,
        ),
    )


def _register_factories() -> None:
    ext.register_builtin_factory(
        "tools",
        "file_read",
        lambda _p, ctx: FileReadTool(
            ctx.base,
            trace_dir=ctx.trace_dir,
            private_paths=list(ctx.private_paths or []),
            run_boundary=ctx.run_boundary,
        ),
    )
    ext.register_builtin_factory(
        "tools",
        "file_write",
        lambda _p, ctx: FileWriteTool(
            ctx.base,
            trace_dir=ctx.trace_dir,
            private_paths=list(ctx.private_paths or []),
            run_boundary=ctx.run_boundary,
        ),
    )
    for name, discovery in (("list_dir", ListDirTool), ("glob", GlobTool), ("grep", GrepTool)):
        ext.register_builtin_factory(
            "tools",
            name,
            lambda _p, ctx, cls=discovery: cls(
                ctx.base,
                trace_dir=ctx.trace_dir,
                private_paths=list(ctx.private_paths or []),
                run_boundary=ctx.run_boundary,
            ),
        )
    ext.register_builtin_factory(
        "tools", "load_skill", lambda _p, ctx: LoadSkillTool(ctx.base, ctx.skills)
    )
    ext.register_builtin_factory(
        "tools",
        "notes",
        # Built here from its spec-time limits and bound to the run's storage
        # by the agent loop, which owns the run directory, the redaction
        # patterns and the journal — the same arrangement the spill readers use.
        lambda p, _ctx: NotesTool(
            max_notes=p.get("max_notes", DEFAULT_MAX_NOTES),
            max_note_bytes=p.get("max_note_bytes", 0) or 0,
        ),
    )
    ext.register_builtin_factory(
        "tools",
        "shell",
        lambda p, ctx: ShellTool(
            ctx.base,
            list(p.get("commands", []) or []),
            confinement=ctx.confinement,
            trace_root=ctx.trace_root,
            trace_dir=ctx.trace_dir,
            private_paths=list(ctx.private_paths or []),
            run_boundary=ctx.run_boundary,
        ),
    )
    ext.register_builtin_factory(
        "tools", "http_get", lambda p, ctx: HttpGetTool(ctx.base, list(p.get("hosts", [])))
    )
    ext.register_builtin_factory(
        "tools",
        "recall_runs",
        lambda p, _ctx: RecallRunsTool(
            limit=p.get("limit", 3),
            include_output=p.get("include_output", True),
            scope=p.get("scope", "harness"),
        ),
    )
    ext.register_builtin_factory(
        "tools",
        PROPOSE_MEMORY_TOOL,
        # Built from its spec-time cap and bound by the agent loop to the
        # running spec, this run's redaction and its journal — the arrangement
        # `notes` uses, for the same reason: the loop owns all three.
        lambda p, _ctx: ProposeMemoryTool(
            max_per_run=p.get("max_per_run", _PROPOSE_MEMORY_PER_RUN_DEFAULT),
        ),
    )


_register_factories()
