"""One process, many harnesses: credentials must not bleed between them."""

from __future__ import annotations

import os
from pathlib import Path

from hiveloom import ext
from hiveloom.harness import construct
from hiveloom.models import claude as claude_module
from hiveloom.models import openai_compat


def _harness_with_key(tmp_path: Path, name: str, variable: str, key: str) -> Path:
    directory = tmp_path / name
    construct.init_harness(directory, name=name, task="Do a thing.")
    (directory / ".env").write_text(f"{variable}={key}\n")
    return directory


def test_each_harness_gets_its_own_env_key_in_one_process(tmp_path: Path, monkeypatch):
    """A server or an eval can host many harnesses in ONE process.

    Reading a `.env` into `os.environ` would leave the first harness's key
    there, and every harness built afterwards would silently run on it, billed
    to the first one's account.
    """
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    seen: list[str | None] = []
    monkeypatch.setattr(
        claude_module,
        "ClaudeProvider",
        lambda api_key=None, base_url=None: seen.append(api_key),
    )

    first = _harness_with_key(tmp_path, "first", "ANTHROPIC_API_KEY", "sk-first")
    second = _harness_with_key(tmp_path, "second", "ANTHROPIC_API_KEY", "sk-second")

    ext.build_provider("claude", first)
    ext.build_provider("claude", second)

    assert seen == ["sk-first", "sk-second"]
    # ...and reading a harness's .env never wrote it into this process.
    assert "ANTHROPIC_API_KEY" not in os.environ


def test_openai_compatible_providers_do_not_bleed_keys_either(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    seen: list[str | None] = []
    monkeypatch.setattr(
        openai_compat,
        "OpenAICompatProvider",
        lambda base_url, api_key=None, **_: seen.append(api_key),
    )

    first = _harness_with_key(tmp_path, "one", "OPENAI_API_KEY", "sk-one")
    second = _harness_with_key(tmp_path, "two", "OPENAI_API_KEY", "sk-two")

    ext.build_provider("openai", first)
    ext.build_provider("openai", second)

    assert seen == ["sk-one", "sk-two"]


def test_the_process_environment_still_wins_over_a_harness_env(tmp_path: Path, monkeypatch):
    """Unchanged precedence: an exported key still overrides the harness file."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-from-the-environment")
    seen: list[str | None] = []
    monkeypatch.setattr(
        claude_module,
        "ClaudeProvider",
        lambda api_key=None, base_url=None: seen.append(api_key),
    )

    harness = _harness_with_key(tmp_path, "h", "ANTHROPIC_API_KEY", "sk-from-the-file")
    ext.build_provider("claude", harness)

    assert seen == ["sk-from-the-environment"]
