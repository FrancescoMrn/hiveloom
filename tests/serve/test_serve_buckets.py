"""Files that stay in the owner's S3 bucket: read for one run, never kept."""

from __future__ import annotations

import hashlib
import http.server
import json
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
import yaml
from serve_client import Script, build_harness, serving

from hiveloom.errors import SpecError
from hiveloom.harness import construct
from hiveloom.harness.project import PROJECT_FILENAME, ProjectConfig, init_project, load_project
from hiveloom.models.fake import tool_response
from hiveloom.serve import buckets
from hiveloom.serve.errors import ApiError

ORDERS = "bucket://orders/2026/12/orders-1042.csv"
CSV = b"order,total\n1042,12.50\n"


class S3:
    """Answers signed GETs like S3 does. ``objects`` is ``{(bucket, key): bytes}``.
    ``asked`` has the path of each request, its query and its headers."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.asked: list[tuple[str, dict[str, list[str]], dict[str, str]]] = []
        self.refuse: tuple[int, str] | None = None
        self.gate: threading.Event | None = None
        s3 = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                split = urlsplit(self.path)
                bucket, _, key = unquote(split.path).lstrip("/").partition("/")
                s3.asked.append((f"{bucket}/{key}", parse_qs(split.query), dict(self.headers)))
                if s3.gate is not None:
                    s3.gate.wait(10)
                body = s3.objects.get((bucket, key))
                status, code = s3.refuse or ((404, "NoSuchKey") if body is None else (200, ""))
                if status != 200:
                    body = f"<Error><Code>{code}</Code><Message>no</Message></Error>".encode()
                self.send_response(status)
                if status == 307:
                    self.send_header("Location", f"{s3.url}/acme-orders/elsewhere")
                self.send_header("ETag", '"abc123"')
                self.send_header("x-amz-version-id", "v7")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self) -> None:
        if self.gate is not None:
            self.gate.set()
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def s3():
    store = S3()
    store.objects["acme-orders", "incoming/2026/12/orders-1042.csv"] = CSV
    yield store
    store.close()


@pytest.fixture
def project(tmp_path, s3, monkeypatch):
    """A project of one harness that may read files, with the bucket connected."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "not-a-real-secret")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    root = init_project(tmp_path / "hiveloom", "acme").root
    construct.add_tool(build_harness(root / "harnesses" / "orders"), builtin="file_read")
    connect(root, url="s3://acme-orders/incoming", region="eu-central-1", endpoint_url=s3.url)
    return root


def connect(root, **bucket) -> None:
    file = root / PROJECT_FILENAME
    config = yaml.safe_load(file.read_text())
    file.write_text(yaml.safe_dump({**config, "buckets": {"orders": bucket}}))


def reads(path="files/orders-1042.csv"):
    """A model that reads ``path`` once and answers with what it saw."""

    def reply(messages):
        last = messages[-1]["content"]
        if isinstance(last, str) and "Files attached" in last:
            return tool_response("file_read", {"path": path})
        return f"saw: {json.dumps(last)}"

    return Script(reply)


def journal(root):
    (path,) = (root / "harnesses" / "orders" / ".hiveloom" / "traces").glob("run_*.jsonl")
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_a_run_reads_a_file_of_the_bucket(project, s3):
    with serving(project, reads()) as client:
        answer = client.ok("POST", "/v1/messages", {"content": "Check it", "file_ids": [ORDERS]})
    assert "1042,12.50" in answer["reply"]["content"]
    ((asked, query, headers),) = s3.asked
    assert asked == "acme-orders/incoming/2026/12/orders-1042.csv"
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/eu-central-1/s3/aws4_request" in headers["Authorization"]
    assert not any(name.startswith("X-Amz") for name in query), "the address opens nothing"


def test_the_journal_says_which_version_it_was(project, s3):
    with serving(project, reads()) as client:
        client.ok("POST", "/v1/messages", {"content": "Check it", "file_ids": [ORDERS]})
    events = journal(project)
    started = next(e for e in events if e["type"] == "run_started")
    (source,) = started["payload"]["file_sources"]
    assert source == {
        "path": "files/orders-1042.csv",
        "source": ORDERS,
        "bytes": len(CSV),
        "sha256": hashlib.sha256(CSV).hexdigest(),
        "etag": "abc123",
        "version_id": "v7",
    }
    assert "AKIDEXAMPLE" not in json.dumps(events)


def test_nothing_of_the_file_is_kept(project, s3, tmp_path):
    """The journal has what the agent read, by design. The file itself is gone."""
    with serving(project, state_dir=tmp_path / "state") as client:
        client.ok("POST", "/v1/messages", {"content": "Check it", "file_ids": [ORDERS]})
        assert client.ok("GET", "/v1/files")["files"] == []
    kept = [p for p in (tmp_path / "state").rglob("*") if p.is_file()]
    assert kept, "the state itself is there"
    assert not any(b"1042,12.50" in p.read_bytes() for p in kept)


