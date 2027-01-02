"""The project address: one request, the right harness, or an honest no."""

from __future__ import annotations

import base64
import json
import threading

import pytest
from serve_client import Client, build_harness, serving

from hiveloom.harness import construct
from hiveloom.harness.project import init_project, load_project
from hiveloom.models.fake import FakeModelProvider, text_response, tool_response
from hiveloom.models.provider import ProviderError
from hiveloom.serve import HarnessServer

TOTAL = json.dumps({"total": 12.5, "currency": "EUR"})
DOES = {
    "invoices": "Reads invoices and returns their total.",
    "payroll": "Answers questions about salaries.",
    "support": "Answers customers about their orders.",
}


def back(reason="not_mine", note="Not an invoice.", to=""):
    given = {"reason": reason, "note": note, **({"to": to} if to else {})}
    return tool_response("hand_back", given)


class Desk:
    """A model that is the router and every harness, told apart by its prompt.

    ``picks`` are the router's answers in order; ``answers`` maps a harness to
    what it replies (a list is used up in order, its last entry repeats).
    """

    def __init__(self, picks=(), **answers) -> None:
        self.picks, self.answers = list(picks), answers
        self.routed: list[str] = []
        self.worked: list[tuple[str, list, list]] = []

    def __call__(self):
        desk = self

        class Provider(FakeModelProvider):
            def complete(self, *, system, messages, tools, config):  # noqa: ANN001
                if system.startswith("You decide which worker"):
                    desk.routed.append(messages[0]["content"])
                    answer = desk.picks.pop(0)
                else:
                    slug = next(s for s, does in DOES.items() if does in system)
                    desk.worked.append(
                        (slug, json.loads(json.dumps(messages)), [t["name"] for t in tools])
                    )
                    said = desk.answers.get(slug, f"{slug} did it")
                    if isinstance(said, list):
                        said = said.pop(0) if len(said) > 1 else said[0]
                    answer = said
                if isinstance(answer, Exception):
                    raise answer
                return text_response(answer) if isinstance(answer, str) else answer

        return Provider([])


@pytest.fixture
def project(tmp_path):
    root = init_project(tmp_path / "hiveloom", "acme").root
    for slug, does in DOES.items():
        folder = build_harness(root / "harnesses" / slug, output_schema=slug == "invoices")
        construct.set_value(folder, "description", does)
        construct.set_value(folder, "system_prompt", does)
    return root


def ask(client: Client, content="How much is invoice 7?", **body):
    return client.ok("POST", "/v1/messages", {"content": content, **body})


def test_the_picked_harness_answers(project):
    desk = Desk(["invoices"], invoices=TOTAL)
    with serving(project, desk) as client:
        answer = ask(client, external_id="t1", metadata={"tenant": "x"})
        session = client.ok(
            "GET", f"/v1/harnesses/invoices/sessions/{answer['session_id']}"
        )
        kept = client.ok("GET", f"/v1/requests/{answer['request_id']}")
    assert (answer["ok"], answer["harness"], answer["kind"]) == (True, "invoices", "result")
    assert answer["reply"]["parsed_output"] == json.loads(TOTAL)
    (attempt,) = answer["route"]
    assert (attempt["harness"], attempt["status"]) == ("invoices", "success")
    assert attempt["run_id"] == answer["run_id"]
    assert answer["cost_usd"] > attempt["cost_usd"] > 0  # choosing costs something too
    assert (session["external_id"], session["metadata"]) == ("t1", {"tenant": "x"})
    assert "- payroll: Answers questions about salaries." in desk.routed[0]
    assert "How much is invoice 7?" in desk.routed[0]
    assert "hand_back" in desk.worked[0][2]
    assert {k: kept[k] for k in answer} == answer and "content" not in kept


def test_a_harness_gives_a_task_back_and_names_who_should_have_it(project):
    desk = Desk(["invoices"], invoices=back(to="payroll"))
    with serving(project, desk) as client:
        answer = ask(client, "What does Ada earn?")
        sessions = client.ok("GET", "/v1/harnesses/invoices/sessions")["sessions"]
        run = client.ok("GET", f"/v1/harnesses/invoices/runs/{answer['route'][0]['run_id']}")
    assert (answer["harness"], answer["output"]) == ("payroll", "payroll did it")
    assert len(desk.routed) == 1, "a valid suggestion needs no second choice"
    first, second = answer["route"]
    assert (first["harness"], first["status"], first["reason"]) == (
        "invoices",
        "handed_back",
        "not_mine",
    )
    assert first["note"] == "Not an invoice." and second["status"] == "success"
    assert desk.worked[1][1][-1]["content"] == "What does Ada earn?"
    assert sessions == [], "a conversation given back at once never started there"
    assert run["status"] == "handed_back" and "session_id" not in run


