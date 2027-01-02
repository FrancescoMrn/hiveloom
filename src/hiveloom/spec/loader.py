"""YAML <-> spec loading, round-trip-safe dumping, and code-hook resolution.

The loader is the enforcement layer: every path that creates or mutates a
harness goes through :func:`load_spec` (structural validation) and, for a full
check, :func:`resolve_hooks` (code hook import + signature check). Both fail
fast with actionable messages rather than surfacing errors mid-run.
"""

from __future__ import annotations

import importlib.util
import inspect
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from hiveloom.errors import SpecError
from hiveloom.spec.schema import (
    AutopilotConfig,
    CodeGuardrailRef,
    CodeHookRef,
    CodeToolRef,
    CodeValidatorRef,
    EvolutionConfig,
    HarnessSpec,
    MemoryConfig,
    TraceExcerptConfig,
    is_retired_path,
)

HARNESS_FILENAME = "harness.yaml"


# --------------------------------------------------------------------------- #
# YAML dumping (round-trip safe)
# --------------------------------------------------------------------------- #
class _SpecDumper(yaml.SafeDumper):
    """A dumper that keeps key order and renders multi-line strings as blocks."""


def _represent_str(dumper: yaml.Dumper, data: str) -> yaml.ScalarNode:
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


_SpecDumper.add_representer(str, _represent_str)


def spec_to_dict(spec: HarnessSpec) -> dict[str, Any]:
    """Serialize a spec to a plain dict with a stable, readable shape."""
    data = spec.model_dump(mode="json", exclude_none=True)
    # An unused provider-params field must not invalidate existing run cohorts.
    if not data.get("model", {}).get("params"):
        data["model"].pop("params", None)
    # Likewise the reasoning level: 'default' sends nothing.
    if data["model"].get("reasoning") == "default":
        data["model"].pop("reasoning")
    # Sampling is opt-in; its default must not change other policies' hashes.
    loop = data.get("loop", {})
    if loop.get("policy") != "best_of_n" and loop.get("attempts") == 3:
        loop.pop("attempts", None)
    # Empty lists for these fields are the default; omit them so specs that
    # predate a field keep their exact YAML shape (and version hash) on rewrite.
    for optional_list in ("extensions", "hooks", "skills"):
        if not data.get(optional_list):
            data.pop(optional_list, None)
    # Preserve the pre-structured representation when regexes are the only
    # policy. Loading an existing harness must not change its behavior hash or
    # rewrite its YAML merely because the runtime learned keys and paths.
    redaction = data.get("logging", {}).get("redact")
    if isinstance(redaction, dict) and not redaction.get("keys") and not redaction.get("paths"):
        data["logging"]["redact"] = redaction.get("patterns", [])
    trace_excerpts = data.get("evolution", {}).get("trace_excerpts")
    if trace_excerpts == TraceExcerptConfig().model_dump(mode="json"):
        data["evolution"].pop("trace_excerpts", None)
    if not data.get("evolution", {}).get("objectives"):
        data["evolution"].pop("objectives", None)
    autopilot = data.get("evolution", {}).get("autopilot")
    if autopilot == AutopilotConfig().model_dump(mode="json", exclude_none=True):
        data["evolution"].pop("autopilot", None)
    # A harness that has learned nothing keeps the exact YAML — and therefore
    # the exact version hash and fitness bucket — it had before memory existed.
    # The section reappears the moment anything in it is not the default.
    if data.get("memory") == MemoryConfig().model_dump(mode="json"):
        data.pop("memory", None)
    return data


def dump_spec(spec: HarnessSpec) -> str:
    """Serialize a spec to YAML. ``load_spec(dump_spec(s))`` is stable."""
    return _dump_mapping(spec_to_dict(spec))


def dump_spec_for_behavior_hash(spec: HarnessSpec) -> str:
    """Canonical behavior input, stable across the format-field rename.

    ``schema_version`` names document identity more clearly, but renaming that
    key does not change harness behavior. Keep the pre-migration spelling only
    inside the behavior hash input so existing version buckets remain valid.
    """
    data = spec_to_dict(spec)
    schema_version = data.pop("schema_version")
    return _dump_mapping({"version": schema_version, **_with_retired_fields(spec, data)})


# What every spec dumped before `delegation` was removed carried by default.
_RETIRED_DELEGATION_DEFAULT: dict[str, Any] = {
    "enabled": False,
    "directory": "local",
    "when": ["model_choice"],
    "min_peer_success_rate": 0.0,
    "min_peer_runs": 0,
    "max_depth": 2,
    "budget_share": 0.5,
    "exclude": [],
}


