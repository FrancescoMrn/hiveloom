"""Offline tests for the Claude provider: prompt caching and overflow classification.

The ``anthropic`` SDK is faked in ``sys.modules`` (the provider imports it
lazily), so these run with no SDK installed and no API key.
"""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest

from hiveloom.models.provider import (
    ContextOverflowError,
    ModelConfig,
    ProviderError,
    ProviderUnreachable,
)


def _response(
    text: str = "ok",
    *,
    cache_read: int = 0,
    cache_write: int = 0,
) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        id="msg_fixture",
        model="claude-served-fixture",
        content=[types.SimpleNamespace(type="text", text=text)],
        stop_reason="end_turn",
        usage=types.SimpleNamespace(
            input_tokens=10,
            output_tokens=5,
            cache_read_input_tokens=cache_read,
            cache_creation_input_tokens=cache_write,
        ),
    )


def _make_provider(monkeypatch: pytest.MonkeyPatch, create):
    """Install a fake ``anthropic`` module and return a ClaudeProvider over it."""
    module = types.ModuleType("anthropic")

    class APIStatusError(Exception):
        pass

    class BadRequestError(APIStatusError):
        pass

    class AuthenticationError(APIStatusError):
        pass

    class RateLimitError(APIStatusError):
        pass

    class InternalServerError(APIStatusError):
        pass

    class APIConnectionError(Exception):
        pass

    class Anthropic:
        def __init__(self, api_key: str | None = None):
            self.messages = types.SimpleNamespace(create=create)

    module.APIStatusError = APIStatusError
    module.BadRequestError = BadRequestError
    module.AuthenticationError = AuthenticationError
    module.RateLimitError = RateLimitError
    module.InternalServerError = InternalServerError
    module.APIConnectionError = APIConnectionError
    module.Anthropic = Anthropic
    monkeypatch.setitem(sys.modules, "anthropic", module)

    from hiveloom.models.claude import ClaudeProvider

    return ClaudeProvider(api_key="test"), module


