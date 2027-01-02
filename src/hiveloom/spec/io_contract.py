"""What goes into a harness and what comes out, as typed data.

A harness may declare two JSON Schemas: ``input_schema`` (what a caller must
send) and the ``schema_file`` of an ``output_schema`` validator (what the run
must produce). This module is the one place that reads both, turns structured
input into the task text a model sees, and decodes a verified answer back into
an object, so the CLI, the HTTP server and the cloud agree on all of it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hiveloom.errors import SpecError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Sequence

    from hiveloom.spec.schema import HarnessSpec

#: A living-dataset case holds at most this much input; see ``LivingCase``.
MAX_CASE_CHARS = 16_000


class InputSchemaError(ValueError):
    """The caller's structured input does not satisfy the harness's ``input_schema``."""


def load_schema(base: str | Path, relative: str) -> dict[str, Any]:
    """Read and check one JSON Schema file inside a harness folder."""
    import jsonschema

    root = Path(base).resolve()
    path = (root / relative).resolve()
    if root not in path.parents:
        raise SpecError(f"schema file {relative!r} must stay inside the harness folder")
    if not path.is_file():
        raise SpecError(f"schema file not found: {relative}")
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SpecError(f"{relative} is not valid JSON: {exc}") from exc
    if not isinstance(schema, dict):
        raise SpecError(f"{relative} must be a JSON Schema object")
    try:
        jsonschema.validators.validator_for(schema).check_schema(schema)
    except jsonschema.SchemaError as exc:
        raise SpecError(f"{relative} is not a valid JSON Schema: {exc.message}") from exc
    return schema


def input_schema(spec: HarnessSpec, base: str | Path) -> dict[str, Any] | None:
    """The harness's declared input schema, or ``None`` when it takes free text."""
    return load_schema(base, spec.input_schema) if spec.input_schema else None


def output_schema(spec: HarnessSpec, base: str | Path) -> dict[str, Any] | None:
    """The schema of the first ``output_schema`` validator, or ``None``."""
    for ref in spec.verify.validators:
        if getattr(ref, "builtin", None) == "output_schema":
            schema_file = ref.params().get("schema_file")
            if isinstance(schema_file, str):
                return load_schema(base, schema_file)
    return None


def validate_input(value: Any, schema: dict[str, Any] | None) -> None:
    """Raise :class:`InputSchemaError` naming the first field that is wrong."""
    if schema is None:
        return
    import jsonschema

    validator = jsonschema.validators.validator_for(schema)(schema)
    error = next(iter(sorted(validator.iter_errors(value), key=lambda e: list(e.path))), None)
    if error is None:
        return
    where = ".".join(str(part) for part in error.path)
    raise InputSchemaError(
        f"input does not match the harness's input_schema: {where + ': ' if where else ''}"
        f"{error.message}"
    )


def serialize_input(value: Any) -> str:
    """The task text for a caller's ``input``: a string as is, anything else as
    JSON with sorted keys, so equal payloads always give the same text."""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)


def parse_output(output: str) -> Any:
    """The decoded JSON answer, or ``None`` when the text is not JSON."""
    try:
        return json.loads(output)
    except (json.JSONDecodeError, TypeError):
        return None


#: What a caller takes as an answer: only the result the harness declares, or
#: also plain words when the message was not a task for one.
EXPECT_RESULT, EXPECT_ANY = "result", "any"
EXPECTS = (EXPECT_RESULT, EXPECT_ANY)

#: What an answer is: it went through every check, or it is plain words.
RESULT, REPLY = "result", "reply"

_JSON_START = re.compile(r"(?:```[\w-]*\s*)?(?:\{|\[\s*[\[{\"\]\d-])")


def is_result_attempt(output: str) -> bool:
    """Whether ``output`` sets out to be a JSON object or array, valid or not.

    A code fence around it still counts: a model that wraps its record in one
    meant a record, and has to be told so by the checks. JSON inside a sentence
    is part of the sentence.
    """
    return _JSON_START.match(output.strip()) is not None


FILES_NOTE = "Files attached to this task (read-only, in the working directory):"


def describe_files(paths: Sequence[str]) -> str:
    """The note that tells the model which caller files it can read."""
    return "\n".join([FILES_NOTE, *(f"- {path}" for path in paths)]) if paths else ""


def task_text(content: str | None, value: Any, files: Sequence[str] = ()) -> str:
    """The task text for a message and/or its structured input, plus its files."""
    parts = [content] if content else []
    if value is not None:
        parts.append(f"Input:\n{serialize_input(value)}" if content else serialize_input(value))
    if files:
        parts.append(describe_files(files))
    return "\n\n".join(parts)


def split_files(text: str) -> tuple[str, str]:
    """A task text without its note about files, and that note."""
    at = text.rfind(FILES_NOTE)
    return (text[:at].rstrip(), text[at:]) if at >= 0 else (text, "")


def filled_task(message: str, value: Any) -> str:
    """The task text of a message in words and the fields it was turned into.

    The words stay: they can hold more than the fields do. They are left out
    when they say nothing else, because a field holds them all or because they
    were the fields already, written as JSON.
    """
    if value is None:
        return message
    words, files = split_files(message)
    held = isinstance(value, dict) and words in value.values()
    text = task_text(None if held or parse_output(words) == value else words, value)
    return f"{text}\n\n{files}" if files else text


def conversation_task(history: Sequence[dict[str, Any]], message: str) -> str:
    """One standalone task text for a turn that depends on earlier turns.

    A living-dataset case is replayed as a single input. A later turn of a
    conversation means nothing without the turns before it, so they are
    written into the text, dropping the oldest ones if they do not fit.
    """
    turns = [
        f"{turn.get('role')}: {turn['content']}"
        for turn in history
        if isinstance(turn.get("content"), str)
    ]
    if not turns:
        return message
    head, tail = "Conversation so far:\n", f"\n\nCurrent message:\n{message}"
    room = MAX_CASE_CHARS - len(head) - len(tail)
    kept: list[str] = []
    for turn in reversed(turns):
        if len(turn) + 1 > room:
            break
        kept.append(turn)
        room -= len(turn) + 1
    return head + "\n".join(reversed(kept)) + tail if kept else message
