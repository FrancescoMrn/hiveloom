"""The OpenAPI 3.1 document of one served harness.

``input_schema`` becomes the request's ``input`` and the ``output_schema``
validator's file becomes ``parsed_output``, so a client generated from this
document is typed for the harness it calls.
"""

from __future__ import annotations

from typing import Any

from hiveloom import __version__

_ANY = {"description": "Any JSON value; a string is passed to the harness as it is."}


def _component(name: str, schema: dict[str, Any]) -> dict[str, Any]:
    """``schema`` with its local ``$ref``s pointed at where it is embedded."""
    prefix = f"#/components/schemas/{name}"

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                key: prefix + value[1:]
                if key == "$ref" and isinstance(value, str) and value.startswith("#")
                else walk(value)
                for key, value in node.items()
                if key not in ("$schema", "$id")
            }
        return [walk(item) for item in node] if isinstance(node, list) else node

    return walk(schema)


def _ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/schemas/{name}"}


def _body(schema: dict[str, Any], *, content_type: str = "application/json") -> dict[str, Any]:
    return {"required": True, "content": {content_type: {"schema": schema}}}


def _answers(*pairs: tuple[int, str, dict[str, Any] | None]) -> dict[str, Any]:
    answers: dict[str, Any] = {}
    for status, description, schema in pairs:
        answers[str(status)] = {"description": description}
        if schema is not None:
            answers[str(status)]["content"] = {"application/json": {"schema": schema}}
    answers["default"] = {
        "description": "Error",
        "content": {"application/json": {"schema": _ref("Error")}},
    }
    return answers


def _object(
    properties: dict[str, Any], required: list[str] | None = None, *, closed: bool = False
) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    if closed:
        schema["additionalProperties"] = False
    return schema


def _streaming(schema: str) -> dict[str, Any]:
    line = {"schema": {"type": "string", "description": f"One JSON event per line; last: {schema}"}}
    return {"application/x-ndjson": line, "text/event-stream": line}


