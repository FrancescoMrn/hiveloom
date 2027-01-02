"""Error types and process exit codes shared across hiveloom.

Exit codes are part of the CLI contract (see section 6 of the build spec):
agents driving the CLI branch on them, so they are defined once here.
"""

from __future__ import annotations


class ExitCode:
    """Canonical process exit codes for the ``hiveloom`` CLI."""

    OK = 0
    VERIFY_FAILED = 1
    GUARDRAIL_HALT = 2
    SPEC_ERROR = 3
    RUNTIME_ERROR = 4
    # An eval run or resume stopped by Ctrl-C, SIGTERM or SIGHUP (the shell's 128 + SIGINT).
    INTERRUPTED = 130


class HiveloomError(Exception):
    """Base class for all hiveloom errors."""


class SpecError(HiveloomError):
    """Raised when a harness spec is invalid or cannot be loaded.

    The message is expected to be human-readable and actionable — it is
    surfaced verbatim to the CLI user (or the agent driving the CLI).
    """


class CatalogError(HiveloomError):
    """Raised when a referenced builtin (tool/guardrail/validator/policy) is unknown."""


class ProposalQueueError(SpecError):
    """Raised for a caller mistake against the proposal queue.

    Covers an unknown proposal id, a proposal that is no longer pending, or a
    proposal whose stored ``spec_version_hash`` no longer matches the live
    harness (the harness changed since the proposal was drafted — regenerate
    it). Subclasses :class:`SpecError` so the CLI's ``_guard`` maps it to
    :class:`ExitCode.SPEC_ERROR`, same as other actionable caller errors.

    Distinct from :class:`hiveloom.evolve.evolver.ProposalError`, which is
    raised when the *model's* proposal content is malformed.
    """


class McpError(HiveloomError):
    """Raised when a declared MCP server is unavailable or misbehaves at runtime.

    The spec reference validated fine; this is a runtime failure (exit 4) —
    connecting to the declared server, or the process/network behind it,
    failed.
    """
