"""The ModelProvider ABC and hiveloom's normalized model I/O types.

Messages are represented as a provider-neutral list of dicts:

    {"role": "user" | "assistant", "content": str | list[block]}

where a block is one of::

    {"type": "text", "text": "..."}
    {"type": "tool_use", "id": "...", "name": "...", "input": {...}}
    {"type": "tool_result", "tool_use_id": "...", "content": "...", "is_error": bool}

This mirrors the Anthropic content-block shape but uses only plain dicts, so no
provider SDK type escapes this package.
"""

from __future__ import annotations

import json
import math
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from contextvars import ContextVar
from fractions import Fraction
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from hiveloom.models.reasoning import ReasoningLevel

Message = dict[str, Any]

PROVIDER_METADATA_MAX_BYTES = 16 * 1024
PROVIDER_REASONING_MAX_BYTES = 256 * 1024


def _bounded_json(value: Any, *, field: str, max_bytes: int) -> Any:
    """Validate a provider-owned payload before it can enter public records."""
    try:
        encoded = json.dumps(value, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must contain only JSON-safe values") from exc
    if len(encoded) > max_bytes:
        raise ValueError(f"{field} exceeds the {max_bytes}-byte limit")
    return value


# These fields control identity, transcript, tool authority, response shape, or
# accounting. Extra request fields cannot replace them through provider aliases.
RESERVED_MODEL_PARAMS = frozenset({
    "model", "messages", "system", "input", "tools", "functions",
    "max_tokens", "max_completion_tokens", "max_output_tokens", "temperature",
    "stream", "stream_options", "n",
})


def validate_model_params(value: dict[str, Any]) -> dict[str, Any]:
    reserved = RESERVED_MODEL_PARAMS.intersection(value)
    if reserved:
        raise ValueError(
            f"model.params cannot set {sorted(reserved)}: "
            "these fields are controlled by the harness"
        )
    return _bounded_json(value, field="model.params", max_bytes=64 * 1024)


class Usage(BaseModel):
    """Token usage for a single model call.

    ``input_tokens`` counts only the *uncached* input, mirroring the Anthropic
    convention; prompt-cache traffic is broken out into ``cache_read_tokens``
    (prefix served from cache) and ``cache_write_tokens`` (prefix written to
    cache). Providers whose usage reports cached tokens inside the prompt
    total must subtract them during normalization.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    # Informational: tokens the model spent reasoning, when the provider reports
    # them. Already counted in ``output_tokens`` — never add the two, and cost
    # math ignores this field.
    reasoning_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        """Add provider-call usage without losing cache accounting."""
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            reasoning_tokens=self.reasoning_tokens + other.reasoning_tokens,
        )


class ContextOverflowError(RuntimeError):
    """The provider rejected a request because the prompt exceeded the model's
    context window. Raised instead of a generic error so the agent loop can
    force a compaction and retry the turn rather than failing the run."""


class ProviderError(RuntimeError):
    """The provider answered, but not with a completion: an HTTP error status,
    an error body, a body that is not a completion. ``RuntimeError`` so that
    nothing catching the old bare errors breaks; typed so the agent loop can
    name the failure kind without reading the message."""


class ProviderUnreachable(ProviderError):
    """No complete answer reached the client: a refused connection, a DNS
    failure, a timeout, a reply cut off mid-body or a stream that stalled."""


class ToolCall(BaseModel):
    """A normalized tool-use request from the model."""

    id: str
    name: str
    input: dict[str, Any] = Field(default_factory=dict)
    arguments_error: Literal["", "invalid_json", "not_object"] = ""


class ModelResponse(BaseModel):
    """A normalized model response (no Anthropic types)."""

    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    stop_reason: str = "end_turn"
    usage: Usage = Field(default_factory=Usage)
    content_blocks: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Assistant content blocks to append to history verbatim.",
    )
    model: str = Field(
        default="",
        description="Effective model identity reported by the provider, when available.",
    )
    provider_request_id: str = Field(
        default="", description="Provider request/response identifier, when available."
    )
    billed_cost: float | None = Field(
        default=None,
        ge=0,
        description="Provider-reported charge for this call in billed_currency.",
    )
    billed_currency: str = Field(
        default="", description="Currency code for billed_cost, normally ISO 4217."
    )
    billed_cost_usd: float | None = Field(
        default=None,
        ge=0,
        description="Optional provider/extension conversion of billed_cost to USD.",
    )
    reasoning: Any | None = Field(
        default=None,
        description="Opaque JSON replay data required by the same provider on later turns.",
    )
    provider_metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Bounded JSON-safe routing/provenance metadata owned by the provider.",
    )
    reasoning_sent: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "The reasoning-control request fields this call actually sent "
            "(keys and values; empty when none), after `model.params` overrides."
        ),
    )
    text_is_reasoning: bool = Field(
        default=False,
        description=(
            "True when `text` is reasoning salvaged from a reply whose answer "
            "content was blank: the turn carries no final answer."
        ),
    )

    @field_validator("billed_cost", "billed_cost_usd")
    @classmethod
    def _finite_cost(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("provider cost must be finite")
        return value

    @field_validator("billed_currency")
    @classmethod
    def _currency_code(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized and (not normalized.isalpha() or not 3 <= len(normalized) <= 8):
            raise ValueError("billed_currency must be a 3-8 letter currency code")
        return normalized

    @field_validator("provider_metadata")
    @classmethod
    def _bounded_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _bounded_json(
            value, field="provider_metadata", max_bytes=PROVIDER_METADATA_MAX_BYTES
        )

    @field_validator("reasoning")
    @classmethod
    def _bounded_reasoning(cls, value: Any | None) -> Any | None:
        if value is None:
            return None
        return _bounded_json(value, field="reasoning", max_bytes=PROVIDER_REASONING_MAX_BYTES)

    @model_validator(mode="after")
    def _cost_has_currency(self) -> ModelResponse:
        if self.billed_cost is not None and not self.billed_currency:
            raise ValueError("billed_currency is required when billed_cost is set")
        if self.billed_cost_usd is not None and self.billed_cost is None:
            raise ValueError("billed_cost is required when billed_cost_usd is set")
        return self

    def resolved_cost_usd(self, estimated_cost_usd: float) -> tuple[float, str]:
        """Return the charge usable by USD guardrails and how it was obtained."""
        if self.billed_cost_usd is not None:
            return self.billed_cost_usd, "billed"
        if self.billed_cost is not None and self.billed_currency == "USD":
            return self.billed_cost, "billed"
        return estimated_cost_usd, "estimated"


class ModelConfig(BaseModel):
    """The subset of model settings a provider needs for a call."""

    id: str
    max_tokens: int = 4096
    temperature: float | None = None
    # Extra provider request fields from spec `model.params`, merged into the
    # call verbatim. Empty for every provider that does not need them.
    params: dict[str, Any] = Field(default_factory=dict)
    # The spec's `model.reasoning`. "default" sends nothing; any other level is
    # mapped to the field the provider's host reads (see models/reasoning.py).
    reasoning: ReasoningLevel = "default"

    @field_validator("params")
    @classmethod
    def _check_params(cls, value: dict[str, Any]) -> dict[str, Any]:
        return validate_model_params(value)

    # Which provider serves `id`. Carried for pricing, not for dispatch: an
    # open-catalog provider accepts model ids that are not individually
    # registered, and the *provider* is then the only thing that says what an
    # unregistered id costs (a local Ollama model is free; an unknown hosted
    # one is not). Defaulted so existing callers keep working.
    provider: str = ""


class ModelCapabilities(BaseModel):
    """Provider-neutral capability declarations or live observations."""

    tool_calling: bool | None = None
    structured_output: bool | None = None
    reasoning_replay: bool | None = None


class ProviderCapabilityObservation(BaseModel):
    """Bounded evidence returned by a provider's live capability probe."""

    effective_models: list[str] = Field(default_factory=list)
    provider_request_ids: list[str] = Field(default_factory=list)
    capabilities: ModelCapabilities = Field(default_factory=ModelCapabilities)
    usage: Usage = Field(default_factory=Usage)
    cost_usd: float = 0.0
    cost_source: str = "none"
    calls: int = 0


# Fallback per-1M-token pricing (input, output) in USD when a model id is not
# in the registry: assume Haiku-class pricing rather than zero, so budget
# guardrails stay conservative. Real pricing lives in the model registry
# (builtin Claude models plus anything from extensions or models.yaml).
_FALLBACK_PRICE: tuple[float, float] = (1.00, 5.00)

# Prompt-cache pricing as multiples of the input price. These are Anthropic's
# list multipliers (5-minute ephemeral cache); other labs bill cache reads at
# 0.25-0.5x and writes at 1.0x, close enough that per-model cache pricing is
# not worth carrying in the registry yet.
_CACHE_READ_MULTIPLIER = 0.1
_CACHE_WRITE_MULTIPLIER = 1.25


def estimate_tokens(text: str) -> int:
    """Cheap, offline token estimate (~4 chars/token). Used for budgeting."""
    if not text:
        return 0
    return max(1, len(text) // 4)


def _estimate_messages_tokens(system: str, messages: list[Message]) -> int:
    total = estimate_tokens(system)
    for message in messages:
        content = message.get("content", "")
        if isinstance(content, str):
            total += estimate_tokens(content)
        elif isinstance(content, list):
            for block in content:
                for value in block.values():
                    if isinstance(value, str):
                        total += estimate_tokens(value)
                    elif isinstance(value, dict):
                        total += estimate_tokens(str(value))
    return total


class ModelProvider(ABC):
    """Abstract model provider. Implementations normalize to hiveloom types."""

    @abstractmethod
    def complete(
        self,
        *,
        system: str,
        messages: list[Message],
        tools: list[dict[str, Any]],
        config: ModelConfig,
    ) -> ModelResponse:
        """Run one model turn and return a normalized response."""

    def count_tokens(
        self,
        *,
        system: str,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> int:
        """Estimate the input token count for a prospective call.

        The default is a fast offline heuristic; providers may override with a
        real token-counting API.
        """
        return _estimate_messages_tokens(system, messages)

    def declared_capabilities(self, model_id: str) -> ModelCapabilities:
        """Return registry declarations without contacting the provider."""
        from hiveloom import ext

        info = ext.model_info(model_id)
        if info is None:
            return ModelCapabilities()
        return ModelCapabilities(
            tool_calling=info.supports_tool_calling,
            structured_output=info.supports_structured_output,
            reasoning_replay=info.supports_reasoning_replay,
        )

    def probe_capabilities(self, config: ModelConfig) -> ProviderCapabilityObservation:
        """Perform a generic tool/reasoning probe; adapters may override it."""
        tool = {
            "name": "hiveloom_capability_probe",
            "description": "Return the fixed capability probe token.",
            "input_schema": {
                "type": "object",
                "properties": {"token": {"type": "string", "const": "ok"}},
                "required": ["token"],
                "additionalProperties": False,
            },
        }
        messages: list[Message] = [
            {
                "role": "user",
                "content": (
                    "Call hiveloom_capability_probe once with token set to ok. "
                    "Do not answer in text."
                ),
            }
        ]
        probe_config = config.model_copy(update={"max_tokens": min(config.max_tokens, 128)})
        first = self.complete(
            system="This is a framework capability probe.",
            messages=messages,
            tools=[tool],
            config=probe_config,
        )
        calls = [first]
        tool_supported = any(
            call.name == "hiveloom_capability_probe" for call in first.tool_calls
        )
        has_reasoning = first.reasoning is not None or any(
            block.get("type") in {"thinking", "redacted_thinking", "provider_reasoning"}
            for block in first.content_blocks
        )
        reasoning_replay: bool | None = None
        if tool_supported and has_reasoning:
            assistant_blocks = list(first.content_blocks)
            if first.reasoning is not None:
                assistant_blocks.append(
                    {"type": "provider_reasoning", "data": first.reasoning}
                )
            call = next(
                call
                for call in first.tool_calls
                if call.name == "hiveloom_capability_probe"
            )
            replay_messages = [
                *messages,
                {"role": "assistant", "content": assistant_blocks},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": call.id,
                            "content": '{"ok":true}',
                            "is_error": False,
                        }
                    ],
                },
            ]
            try:
                second = self.complete(
                    system="This is a framework capability probe.",
                    messages=replay_messages,
                    tools=[],
                    config=probe_config,
                )
                calls.append(second)
                reasoning_replay = True
            except Exception:  # noqa: BLE001 - failure is the observed capability
                reasoning_replay = False

        usage = Usage()
        effective_models: list[str] = []
        request_ids: list[str] = []
        costs: list[tuple[float, str]] = []
        for response in calls:
            usage += response.usage
            if response.model and response.model not in effective_models:
                effective_models.append(response.model)
            if response.provider_request_id:
                request_ids.append(response.provider_request_id)
            estimate = self.estimated_cost(response.usage, config.id, config.provider)
            costs.append(response.resolved_cost_usd(estimate))
        cost_sources = {source for _, source in costs}
        cost_source = (
            "none"
            if not costs
            else next(iter(cost_sources))
            if len(cost_sources) == 1
            else "mixed"
        )
        return ProviderCapabilityObservation(
            effective_models=effective_models,
            provider_request_ids=request_ids,
            capabilities=ModelCapabilities(
                tool_calling=tool_supported,
                # The generic complete() contract has no response-format
                # parameter, so only a provider override can observe this.
                structured_output=None,
                reasoning_replay=reasoning_replay,
            ),
            usage=usage,
            cost_usd=sum(cost for cost, _ in costs),
            cost_source=cost_source,
            calls=len(calls),
        )

    def estimated_cost(self, usage: Usage, model_id: str, provider: str = "") -> float:
        """Return the USD cost of ``usage`` for ``model_id`` (registry-priced).

        ``provider`` only matters for ids the registry does not know: it selects
        that provider's declared default price instead of ``_FALLBACK_PRICE``,
        which is what keeps a budget guardrail from charging Haiku rates for a
        free local model.
        """
        from hiveloom import ext

        in_price, out_price = ext.model_pricing(model_id, provider=provider) or _FALLBACK_PRICE
        weighted_input = (
            usage.input_tokens
            + usage.cache_read_tokens * _CACHE_READ_MULTIPLIER
            + usage.cache_write_tokens * _CACHE_WRITE_MULTIPLIER
        )
        return (weighted_input / 1_000_000) * in_price + (
            usage.output_tokens / 1_000_000
        ) * out_price


