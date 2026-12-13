"""Embedding a turn in an asyncio application."""

import asyncio

import pytest

from hiveloom import construct
from hiveloom.loop.control import RunControl
from hiveloom.models.fake import FakeModelProvider, text_response, tool_response
from hiveloom.models.openai_compat import OpenAICompatProvider
from hiveloom.models.provider import AttemptBudget
from hiveloom.runner import stream_harness
from hiveloom.tools.registry import FunctionTool


@pytest.fixture
def harness(harness_dir):
    construct.set_field(harness_dir, "loop.require_verification", "false")
    return harness_dir


async def collect(harness, provider, **kwargs):
    async with asyncio.timeout(5):
        return [
            event async for event in stream_harness(harness, "go", provider=provider, **kwargs)
        ]


def test_order_and_billed_refund(harness):
    budget = AttemptBudget(0.3, lambda config: 0.3)
    response = text_response("answer")
    response.billed_cost = 0.1
    response.billed_currency = "USD"
    events = asyncio.run(collect(harness, FakeModelProvider([response]), budget=budget))
    assert events[0].type == "run_started"
    assert events[-1].type == "run_finished"
    assert events[-1].payload["output"] == "answer"
    assert [e.seq for e in events] == sorted({e.seq for e in events})
    assert budget.remaining_usd == 0.2


@pytest.mark.parametrize("maximum", [None, -1, float("nan"), float("inf"), 0.31])
def test_fail_closed(harness, maximum):
    provider = FakeModelProvider([])
    budget = AttemptBudget(0.3, lambda config: maximum)
    events = asyncio.run(collect(harness, provider, budget=budget))
    assert events[-1].payload["status"] == "guardrail_halt"
    assert not provider.calls
    assert budget.remaining_usd == 0.3


def test_shared_last_reservation(harness):
    async def run():
        started = asyncio.Event()
        release = asyncio.Event()
        budget = AttemptBudget(1, lambda config: 1)

        class Slow(FakeModelProvider):
            async def complete(self, **kwargs):
                started.set()
                await release.wait()
                return text_response("done")

        first = asyncio.create_task(collect(harness, Slow([]), budget=budget))
        await asyncio.wait_for(started.wait(), 3)
        second = FakeModelProvider([])
        events = await collect(harness, second, budget=budget)
        assert events[-1].payload["status"] == "guardrail_halt"
        assert not second.calls
        release.set()
        assert (await first)[-1].payload["status"] == "success"
        assert budget.remaining_usd == 0

    asyncio.run(run())


@pytest.mark.parametrize("during", ["model", "sequential", "parallel"])
def test_stop_cancels_callback_and_discards_late_result(harness, during):
    async def run():
        control = RunControl()
        budget = AttemptBudget(1, lambda config: 1)
        started = asyncio.Event()
        cancelled = asyncio.Event()
        release = asyncio.Event()

        async def late():
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                return "late"

        class Slow(FakeModelProvider):
            async def complete(self, **kwargs):
                if during == "model":
                    response = text_response(await late())
                else:
                    response = super().complete(**kwargs)
                return response.model_copy(update={"billed_cost": 0.1, "billed_currency": "USD"})

        class Tools:
            def apply(self, registry):
                registry.register(FunctionTool(late, "slow", "wait", []))

        if during != "model":
            construct.set_field(harness, "loop.tool_execution", during)
        provider = Slow([tool_response("slow", {})])
        task = asyncio.create_task(
            collect(harness, provider, control=control, budget=budget, tool_policy=Tools())
        )
        await asyncio.wait_for(started.wait(), 3)
        control.request_stop("cancel")
        await asyncio.wait_for(cancelled.wait(), 1)
        events = await asyncio.wait_for(task, 1)
        release.set()
        await asyncio.sleep(0)
        assert events[-1].payload["status"] == "stopped"
        assert events[-1].payload["reason"] == "cancel"
        assert not any(e.type == "tool_result" for e in events)
        assert budget.remaining_usd == (0 if during == "model" else 0.9)

    asyncio.run(run())


def test_retry_needs_new_funds(harness, monkeypatch):
    sends = []

    def fail(request, **kwargs):
        sends.append(request)
        raise TimeoutError

    monkeypatch.setattr("urllib.request.urlopen", fail)
    provider = OpenAICompatProvider("https://example.invalid", sleep=lambda _: None)
    budget = AttemptBudget(1, lambda config: 1)
    events = asyncio.run(collect(harness, provider, budget=budget))
    assert events[-1].payload["status"] == "guardrail_halt"
    assert len(sends) == 1
    assert budget.remaining_usd == 0


