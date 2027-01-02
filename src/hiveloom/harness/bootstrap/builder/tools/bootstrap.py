"""Typed tools for the packaged bootstrap-builder harness.

Each tool delegates into the caller-injected ``BootstrapSession`` via
``run_context["context"]["bootstrap"]`` and returns either structured JSON or
``{"refused": reason}`` so the builder agent can repair its work in-loop.
"""

from __future__ import annotations

import json
from typing import Any

from hiveloom.tools import ToolResult, tool
from hiveloom.tools.registry import ToolError


def _call(
    run_context: dict[str, Any] | None, _tool_name: str, **arguments: Any
) -> ToolResult:
    context = (run_context or {}).get("context")
    session = context.get("bootstrap") if isinstance(context, dict) else None
    if session is None:
        raise ToolError("this run was not launched by hiveloom bootstrap")
    payload = session.call(_tool_name, arguments)
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2)
    return ToolResult(content=text)


@tool(
    description=(
        "Read the bootstrap brief: the user's loose task description, optional examples or "
        "seed files, target executor model, autopilot settings, and the live builtin catalog "
        "(tools, validators, guardrails, loop policies). Call this first."
    ),
    tags=["read"],
)
def inspect_brief(run_context: dict[str, Any] | None = None) -> ToolResult:
    return _call(run_context, "inspect_brief")


@tool(
    description=(
        "Read a user-supplied sample or seed file listed in inspect_brief(). "
        "Path must stay inside the permitted sample root."
    ),
    tags=["read"],
)
def read_sample_file(path: str, run_context: dict[str, Any] | None = None) -> ToolResult:
    return _call(run_context, "read_sample_file", path=path)


@tool(
    description=(
        "Initialize or update the target harness through the validated construction API. "
        "Configures the executor prompt, loop policy/steps, builtin tools, output schema or "
        "validators, full scaffolding mutability, relevant memory selection, and autopilot."
    ),
    tags=["write"],
)
def configure_harness(
    name: str,
    description: str,
    system_prompt: str,
    builtin_tools: list[dict[str, Any]] | None = None,
    validators: list[dict[str, Any]] | None = None,
    output_schema: dict[str, Any] | None = None,
    loop_policy: str = "react",
    loop_steps: list[Any] | None = None,
    max_turns: int = 8,
    enable_propose_memory: bool = True,
    run_context: dict[str, Any] | None = None,
) -> ToolResult:
    return _call(
        run_context,
        "configure_harness",
        name=name,
        description=description,
        system_prompt=system_prompt,
        builtin_tools=builtin_tools or [],
        validators=validators or [],
        output_schema=output_schema,
        loop_policy=loop_policy,
        loop_steps=loop_steps or [],
        max_turns=max_turns,
        enable_propose_memory=enable_propose_memory,
    )


@tool(
    description=(
        "Write a real, working Python helper tool under tools/confined/<filename>.py and "
        "register it with confined=True. Stubs (NotImplementedError / TODO) are refused. "
        "The tool function must be decorated with @hiveloom.tools.tool and fully type-annotated."
    ),
    tags=["write"],
)
def write_confined_tool(
    filename: str,
    function_name: str,
    description: str,
    source: str,
    allow_in_autopilot: bool = True,
    run_context: dict[str, Any] | None = None,
) -> ToolResult:
    return _call(
        run_context,
        "write_confined_tool",
        filename=filename,
        function_name=function_name,
        description=description,
        source=source,
        allow_in_autopilot=allow_in_autopilot,
    )


@tool(
    description=(
        "Create or update a packaged skill under skills/<slug>/SKILL.md and register it "
        "on the target harness for domain procedures or edge-case guidance."
    ),
    tags=["write"],
)
def write_skill(
    slug: str,
    description: str,
    body: str,
    run_context: dict[str, Any] | None = None,
) -> ToolResult:
    return _call(
        run_context,
        "write_skill",
        slug=slug,
        description=description,
        body=body,
    )


@tool(
    description=(
        "Seed the harness's living dataset: optional deterministic contract criteria "
        "(contains, not_contains, exact, regex, json_field, json_present) plus at least "
        "2 working cases and at least 1 distinct sealed regression holdout case."
    ),
    tags=["write"],
)
def seed_living_dataset(
    working_cases: list[dict[str, Any]],
    regression_cases: list[dict[str, Any]],
    criteria: list[dict[str, Any]] | None = None,
    run_context: dict[str, Any] | None = None,
) -> ToolResult:
    return _call(
        run_context,
        "seed_living_dataset",
        working_cases=working_cases,
        regression_cases=regression_cases,
        criteria=criteria,
    )


@tool(
    description=(
        "Validate the bootstrapped harness, run a dry-run assembly check, verify that the "
        "living dataset has working and sealed regression cases, and optionally smoke-test "
        "seed cases when smoke execution is enabled. Call this before finishing."
    ),
    tags=["read"],
)
def verify_bootstrap(
    run_smoke: bool = False,
    run_context: dict[str, Any] | None = None,
) -> ToolResult:
    return _call(run_context, "verify_bootstrap", run_smoke=run_smoke)
