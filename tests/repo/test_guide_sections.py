"""Section addressing in ``hiveloom guide``: every heading is a pointer.

A pointer is ``<topic>#<anchor>`` with GitHub's heading slug as the anchor, so
one string works as a link fragment for a human and as an argument for an
agent. The last test keeps the pointers and anchor links written in the shipped
documents from rotting when a heading is renamed.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fixture_paths import REPO_ROOT
from typer.testing import CliRunner

from hiveloom import guide
from hiveloom.cli import app
from hiveloom.errors import ExitCode, SpecError

runner = CliRunner()
REPO = REPO_ROOT
ANCHOR = "bootstrap-a-self-improving-harness"
POINTER = f"improving#{ANCHOR}"

DOC = """---
name: demo
description: "# not a heading: front matter"
---
# Title

intro

## First part

```bash
# a comment inside a code fence is not a heading
hiveloom run . --json
```

### Detail

deep

## Second part

~~~
## neither is this
~~~

## First part

again
"""


def test_slugify_matches_github_heading_anchors():
    assert guide.slugify("Task → skill map") == "task--skill-map"
    assert (
        guide.slugify("2. Confined Python helper tools (`tools/confined/*.py`)")
        == "2-confined-python-helper-tools-toolsconfinedpy"
    )
    assert guide.slugify("See [the spec](docs/spec.md) first") == "see-the-spec-first"
    assert guide.slugify("Evolve autonomously: `evolve --research`") == (
        "evolve-autonomously-evolve---research"
    )


def test_outline_skips_front_matter_and_code_fences_and_numbers_duplicates():
    sections = guide.outline(DOC)
    assert [(s["level"], s["anchor"]) for s in sections] == [
        (1, "title"),
        (2, "first-part"),
        (3, "detail"),
        (2, "second-part"),
        (2, "first-part-1"),
    ]
    by_anchor = {s["anchor"]: s for s in sections}
    lines = DOC.splitlines()
    # A section runs to the next heading of the same or a higher level, so it
    # carries its subsections and nothing after them.
    first = by_anchor["first-part"]
    body = lines[first["line"] - 1 : first["line"] - 1 + first["lines"]]
    assert body[0] == "## First part"
    assert "### Detail" in body
    assert "## Second part" not in body
    assert by_anchor["title"]["lines"] == len(lines) - (by_anchor["title"]["line"] - 1)


def test_split_pointer():
    assert guide.split_pointer("autopilot#agentic-bootstrap") == ("autopilot", "agentic-bootstrap")
    assert guide.split_pointer("autopilot") == ("autopilot", None)
    assert guide.split_pointer("autopilot#") == ("autopilot", None)


def test_read_section_returns_the_section_and_names_near_misses(monkeypatch):
    monkeypatch.setattr(guide, "read_topic", lambda name: DOC)
    found = guide.read_section("demo", "#Detail")
    assert found["pointer"] == "demo#detail"
    assert found["markdown"] == "### Detail\n\ndeep\n"

    with pytest.raises(SpecError) as excinfo:
        guide.read_section("demo", "second")
    assert "second-part" in str(excinfo.value)
    assert "--toc" in str(excinfo.value)


def test_cli_toc_lists_sections_with_pointers():
    r = runner.invoke(app, ["guide", "improving", "--toc", "--json"])
    assert r.exit_code == ExitCode.OK
    payload = json.loads(r.stdout)
    assert payload["topic"] == "improving"
    first = payload["sections"][0]
    assert set(first) == {"anchor", "pointer", "title", "level", "line", "lines"}
    assert first["level"] == 1
    assert all(s["pointer"] == f"improving#{s['anchor']}" for s in payload["sections"])

    text = runner.invoke(app, ["guide", "improving", "--toc"])
    assert text.exit_code == ExitCode.OK
    assert POINTER in text.stdout


def test_cli_prints_one_section_by_pointer_or_option():
    by_pointer = runner.invoke(app, ["guide", POINTER])
    by_option = runner.invoke(app, ["guide", "improving", "--section", ANCHOR])
    assert by_pointer.exit_code == by_option.exit_code == ExitCode.OK
    assert by_pointer.stdout == by_option.stdout
    assert by_pointer.stdout.startswith("### Bootstrap a self-improving harness\n")
    # Only that section: the next one is not included.
    assert "### Choose a mode" not in by_pointer.stdout

    as_json = runner.invoke(app, ["guide", POINTER, "--json"])
    payload = json.loads(as_json.stdout)
    assert payload["ok"] is True
    assert payload["pointer"] == POINTER
    assert payload["markdown"] == by_pointer.stdout


def test_cli_section_errors_are_spec_errors():
    unknown = runner.invoke(app, ["guide", "improving", "--section", "nope-nope", "--json"])
    assert unknown.exit_code == ExitCode.SPEC_ERROR
    assert "has no section" in json.loads(unknown.stdout)["error"]

    twice = runner.invoke(
        app, ["guide", POINTER, "--section", "other", "--json"]
    )
    assert twice.exit_code == ExitCode.SPEC_ERROR

    bad_topic = runner.invoke(app, ["guide", "nope#anything", "--json"])
    assert bad_topic.exit_code == ExitCode.SPEC_ERROR
    assert "unknown guide topic" in json.loads(bad_topic.stdout)["error"]


def test_a_topic_name_from_an_earlier_release_still_opens():
    names = {t["name"] for t in guide.list_topics()}
    for old, new in guide.TOPIC_ALIASES.items():
        assert old not in names and new in names
        assert guide.read_topic(old) == guide.read_topic(new)
        assert guide.list_sections(old)[0]["pointer"].startswith(f"{new}#")


def test_every_document_is_in_the_index():
    """A page nobody links to from the index is a page nobody finds."""
    index = (REPO / "docs" / "README.md").read_text(encoding="utf-8")
    listed = set(re.findall(r"\]\(([a-z-]+\.md)\)", index))
    pages = {p.name for p in (REPO / "docs").glob("*.md")} - {"README.md"}
    assert listed == pages


def test_every_topic_has_an_outline():
    for topic in guide.list_topics():
        sections = guide.list_sections(topic["name"])
        assert sections, topic["name"]
        anchors = [s["anchor"] for s in sections]
        assert len(anchors) == len(set(anchors)), topic["name"]


def test_pointers_and_anchor_links_in_the_shipped_docs_resolve():
    """Renaming a heading must not silently break a pointer handed to an agent
    or a link a person clicks."""
    topics = {t["name"]: t["path"] for t in guide.list_topics()}
    files = sorted(
        {REPO / path for path in topics.values()}
        | {REPO / "README.md", REPO / "skills" / "README.md", REPO / "harnesses" / "README.md"}
        | set((REPO / "docs").glob("*.md"))
    )
    cache: dict[Path, set[str]] = {}

    def anchors(path: Path) -> set[str]:
        path = path.resolve()
        if path not in cache:
            cache[path] = {s["anchor"] for s in guide.outline(path.read_text(encoding="utf-8"))}
        return cache[path]

    names = "|".join(sorted(map(re.escape, topics), key=len, reverse=True))
    pointer = re.compile(rf"(?<![\w./-])({names})#([a-z0-9][\w-]*)")
    section = re.compile(rf"guide ({names}) --section ([a-z0-9][\w-]*)")
    link = re.compile(r"\]\(([^)\s]*?)#([^)\s]+)\)")
    github = "https://github.com/FrancescoMrn/hiveloom/blob/main/"

    broken: list[str] = []
    checked = 0
    for file in files:
        text = file.read_text(encoding="utf-8")
        for match in [*pointer.finditer(text), *section.finditer(text)]:
            checked += 1
            if match.group(2) not in anchors(REPO / topics[match.group(1)]):
                broken.append(f"{file.relative_to(REPO)}: {match.group(0)}")
        for match in link.finditer(text):
            target, fragment = match.groups()
            if target.startswith(github):
                destination = REPO / target.removeprefix(github)
            elif target.startswith(("http://", "https://")):
                continue
            else:
                destination = file if not target else file.parent / target
            if destination.suffix != ".md" or not destination.exists():
                continue
            checked += 1
            if fragment not in anchors(destination):
                broken.append(f"{file.relative_to(REPO)}: {match.group(0)}")
    assert not broken, "\n".join(broken)
    assert checked > 40  # the scan is finding the pointers, not passing on nothing