def _with_retired_fields(spec: HarnessSpec, data: dict[str, Any]) -> dict[str, Any]:
    """Put the removed ``delegation`` defaults back, for the hash input only.

    They were part of the hash of every harness, so leaving them out would give
    each one a new version for no change in behavior and orphan its run
    history. The mutable list ended in ``delegation`` by default; a document
    that spelled its own list out is hashed with the list it wrote.
    """
    written = spec._retired.evolution if spec._retired is not None else {}
    evolution = dict(data["evolution"])
    for key in ("mutable", "frozen"):
        current = evolution.get(key)
        original = written.get(key)
        if original is not None and [p for p in original if not is_retired_path(p)] == current:
            evolution[key] = original
        elif key == "mutable" and current == EvolutionConfig().mutable:
            evolution[key] = [*current, "delegation"]
    restored: dict[str, Any] = {}
    for key, value in data.items():
        if key == "evolution":
            restored["delegation"] = dict(_RETIRED_DELEGATION_DEFAULT)
            value = evolution
        restored[key] = value
    return restored


def _dump_mapping(data: dict[str, Any]) -> str:
    """Stable YAML serialization shared by public and behavior-hash dumps."""
    return yaml.dump(
        data,
        Dumper=_SpecDumper,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
        width=100,
    )


def atomic_write_text(path: str | Path, content: str) -> None:
    """Durably replace a text file without exposing a partially-written spec."""
    target = Path(path)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


# --------------------------------------------------------------------------- #
# Loading & validation
# --------------------------------------------------------------------------- #
def _format_validation_error(exc: ValidationError, source: str) -> str:
    lines = [f"invalid harness spec ({source}):"]
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "<root>"
        lines.append(f"  - {loc}: {err['msg']}")
    return "\n".join(lines)


def spec_from_dict(
    data: dict[str, Any], source: str = "<dict>", base_dir: Path | None = None
) -> HarnessSpec:
    """Validate a raw dict into a :class:`HarnessSpec`, raising :class:`SpecError`.

    Extensions run first — environment ones (packs, user dir) always, plus the
    dict's own ``extensions:`` when ``base_dir`` is given — so ``builtin:`` refs
    they register validate exactly like builtins.
    """
    from hiveloom import ext

    ext.ensure_environment_loaded()
    declared = data.get("extensions") or []
    if declared and base_dir is not None:
        ext.load_harness_extensions(declared, Path(base_dir))
    try:
        return HarnessSpec.model_validate(data)
    except ValidationError as exc:
        raise SpecError(_format_validation_error(exc, source)) from exc


def harness_path(path: str | Path) -> Path:
    """Resolve a harness dir or file path to the ``harness.yaml`` file path."""
    p = Path(path)
    if p.is_dir():
        return p / HARNESS_FILENAME
    return p


def load_raw(path: str | Path) -> dict[str, Any]:
    """Load a harness YAML file into a raw dict (no schema validation)."""
    yaml_path = harness_path(path)
    if not yaml_path.exists():
        raise SpecError(f"no harness spec found at {yaml_path}")
    try:
        data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SpecError(f"could not parse YAML in {yaml_path}: {exc}") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise SpecError(f"{yaml_path} must contain a YAML mapping at the top level")
    return data


def load_spec(path: str | Path) -> HarnessSpec:
    """Load and structurally validate a harness spec from a dir or file path."""
    yaml_path = harness_path(path)
    return spec_from_dict(
        load_raw(yaml_path), source=str(yaml_path), base_dir=yaml_path.parent
    )


# --------------------------------------------------------------------------- #
# Code-hook resolution
# --------------------------------------------------------------------------- #
def import_hook(code_ref: str, base_dir: Path):
    """Import ``path.py:function`` relative to ``base_dir`` and return the callable."""
    rel_path, func_name = code_ref.rsplit(":", 1)
    file_path = (base_dir / rel_path).resolve()
    if not file_path.exists():
        raise SpecError(f"code hook file not found: {rel_path} (resolved: {file_path})")

    module_name = f"hiveloom_hook_{abs(hash(str(file_path)))}"
    module_spec = importlib.util.spec_from_file_location(module_name, file_path)
    if module_spec is None or module_spec.loader is None:
        raise SpecError(f"could not load code hook module: {rel_path}")
    module = importlib.util.module_from_spec(module_spec)
    # Registered before it runs, as a normal import would be: postponed
    # annotations (TypedDict or dataclass fields under `from __future__ import
    # annotations`) resolve through sys.modules, and a tool's item schema is
    # built from them.
    sys.modules[module_name] = module
    try:
        module_spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - surface any import-time failure clearly
        sys.modules.pop(module_name, None)
        raise SpecError(f"error importing code hook {rel_path}: {exc}") from exc

    if not hasattr(module, func_name):
        raise SpecError(f"code hook '{func_name}' not found in {rel_path}")
    func = getattr(module, func_name)
    if not callable(func):
        raise SpecError(f"code hook {code_ref} is not callable")
    return func


