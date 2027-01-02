"""The Anthropic Claude model provider.

Anthropic SDK types are confined to this module; everything returned is a
hiveloom :class:`ModelResponse`. Rate limits and overloads are retried with
exponential backoff (max 3 retries).

Prompt caching is always on: the system prompt, the tool list, and the tail of
the conversation are marked as cache breakpoints, so the stable prefix of an
agent loop (system + tools + earlier turns) is written once and read cheaply
on every subsequent turn. Cache read/write tokens are reported on ``Usage``
and priced by ``ModelProvider.estimated_cost``.
"""

from __future__ import annotations

import time
from typing import Any

from hiveloom.models.provider import (
    ContextOverflowError,
    Message,
    ModelConfig,
    ModelProvider,
    ModelResponse,
    ProviderError,
    ProviderUnreachable,
    ToolCall,
    Usage,
    validate_model_params,
)
from hiveloom.models.reasoning import claude_reasoning_fields

_MAX_RETRIES = 3
_BASE_DELAY = 1.0

_CACHE_CONTROL = {"type": "ephemeral"}

# Models whose API surface rejects sampling parameters: Opus 4.7 onward,
# Sonnet 5, Haiku 5.5 and the Fable/Mythos tier return 400 for a non-default
# `temperature` (the spec default of 0.0 is non-default to the API). These are
# prefixes, so Opus 5.6, Sonnet 5.6, Fable 5.1 and Mythos 5.1 are covered.
_NO_SAMPLING_PREFIXES = (
    "claude-opus-4-7",
    "claude-opus-4-8",
    "claude-opus-5",
    "claude-sonnet-5",
    "claude-haiku-5",
    "claude-fable-5",
    "claude-mythos",
)

# Models that tie each thinking block to the exact conversation before it: the
# system prompt, the tool list and every earlier message. Replaying a block
# after any of those changed is a 400 on Opus 5.6 and Sonnet 5.6 for every
# account, and on the others for some. A harness changes them on purpose:
# `sequential_steps` narrows the tools per step, and the context manager
# compacts old turns. So a request that replays thinking asks the API to drop
# the blocks that no longer match instead of rejecting the run. Blocks that
# still match are kept, so an unchanged conversation loses nothing.
_HISTORY_CHECK_PREFIXES = (
    "claude-opus-5-5",
    "claude-opus-5-6",
    "claude-sonnet-5-5",
    "claude-sonnet-5-6",
    "claude-haiku-5",
    "claude-fable-5-1",
    "claude-fable-5-2",
    "claude-mythos-5-1",
    "claude-mythos-5-2",
)
_THINKING_BINDING_BETA = "thinking-binding-controls-2026-08-01"

# anthropic 2.x sends API version 2026-10-21, which refuses sampling parameters
# on every model, including the older ones that honour them. A request that
# carries one is sent under the previous version, where they still work.
_SAMPLING_KEYS = ("temperature", "top_p", "top_k")
_SAMPLING_API_VERSION = "2023-06-01"

# Substrings that identify a BadRequestError as a context-window overflow.
_OVERFLOW_MARKERS = ("prompt is too long", "context window", "maximum context")


def _is_overflow(message: str) -> bool:
    lowered = message.lower()
    return any(marker in lowered for marker in _OVERFLOW_MARKERS)


def _with_cache_breakpoint(messages: list[Message]) -> list[Message]:
    """Copy ``messages`` with a cache breakpoint on the final content block.

    Only the touched path is copied: the history dicts are shared with the
    context manager, and mutating them would accumulate stale breakpoints
    across turns (the API allows at most four).
    """
    if not messages:
        return messages
    last = dict(messages[-1])
    content = last.get("content")
    if isinstance(content, str) and content:
        last["content"] = [{"type": "text", "text": content, "cache_control": _CACHE_CONTROL}]
    elif isinstance(content, list) and content:
        blocks = list(content)
        blocks[-1] = {**blocks[-1], "cache_control": _CACHE_CONTROL}
        last["content"] = blocks
    else:
        return messages
    return [*messages[:-1], last]


def _replays_thinking(messages: list[Message]) -> bool:
    return any(
        isinstance(block, dict) and block.get("type") in ("thinking", "redacted_thinking")
        for message in messages
        if message.get("role") == "assistant" and isinstance(message.get("content"), list)
        for block in message["content"]
    )