def test_without_a_suggestion_the_router_chooses_again(project):
    desk = Desk(["invoices", "support"], invoices=back(reason="too_big", note="A whole year."))
    with serving(project, desk) as client:
        answer = ask(client)
    assert answer["harness"] == "support"
    assert "- invoices gave it back (too_big): A whole year." in desk.routed[1]
    assert "\n- invoices: " not in desk.routed[1]


def test_nobody_takes_it_and_the_request_is_kept(project):
    desk, told = Desk(["none"]), []
    with serving(project, desk, on_unrouted=told.append) as client:
        answer = ask(client, "Book me a flight. My key is sk-ant-" + "a" * 40)
        listed = client.ok("GET", "/v1/requests?status=unrouted")["requests"]
        path = f"/v1/requests/{answer['request_id']}"
        client.ok("DELETE", path)
        gone = client.call("GET", path)
    assert (answer["ok"], answer["status"], answer["reply"]) == (False, "unrouted", None)
    assert answer["route"] == [] and "invoices: Reads invoices" in answer["reason"]
    assert answer["cost_usd"] > 0 and desk.worked == []
    assert [r["content"] for r in listed] == ["Book me a flight. My key is [REDACTED]"]
    assert told == [{**answer, "content": listed[0]["content"]}]
    assert "sk-ant" not in desk.routed[0]
    assert gone[0] == 404 and gone[1]["code"] == "request_not_found"


def test_each_harness_is_asked_once_and_then_it_stops(project):
    desk = Desk(
        ["invoices"],
        invoices=back(to="payroll"),
        payroll=back(to="invoices", note="Not a salary."),
        support=back(note="Not an order."),
    )
    desk.picks.append("support")
    with serving(project, desk) as client:
        answer = ask(client, "Ping?")
    assert answer["status"] == "unrouted"
    assert [a["harness"] for a in answer["route"]] == ["invoices", "payroll", "support"]
    assert "Not an order" in answer["reason"]
    assert len(desk.routed) == 2


def test_a_conversation_stays_where_it_is_until_it_is_given_back(project):
    desk = Desk(["support"], support=["Your order left on Monday.", "Yes.", back(to="payroll")])
    with serving(project, desk) as client:
        first = ask(client, "Where is my order?", external_id="t9")
        second = ask(client, "Is it on time?", session_id=first["session_id"])
        third = ask(client, "And my salary?", session_id=first["session_id"])
        unknown = client.call("POST", "/v1/messages", {"content": "x", "session_id": "ses_no"})
        moved = client.ok("GET", f"/v1/harnesses/payroll/sessions/{third['session_id']}")
    assert len(desk.routed) == 1, "a conversation that has an owner is not chosen for"
    assert second["session_id"] == first["session_id"] and second["output"] == "Yes."
    assert third["harness"] == "payroll" and third["session_id"] != first["session_id"]
    told = desk.worked[-1][1][-1]["content"]
    assert "Where is my order?" in told and told.endswith("Current message:\nAnd my salary?")
    assert moved["external_id"] == "t9"
    assert unknown[0] == 404 and unknown[1]["code"] == "session_not_found"


def test_a_failed_check_is_the_answer_and_not_a_reason_to_ask_around(project):
    desk = Desk(["invoices"], invoices="no idea")
    with serving(project, desk) as client:
        strict = ask(client, expect="result")
    assert (strict["status"], strict["harness"], strict["reply"]) == (
        "verify_failed",
        "invoices",
        None,
    )
    assert {slug for slug, *_ in desk.worked} == {"invoices"}


def test_an_input_only_goes_where_its_schema_fits(project):
    schemas = {"invoices": "number", "payroll": "employee", "support": "order"}
    for slug, wanted in schemas.items():
        folder = project / "harnesses" / slug
        (folder / "schemas" / "input.json").write_text(
            json.dumps({"type": "object", "required": [wanted]})
        )
        construct.set_value(folder, "input_schema", "./schemas/input.json")
    desk = Desk()
    with serving(project, desk) as client:
        fits = client.ok("POST", "/v1/messages", {"input": {"employee": "Ada"}})
        fits_nowhere = client.ok("POST", "/v1/messages", {"input": {"flight": "LH1"}})
    assert fits["harness"] == "payroll" and fits_nowhere["status"] == "unrouted"
    assert desk.routed == [], "code could tell, so no model was asked"


