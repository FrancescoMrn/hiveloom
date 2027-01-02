"""Isolated subprocess entry point for ``CodeToolRef(confined=True)`` tools.

Never imported and run in the parent process: ``ConfinedFunctionTool`` spawns
this script via :func:`hiveloom.runtime.safety.confine.run_confined` so neither module-level
code nor the tool call itself inherits host credentials, network access, or
visibility into ``.hiveloom`` / ``$HIVELOOM_HOME``.

Protocol:
* ``--mode describe`` imports the target function inside the sandbox, inspects
  its signature and ``@tool`` decorator metadata, and emits a framed JSON
  description.
* ``--mode execute`` reads JSON ``{"kwargs": {...}}`` from stdin, redirects
  stray ``stdout`` prints during user code execution so they cannot corrupt the
  protocol frame, and emits a framed JSON outcome.
"""

from __future__ import annotations

import argparse
import contextlib
import inspect
import io
import json
import sys
from pathlib import Path
from typing import Any

# Ensure `hiveloom` is importable even when `PYTHONPATH` was scrubbed.
_PKG_ROOT = str(Path(__file__).resolve().parents[2])
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

FRAME_PREFIX = "\n__HIVELOOM_CONFINED_JSON__:"


def _emit(payload: dict[str, Any]) -> None:
    sys.__stdout__.write(FRAME_PREFIX + json.dumps(payload, ensure_ascii=False) + "\n")
    sys.__stdout__.flush()


def _describe(base_dir: Path, code_ref: str) -> dict[str, Any]:
    from hiveloom.spec.loader import _accepts_n_params, import_hook
    from hiveloom.tools.registry import RUN_CONTEXT_PARAM, schema_from_function

    func = import_hook(code_ref, base_dir)
    if not _accepts_n_params(func, 1):
        raise ValueError(f"tool hook {code_ref} must accept at least one parameter")
    meta = getattr(func, "__hiveloom_tool__", {})
    input_schema = schema_from_function(func)
    wants_run_context = RUN_CONTEXT_PARAM in inspect.signature(func).parameters
    handles = [
        name
        for name in meta.get("handles", ())
        if name in input_schema.get("properties", {})
    ]
    return {
        "ok": True,
        "name": func.__name__,
        "description": meta.get("description", ""),
        "tags": list(meta.get("tags", [])),
        "guidelines": meta.get("guidelines", ""),
        "input_schema": input_schema,
        "wants_run_context": wants_run_context,
        "handle_params": handles,
    }


def _execute(base_dir: Path, code_ref: str, raw_stdin: str) -> dict[str, Any]:
    from hiveloom.spec.loader import import_hook
    from hiveloom.tools.registry import ToolError, ToolResult

    envelope = json.loads(raw_stdin) if raw_stdin.strip() else {}
    kwargs = envelope.get("kwargs") or {}
    if not isinstance(kwargs, dict):
        raise ValueError("confined tool stdin payload 'kwargs' must be an object")

    func = import_hook(code_ref, base_dir)
    try:
        result = func(**kwargs)
    except ToolError as exc:
        return {
            "ok": False,
            "kind": "tool_error",
            "message": str(exc),
            "retryable": bool(exc.retryable),
        }
    except Exception as exc:  # noqa: BLE001 - returned as structured tool failure
        return {
            "ok": False,
            "kind": "exception",
            "exc_type": type(exc).__name__,
            "message": str(exc),
        }

    if isinstance(result, ToolResult):
        return {
            "ok": True,
            "kind": "tool_result",
            "payload": result.model_dump(mode="json"),
        }
    return {
        "ok": True,
        "kind": "text",
        "payload": result if isinstance(result, str) else str(result),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hiveloom-confined-worker")
    parser.add_argument("--mode", choices=("describe", "execute"), required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--ref", required=True)
    args = parser.parse_args(argv)

    base_dir = Path(args.base).resolve()
    raw_stdin = sys.stdin.read() if args.mode == "execute" else ""

    captured = io.StringIO()
    try:
        with contextlib.redirect_stdout(captured):
            if args.mode == "describe":
                payload = _describe(base_dir, args.ref)
            else:
                payload = _execute(base_dir, args.ref, raw_stdin)
    except Exception as exc:  # noqa: BLE001 - report load/validation failures cleanly
        _emit(
            {
                "ok": False,
                "kind": "load_error",
                "exc_type": type(exc).__name__,
                "message": str(exc),
            }
        )
        return 1

    _emit(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
