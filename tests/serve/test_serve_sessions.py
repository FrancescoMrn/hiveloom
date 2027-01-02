"""Sessions, messages, queueing, steering, webhooks and restarts of `hiveloom serve`."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from serve_client import KEY, Client, Receiver, Script, build_harness, serving

from hiveloom.logging.hive import Hive
from hiveloom.models.fake import tool_response
from hiveloom.models.provider import ProviderError
from hiveloom.serve import HarnessServer, webhooks
from hiveloom.serve.stores import HarnessState

TOTAL = json.dumps({"total": 12.5, "currency": "EUR"})


class Gate(Script):
    """Holds the first model call until the test opens it."""

    def __init__(self, reply=None) -> None:
        super().__init__(self._gated)
        self.entered, self.open = threading.Event(), threading.Event()
        self._reply = reply or (lambda messages: f"answer to: {messages[-1]['content']}")

    def _gated(self, messages):
        if not self.entered.is_set():
            self.entered.set()
            assert self.open.wait(15)
        return self._reply(messages)


def _session(client: Client, **body) -> str:
    return client.ok("POST", "/v1/sessions", body)["session_id"]


def test_a_session_keeps_the_conversation(tmp_path):
    script = Script()
    with serving(build_harness(tmp_path / "desk"), script) as client:
        ses = _session(client, external_id="ticket_1", metadata={"tenant": "org_42"})
        first = client.ok("POST", f"/v1/sessions/{ses}/messages", {"content": "hello"})
        second = client.ok(
            "POST", f"/v1/harnesses/desk/sessions/{ses}/messages", {"content": "and now?"}
        )
        history = client.ok("GET", f"/v1/sessions/{ses}/messages")
        page = client.ok("GET", f"/v1/sessions/{ses}/messages?limit=3")
        rest = client.ok("GET", f"/v1/sessions/{ses}/messages?after={page['next']}")
        found = client.ok("GET", "/v1/sessions?external_id=ticket_1")
        missing = client.ok("GET", "/v1/sessions?external_id=other")

    assert first["ok"] and first["status"] == "success"
    assert first["reply"]["content"] == "answer to: hello"
    assert first["usage"]["input_tokens"] == 100 and first["usage"]["output_tokens"] == 20
    assert first["cost_usd"] > 0 and first["run_id"].startswith("run_")
    assert "trace_path" not in json.dumps(first)
    assert [m["content"] for m in script.calls[1]] == ["hello", "answer to: hello", "and now?"]
    assert [m["role"] for m in history["messages"]] == ["user", "assistant"] * 2
    assert history["messages"][3]["reply_to"] == second["message_id"]
    assert history["next"] is None
    assert [m["message_id"] for m in rest["messages"]] == [history["messages"][3]["message_id"]]
    assert [s["session_id"] for s in found["sessions"]] == [ses]
    assert found["sessions"][0]["metadata"] == {"tenant": "org_42"}
    assert missing["sessions"] == []


def test_a_message_can_carry_structured_input_and_typed_output(tmp_path):
    script = Script(lambda messages: TOTAL)
    with serving(build_harness(tmp_path / "h", output_schema=True), script) as client:
        answer = client.ok(
            "POST", "/v1/messages", {"content": "Sum it.", "input": {"b": 2, "a": 1}}
        )
        again = client.ok("GET", f"/v1/messages/{answer['message_id']}")
        run = client.ok("GET", f"/v1/runs/{answer['run_id']}")
    assert answer["reply"]["parsed_output"] == {"total": 12.5, "currency": "EUR"}
    assert answer["session_id"].startswith("ses_")
    assert script.calls[0][-1]["content"] == 'Sum it.\n\nInput:\n{\n  "a": 1,\n  "b": 2\n}'
    assert again == answer
    assert run["parsed_output"] == {"total": 12.5, "currency": "EUR"} and run["execution"]


def test_an_unverified_answer_is_never_offered_as_the_reply(tmp_path):
    with serving(
        build_harness(tmp_path / "h", output_schema=True), Script(lambda m: "not json")
    ) as client:
        ses = _session(client)
        status, answer = client.call(
            "POST", f"/v1/sessions/{ses}/messages", {"content": "go", "expect": "result"}
        )
        history = client.ok("GET", f"/v1/sessions/{ses}/messages")["messages"]
    assert status == 200 and answer["ok"] is False
    assert answer["status"] == "verify_failed" and answer["reply"] is None
    assert answer["output"] == "not json"
    assert [m["role"] for m in history] == ["user"] and history[0]["status"] == "verify_failed"


def test_a_message_takes_words_and_a_run_asks_for_the_result(tmp_path):
    script = Script(lambda m: TOTAL if "invoice" in m[-1]["content"] else "Which one?")
    with serving(build_harness(tmp_path / "h", output_schema=True), script) as client:
        ses = _session(client)
        path = f"/v1/sessions/{ses}/messages"
        asked = client.ok("POST", path, {"content": "What is the total?"})
        given = client.ok("POST", path, {"content": "invoice 7"})
        again = client.ok("GET", f"/v1/messages/{asked['message_id']}")
        strict = client.ok("POST", "/v1/runs", {"input": "What is the total?"})
        opened = client.ok("POST", "/v1/runs", {"input": "Which?", "expect": "any"})
        refused = client.call("POST", "/v1/runs", {"input": "x", "expect": "json"})
    assert (asked["ok"], asked["kind"]) == (True, "reply")
    assert asked["reply"]["content"] == "Which one?" and asked["reply"]["parsed_output"] is None
    assert (given["kind"], given["reply"]["parsed_output"]) == ("result", json.loads(TOTAL))
    assert again == asked
    assert (strict["status"], strict["kind"]) == ("verify_failed", None)
    assert (opened["kind"], opened["parsed_output"]) == ("reply", None)
    assert refused[0] == 400 and refused[1]["code"] == "invalid_expect"


def test_a_failed_turn_keeps_what_the_user_said(tmp_path):
    answers = iter(["nope", "nope", "nope", "nope", TOTAL])
    script = Script(lambda messages: next(answers))
    harness = build_harness(tmp_path / "h", output_schema=True)
    with serving(harness, script) as client:
        ses = _session(client)
        strict = {"expect": "result"}
        failed = client.ok(
            "POST", f"/v1/sessions/{ses}/messages", {"content": "it is in EUR", **strict}
        )
        while failed["status"] != "success" and len(script.calls) < 5:
            failed = client.ok(
                "POST", f"/v1/sessions/{ses}/messages", {"content": "again", **strict}
            )
    last = script.calls[-1]
    assert last[0]["content"] == "it is in EUR"
    assert last[1]["role"] == "assistant" and "No answer was sent" in last[1]["content"]


def test_queued_messages_run_in_order_and_see_each_other(tmp_path):
    gate = Gate()
    with serving(build_harness(tmp_path / "h"), gate) as client, ThreadPoolExecutor() as pool:
        ses = _session(client)
        path = f"/v1/sessions/{ses}/messages"
        first = pool.submit(client.ok, "POST", path, {"content": "one"})
        assert gate.entered.wait(10)
        queued = client.call("POST", path, {"content": "two", "mode": "async"})
        third = pool.submit(client.ok, "POST", path, {"content": "three"})
        while not client.ok("GET", f"/v1/sessions/{ses}")["busy"]:
            pass
        gate.open.set()
        assert first.result(20)["reply"]["content"] == "answer to: one"
        assert third.result(20)["reply"]["content"] == "answer to: three"
        second = client.until_done(f"/v1/messages/{queued[1]['message_id']}")
    assert queued[0] == 202 and queued[1]["status"] == "queued"
    assert second["reply"]["content"] == "answer to: two"
    # "two" arrived before "one" was answered, and still has to see that answer.
    assert [m["content"] for m in gate.calls[1]] == ["one", "answer to: one", "two"]
    assert [m["content"] for m in gate.calls[2]] == [
        "one", "answer to: one", "two", "answer to: two", "three",
    ]  # fmt: skip


def test_reject_answers_409_while_busy(tmp_path):
    gate = Gate()
    with serving(build_harness(tmp_path / "h"), gate) as client, ThreadPoolExecutor() as pool:
        ses = _session(client)
        path = f"/v1/sessions/{ses}/messages"
        first = pool.submit(client.ok, "POST", path, {"content": "one"})
        assert gate.entered.wait(10)
        status, refused = client.call("POST", path, {"content": "two", "on_busy": "reject"})
        gate.open.set()
        first.result(20)
        history = client.ok("GET", path)["messages"]
    assert status == 409 and refused["code"] == "session_busy"
    assert len(history) == 2  # the refused message was not stored


def test_steering_joins_the_running_turn(tmp_path):
    seen: list[str] = []

    def reply(messages):
        seen.append(json.dumps(messages))
        if len(seen) == 1:
            return tool_response("file_read", {"path": "README.md"}, call_id="c1")
        return "done"

    gate = Gate(reply)
    harness = build_harness(tmp_path / "h")
    from hiveloom.harness import construct

    construct.add_tool(harness, builtin="file_read")
    with serving(harness, gate) as client, ThreadPoolExecutor() as pool:
        ses = _session(client)
        path = f"/v1/sessions/{ses}/messages"
        first = pool.submit(client.ok, "POST", path, {"content": "one"})
        assert gate.entered.wait(10)
        status, steered = client.call(
            "POST", path, {"content": "only EUR please", "on_busy": "steer"}
        )
        waiting = client.ok("GET", f"/v1/messages/{steered['message_id']}")
        gate.open.set()
        answer = first.result(20)
        joined = client.ok("GET", f"/v1/messages/{steered['message_id']}")
        client.ok("POST", path, {"content": "next"})
    assert status == 202 and steered["status"] == waiting["status"] == "steered"
    assert steered["run_id"] == answer["run_id"] == joined["run_id"]
    assert "only EUR please" in seen[1] and joined["status"] == "success"
    # Later turns see both messages as what the user said in that turn.
    assert gate.calls[-1][0]["content"] == "one\n\nonly EUR please"


def test_a_steering_message_the_run_never_read_gets_its_own_turn(tmp_path):
    gate = Gate()
    receiver = Receiver()
    try:
        with serving(build_harness(tmp_path / "h"), gate) as client, ThreadPoolExecutor() as pool:
            ses = _session(client)
            path = f"/v1/sessions/{ses}/messages"
            first = pool.submit(client.ok, "POST", path, {"content": "one"})
            assert gate.entered.wait(10)
            # The run's only model call is already under way: it will not read this.
            _status, late = client.call(
                "POST",
                path,
                {"content": "late", "on_busy": "steer", "callback_url": receiver.url},
            )
            gate.open.set()
            answer = first.result(20)
            own = client.until_done(f"/v1/messages/{late['message_id']}")
            _headers, event = receiver.wait()
    finally:
        receiver.close()
    assert own["run_id"] != answer["run_id"]
    assert own["reply"]["content"] == "answer to: late"
    assert [m["content"] for m in gate.calls[1]] == ["one", "answer to: one", "late"]
    assert event["message_id"] == late["message_id"] and event["run_id"] == own["run_id"]


def test_async_result_is_delivered_signed_and_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(webhooks, "RETRY_DELAYS", (0.05, 0.05))
    receiver = Receiver(statuses=(500,))
    try:
        with serving(build_harness(tmp_path / "h"), webhook_secret="hook-secret") as client:
            status, accepted = client.call(
                "POST",
                "/v1/messages",
                {"content": "hi", "mode": "async", "callback_url": receiver.url},
            )
            receiver.wait()
            headers, event = receiver.wait()
            deadline = threading.Event()
            for _ in range(100):
                polled = client.until_done(f"/v1/messages/{accepted['message_id']}")
                if polled["callback"]["status"] == "delivered":
                    break
                deadline.wait(0.05)
    finally:
        receiver.close()
    assert status == 202
    body = receiver.received[-1][1]
    expected = hmac.new(b"hook-secret", body, hashlib.sha256).hexdigest()
    assert headers["X-Hiveloom-Signature"] == f"sha256={expected}"
    assert receiver.received[0][1] == body  # a retry is the same event, byte for byte
    assert headers["X-Hiveloom-Event-Id"] == event["event_id"]
    assert event["type"] == "message.completed" and event["harness"] == "h"
    assert event["reply"]["content"] == "answer to: hi"
    assert polled["callback"] == {"status": "delivered", "attempts": 2, "last_error": ""}


def test_callbacks_need_a_secret_and_a_real_url(tmp_path, monkeypatch):
    monkeypatch.delenv("HIVELOOM_API_KEY", raising=False)
    body = {"content": "hi", "mode": "async", "callback_url": "http://127.0.0.1:9/x"}
    with serving(build_harness(tmp_path / "h"), api_key=None) as client:
        assert client.call("POST", "/v1/messages", body)[1]["code"] == "webhook_secret_missing"
    with serving(tmp_path / "h") as client:
        for url in ("ftp://x/y", "/relative", "http://user:pw@host/", 7):
            status, refused = client.call("POST", "/v1/messages", {**body, "callback_url": url})
            assert (status, refused["code"]) == (400, "invalid_callback_url"), url
    with serving(tmp_path / "h", execution_mode="cloud_managed") as client:
        # A shared host must not be used to reach plain-HTTP or internal targets.
        assert client.call("POST", "/v1/messages", body)[1]["code"] == "invalid_callback_url"
    delivered, error = webhooks.deliver(
        "https://localhost/x", b"{}", secret="s", event_id="e", public_only=True
    )
    assert not delivered and "non-public" in error


def test_streams_as_ndjson_or_server_sent_events(tmp_path):
    with serving(build_harness(tmp_path / "h")) as client:
        body = {"content": "hi", "mode": "stream"}
        _status, headers, raw = client.raw("POST", "/v1/messages", body)
        _status, sse_headers, sse = client.raw(
            "POST", "/v1/messages", body, {"Accept": "text/event-stream"}
        )
    lines = [json.loads(line) for line in raw.splitlines()]
    assert headers["Content-Type"] == "application/x-ndjson"
    assert lines[0]["type"] == "message_accepted" and lines[1]["type"] == "run_started"
    assert lines[-1]["type"] == "message_completed"
    assert lines[-1]["reply"]["content"] == "answer to: hi"
    assert lines[0]["message_id"] == lines[-1]["message_id"]
    events = [block.split("\n") for block in sse.decode().strip().split("\n\n")]
    assert sse_headers["Content-Type"] == "text/event-stream"
    assert events[0][0] == "event: message_accepted"
    assert events[-1][0] == "event: message_completed"
    assert json.loads(events[-1][1].removeprefix("data: "))["ok"] is True


def test_an_idempotency_key_runs_the_work_once(tmp_path):
    gate = Gate()
    key = {"Idempotency-Key": "k-1"}
    with serving(build_harness(tmp_path / "h"), gate) as client, ThreadPoolExecutor() as pool:
        first = pool.submit(client.call, "POST", "/v1/messages", {"content": "x"}, key)
        assert gate.entered.wait(10)
        status, busy = client.call("POST", "/v1/messages", {"content": "x"}, key)
        gate.open.set()
        original = first.result(20)
        replay = client.raw("POST", "/v1/messages", {"content": "x"}, key)
        reused = client.call("POST", "/v1/messages", {"content": "other"}, key)
        sessions = client.ok("GET", "/v1/sessions")["sessions"]
    assert (status, busy["code"]) == (409, "idempotency_in_progress")
    assert json.loads(replay[2]) == original[1] and replay[1]["Idempotent-Replayed"] == "true"
    assert reused[0] == 422 and reused[1]["code"] == "idempotency_key_reused"
    assert len(gate.calls) == 1 and len(sessions) == 1


def test_a_run_that_errored_can_be_retried_with_its_key(tmp_path):
    outcomes = iter([ProviderError("upstream is down"), "fine"])

    def reply(messages):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    key = {"Idempotency-Key": "k-2"}
    with serving(build_harness(tmp_path / "h"), Script(reply)) as client:
        _status, failed = client.call("POST", "/v1/runs", {"input": "x"}, key)
        _status, retried = client.call("POST", "/v1/runs", {"input": "x"}, key)
    assert failed["status"] == "error" and failed["failure_kind"] == "provider_error"
    assert retried["status"] == "success"


def test_queued_work_survives_a_restart_and_interrupted_work_is_reported(tmp_path):
    harness = build_harness(tmp_path / "h")
    state = HarnessState(harness / ".hiveloom" / "serve")
    store = state.sessions
    ses = store.create(external_id=None, metadata={}, file_ids=[])["session_id"]
    messages = {}
    for run_id, text in (("run_aaaaaaaaaaaaaaaa", "cut off"), ("run_bbbbbbbbbbbbbbbb", "waiting")):
        messages[text] = store.add_user_message(
            session_id=ses, content=text, input_value=None, text=text, file_ids=[],
            status="queued", run_id=run_id,
        )  # fmt: skip
        store.add_run(
            run_id=run_id,
            request={
                "text": text, "input": None, "conversation": None, "files": {}, "attachments": [],
            },
            mode="async",
            trigger="api",
            session_id=ses,
            message_id=messages[text],
        )  # fmt: skip
    store.start_run("run_aaaaaaaaaaaaaaaa", started_at="2026-01-01T00:00:00Z")
    state.close()

    script = Script()
    with serving(harness, script) as client:
        cut = client.ok("GET", f"/v1/messages/{messages['cut off']}")
        done = client.until_done(f"/v1/messages/{messages['waiting']}")
    assert cut["ok"] is False and cut["status"] == "error"
    assert cut["failure_kind"] == "interrupted"
    assert done["reply"]["content"] == "answer to: waiting"
    assert len(script.calls) == 1  # interrupted work was not silently run again


def test_deleting_a_session_erases_its_traces_too(tmp_path):
    harness = build_harness(tmp_path / "h")
    from hiveloom.evolve.autopilot.dataset import LivingDataset
    from hiveloom.harness import construct

    construct.set_value(harness, "evolution.autopilot.enabled", True)
    with serving(harness) as client:
        ses = _session(client)
        run = client.ok("POST", f"/v1/sessions/{ses}/messages", {"content": "my iban is X"})
        journal = harness / ".hiveloom" / "traces" / f"{run['run_id']}.jsonl"
        assert journal.is_file() and LivingDataset(harness).regression()
        gone = client.ok("DELETE", f"/v1/sessions/{ses}")
        after = [
            client.call("GET", path)[0]
            for path in (
                f"/v1/sessions/{ses}",
                f"/v1/sessions/{ses}/messages",
                f"/v1/messages/{run['message_id']}",
                f"/v1/runs/{run['run_id']}",
                f"/v1/traces/{run['run_id']}",
            )
        ]
    assert gone["deleted"] is True and after == [404] * 5
    assert not journal.exists() and not LivingDataset(harness).regression()
    with Hive() as hive:
        assert hive.get_run(run["run_id"]) is None
    stored = b"".join(p.read_bytes() for p in (harness / ".hiveloom/serve").rglob("*.db*"))
    assert b"my iban is X" not in stored


def test_deleting_a_busy_session_stops_its_turn_first(tmp_path):
    gate = Gate()
    with serving(build_harness(tmp_path / "h"), gate) as client, ThreadPoolExecutor() as pool:
        ses = _session(client)
        path = f"/v1/sessions/{ses}/messages"
        first = pool.submit(client.call, "POST", path, {"content": "one"})
        assert gate.entered.wait(10)
        waiting = pool.submit(client.call, "POST", path, {"content": "two"})
        while len(client.ok("GET", path)["messages"]) < 2:
            pass
        status, answer = client.call("DELETE", f"/v1/sessions/{ses}")
        assert waiting.result(10)[0] == 404
        gate.open.set()
        first.result(20)
        assert client.server.engine.drain(10)
        state = client.server.engine.runtime("h").state
        left = state.rows("SELECT * FROM messages") + state.rows("SELECT * FROM runs")
    assert status == 202 and answer["deleted"] is False
    assert left == []


def test_a_session_keeps_files_its_turns_write(tmp_path):
    from hiveloom.harness import construct

    harness = build_harness(tmp_path / "h")
    construct.add_tool(harness, builtin="file_write")
    construct.add_tool(harness, builtin="file_read")
    steps = iter(
        [
            tool_response("file_write", {"path": "draft.txt", "content": "v1"}, call_id="c1"),
            "written",
            tool_response("file_read", {"path": "draft.txt"}, call_id="c2"),
            "read",
            tool_response("file_read", {"path": "draft.txt"}, call_id="c3"),
            "other",
        ]
    )
    script = Script(lambda messages: next(steps))
    with serving(harness, script) as client:
        ses = _session(client)
        client.ok("POST", f"/v1/sessions/{ses}/messages", {"content": "write"})
        client.ok("POST", f"/v1/sessions/{ses}/messages", {"content": "read"})
        client.ok("POST", "/v1/messages", {"content": "read from another session"})
    assert "v1" in json.dumps(script.calls[3][-1])
    assert "v1" not in json.dumps(script.calls[5][-1])  # sessions do not share files
    assert not (harness / "draft.txt").exists()


def test_one_server_per_state_directory(tmp_path):
    from hiveloom.errors import SpecError

    harness = build_harness(tmp_path / "h")
    with serving(harness):
        with pytest.raises(SpecError, match="--state-dir"):
            HarnessServer(harness, port=0, api_key=KEY)
        with serving(harness, state_dir=tmp_path / "elsewhere") as other:
            assert other.ok("POST", "/v1/messages", {"content": "hi"})["ok"]
    assert (tmp_path / "elsewhere" / "h" / "sessions.db").is_file()