def test_compaction_needs_new_funds(harness):
    construct.add_tool(harness, builtin="file_read")
    construct.set_field(harness, "context.max_input_tokens", "1")
    construct.set_field(harness, "context.compaction.trigger_at_pct", "1")
    (harness / "notes.txt").write_text("alpha beta")
    provider = FakeModelProvider([tool_response("file_read", {"path": "notes.txt"})])
    budget = AttemptBudget(1, lambda config: 1)
    events = asyncio.run(collect(harness, provider, budget=budget))
    assert any(e.payload.get("phase") == "compaction" for e in events)
    assert events[-1].payload["status"] == "guardrail_halt"
    assert len(provider.calls) == 1


def test_close_cancels_hook_before_send(harness, monkeypatch):
    from hiveloom import ext

    async def run():
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def hook(payload):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        monkeypatch.setattr(ext, "ambient_hooks", lambda: [("before_model_call", "wait", hook)])
        provider = FakeModelProvider([])
        stream = stream_harness(harness, "go", provider=provider)
        assert (await anext(stream)).type == "run_started"
        await asyncio.wait_for(started.wait(), 2)
        await stream.aclose()
        await asyncio.wait_for(cancelled.wait(), 2)
        assert not provider.calls

    asyncio.run(run())


def test_retry_settles_only_last_attempt(harness):
    from hiveloom.models.provider import reserve_retry

    budget = AttemptBudget(0.6, lambda config: 0.3)

    class Retry(FakeModelProvider):
        async def complete(self, **kwargs):
            assert budget.remaining_usd == 0.3
            reserve_retry()
            assert budget.remaining_usd == 0
            return text_response("done").model_copy(
                update={"billed_cost": 0.1, "billed_currency": "USD"}
            )

    events = asyncio.run(collect(harness, Retry([]), budget=budget))
    assert events[-1].payload["status"] == "success"
    assert budget.remaining_usd == 0.2


def test_stop_does_not_wait_for_blocking_provider(harness):
    import threading

    async def run():
        started = asyncio.Event()
        loop = asyncio.get_running_loop()
        release = threading.Event()
        control = RunControl()
        budget = AttemptBudget(1, lambda config: 1)

        class Blocking(FakeModelProvider):
            def complete(self, **kwargs):
                loop.call_soon_threadsafe(started.set)
                release.wait(timeout=5)
                return text_response("late").model_copy(
                    update={"billed_cost": 0, "billed_currency": "USD"}
                )

        task = asyncio.create_task(collect(harness, Blocking([]), control=control, budget=budget))
        try:
            await asyncio.wait_for(started.wait(), 2)
            control.request_stop()
            events = await asyncio.wait_for(task, 1)
            assert events[-1].payload["status"] == "stopped"
            assert budget.remaining_usd == 0
        finally:
            release.set()

    asyncio.run(run())


def test_cancel_consumer_and_terminal_hook(harness, monkeypatch):
    from hiveloom import ext

    async def run():
        started = asyncio.Event()
        cancelled = asyncio.Event()
        control = RunControl()

        async def hook(payload):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        monkeypatch.setattr(ext, "ambient_hooks", lambda: [("run_finished", "watch", hook)])
        task = asyncio.create_task(collect(harness, FakeModelProvider([]), control=control))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(cancelled.wait(), 2)
        assert control.stop_requested()

    asyncio.run(run())


def test_claude_disables_hidden_retries(harness, monkeypatch):
    from unittest.mock import Mock

    import anthropic

    from hiveloom.models.claude import ClaudeProvider

    client = Mock()
    monkeypatch.setattr(anthropic, "Anthropic", lambda: client)
    client.messages.count_tokens.return_value.input_tokens = 1
    send = client.with_options.return_value.messages.create
    send.side_effect = anthropic.APIConnectionError(request=Mock())
    budget = AttemptBudget(1, lambda config: 1)
    events = asyncio.run(collect(harness, ClaudeProvider(sleep=lambda _: None), budget=budget))
    assert events[-1].payload["status"] == "guardrail_halt"
    client.with_options.assert_called_once_with(max_retries=0)
    assert send.call_count == 1