def test_a_conversation_goes_on_with_the_file(project, s3):
    with serving(project, reads()) as client:
        first = client.ok("POST", "/v1/messages", {"content": "Check it", "file_ids": [ORDERS]})
        s3.objects.clear()
        # Gone since: the conversation still works, without it.
        again = client.ok(
            "POST", "/v1/messages", {"content": "And?", "session_id": first["session_id"]}
        )
    assert again["ok"] and len(s3.asked) == 2


@pytest.mark.parametrize(
    ("refuse", "status", "code", "said"),
    [
        (None, 404, "file_not_found", "NoSuchKey"),
        ((403, "AccessDenied"), 404, "file_not_found", "does not let us read it"),
        ((400, "AuthorizationHeaderMalformed"), 500, "bucket_unavailable", "Malformed"),
        ((307, "TemporaryRedirect"), 500, "bucket_unavailable", "TemporaryRedirect"),
    ],
)
def test_a_file_the_bucket_does_not_give_costs_no_model_call(
    project, s3, refuse, status, code, said
):
    s3.objects.clear()
    s3.refuse = refuse
    script = Script()
    with serving(project, script) as client:
        got, answer = client.call(
            "POST", "/v1/messages", {"content": "Check it", "file_ids": [ORDERS]}
        )
    assert (got, answer["code"]) == (status, code)
    assert said in answer["error"]
    assert script.calls == []
    assert len(s3.asked) == 1, "a redirect is not followed"


def test_a_file_over_the_limit_is_refused_and_removed(project, s3, monkeypatch, tmp_path):
    monkeypatch.setattr(buckets, "MAX_FILE_BYTES", 10)
    with serving(project) as client:
        status, answer = client.call(
            "POST", "/v1/messages", {"content": "Check it", "file_ids": [ORDERS]}
        )
    assert (status, answer["code"]) == (413, "too_large")
    client = buckets.s3_client("acme-orders", region="eu-central-1", endpoint_url=s3.url)
    stored = buckets.StoredFile(client, "acme-orders", "incoming/2026/12/orders-1042.csv")
    with pytest.raises(ApiError):
        buckets.download(stored, tmp_path / "x", what="x")
    assert not (tmp_path / "x").exists()


@pytest.mark.parametrize(
    "address",
    [
        "bucket://orders",
        "bucket://orders/",
        "bucket://orders/folder/",
        "bucket://orders/../secrets.csv",
        "bucket://orders/a/../../secrets.csv",
        "bucket://orders/a//b.csv",
        "bucket://orders/./b.csv",
        "bucket://Orders/b.csv",
        "bucket://orders/a\nb.csv",
        "bucket://orders/" + "a" * 1025,
    ],
)
def test_an_address_cannot_leave_the_folder(project, s3, address):
    with serving(project) as client:
        status, answer = client.call(
            "POST", "/v1/messages", {"content": "Check it", "file_ids": [address]}
        )
    assert (status, answer["code"]) == (400, "invalid_file_ids")
    assert s3.asked == []


def test_a_path_is_taken_as_written(project, s3):
    """Encoded dots stay a strange name: they are not decoded into a way out."""
    s3.objects["acme-orders", "incoming/%2e%2e/a b?c#d.csv"] = CSV
    with serving(project, reads("files/a b?c#d.csv")) as client:
        answer = client.ok(
            "POST",
            "/v1/messages",
            {"content": "Check it", "file_ids": ["bucket://orders/%2e%2e/a b?c#d.csv"]},
        )
    assert "1042" in answer["reply"]["content"]
    assert s3.asked[0][0] == "acme-orders/incoming/%2e%2e/a b?c#d.csv"


def test_two_files_of_one_name_both_arrive(project, s3):
    s3.objects["acme-orders", "incoming/a/list.csv"] = b"first"
    s3.objects["acme-orders", "incoming/b/list.csv"] = b"second"
    script = Script()
    with serving(project, script) as client:
        client.ok(
            "POST",
            "/v1/messages",
            {
                "content": "Compare",
                "file_ids": ["bucket://orders/a/list.csv", "bucket://orders/b/list.csv"],
            },
        )
    told = script.calls[0][-1]["content"]
    other = buckets.short_id("bucket://orders/b/list.csv")
    assert "files/list.csv" in told and f"files/list-{other}.csv" in told


def test_a_bucket_nobody_connected(project, s3, tmp_path):
    with serving(project) as client:
        status, answer = client.call(
            "POST", "/v1/messages", {"content": "x", "file_ids": ["bucket://invoices/a.pdf"]}
        )
        assert (status, answer["code"]) == (404, "bucket_not_found")
    with serving(build_harness(tmp_path / "alone")) as client:
        status, answer = client.call("POST", "/v1/runs", {"input": "x", "file_ids": [ORDERS]})
        assert (status, answer["code"]) == (404, "bucket_not_found")