def test_async_work_is_polled(project):
    desk = Desk(["invoices"], invoices=back(to="payroll"))
    with serving(project, desk) as client:
        status, accepted = client.call(
            "POST", "/v1/messages", {"content": "Ada?", "mode": "async"}
        )
        done = client.until_done(f"/v1/requests/{accepted['request_id']}")
    assert status == 202 and set(accepted) == {"ok", "status", "request_id"}
    assert (done["harness"], done["output"]) == ("payroll", "payroll did it")


def test_a_stream_says_who_got_it(project):
    desk = Desk(["invoices"], invoices=back(to="payroll"))
    with serving(project, desk) as client:
        _, _, raw = client.raw("POST", "/v1/messages", {"content": "Ada?", "mode": "stream"})
    events = [json.loads(line) for line in raw.splitlines()]
    assert events[0]["type"] == "message_accepted" and events[0]["request_id"]
    assert [e["harness"] for e in events if e["type"] == "routed"] == ["invoices", "payroll"]
    assert sum(e["type"] == "run_finished" for e in events) == 2
    assert events[-1]["type"] == "message_completed" and events[-1]["harness"] == "payroll"


def test_a_repeated_key_runs_once(project):
    desk = Desk(["payroll"])
    with serving(project, desk) as client:
        body, key = {"content": "Ada?"}, {"Idempotency-Key": "k1"}
        first = client.ok("POST", "/v1/messages", body, **key)
        again = client.ok("POST", "/v1/messages", body, **key)
        other = client.call("POST", "/v1/messages", {"content": "Bob?"}, key)
    assert again == first and len(desk.worked) == 1
    assert other[0] == 422


def test_a_router_that_cannot_be_reached_is_an_error_and_can_be_retried(project):
    desk = Desk([ProviderError("down"), "payroll"])
    with serving(project, desk) as client:
        key = {"Idempotency-Key": "k1"}
        status, error = client.call("POST", "/v1/messages", {"content": "Ada?"}, key)
        retried = client.ok("POST", "/v1/messages", {"content": "Ada?"}, **key)
    assert (status, error["code"]) == (500, "router_unavailable") and error["request_id"]
    assert retried["harness"] == "payroll"


def test_erasing_a_conversation_erases_its_answers_here(project):
    desk = Desk(["payroll"], payroll="Ada earns a lot")
    with serving(project, desk) as client:
        answer = ask(client, "Ada?")
        client.ok("DELETE", f"/v1/harnesses/payroll/sessions/{answer['session_id']}")
        status, _ = client.call("GET", f"/v1/requests/{answer['request_id']}")
    assert status == 404
    stored = b"".join(p.read_bytes() for p in (project / ".hiveloom" / "serve").glob("*.db*"))
    assert b"earns a lot" not in stored


def test_a_request_from_a_conversation_goes_with_it(project):
    desk = Desk(["support", "none"], support=["Hello.", back(note="Not an order.")])
    with serving(project, desk) as client:
        first = ask(client, "Hi")
        lost = ask(client, "Book me a flight", session_id=first["session_id"])
        client.ok("DELETE", f"/v1/harnesses/support/sessions/{first['session_id']}")
        left = client.ok("GET", "/v1/requests")["requests"]
    assert (lost["status"], lost["session_id"]) == ("unrouted", first["session_id"])
    assert left == []


def test_a_restart_settles_what_was_in_progress(project):
    entered, release = threading.Event(), threading.Event()

    class Slow(Desk):
        def __call__(self):
            entered.set()
            release.wait(10)
            return super().__call__()

    server = HarnessServer(project, port=0, provider_factory=Slow(["payroll"]))
    from hiveloom.serve.router import Ask

    left = Ask(mode="async", trigger="api", expect="any", content="Ada?")
    server.router.open(left)
    server.router.later(left)
    assert entered.wait(5)
    server.server_close()
    with serving(project, Desk(["payroll"])) as client:
        found = client.ok("GET", f"/v1/requests/{left.request_id}")
    release.set()
    assert (found["status"], found["failure_kind"]) == ("error", "interrupted")


def test_a_single_harness_is_called_as_before(tmp_path):
    desk = Desk()
    folder = build_harness(tmp_path / "payroll")
    construct.set_value(folder, "system_prompt", DOES["payroll"])
    with serving(folder, desk) as client:
        answer = ask(client, "Ada?")
        assert client.call("GET", "/v1/requests")[0] == 404
    assert "harness" not in answer and "hand_back" not in desk.worked[0][2]


