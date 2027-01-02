"""One request to a project, or to one harness, from this process.

What ``POST /v1/messages`` does, without a server: the same choice of a
harness, the same sessions, files, journals and answer. ``hiveloom ask`` is
this with a command line around it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hiveloom.serve.buckets import is_address
from hiveloom.serve.engine import Answer, Work, message_payload
from hiveloom.serve.router import Ask
from hiveloom.spec import io_contract

if TYPE_CHECKING:  # pragma: no cover - typing only
    from hiveloom.serve.simple import HarnessServer

#: How long a file given to ``ask`` is kept, for the questions that follow it.
FILE_SECONDS = 24 * 3600


def ask(
    server: HarnessServer,
    content: str | None = None,
    *,
    input_value: Any = None,
    files: Sequence[str | Path] = (),
    session_id: str | None = None,
    expect: str = io_contract.EXPECT_ANY,
    on_step: Callable[[str, Any], None] | None = None,
) -> dict[str, Any]:
    """Send one message and wait for its answer, the payload HTTP would give.

    ``on_step`` hears of each harness that gets it, ``("routed", attempt)``, and
    of the events of its run, ``("event", event)``. Raises
    :class:`~hiveloom.serve.errors.ApiError` for a request that cannot be taken.
    """
    owner = server.router or server.engine.runtime(server.single or "")
    if input_value is not None and server.router is None:
        loaded = owner.current()
        io_contract.validate_input(
            input_value, io_contract.input_schema(loaded.spec, loaded.base)
        )
    file_ids = []
    for file in files:
        if is_address(str(file)):  # stays in its bucket
            found = owner.state.files.within_reach(str(file))[0]
        else:
            path = Path(file)
            found = owner.state.files.add(path.name, path.read_bytes(), ttl_seconds=FILE_SECONDS)
        file_ids.append(found["file_id"])
    step = on_step or (lambda kind, item: None)
    if server.router is not None:
        request = Ask(
            mode="stream",
            trigger="cli",
            expect=expect,
            content=content,
            input_value=input_value,
            file_ids=file_ids,
            session_id=session_id,
        )
        server.router.open(request)
        answer = None
        for kind, item in server.router.handle(request):
            if kind == "completed":
                answer = item
            elif kind != "idle":
                step(kind, item)
        return _settled(answer)
    if session_id is None:
        session_id = owner.state.sessions.create(external_id=None, metadata={}, file_ids=[])[
            "session_id"
        ]
    ticket = server.engine.submit(
        owner,
        Work(
            mode="stream",
            trigger="cli",
            content=content,
            input_value=input_value,
            file_ids=file_ids,
            session_id=session_id,
            expect=expect,
        ),
    )
    for item in ticket.follow():
        if isinstance(item, Answer):
            return {"harness": owner.slug, **message_payload(_settled(item))}
        step("event", item)
    raise AssertionError("a ticket always ends with its answer")  # pragma: no cover


def _settled(answer: Answer | None) -> dict[str, Any]:
    if answer is None:  # pragma: no cover - a request always ends with its answer
        raise AssertionError("the request ended without an answer")
    if answer.error is not None:
        raise answer.error
    return answer.payload