class BudgetHalt(BaseException):
    """Stop even when a nested policy would otherwise recover from a provider error."""


class AttemptBudget:
    """A shared USD balance backed by host-guaranteed per-request ceilings."""

    def __init__(self, limit_usd: float, maximum_usd: Callable[[ModelConfig], float | None]):
        if type(limit_usd) not in (int, float) or not math.isfinite(limit_usd) or limit_usd < 0:
            raise ValueError("expected a finite nonnegative USD limit")
        self._remaining = Fraction(str(limit_usd))
        self._maximum = maximum_usd
        self._lock = threading.Lock()

    @property
    def remaining_usd(self) -> float:
        with self._lock:
            return float(self._remaining)

    def _reserve(self, config: ModelConfig) -> Fraction:
        maximum = self._maximum(config.model_copy(deep=True))
        if type(maximum) not in (float, int) or not math.isfinite(maximum) or maximum < 0:
            raise BudgetHalt("unknown maximum cost for model attempt")
        amount = Fraction(str(maximum))
        with self._lock:
            if amount > self._remaining:
                raise BudgetHalt("insufficient budget for model attempt")
            self._remaining -= amount
        return amount

    def _settle(self, reserved: Fraction, response: ModelResponse) -> None:
        cost, source = response.resolved_cost_usd(0)
        if source == "billed":
            refund = reserved - Fraction(str(cost))
            with self._lock:
                self._remaining += refund
            if refund < 0:
                raise BudgetHalt("billed cost exceeded guaranteed maximum")


_retry: ContextVar[Callable[[], None] | None] = ContextVar("model_retry", default=None)


def reserve_retry() -> None:
    """Providers must call this before each additional physical send."""
    reserve = _retry.get()
    if reserve is not None:
        reserve()


def complete_attempt(
    provider: ModelProvider, *, config: ModelConfig, **kwargs: Any
) -> ModelResponse:
    from hiveloom.loop.control import current_stream

    stream = current_stream.get()
    if stream is None:
        return provider.complete(config=config, **kwargs)

    reserved = Fraction(0)

    def reserve():
        nonlocal reserved
        stream.check()
        if stream.budget is not None:
            reserved = stream.budget._reserve(config)
        stream.check()

    def send():
        _retry.set(reserve)
        reserve()
        return provider.complete(config=config, **kwargs)

    response = stream.call_model(send)
    if stream.budget is not None:
        stream.budget._settle(reserved, response)
    return response
