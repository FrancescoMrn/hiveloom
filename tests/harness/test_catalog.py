"""Tests for the builtin catalog."""

from __future__ import annotations

import pytest

from hiveloom.harness import catalog


def test_catalogs_have_expected_kinds():
    assert set(catalog.CATALOGS) == {
        "tools",
        "guardrails",
        "validators",
        "policies",
        "compaction",
        "hooks",
        "datasets",
        "scorers",
    }


def test_known_builtins_present():
    assert "file_read" in catalog.BUILTIN_TOOLS
    assert "max_cost_usd" in catalog.BUILTIN_GUARDRAILS
    assert "output_schema" in catalog.BUILTIN_VALIDATORS
    assert "react" in catalog.POLICIES
    assert "sequential_steps" in catalog.POLICIES


def test_validate_params_accepts_valid():
    entry = catalog.BUILTIN_GUARDRAILS["max_cost_usd"]
    assert catalog.validate_builtin_params(entry, {"value": 0.5}) == []


def test_validate_params_rejects_unknown():
    entry = catalog.BUILTIN_GUARDRAILS["tool_allowlist"]
    problems = catalog.validate_builtin_params(entry, {"value": 1})
    assert problems and "no parameter" in problems[0]


def test_validate_params_rejects_missing_required():
    entry = catalog.BUILTIN_VALIDATORS["output_schema"]
    problems = catalog.validate_builtin_params(entry, {})
    assert problems and "requires parameter" in problems[0]


def test_validate_params_rejects_bad_type():
    entry = catalog.BUILTIN_GUARDRAILS["max_wall_clock_seconds"]
    problems = catalog.validate_builtin_params(entry, {"value": "soon"})
    assert problems and "must be int" in problems[0]


def test_bool_not_accepted_as_int():
    entry = catalog.BUILTIN_GUARDRAILS["max_wall_clock_seconds"]
    problems = catalog.validate_builtin_params(entry, {"value": True})
    assert problems


def test_shell_rules_are_validated_at_spec_time():
    """`hiveloom validate` must refuse what ShellTool would refuse to build."""
    entry = catalog.BUILTIN_TOOLS["shell"]
    assert catalog.validate_builtin_params(entry, {"commands": ["cat app.log"]}) == []

    problems = catalog.validate_builtin_params(
        entry, {"commands": [{"argv": ["cat"], "allow_extra_args": True}]}
    )
    assert problems and "cannot allow arbitrary extra arguments" in problems[0]
    assert "commands[0]" in problems[0]


def test_shell_rule_shape_problems_name_their_index():
    entry = catalog.BUILTIN_TOOLS["shell"]
    problems = catalog.validate_builtin_params(entry, {"commands": ["ls", 7]})
    assert problems == ["shell commands[1]: shell command rules must be strings or mappings"]


def test_parse_shell_rule_allows_extra_args_for_safe_binaries():
    assert catalog.parse_shell_rule({"argv": ["grep"], "allow_extra_args": True}) == (
        ["grep"],
        True,
    )
    assert catalog.parse_shell_rule("wc -l app.log") == (["wc", "-l", "app.log"], False)


def test_parse_shell_rule_refuses_a_rule_the_shell_tool_never_runs():
    # The tool refuses interpreters and find's action flags at run time; a
    # rule naming them would be advertised to the model and never work.
    with pytest.raises(ValueError, match="'python3'"):
        catalog.parse_shell_rule("python3 check.py")
    with pytest.raises(ValueError, match="'-delete'"):
        catalog.parse_shell_rule("find . -name '*.tmp' -delete")


def test_notes_is_a_catalog_tool_with_bounded_parameters():
    # The catalog is the truth: a builtin nobody can spell does not exist.
    entry = catalog.BUILTIN_TOOLS["notes"]
    assert {p.name for p in entry.params} == {"max_notes", "max_note_bytes"}
    assert catalog.validate_builtin_params(entry, {"max_notes": 8}) == []
    assert catalog.validate_builtin_params(entry, {"max_notes": "many"})
    assert catalog.validate_builtin_params(entry, {"retention": "forever"})


def test_propose_memory_is_a_catalog_tool_with_bounded_parameters():
    entry = catalog.BUILTIN_TOOLS["propose_memory"]
    assert {p.name for p in entry.params} == {"max_per_run"}
    assert catalog.validate_builtin_params(entry, {"max_per_run": 2}) == []
    assert catalog.validate_builtin_params(entry, {"max_per_run": "plenty"})
    assert catalog.validate_builtin_params(entry, {"harness": "../other"})


def test_the_runtime_tools_are_not_spellable_in_a_spec():
    # read/search/transform_result are runtime machinery the loop activates,
    # not builtins a harness declares.
    for name in ("read_tool_result", "search_tool_result", "transform_result"):
        assert name not in catalog.BUILTIN_TOOLS