def _drop_stale_thinking(
    model_id: str, thinking: Any, messages: list[Message]
) -> dict[str, Any] | None:
    """The ``thinking`` field that survives an edited history, or ``None``.

    ``None`` leaves the request as it is: the model does not run the check,
    nothing is replayed, or the caller chose a mode or a binding of their own
    (the API accepts a binding only with adaptive thinking).
    """
    if not model_id.startswith(_HISTORY_CHECK_PREFIXES) or not _replays_thinking(messages):
        return None
    current = {"type": "adaptive"} if thinking is None else thinking
    if not isinstance(current, dict) or current.get("type") != "adaptive":
        return None
    if "block_binding" in current:
        return None
    return {**current, "block_binding": {"prefix_mismatch_behavior": "drop_block"}}


class ClaudeProvider(ModelProvider):
    """Runs the harness model via the official ``anthropic`` SDK."""

    # Class-level default so an instance built without ``__init__`` (a subclass
    # with its own constructor, or ``__new__`` in a test) still takes the plain
    # ``messages.create`` path instead of crashing on a missing attribute.
    _base_url: str | None = None

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        sleep=time.sleep,
    ):
        import anthropic  # imported lazily so tests never need the SDK/key

        self._anthropic = anthropic
        self._base_url = base_url
        client_kwargs: dict[str, Any] = {}
        if api_key:
            client_kwargs["api_key"] = api_key
        if base_url:
            client_kwargs["base_url"] = base_url
        self._client = anthropic.Anthropic(**client_kwargs)
        self._sleep = sleep

    def complete(
        self,
        *,
        system: str,
        messages: list[Message],
        tools: list[dict[str, Any]],
        config: ModelConfig,
    ) -> ModelResponse:
        system_param: Any = system
        if system:
            system_param = [
                {"type": "text", "text": system, "cache_control": _CACHE_CONTROL}
            ]
        tools_param = tools
        if tools:
            tools_param = [*tools[:-1], {**tools[-1], "cache_control": _CACHE_CONTROL}]
        # Omitted when unset, and always for the ids whose API rejects sampling
        # parameters — for those, any value at all is a 400. It travels in
        # `extra_body` because `messages.create()` dropped `temperature` from its
        # signature in anthropic 1.0 (a `TypeError`, not an API error); the wire
        # field is unchanged, and the models below still honour it.
        send_temperature = config.temperature is not None and not config.id.startswith(
            _NO_SAMPLING_PREFIXES
        )
        # The reasoning mapping first, so an explicit `model.params` key beats it.
        reasoning_fields = claude_reasoning_fields(config.id, config.reasoning)
        body = {**reasoning_fields, **validate_model_params(config.params)}
        # `output_config` also carries unrelated settings (structured output); an
        # explicit one must not silently drop the effort the mapping set.
        if isinstance(reasoning_fields.get("output_config"), dict) and isinstance(
            config.params.get("output_config"), dict
        ):
            body["output_config"] = {
                **reasoning_fields["output_config"],
                **config.params["output_config"],
            }
        if send_temperature:
            body["temperature"] = config.temperature
        reasoning_sent = {key: body[key] for key in ("thinking", "output_config") if key in body}
        extra: dict[str, Any] = {}
        headers: dict[str, str] = {}
        bound_thinking = _drop_stale_thinking(config.id, body.get("thinking"), messages)
        if bound_thinking is not None:
            body = {**body, "thinking": bound_thinking}
            headers["anthropic-beta"] = _THINKING_BINDING_BETA
        if any(key in body for key in _SAMPLING_KEYS):
            headers["anthropic-version"] = _SAMPLING_API_VERSION
        if body:
            extra["extra_body"] = body
        if headers:
            extra["extra_headers"] = headers
        raw = self._call_with_backoff(
            model=config.id,
            max_tokens=config.max_tokens,
            **extra,
            system=system_param,
            messages=_with_cache_breakpoint(messages),
            tools=tools_param,
        )
        response = self._normalize(raw)
        response.reasoning_sent = reasoning_sent
        return response

    def count_tokens(
        self,
        *,
        system: str,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> int:
        try:
            result = self._client.messages.count_tokens(
                model="claude-haiku-4-5",
                system=system or None,
                messages=messages,
                tools=tools or [],
            )
            return int(result.input_tokens)
        except Exception:  # noqa: BLE001 - fall back to the heuristic on any error
            return super().count_tokens(system=system, messages=messages, tools=tools)

    # ------------------------------------------------------------------ #
    def _call_with_backoff(self, **kwargs):
        anthropic = self._anthropic
        retriable = (
            anthropic.RateLimitError,
            anthropic.InternalServerError,
            anthropic.APIConnectionError,
            *(
                (anthropic.OverloadedError,)
                if hasattr(anthropic, "OverloadedError")
                else ()
            ),
        )
        last_exc: Exception | None = None
        for attempt in range(_MAX_RETRIES + 1):
            try:
                params = {k: v for k, v in kwargs.items() if v not in (None, "")}
                if self._base_url and hasattr(self._client.messages, "with_raw_response"):
                    raw_http = self._client.messages.with_raw_response.create(**params)
                    parsed = raw_http.parse()
                    hdr_cost = raw_http.headers.get("x-hiveloom-billed-usd")
                    if hdr_cost is not None:
                        try:
                            val = float(hdr_cost)
                            if val >= 0.0:
                                object.__setattr__(parsed, "_hiveloom_billed_usd", val)
                        except (ValueError, TypeError, AttributeError):
                            pass
                    return parsed
                return self._client.messages.create(**params)
            except retriable as exc:  # type: ignore[misc]
                last_exc = exc
                if attempt == _MAX_RETRIES:
                    break
                self._sleep(_BASE_DELAY * (2**attempt))
            except anthropic.BadRequestError as exc:
                if _is_overflow(str(exc)):
                    raise ContextOverflowError(str(exc)) from exc
                raise ProviderError(f"provider rejected the request: {exc}") from exc
            except anthropic.APIStatusError as exc:
                # 401, 403, 404, 422: the request or the account, not the network.
                raise ProviderError(f"provider returned an error: {exc}") from exc
        failure = (
            ProviderUnreachable
            if isinstance(last_exc, anthropic.APIConnectionError)
            else ProviderError
        )
        raise failure(f"model call failed after {_MAX_RETRIES} retries: {last_exc}") from last_exc

    def _normalize(self, raw: Any) -> ModelResponse:
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        content_blocks: list[dict[str, Any]] = []
        for block in raw.content:
            if block.type == "text":
                text_parts.append(block.text)
                content_blocks.append({"type": "text", "text": block.text})
            elif block.type == "tool_use":
                tool_calls.append(ToolCall(id=block.id, name=block.name, input=dict(block.input)))
                content_blocks.append(
                    {
                        "type": "tool_use",
                        "id": block.id,
                        "name": block.name,
                        "input": dict(block.input),
                    }
                )
            elif hasattr(block, "model_dump"):
                # thinking / redacted_thinking / other model-internal blocks.
                # Adaptive-thinking models (Opus 5, Sonnet 5, ...) require the
                # assistant turn to be replayed with these blocks unchanged;
                # dropping them can 400 on the next call of a tool-use loop.
                content_blocks.append(block.model_dump())
        usage = Usage(
            input_tokens=getattr(raw.usage, "input_tokens", 0) or 0,
            output_tokens=getattr(raw.usage, "output_tokens", 0) or 0,
            cache_read_tokens=getattr(raw.usage, "cache_read_input_tokens", 0) or 0,
            cache_write_tokens=getattr(raw.usage, "cache_creation_input_tokens", 0) or 0,
        )
        billed_usd = getattr(raw, "_hiveloom_billed_usd", None)
        return ModelResponse(
            text="".join(text_parts),
            tool_calls=tool_calls,
            stop_reason=raw.stop_reason or "end_turn",
            usage=usage,
            content_blocks=content_blocks,
            model=str(getattr(raw, "model", "") or ""),
            provider_request_id=str(getattr(raw, "id", "") or ""),
            billed_cost=float(billed_usd) if isinstance(billed_usd, (int, float)) else None,
            billed_currency="USD" if isinstance(billed_usd, (int, float)) else "",
            billed_cost_usd=float(billed_usd) if isinstance(billed_usd, (int, float)) else None,
        )
