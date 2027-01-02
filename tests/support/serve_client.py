"""A small client and harness builder shared by the ``hiveloom serve`` tests."""

from __future__ import annotations

import contextlib
import http.client
import http.server
import json
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from hiveloom.harness import construct
from hiveloom.models.fake import FakeModelProvider, text_response
from hiveloom.serve import HarnessServer

KEY = "sekret"
OUTPUT_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["total", "currency"],
    "properties": {"total": {"type": "number"}, "currency": {"$ref": "#/$defs/code"}},
    "$defs": {"code": {"type": "string", "pattern": "^[A-Z]{3}$"}},
}


def build_harness(directory: Path, *, output_schema: bool = False) -> Path:
    construct.init_harness(directory, name=directory.name, task="Do a small thing.")
    if output_schema:
        (directory / "schemas" / "output.json").write_text(json.dumps(OUTPUT_SCHEMA))
        construct.add_validator(
            directory, builtin="output_schema", schema_file="./schemas/output.json"
        )
    return directory


class Script:
    """A provider factory whose replies are decided per model call, across runs.

    ``reply`` gets the messages of the call and returns text or a
    ``ModelResponse``; every call is recorded in ``calls``.
    """

    def __init__(self, reply: Callable[[list[dict[str, Any]]], Any] | None = None) -> None:
        self.reply = reply or (lambda messages: f"answer to: {messages[-1]['content']}")
        self.calls: list[list[dict[str, Any]]] = []

    def __call__(self) -> FakeModelProvider:
        script = self

        class Provider(FakeModelProvider):
            def complete(self, *, system, messages, tools, config):  # noqa: ANN001
                script.calls.append(json.loads(json.dumps(messages)))
                answer = script.reply(messages)
                return text_response(answer) if isinstance(answer, str) else answer

        return Provider([])


class Client:
    def __init__(self, server: HarnessServer, key: str | None = KEY) -> None:
        self.port = server.server_address[1]
        self.key = key

    def raw(
        self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        sent = {"X-API-Key": self.key} if self.key else {}
        if body is not None and not isinstance(body, bytes):
            body, sent["Content-Type"] = json.dumps(body).encode(), "application/json"
        sent.update(headers or {})
        try:
            connection.request(method, path, body=body, headers=sent)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def call(
        self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None
    ) -> tuple[int, dict[str, Any]]:
        status, _headers, raw = self.raw(method, path, body, headers)
        return status, json.loads(raw)

    def ok(self, method: str, path: str, body: Any = None, **headers: str) -> dict[str, Any]:
        status, payload = self.call(method, path, body, headers)
        assert status < 300, (status, payload)
        return payload

    def until_done(self, path: str, *, seconds: float = 15) -> dict[str, Any]:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            payload = self.ok("GET", path)
            if payload["status"] not in ("queued", "running", "steered"):
                return payload
            time.sleep(0.02)
        raise AssertionError(f"{path} did not finish: {payload}")


@contextlib.contextmanager
def serving(target: Any, factory: Any = None, **options: Any) -> Iterator[Client]:
    options.setdefault("api_key", KEY)
    server = HarnessServer(target, port=0, provider_factory=factory or Script(), **options)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    client = Client(server, options["api_key"])
    client.server = server
    try:
        yield client
    finally:
        server.shutdown()
        server.engine.drain(5)
        server.server_close()
        thread.join(timeout=5)


class Receiver:
    """A webhook endpoint. ``statuses`` are answered in order, then 200."""

    def __init__(self, statuses: tuple[int, ...] = ()) -> None:
        self.received: list[tuple[dict[str, str], bytes]] = []
        self._arrived = threading.Semaphore(0)
        pending, receiver = list(statuses), self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(pending.pop(0) if pending else 200)
                self.end_headers()
                receiver.received.append((dict(self.headers), body))
                receiver._arrived.release()

            def log_message(self, *args: Any) -> None:
                pass

        self._server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/hook"
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    def wait(self) -> tuple[dict[str, str], dict[str, Any]]:
        assert self._arrived.acquire(timeout=15), "no webhook arrived"
        headers, body = self.received[-1]
        return headers, json.loads(body)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