def _accepts_n_params(func, minimum: int) -> bool:
    """True if ``func`` can be called with at least ``minimum`` positional args."""
    try:
        sig = inspect.signature(func)
    except (ValueError, TypeError):
        return True  # builtins / C callables — assume ok
    positional = 0
    absorbs_extra_positionals = False
    for param in sig.parameters.values():
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            positional += 1
        elif param.kind == inspect.Parameter.VAR_POSITIONAL:
            # *args takes whatever is left over; **kwargs does not. Counting
            # **kwargs here passed `def validate(output, **_)` — one positional
            # parameter against a two-positional-argument protocol — and the
            # mismatch then surfaced as a TypeError mid-run, once every cell of
            # a sweep had already been dispatched.
            absorbs_extra_positionals = True
    return absorbs_extra_positionals or positional >= minimum


def resolve_hooks(spec: HarnessSpec, base_dir: str | Path) -> None:
    """Import every code hook and check its signature against the protocol.

    Raises :class:`SpecError` on the first failure with an actionable message.
    Validators must accept ``(run_output, run_context)``; tools and guardrails
    must be callable and accept at least one argument.
    """
    base = Path(base_dir)
    if base.is_file():
        base = base.parent

    if spec.input_schema:
        from hiveloom.spec.io_contract import input_schema

        input_schema(spec, base)  # raises SpecError on a missing/invalid schema

    for tool in spec.tools:
        if isinstance(tool, CodeToolRef):
            if tool.confined:
                from hiveloom.runtime.safety.private import runtime_private_paths
                from hiveloom.tools.registry import describe_confined_tool

                describe_confined_tool(
                    tool.code,
                    base,
                    confinement=spec.confinement,
                    private_paths=runtime_private_paths(base, spec),
                )
            else:
                func = import_hook(tool.code, base)
                if not _accepts_n_params(func, 1):
                    raise SpecError(
                        f"tool hook {tool.code} must accept at least one parameter"
                    )

    for validator in spec.verify.validators:
        if isinstance(validator, CodeValidatorRef):
            func = import_hook(validator.code, base)
            if not _accepts_n_params(func, 2):
                raise SpecError(
                    f"validator hook {validator.code} must accept "
                    "(run_output, run_context)"
                )

    for guardrail in spec.guardrails:
        if isinstance(guardrail, CodeGuardrailRef):
            func = import_hook(guardrail.code, base)
            if not _accepts_n_params(func, 1):
                raise SpecError(
                    f"guardrail hook {guardrail.code} must accept at least one parameter"
                )

    for hook in spec.hooks:
        if isinstance(hook, CodeHookRef):
            func = import_hook(hook.code, base)
            if not _accepts_n_params(func, 1):
                raise SpecError(
                    f"event hook {hook.code} must accept the event payload parameter"
                )

    if spec.skills:
        from hiveloom.runtime.skills import load_skills

        load_skills(spec, base)  # raises SpecError on missing/invalid skills


def validate_harness(path: str | Path) -> HarnessSpec:
    """Full validation: structural spec load plus code-hook resolution."""
    yaml_path = harness_path(path)
    spec = load_spec(yaml_path)
    resolve_hooks(spec, yaml_path.parent)
    return spec


# Below this, a model that reasons by default can spend the whole output budget
# thinking and return nothing. A heuristic, not a limit: it only drives a
# warning, never a rejection.
SMALL_REASONING_BUDGET_TOKENS = 2048


def spec_warnings(spec: HarnessSpec) -> list[str]:
    """Problems that do not stop a harness from running but probably should be fixed."""
    from hiveloom import ext

    warnings: list[str] = []
    info = ext.model_info(spec.model.id)
    if (
        spec.model.reasoning == "default"
        and spec.model.max_tokens < SMALL_REASONING_BUDGET_TOKENS
        and info is not None
        and info.reasoning
    ):
        warnings.append(
            f"model '{spec.model.id}' reasons before answering and model.max_tokens is only "
            f"{spec.model.max_tokens}: it can spend the whole budget thinking and return "
            "nothing. Raise model.max_tokens or set model.reasoning."
        )
    for name in spec._retired.enabled if spec._retired is not None else ():
        warnings.append(
            f"this harness enables '{name}', which hiveloom no longer supports: the block "
            "is ignored. Run 'hiveloom migrate' to remove it."
        )
    return warnings