def test_cache_breakpoints_on_system_tools_and_last_message(monkeypatch):
    captured: dict[str, Any] = {}

    def create(**kwargs):
        captured.update(kwargs)
        return _response()

    provider, _ = _make_provider(monkeypatch, create)
    messages = [{"role": "user", "content": "hello"}]
    tools = [{"name": "a", "input_schema": {}}, {"name": "b", "input_schema": {}}]
    provider.complete(
        system="sys", messages=messages, tools=tools, config=ModelConfig(id="m")
    )

    assert captured["system"] == [
        {"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}
    ]
    assert "cache_control" not in captured["tools"][0]
    assert captured["tools"][1]["cache_control"] == {"type": "ephemeral"}
    sent_block = captured["messages"][-1]["content"][0]
    assert sent_block["cache_control"] == {"type": "ephemeral"}
    # The shared history and tool dicts must not accumulate breakpoints.
    assert messages == [{"role": "user", "content": "hello"}]
    assert "cache_control" not in tools[1]


def test_cache_breakpoint_copies_block_content_without_mutating_history(monkeypatch):
    captured: dict[str, Any] = {}

    def create(**kwargs):
        captured.update(kwargs)
        return _response()

    provider, _ = _make_provider(monkeypatch, create)
    block = {"type": "tool_result", "tool_use_id": "t1", "content": "r"}
    tool_use = {"type": "tool_use", "id": "t1", "name": "a", "input": {}}
    messages = [
        {"role": "assistant", "content": [tool_use]},
        {"role": "user", "content": [block]},
    ]
    provider.complete(system="", messages=messages, tools=[], config=ModelConfig(id="m"))

    assert captured["messages"][-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in block
    # Earlier messages pass through as the very same objects (no deep copy).
    assert captured["messages"][0] is messages[0]


def test_usage_reports_cache_tokens(monkeypatch):
    provider, _ = _make_provider(
        monkeypatch, lambda **kw: _response(cache_read=800, cache_write=200)
    )
    result = provider.complete(
        system="s", messages=[{"role": "user", "content": "x"}], tools=[],
        config=ModelConfig(id="m"),
    )
    assert result.usage.cache_read_tokens == 800
    assert result.usage.cache_write_tokens == 200
    assert result.usage.input_tokens == 10
    assert result.model == "claude-served-fixture"
    assert result.provider_request_id == "msg_fixture"


def test_overflow_bad_request_maps_to_context_overflow(monkeypatch):
    def create(**kwargs):
        raise sys.modules["anthropic"].BadRequestError(
            "prompt is too long: 250000 tokens > 200000 maximum"
        )

    provider, _ = _make_provider(monkeypatch, create)
    with pytest.raises(ContextOverflowError):
        provider.complete(
            system="s", messages=[{"role": "user", "content": "x"}], tools=[],
            config=ModelConfig(id="m"),
        )


def test_other_bad_request_is_a_provider_error_keeping_the_cause(monkeypatch):
    def create(**kwargs):
        raise sys.modules["anthropic"].BadRequestError("invalid tool schema")

    provider, module = _make_provider(monkeypatch, create)
    with pytest.raises(ProviderError, match="invalid tool schema") as excinfo:
        provider.complete(
            system="s", messages=[{"role": "user", "content": "x"}], tools=[],
            config=ModelConfig(id="m"),
        )
    assert isinstance(excinfo.value.__cause__, module.BadRequestError)
    assert not isinstance(excinfo.value, ProviderUnreachable)


def test_an_authentication_error_is_a_provider_error_not_unreachable(monkeypatch):
    def create(**kwargs):
        raise sys.modules["anthropic"].AuthenticationError("invalid x-api-key")

    provider, _module = _make_provider(monkeypatch, create)
    with pytest.raises(ProviderError, match="invalid x-api-key") as excinfo:
        provider.complete(
            system="s", messages=[{"role": "user", "content": "x"}], tools=[],
            config=ModelConfig(id="m"),
        )
    assert not isinstance(excinfo.value, ProviderUnreachable)


def test_temperature_travels_in_extra_body_only_where_it_is_accepted(monkeypatch):
    """The signature here mirrors ``anthropic`` 1.x: no ``temperature`` keyword.

    A permissive ``**kwargs`` fake hid a real crash — the SDK removed the
    parameter in 1.0, so every run of a harness that set one died at turn 0 with
    ``Messages.create() got an unexpected keyword argument 'temperature'``.
    """
    captured: dict[str, Any] = {}

    def create(
        *,
        model,
        max_tokens,
        system=None,
        messages=None,
        tools=None,
        extra_body=None,
        extra_headers=None,
        stop_sequences=None,
        metadata=None,
    ):
        captured.clear()
        captured.update(
            model=model, max_tokens=max_tokens, system=system, messages=messages,
            tools=tools, extra_body=extra_body, extra_headers=extra_headers,
        )
        return _response()

    provider, _ = _make_provider(monkeypatch, create)
    provider.complete(
        system="s", messages=[{"role": "user", "content": "x"}], tools=[],
        config=ModelConfig(id="claude-opus-5"),
    )
    assert captured["extra_body"] is None

    provider.complete(
        system="s", messages=[{"role": "user", "content": "x"}], tools=[],
        config=ModelConfig(id="claude-haiku-4-5", temperature=0.0),
    )
    assert captured["extra_body"] == {"temperature": 0.0}
    # anthropic 2.x defaults to an API version that refuses it on every model.
    assert captured["extra_headers"] == {"anthropic-version": "2023-06-01"}

    provider.complete(
        system="s", messages=[{"role": "user", "content": "x"}], tools=[],
        config=ModelConfig(id="claude-haiku-5-5", temperature=0.0),
    )
    assert captured["extra_body"] is None
    assert captured["extra_headers"] is None


_REPLAYED = [
    {"role": "user", "content": "x"},
    {
        "role": "assistant",
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "tool_use", "id": "t1", "name": "f", "input": {}},
        ],
    },
    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "1"}]},
]


def _sent(monkeypatch, messages, config):
    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        return _response()

    provider, _ = _make_provider(monkeypatch, create)
    result = provider.complete(system="s", messages=messages, tools=[], config=config)
    return captured, result