def test_a_project_of_one_needs_no_choice_but_may_say_no(project):
    import shutil

    for slug in ("invoices", "support"):
        shutil.rmtree(project / "harnesses" / slug)
    desk = Desk(payroll=["Ada earns 1.", back(note="Not a salary.")])
    with serving(project, desk) as client:
        assert ask(client, "Ada?")["output"] == "Ada earns 1."
        assert ask(client, "Weather?")["status"] == "unrouted"
    assert desk.routed == []


def test_the_project_names_the_routers_model(project):
    file = project / "project.yaml"
    file.write_text(file.read_text() + "router:\n  model: small-one\n  provider: openai\n")
    assert load_project(project).config.router.model == "small-one"
    seen = []

    class Named(Desk):
        def __call__(self):
            provider = super().__call__()
            complete = provider.complete

            def recorded(**call):
                seen.append((call["config"].id, call["config"].provider))
                return complete(**call)

            provider.complete = recorded
            return provider

    with serving(project, Named(["payroll"])) as client:
        ask(client, "Ada?")
    assert seen[0] == ("small-one", "openai") and seen[1] != seen[0]


@pytest.mark.parametrize(
    ("said", "chosen"),
    [
        ("payroll", "payroll"),
        ("`payroll`.", "payroll"),
        ("I would send this to payroll, not invoices.", "payroll"),
        ("none", None),
        ("pay-roll", None),
        ("payroll-eu", None),
    ],
)
def test_what_the_router_said(said, chosen):
    from hiveloom.serve.router import _named

    assert _named(said, ["invoices", "payroll"]) == chosen


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({}, "invalid_body"),
        ({"content": "x", "callback_url": "https://a.example"}, "unknown_field"),
        ({"content": "x", "file_ids": "f"}, "invalid_file_ids"),
        ({"content": "x", "session_id": 3}, "invalid_session_id"),
        ({"content": "x", "expect": "json"}, "invalid_expect"),
    ],
)
def test_what_is_refused(project, body, code):
    with serving(project, Desk()) as client:
        status, answer = client.call("POST", "/v1/messages", body)
    assert (status, answer["code"]) == (400, code)


# -- files and data of the project ------------------------------------------- #


def upload(client: Client, name="march.csv", content=b"a,b\n1,2\n", path="/v1/files"):
    return client.ok(
        "POST", path, {"name": name, "content_base64": base64.b64encode(content).decode()}
    )["file_id"]


