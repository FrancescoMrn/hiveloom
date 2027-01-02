"""`hiveloom serve` connection handling: kept-alive sockets and IPv6 binds.

An error answered before the request body is read (401, 404, an oversized
body) must not leave that body in the socket, where it would be parsed as
the next request on a kept-alive connection. And the server binds an IPv6
host (dual stack for ``::``), which Fly's private network needs.
"""

from __future__ import annotations

import http.client
import json
import shutil
import socket
import threading
from pathlib import Path

import pytest
from fixture_paths import HARNESSES

from hiveloom.models.fake import FakeModelProvider, text_response, tool_response
from hiveloom.serve import HarnessServer
from hiveloom.serve import simple as serve_simple

EXAMPLE_HARNESS = HARNESSES / "example-summarizer"

_VALID_SUMMARY = json.dumps(
    {"title": "Fox", "summary": "A fox jumps a dog.", "key_points": ["fox", "dog"]}
)
_LONG_INPUT = "The quick brown fox jumps over the lazy dog. " * 5


def _make_harness(tmp_path: Path) -> Path:
    target = tmp_path / "summarizer"
    shutil.copytree(EXAMPLE_HARNESS, target)
    (target / "notes.txt").write_text("The quick brown fox jumps over the lazy dog. " * 20)
    return target


def _factory() -> FakeModelProvider:
    return FakeModelProvider(
        [
            tool_response("file_read", {"path": "notes.txt"}, call_id="c1"),
            text_response(_VALID_SUMMARY),
        ]
    )


def _start(srv: HarnessServer):
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return thread


def _stop(srv: HarnessServer, thread: threading.Thread) -> None:
    srv.shutdown()
    srv.server_close()
    thread.join(timeout=5)


@pytest.fixture()
def keyed_server(tmp_path):
    srv = HarnessServer(
        _make_harness(tmp_path), port=0, api_key="sekret", provider_factory=_factory
    )
    thread = _start(srv)
    yield srv
    _stop(srv, thread)


def _request(conn: http.client.HTTPConnection, path: str, body: dict, headers: dict | None = None):
    conn.request(
        "POST",
        path,
        body=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    response = conn.getresponse()
    return response.status, response.getheader("Connection"), response.read()


def test_early_errors_leave_a_kept_alive_connection_usable(keyed_server):
    conn = http.client.HTTPConnection("127.0.0.1", keyed_server.server_address[1], timeout=10)
    try:
        # 401 and 404 are answered before the handler reads the body.
        status, _, _ = _request(conn, "/runs", {"input": _LONG_INPUT})
        assert status == 401
        status, _, _ = _request(conn, "/runs/run_x/stop", {"reason": "x" * 2000}, {})
        assert status == 401
        status, _, _ = _request(conn, "/nowhere", {"input": "y" * 5000})
        assert status == 404
        # The same socket still carries a clean request.
        status, connection, raw = _request(
            conn, "/runs", {"input": _LONG_INPUT}, {"Authorization": "Bearer sekret"}
        )
        assert status == 200, raw
        assert connection != "close"
        assert json.loads(raw)["status"] == "success"
    finally:
        conn.close()


def test_an_oversized_unread_body_closes_the_connection(keyed_server, monkeypatch):
    monkeypatch.setattr(serve_simple, "MAX_BODY_BYTES", 1024)
    port = keyed_server.server_address[1]
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(
            b"POST /runs HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer sekret\r\n"
            b"Content-Type: application/json\r\nContent-Length: 4096\r\n\r\n" + b"{" * 512
        )
        received = b""
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break  # the server closed it instead of parsing the rest as a request
            received += chunk
    head = received.split(b"\r\n\r\n", 1)[0].decode()
    assert head.startswith("HTTP/1.1 400")
    assert "Connection: close" in head


def _ipv6_available() -> bool:
    if not socket.has_ipv6:
        return False
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


@pytest.mark.skipif(not _ipv6_available(), reason="no IPv6 loopback on this host")
def test_ipv6_host_binds_dual_stack(tmp_path):
    srv = HarnessServer(_make_harness(tmp_path), host="::", port=0, provider_factory=_factory)
    thread = _start(srv)
    try:
        assert srv.address_family == socket.AF_INET6
        port = srv.server_address[1]
        for host in ("::1", "127.0.0.1"):  # IPv6, and IPv4 through the same socket
            conn = http.client.HTTPConnection(host, port, timeout=10)
            conn.request("GET", "/healthz")
            response = conn.getresponse()
            assert response.status == 200
            assert json.loads(response.read())["name"] == "example-summarizer"
            conn.close()
    finally:
        _stop(srv, thread)


@pytest.mark.skipif(not _ipv6_available(), reason="no IPv6 loopback on this host")
def test_bracketed_ipv6_host_and_ipv4_default(tmp_path):
    harness = _make_harness(tmp_path)
    srv = HarnessServer(harness, host="[::1]", port=0, provider_factory=_factory)
    try:
        assert srv.address_family == socket.AF_INET6
        assert srv.server_address[0] == "::1"
    finally:
        srv.server_close()
    plain = HarnessServer(harness, port=0, provider_factory=_factory)
    try:
        assert plain.address_family == socket.AF_INET
        assert plain.server_address[0] == "127.0.0.1"
    finally:
        plain.server_close()