@pytest.mark.parametrize("model_id", ["claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"])
def test_replayed_thinking_survives_a_step_that_changes_the_tools(monkeypatch, model_id):
    """These models reject thinking replayed after the tools or history changed.

    `sequential_steps` narrows the tools per step and compaction rewrites old
    turns, so the request asks for stale blocks to be dropped, not refused.
    """
    captured, result = _sent(monkeypatch, _REPLAYED, ModelConfig(id=model_id, reasoning="low"))
    assert captured["extra_body"] == {
        "thinking": {
            "type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"},
        },
        "output_config": {"effort": "low"},
    }
    assert captured["extra_headers"] == {"anthropic-beta": "thinking-binding-controls-2026-08-01"}
    # The record of the reasoning setting is about reasoning, not this safeguard.
    assert result.reasoning_sent == {
        "thinking": {"type": "adaptive"}, "output_config": {"effort": "low"},
    }


@pytest.mark.parametrize(
    ("messages", "config"),
    [
        (_REPLAYED[:1], ModelConfig(id="claude-opus-5-6")),  # nothing replayed yet
        (_REPLAYED, ModelConfig(id="claude-opus-4-8")),  # does not run the check
    ],
)
def test_the_stale_thinking_setting_is_sent_only_when_it_can_matter(monkeypatch, messages, config):
    captured, _ = _sent(monkeypatch, messages, config)
    assert "extra_body" not in captured
    assert "extra_headers" not in captured


def test_an_explicit_thinking_choice_beats_the_stale_thinking_setting(monkeypatch):
    off = {"thinking": {"type": "disabled"}}
    captured, _ = _sent(monkeypatch, _REPLAYED, ModelConfig(id="claude-haiku-5-5", params=off))
    assert captured["extra_body"] == off  # the API refuses a binding with thinking off

    own = {
        "thinking": {
            "type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "error"},
        }
    }
    captured, _ = _sent(monkeypatch, _REPLAYED, ModelConfig(id="claude-haiku-5-5", params=own))
    assert captured["extra_body"] == own


def test_thinking_blocks_are_preserved_on_the_assistant_turn(monkeypatch):
    thinking = types.SimpleNamespace(
        type="thinking",
        model_dump=lambda: {"type": "thinking", "thinking": "…", "signature": "sig"},
    )
    raw = types.SimpleNamespace(
        content=[thinking, types.SimpleNamespace(type="text", text="ok")],
        stop_reason="end_turn",
        usage=types.SimpleNamespace(input_tokens=10, output_tokens=5),
    )

    provider, _ = _make_provider(monkeypatch, lambda **kw: raw)
    result = provider.complete(
        system="s", messages=[{"role": "user", "content": "x"}], tools=[],
        config=ModelConfig(id="claude-opus-5"),
    )
    assert result.content_blocks[0] == {
        "type": "thinking", "thinking": "…", "signature": "sig",
    }
    assert result.text == "ok"


def test_provider_params_reach_claude_extra_body(monkeypatch):
    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        return _response()

    provider, _ = _make_provider(monkeypatch, create)
    provider.complete(system="s", messages=[], tools=[], config=ModelConfig(
        id="m", temperature=0.5, params={"thinking": {"type": "disabled"}},
    ))
    assert captured["extra_body"] == {"thinking": {"type": "disabled"}, "temperature": 0.5}


def test_retries_exhausted_on_connection_errors_are_a_provider_unreachable(monkeypatch):
    def create(**kwargs):
        raise sys.modules["anthropic"].APIConnectionError("connection refused")

    provider, _module = _make_provider(monkeypatch, create)
    monkeypatch.setattr(provider, "_sleep", lambda _s: None)
    with pytest.raises(ProviderUnreachable, match="after 3 retries"):
        provider.complete(
            system="s", messages=[{"role": "user", "content": "x"}], tools=[],
            config=ModelConfig(id="m"),
        )


def test_retries_exhausted_on_server_errors_are_a_provider_error(monkeypatch):
    def create(**kwargs):
        raise sys.modules["anthropic"].InternalServerError("overloaded")

    provider, _module = _make_provider(monkeypatch, create)
    monkeypatch.setattr(provider, "_sleep", lambda _s: None)
    with pytest.raises(ProviderError, match="after 3 retries") as excinfo:
        provider.complete(
            system="s", messages=[{"role": "user", "content": "x"}], tools=[],
            config=ModelConfig(id="m"),
        )
    assert not isinstance(excinfo.value, ProviderUnreachable)