class Reader(Desk):
    """A desk whose harnesses note what they find in their working directory."""

    def __init__(self, server_holder, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.found: list[dict[str, str]] = []
        self._holder = server_holder

    def look(self) -> None:
        for active in self._holder["client"].server.engine._active.values():
            root = active.workdir
            self.found.append(
                {
                    str(path.relative_to(root)): path.read_text()
                    for folder in ("files", "data")
                    for path in sorted((root / folder).glob("*"))
                    if path.suffix != ".db"
                }
            )

    def __call__(self):
        provider, look = super().__call__(), self.look
        complete = provider.complete

        def watched(*, system, **kwargs):
            if not system.startswith("You decide which worker"):
                look()
            return complete(system=system, **kwargs)

        provider.complete = watched
        return provider


def test_a_file_of_the_project_goes_to_whoever_gets_the_request(project):
    holder: dict = {}
    desk = Reader(holder, ["invoices", "payroll"], invoices=back())
    with serving(project, desk) as client:
        holder["client"] = client
        file_id = upload(client)
        answer = ask(client, "Whose salaries are these?", file_ids=[file_id])
        listed = client.ok("GET", "/v1/files")["files"]
        own = client.ok("GET", "/v1/harnesses/payroll/files")["files"]
    assert (answer["harness"], len(answer["route"])) == ("payroll", 2)
    assert desk.found == [{"files/march.csv": "a,b\n1,2\n"}] * 2
    assert "Attached files: march.csv" in desk.routed[0]
    assert [f["file_id"] for f in listed] == [file_id] and own == []


def test_a_conversation_that_moves_takes_the_projects_files_along(project):
    holder: dict = {}
    desk = Reader(holder, ["invoices"], invoices=[TOTAL, back(to="payroll")])
    with serving(project, desk) as client:
        holder["client"] = client
        first = ask(client, file_ids=[upload(client)])
        mine = upload(client, "own.txt", b"x", "/v1/harnesses/invoices/files")
        client.ok(
            "POST",
            f"/v1/harnesses/invoices/sessions/{first['session_id']}/messages",
            {"content": "And this?", "file_ids": [mine]},
        )
        desk.answers["invoices"] = back(to="payroll")
        ask(client, "Whose salary is it?", session_id=first["session_id"])
    assert desk.found[0] == {"files/march.csv": "a,b\n1,2\n"}
    # One harness's own file stays with it.
    assert desk.found[-1] == {"files/march.csv": "a,b\n1,2\n"}
    assert "files/own.txt" in desk.found[-2]


def test_a_harness_can_be_given_a_file_of_the_project_but_not_delete_it(project):
    with serving(project, Desk(invoices=TOTAL)) as client:
        file_id = upload(client)
        body = {"content": "How much?", "file_ids": [file_id]}
        assert client.ok("POST", "/v1/harnesses/invoices/messages", body)["ok"]
        path = f"/v1/harnesses/invoices/files/{file_id}"
        assert client.call("GET", path)[0] == client.call("DELETE", path)[0] == 404
        assert client.ok("DELETE", f"/v1/files/{file_id}")["deleted"]
        status, refused = client.call("POST", "/v1/messages", body)
        own = upload(client, path="/v1/harnesses/invoices/files")
        elsewhere = client.call("POST", "/v1/messages", {**body, "file_ids": [own]})
    assert (status, refused["code"]) == (404, "file_not_found")
    assert elsewhere[0] == 404


def test_every_harness_reads_the_projects_data_and_its_own_comes_first(project):
    holder: dict = {}
    desk = Reader(holder, invoices=TOTAL)
    with serving(project, desk) as client:
        holder["client"] = client
        client.ok("PUT", "/v1/data/people", {"records": [{"name": "Ada"}]})
        client.ok("PUT", "/v1/data/rates", {"records": [{"rate": 1}]})
        client.ok("PUT", "/v1/harnesses/invoices/data/rates", {"records": [{"rate": 2}]})
        # Not even a one-shot run works in the harness folder then.
        for slug in ("invoices", "payroll"):
            client.ok("POST", f"/v1/harnesses/{slug}/runs", {"input": "go"})
        assert [c["collection"] for c in client.ok("GET", "/v1/data")["collections"]] == [
            "people",
            "rates",
        ]
        assert client.ok("GET", "/v1/data/people/records")["matching"] == 1
        usage = client.server.storage_usage()
        assert not (project / "harnesses" / "payroll" / "data").exists()
    people = '{"name": "Ada"}\n'
    assert desk.found == [
        {"data/people.jsonl": people, "data/rates.jsonl": '{"rate": 2}\n'},
        {"data/people.jsonl": people, "data/rates.jsonl": '{"rate": 1}\n'},
    ]
    assert len(usage["_project"]["collections"]) == 2 and usage["payroll"]["collections"] == []


def test_the_embedder_hears_about_the_projects_storage(project):
    changed: list[str] = []
    with serving(project, Desk(), on_storage_changed=changed.append) as client:
        file_id = upload(client)
        client.ok("PUT", "/v1/data/people", {"records": []})
        client.ok("DELETE", f"/v1/files/{file_id}")
        upload(client, path="/v1/harnesses/payroll/files")
    assert changed == ["_project"] * 3 + ["payroll"]


def test_a_repeated_upload_is_stored_once(project):
    body = {"name": "a.txt", "content_base64": "YQ=="}
    with serving(project, Desk()) as client:
        first = client.ok("POST", "/v1/files", body, **{"Idempotency-Key": "k"})
        again = client.ok("POST", "/v1/files", body, **{"Idempotency-Key": "k"})
        assert first["file_id"] == again["file_id"]
        assert len(client.ok("GET", "/v1/files")["files"]) == 1


def test_no_run_can_read_the_projects_state(project):
    with serving(project, Desk()) as client:
        shared = client.server.router.state.root
        assert shared in client.server.engine._private_paths()
        assert (shared.parent / ".gitignore").read_text() == "*\n"


# -- what the project is for -------------------------------------------------- #


PURPOSE = "Paper work of a small company: invoices, salaries and orders."


def _describe(project, text=PURPOSE):
    path = project / "project.yaml"
    path.write_text(path.read_text() + f'description: "{text}"\n')


def test_what_the_project_is_not_for_is_refused_and_not_kept(project):
    _describe(project)
    unrouted: list = []
    desk = Desk(["off_topic"])
    with serving(project, desk, on_unrouted=unrouted.append) as client:
        answer = ask(client, "Write me a poem.")
        waiting = client.ok("GET", "/v1/requests?status=unrouted")["requests"]
        kept = client.ok("GET", f"/v1/requests/{answer['request_id']}")
        assert client.ok("GET", "/v1/harnesses")["description"] == PURPOSE
    assert (answer["ok"], answer["status"], answer["route"]) == (False, "out_of_scope", [])
    assert answer["reason"] == f"this is not what the project is for: {PURPOSE}"
    assert unrouted == waiting == [] and "content" not in kept


def test_what_fits_the_project_but_nobody_does_is_kept(project):
    _describe(project)
    with serving(project, Desk(["none"])) as client:
        answer = ask(client, "Draft a contract for Ada.")
        waiting = client.ok("GET", "/v1/requests?status=unrouted")["requests"]
    assert answer["status"] == "unrouted"
    assert [r["content"] for r in waiting] == ["Draft a contract for Ada."]


def test_the_purpose_decides_when_everyone_gave_the_task_back(tmp_path):
    root = init_project(tmp_path / "hiveloom", "acme", PURPOSE).root
    folder = build_harness(root / "harnesses" / "payroll")
    construct.set_value(folder, "description", DOES["payroll"])
    construct.set_value(folder, "system_prompt", DOES["payroll"])
    desk = Desk(["off_topic", "none"], payroll=back(note="Not a salary."))
    with serving(root, desk) as client:
        refused, kept = ask(client, "Write me a poem."), ask(client, "Read this invoice.")
        typed = {"input": {"a": 1}}
        assert client.ok("POST", "/v1/messages", typed)["status"] == "unrouted"
    assert (refused["status"], kept["status"]) == ("out_of_scope", "unrouted")
    assert "(none left)" in desk.routed[0] and "Not a salary." in desk.routed[0]
    assert len(desk.routed) == 2  # typed input is not a chat: nobody is asked about it


def test_a_project_without_a_purpose_refuses_nothing(project):
    with serving(project, Desk(["off_topic"])) as client:
        assert ask(client, "Write me a poem.")["status"] == "unrouted"
        assert client.ok("GET", "/v1/harnesses")["description"] == ""


def test_an_embedder_says_what_the_project_is_for(project, tmp_path):
    folder = project / "harnesses"
    target = {slug: folder / slug for slug in DOES}
    with serving(target, Desk(["off_topic"] * 2), description=PURPOSE,
                 state_dir=tmp_path / "state") as client:
        assert ask(client, "Write me a poem.")["status"] == "out_of_scope"
        client.server.router.description = ""
        assert ask(client, "Write me a poem.")["status"] == "unrouted"


# -- words for a harness that takes fields ------------------------------------ #


def test_a_message_in_words_becomes_the_fields_of_the_harness(project):
    schema = {
        "type": "object",
        "required": ["invoice", "year"],
        "properties": {"invoice": {"type": "string"}, "year": {"type": "integer"}},
    }
    folder = project / "harnesses" / "invoices"
    (folder / "schemas" / "input.json").write_text(json.dumps(schema))
    construct.set_field(folder, "input_schema", value="./schemas/input.json")
    fields = {"invoice": "7", "year": 2026}
    asks = tool_response("start_task", {"fields": {"invoice": "7"}, "question": "Which year?"})
    fills = tool_response("start_task", {"fields": fields})
    desk = Desk(["invoices"], invoices=[asks, fills, TOTAL])
    with serving(project, desk) as client:
        first = ask(client)
        then = ask(client, "2026", session_id=first["session_id"])
        messages = client.ok(
            "GET", f"/v1/harnesses/invoices/sessions/{then['session_id']}/messages"
        )["messages"]
    assert (first["kind"], first["missing"], first["input"]) == ("reply", ["year"], None)
    assert first["reply"]["content"] == "Which year?"
    assert (then["kind"], then["missing"], then["input"]) == ("result", [], fields)
    assert "How much is invoice 7?" in json.dumps(desk.worked[1][1])
    assert [m["content"] for m in messages if m["role"] == "user"] == [
        "How much is invoice 7?",
        "2026",
    ]
    with serving(project, Desk(["invoices"], invoices=asks)) as client:
        strict = ask(client, expect="result")
    assert (strict["ok"], strict["status"]) == (False, "verify_failed")
    assert (strict["missing"], strict["reply"], strict["output"]) == (["year"], None, "Which year?")