def test_every_way_in_takes_one(project, s3):
    own = "/v1/harnesses/orders"
    with serving(project, reads()) as client:
        run = client.ok("POST", f"{own}/runs", {"input": "Check it", "file_ids": [ORDERS]})
        assert "1042" in run["output"]
        session = client.ok("POST", f"{own}/sessions", {"file_ids": [ORDERS]})["session_id"]
        said = client.ok("POST", f"{own}/sessions/{session}/messages", {"content": "Check it"})
        assert "1042" in said["reply"]["content"]
        queued = client.ok(
            "POST", f"{own}/runs", {"input": "Check it", "file_ids": [ORDERS], "mode": "async"}
        )
        assert "1042" in client.until_done(f"{own}/runs/{queued['run_id']}")["output"]
    assert len(s3.asked) == 3


def test_a_slow_bucket_holds_up_nobody_else(project, s3):
    """The file is fetched without the engine's lock, and a message that brings one
    never joins a running turn, which would have to wait for it."""
    s3.gate = threading.Event()
    own = "/v1/harnesses/orders"
    with serving(project, reads()) as client:
        slow = client.ok(
            "POST", f"{own}/runs", {"input": "x", "file_ids": [ORDERS], "mode": "async"}
        )
        deadline = time.monotonic() + 5
        while not s3.asked and time.monotonic() < deadline:
            time.sleep(0.01)
        began = time.monotonic()
        assert client.ok("POST", f"{own}/messages", {"content": "hello"})["ok"]
        assert time.monotonic() - began < 5
        s3.gate.set()
        assert client.until_done(f"{own}/runs/{slow['run_id']}")["ok"]


def test_too_many_files(project, s3):
    ids = [f"bucket://orders/{n}.csv" for n in range(buckets.MAX_FILES + 1)]
    with serving(project) as client:
        status, answer = client.call("POST", "/v1/messages", {"content": "x", "file_ids": ids})
    assert (status, answer["code"]) == (400, "invalid_file_ids")


def test_an_embedding_server_brings_its_own_access(tmp_path, s3):
    """What the cloud does: the temporary credentials of a role, for one file."""
    folder = build_harness(tmp_path / "orders")
    construct.add_tool(folder, builtin="file_read")
    asked = []

    def access(name, path):
        asked.append((name, path))
        role = {"access_key_id": "ASIAROLE", "secret_access_key": "s", "session_token": "t"}
        client = buckets.s3_client(
            "acme-orders", region="eu-central-1", endpoint_url=s3.url, credentials=role
        )
        return buckets.StoredFile(client, "acme-orders", f"incoming/{path}")

    with serving({"orders": folder}, reads(), bucket_access=access) as client:
        answer = client.ok("POST", "/v1/messages", {"content": "Check it", "file_ids": [ORDERS]})
    assert "1042" in answer["reply"]["content"]
    assert asked == [("orders", "2026/12/orders-1042.csv")]
    ((_, _, headers),) = s3.asked
    assert "Credential=ASIAROLE/" in headers["Authorization"]
    assert headers["X-Amz-Security-Token"] == "t"