def build(
    *,
    slug: str,
    name: str,
    description: str,
    version_hash: str,
    input_schema: dict[str, Any] | None,
    output_schema: dict[str, Any] | None,
) -> dict[str, Any]:
    """The OpenAPI document for the harness served as ``slug``."""
    text, integer, number = {"type": "string"}, {"type": "integer"}, {"type": "number"}
    boolean, moment = {"type": "boolean"}, {"type": "string", "format": "date-time"}
    strings = {"type": "array", "items": text}
    file_ids = {
        **strings,
        "description": "Ids of uploaded files, or bucket://<name>/<path> for a file in a bucket "
        "the project connects.",
    }
    nullable_text = {"type": ["string", "null"]}
    metadata = {"type": "object", "additionalProperties": True}
    mode = {"type": "string", "enum": ["sync", "stream", "async"], "default": "sync"}
    ok = {
        "type": "boolean",
        "description": "True when the run ended with an answer: a checked result, or a reply in "
        "plain words. `kind` says which.",
    }

    def expect(default: str) -> dict[str, Any]:
        return {
            "type": "string",
            "enum": ["any", "result"],
            "default": default,
            "description": "`result`: only the harness's checked output. `any`: also a reply in "
            "plain words, when the message is a question or no result can be given.",
        }

    parsed = (
        {"oneOf": [_ref("HarnessOutput"), {"type": "null"}]}
        if output_schema is not None
        else {
            "description": "Decoded JSON output; null for a reply in plain words, and when the "
            "harness declares no schema."
        }
    )
    outcome_fields = {
        "ok": ok,
        "run_id": text,
        "status": {
            "type": "string",
            "description": "success, verify_failed, guardrail_halt, step_failed, max_turns, "
            "truncated, stopped or error; queued, running or steered while unfinished; "
            "handed_back when the project's router gave the harness a task it returned.",
        },
        "kind": {
            "type": ["string", "null"],
            "enum": ["result", "reply", None],
            "description": "`result` went through every check of the harness; `reply` is plain "
            "words, which no check judged. Null when `ok` is false.",
        },
        "output": {"type": "string", "description": "The raw final text, verified or not."},
        "reason": text,
        "failure_kind": text,
        "turns": integer,
        "cost_usd": number,
        "cost_source": {"type": "string", "enum": ["billed", "estimated", "mixed", "none"]},
        "duration_ms": integer,
        "usage": _ref("Usage"),
        "version_hash": text,
        "warnings": strings,
    }
    schemas: dict[str, Any] = {
        "HarnessInput": _component("HarnessInput", input_schema) if input_schema else dict(_ANY),
        "Usage": _object(
            {
                key: integer
                for key in (
                    "input_tokens",
                    "output_tokens",
                    "cache_read_tokens",
                    "cache_write_tokens",
                )
            }
        ),
        "Error": _object(
            {"ok": {"const": False}, "error": text, "code": text}, ["ok", "error", "code"]
        ),
        "File": _object(
            {
                "ok": boolean,
                "file_id": text,
                "name": text,
                "bytes": integer,
                "sha256": text,
                "created_at": moment,
                "expires_at": nullable_text,
            },
            ["file_id", "name", "bytes", "sha256"],
        ),
        "Collection": _object(
            {
                "ok": boolean,
                "collection": text,
                "primary_key": nullable_text,
                "count": integer,
                "fields": {"type": "array", "items": _object({"name": text, "type": text})},
                "bytes": integer,
                "updated_at": moment,
            }
        ),
        "Session": _object(
            {
                "ok": boolean,
                "session_id": text,
                "external_id": nullable_text,
                "metadata": metadata,
                "file_ids": file_ids,
                "busy": boolean,
                "created_at": moment,
                "updated_at": moment,
            },
            ["session_id", "created_at"],
        ),
        "Reply": _object(
            {
                "role": {"const": "assistant"},
                "content": text,
                "parsed_output": parsed,
                "artifacts": {"type": "array", "items": metadata},
            },
            ["role", "content"],
        ),
        "MessageResult": _object(
            {
                **outcome_fields,
                "input": {
                    "description": "The fields the run worked on: the message's `input`, or what "
                    "its words gave. Null when the harness takes text."
                },
                "missing": {
                    **strings,
                    "description": "Needed fields the message did not give; the answer asks for "
                    "them. Empty when nothing was missing.",
                },
                "session_id": text,
                "message_id": text,
                "reply": {
                    "oneOf": [_ref("Reply"), {"type": "null"}],
                    "description": "Null unless `ok` is true.",
                },
            },
            ["ok", "session_id", "message_id", "status"],
        ),
        "RunResult": _object(
            {
                **outcome_fields,
                "parsed_output": parsed,
                "artifacts": {"type": "array", "items": metadata},
            },
            ["ok", "run_id", "status"],
        ),
        "Accepted": _object(
            {"ok": boolean, "status": text, "run_id": text, "message_id": text, "session_id": text},
            ["ok", "status"],
        ),
        "SessionMessage": _object(
            {
                "message_id": text,
                "role": {"type": "string", "enum": ["user", "assistant"]},
                "content": text,
                "status": text,
                "run_id": nullable_text,
                "input": {},
                "file_ids": file_ids,
                "reply_to": nullable_text,
                "parsed_output": parsed,
                "artifacts": {"type": "array", "items": metadata},
                "created_at": moment,
            },
            ["message_id", "role", "content", "status"],
        ),
    }
    if output_schema is not None:
        schemas["HarnessOutput"] = _component("HarnessOutput", output_schema)

    callback = {**nullable_text, "description": "Receives a signed POST when the work finishes."}
    message = _object(
        {
            "content": text,
            "input": _ref("HarnessInput"),
            "file_ids": file_ids,
            "expect": expect("any"),
            "mode": mode,
            "on_busy": {
                "type": "string",
                "enum": ["queue", "steer", "reject"],
                "default": "queue",
            },
            "callback_url": callback,
        },
        closed=True,
    )
    message["anyOf"] = [{"required": ["content"]}, {"required": ["input"]}]
    first_message = {
        **message,
        "properties": {**message["properties"], "external_id": nullable_text, "metadata": metadata},
    }
    first_message["properties"].pop("on_busy")
    run = _object(
        {
            "input": _ref("HarnessInput"),
            "file_ids": file_ids,
            "attachments": {
                "type": "array",
                "items": _object(
                    {"name": text, "content_base64": text}, ["name", "content_base64"], closed=True
                ),
            },
            "expect": expect("result"),
            "mode": mode,
            "callback_url": callback,
        },
        ["input"],
        closed=True,
    )
    records = _object(
        {"primary_key": nullable_text, "records": {"type": "array", "items": metadata}},
        ["records"],
        closed=True,
    )
    outcome = _object(
        {
            "run_id": text,
            "outcome": {"type": "string", "enum": ["success", "failure"]},
            "detail": text,
            "corrected_output": _ref("HarnessOutput") if output_schema is not None else {},
            "source": text,
        },
        ["run_id", "outcome"],
        closed=True,
    )
    upload = {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": _object(
                    {"file": {"type": "string", "format": "binary"}, "ttl_seconds": integer},
                    ["file"],
                )
            },
            "application/json": {
                "schema": _object(
                    {"name": text, "content_base64": text, "ttl_seconds": integer},
                    ["name", "content_base64"],
                    closed=True,
                )
            },
        },
    }

    def path_parameter(key: str) -> dict[str, Any]:
        return {"name": key, "in": "path", "required": True, "schema": text}

    def query(key: str, schema: dict[str, Any]) -> dict[str, Any]:
        return {"name": key, "in": "query", "schema": schema}

    paging = [
        query("limit", {"type": "integer", "minimum": 1, "maximum": 200, "default": 50}),
        query("after", text),
    ]
    idempotent = [
        {
            "name": "Idempotency-Key",
            "in": "header",
            "schema": {"type": "string", "maxLength": 255},
            "description": "Repeating a request with the same key within 24 hours returns the "
            "first answer instead of running it again.",
        }
    ]

    def operation(
        operation_id: str,
        summary: str,
        answers: dict[str, Any],
        *,
        body: dict[str, Any] | None = None,
        parameters: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "operationId": operation_id,
            "summary": summary,
            "responses": answers,
        }
        if parameters:
            entry["parameters"] = parameters
        if body is not None:
            entry["requestBody"] = body
        return entry

    def listing(key: str, item: str) -> dict[str, Any]:
        return _object(
            {
                "ok": boolean,
                key: {"type": "array", "items": _ref(item)},
                "next": {**nullable_text, "description": "Pass as `after` for the next page."},
            }
        )

    def working(result: str) -> dict[str, Any]:
        answers = _answers(
            (200, "Finished; check `ok` before using the answer", _ref(result)),
            (202, "Accepted (`mode: async`, or steered into the running turn)", _ref("Accepted")),
        )
        answers["200"]["content"].update(_streaming(result))
        return answers

    done = _object({"ok": boolean})
    file_id, collection = path_parameter("file_id"), path_parameter("collection")
    session_id, message_id = path_parameter("session_id"), path_parameter("message_id")
    run_id = path_parameter("run_id")
    base = f"/v1/harnesses/{slug}"
    paths: dict[str, Any] = {
        "/files": {
            "post": operation(
                "uploadFile",
                "Upload a file for later runs and messages",
                _answers((201, "Stored", _ref("File"))),
                body=upload,
                parameters=idempotent,
            ),
            "get": operation(
                "listFiles", "List files", _answers((200, "Files", listing("files", "File"))),
                parameters=paging,
            ),
        },
        "/files/{file_id}": {
            "parameters": [file_id],
            "get": operation("getFile", "File metadata", _answers((200, "File", _ref("File")))),
            "delete": operation("deleteFile", "Delete a file", _answers((200, "Deleted", done))),
        },
        "/data": {
            "get": operation(
                "listCollections",
                "List data collections",
                _answers((200, "Collections", listing("collections", "Collection"))),
            )
        },
        "/data/{collection}": {
            "parameters": [collection],
            "put": operation(
                "replaceCollection",
                "Replace a collection's records",
                _answers((200, "Stored", _ref("Collection"))),
                body=_body(records),
            ),
            "get": operation(
                "getCollection",
                "Record count and fields",
                _answers((200, "Collection", _ref("Collection"))),
            ),
            "delete": operation(
                "deleteCollection", "Delete a collection", _answers((200, "Deleted", done))
            ),
        },
        "/data/{collection}/records": {
            "parameters": [collection],
            "get": operation(
                "listRecords",
                "Read records, in the order they were stored",
                _answers(
                    (
                        200,
                        "Records",
                        _object(
                            {
                                "ok": boolean,
                                "collection": text,
                                "records": {
                                    "type": "array",
                                    "items": {"type": "object", "additionalProperties": True},
                                },
                                "matching": {
                                    **integer,
                                    "description": "How many records match `search` in all.",
                                },
                                "next": {
                                    **nullable_text,
                                    "description": "Pass as `after` for the next page.",
                                },
                            }
                        ),
                    )
                ),
                parameters=[
                    query("search", {**text, "description": "Text any field may hold."}),
                    *paging,
                ],
            ),
        },
        "/data/{collection}/upsert": {
            "parameters": [collection],
            "post": operation(
                "upsertRecords",
                "Insert records, replacing those with the same key",
                _answers((200, "Stored", _ref("Collection"))),
                body=_body(records),
            ),
        },
        "/sessions": {
            "post": operation(
                "createSession",
                "Start a conversation",
                _answers((201, "Created", _ref("Session"))),
                body={
                    **_body(
                        _object(
                            {
                                "external_id": nullable_text,
                                "file_ids": file_ids,
                                "metadata": metadata,
                            },
                            closed=True,
                        )
                    ),
                    "required": False,
                },
                parameters=idempotent,
            ),
            "get": operation(
                "listSessions",
                "List sessions, newest first",
                _answers((200, "Sessions", listing("sessions", "Session"))),
                parameters=[query("external_id", text), *paging],
            ),
        },
        "/sessions/{session_id}": {
            "parameters": [session_id],
            "get": operation(
                "getSession", "One session", _answers((200, "Session", _ref("Session")))
            ),
            "delete": operation(
                "deleteSession",
                "Erase a session, its messages, files it produced and its journals",
                _answers((200, "Erased", done), (202, "A running turn is being stopped", done)),
            ),
        },
        "/sessions/{session_id}/messages": {
            "parameters": [session_id],
            "post": operation(
                "postSessionMessage",
                "Post a message for the harness to process",
                working("MessageResult"),
                body=_body(message),
                parameters=idempotent,
            ),
            "get": operation(
                "listSessionMessages",
                "Message history, oldest first",
                _answers((200, "Messages", listing("messages", "SessionMessage"))),
                parameters=paging,
            ),
        },
        "/messages": {
            "post": operation(
                "postMessage",
                "Post a message in a new session",
                working("MessageResult"),
                body=_body(first_message),
                parameters=idempotent,
            )
        },
        "/messages/{message_id}": {
            "parameters": [message_id],
            "get": operation(
                "getMessage",
                "Status and result of a message",
                _answers((200, "Message", _ref("MessageResult"))),
            ),
        },
        "/runs": {
            "post": operation(
                "createRun",
                "Run once, with no conversation",
                working("RunResult"),
                body=_body(run),
                parameters=idempotent,
            )
        },
        "/runs/{run_id}": {
            "parameters": [run_id],
            "get": operation(
                "getRun", "Status and result of a run", _answers((200, "Run", _ref("RunResult")))
            ),
        },
        "/runs/{run_id}/messages": {
            "parameters": [run_id],
            "post": operation(
                "steerRun",
                "Give a running run a further instruction",
                _answers((200, "Queued for its next turn", done)),
                body=_body(_object({"content": text}, ["content"])),
            ),
        },
        "/runs/{run_id}/stop": {
            "parameters": [run_id],
            "post": operation(
                "stopRun",
                "Stop a running run at its next turn",
                _answers((200, "Stopping", done)),
                body={**_body(_object({"reason": text})), "required": False},
            ),
        },
        "/traces/{run_id}": {
            "parameters": [run_id],
            "get": {
                "operationId": "getTrace",
                "summary": "The run's journal",
                "responses": {
                    "200": {
                        "description": "One JSON event per line",
                        "content": {"application/x-ndjson": {"schema": text}},
                    }
                },
            },
        },
        "/outcomes": {
            "post": operation(
                "recordOutcome",
                "Report what really happened, with the corrected output if there is one",
                _answers((200, "Recorded", done)),
                body=_body(outcome),
                parameters=idempotent,
            )
        },
    }
    return {
        "openapi": "3.1.0",
        "info": {
            "title": name,
            "description": description,
            "version": version_hash,
            "x-hiveloom-version": __version__,
        },
        "servers": [{"url": "/"}],
        "security": [{"bearer": []}, {"apiKey": []}],
        "paths": {f"{base}{path}": item for path, item in paths.items()},
        "components": {
            "securitySchemes": {
                "bearer": {"type": "http", "scheme": "bearer"},
                "apiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key"},
            },
            "schemas": schemas,
        },
    }