@pytest.mark.parametrize("trusted", [True, False])
def test_a_machine_with_a_role_needs_no_keys(project, s3, monkeypatch, tmp_path, trusted):
    """Workload identity: the machine's own token is exchanged for a role, and the
    file is read with what comes back."""
    asked = []

    class STS(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_POST(self) -> None:
            sent = self.rfile.read(int(self.headers["Content-Length"])).decode()
            asked.append((self.headers.get("Authorization"), parse_qs(sent)))
            body = (
                b'<AssumeRoleWithWebIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">'
                b"<AssumeRoleWithWebIdentityResult><Credentials><AccessKeyId>ASIAROLE</AccessKeyId>"
                b"<SecretAccessKey>s</SecretAccessKey><SessionToken>of-the-role</SessionToken>"
                b"<Expiration>2099-01-01T00:00:00Z</Expiration></Credentials>"
                b"</AssumeRoleWithWebIdentityResult></AssumeRoleWithWebIdentityResponse>"
            )
            if not trusted:
                body = b"<ErrorResponse><Error><Code>AccessDenied</Code></Error></ErrorResponse>"
            self.send_response(200 if trusted else 403)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    sts = http.server.ThreadingHTTPServer(("127.0.0.1", 0), STS)
    threading.Thread(target=sts.serve_forever, args=(0.02,), daemon=True).start()
    (tmp_path / "token").write_text("the-token-of-this-machine")
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "none"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none"))
    monkeypatch.setenv("AWS_WEB_IDENTITY_TOKEN_FILE", str(tmp_path / "token"))
    monkeypatch.setenv("AWS_ROLE_ARN", "arn:aws:iam::123456789012:role/reads-orders")
    monkeypatch.setenv("AWS_ENDPOINT_URL_STS", f"http://127.0.0.1:{sts.server_address[1]}")
    try:
        with serving(project, reads()) as client:
            status, answer = client.call(
                "POST", "/v1/messages", {"content": "x", "file_ids": [ORDERS]}
            )
    finally:
        sts.shutdown()
        sts.server_close()
    if not trusted:  # not "the file does not exist", which a 403 of the bucket means
        assert (status, answer["code"]) == (500, "bucket_unavailable")
        assert "refused our identity (AccessDenied)" in answer["error"] and s3.asked == []
        return
    assert status == 200 and "1042" in answer["reply"]["content"]
    ((signature, sent),) = asked
    assert signature is None and sent["WebIdentityToken"] == ["the-token-of-this-machine"]
    assert s3.asked[0][2]["X-Amz-Security-Token"] == "of-the-role"


def test_no_identity_is_a_clear_error(project, monkeypatch, tmp_path):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "none"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none"))
    with serving(project) as client:
        status, answer = client.call("POST", "/v1/messages", {"content": "x", "file_ids": [ORDERS]})
    assert (status, answer["code"]) == (500, "bucket_unavailable")
    assert "credentials" in answer["error"]


def test_the_extra_is_named_when_it_is_missing(monkeypatch):
    import builtins

    real = builtins.__import__

    def without(name, *args, **kwargs):
        if name.startswith("botocore"):
            raise ImportError(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without)
    assert buckets.project_access({}) is None, "a project without buckets needs nothing"
    config = ProjectConfig(project="acme", buckets={"orders": {"url": "s3://acme-orders"}})
    with pytest.raises(SpecError, match=r"hiveloom\[s3\]"):
        buckets.project_access(config.buckets)


@pytest.mark.parametrize(
    ("url", "bucket", "prefix"),
    [
        ("s3://acme-orders", "acme-orders", ""),
        ("s3://acme-orders/", "acme-orders", ""),
        ("s3://acme-orders/incoming", "acme-orders", "incoming/"),
        ("s3://acme-orders/incoming/eu/", "acme-orders", "incoming/eu/"),
    ],
)
def test_the_connected_folder(url, bucket, prefix):
    found = ProjectConfig(project="acme", buckets={"orders": {"url": url}}).buckets["orders"]
    assert (found.bucket, found.prefix) == (bucket, prefix)


@pytest.mark.parametrize(
    "buckets_",
    [
        {"orders": {"url": "https://acme-orders.s3.amazonaws.com"}},
        {"orders": {"url": "s3://Acme_Orders"}},
        {"orders": {"url": "s3://acme-orders/a/../b"}},
        {"orders": {"url": "s3://acme-orders/*"}},
        {"orders": {"url": 's3://acme-orders/a"b'}},
        {"orders": {"url": "s3://acme-orders/a//b"}},
        {"Orders!": {"url": "s3://acme-orders"}},
        {"orders": {"url": "s3://acme-orders", "secret_access_key": "x"}},
    ],
)
def test_what_project_yaml_refuses(buckets_):
    with pytest.raises(ValueError):
        ProjectConfig(project="acme", buckets=buckets_)


@pytest.mark.parametrize(
    ("bucket", "host"),
    [
        ("acme-orders", "acme-orders.s3.eu-central-1.amazonaws.com/in/a%20b.csv"),
        ("acme.orders", "s3.eu-central-1.amazonaws.com/acme.orders/in/a%20b.csv"),
    ],
)
def test_a_read_goes_to_the_bucket_s_own_region(monkeypatch, tmp_path, bucket, host):
    """The global address redirects, or refuses, for a new bucket or region."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "not-a-real-secret")
    config = ProjectConfig(
        project="acme",
        buckets={"orders": {"url": f"s3://{bucket}/in", "region": "eu-central-1"}},
    )
    stored = buckets.project_access(config.buckets)("orders", "a b.csv")
    sent = []

    def stop(request, **_):
        sent.append(request.url)
        raise OSError("nothing leaves a test")

    stored.client.meta.events.register("before-send.s3", stop)
    with pytest.raises(ApiError, match="could not be read: OSError"):
        buckets.download(stored, tmp_path / "x", what="the file")
    assert sent[0] == f"https://{host}"


def test_a_project_without_buckets_does_not_mention_them(tmp_path):
    root = init_project(tmp_path / "hiveloom", "acme").root
    assert "buckets" not in (root / PROJECT_FILENAME).read_text()
    assert load_project(root).config.buckets == {}
