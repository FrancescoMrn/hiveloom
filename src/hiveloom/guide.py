"""The agent guidance and reference documents that ship with the package.

``AGENTS.md``, the ``skills/`` folder, and selected ``docs/`` references are the
guidance for an agent driving hiveloom, but an agent that ran
``pip install hiveloom`` has no repository to read them from. The wheel
therefore carries them under ``hiveloom/agent_docs/`` (the repo-root files are
the single source; the build copies them in), and ``hiveloom guide`` prints
them.

Resolution prefers the packaged copy and falls back to the repository layout,
so the command behaves identically in a checkout and in an install.

Every heading of a topic is addressable. A *pointer* is ``<topic>#<anchor>``,
where the anchor is the heading's GitHub-style slug, so the fragment of a link
to the document (``docs/improving.md#autopilot``) and the pointer handed to an
agent (``improving#autopilot``) name the same section.
"""

from __future__ import annotations

import difflib
import re
from pathlib import Path
from typing import Any

from hiveloom.errors import SpecError
from hiveloom.runtime.skills import parse_frontmatter

ENTRY_DOC = "AGENTS.md"
COMPACT_DOC = "SKILL.md"
SKILLS_DIR = "skills"
_SKILL_PREFIX = "hiveloom-"

REFERENCE_TOPICS = (
    (
        "confinement",
        "What a harness confines: processes, network, outgoing data, evolution; and its limits.",
        "docs/task-confinement.md",
    ),
    (
        "use-cases",
        "Three worked examples: documents to records, a checked queue, a backend API.",
        "docs/use-cases.md",
    ),
    (
        "http-api",
        "The backend API of `hiveloom serve`: runs, sessions, files, data, outcomes, projects.",
        "docs/http-api.md",
    ),
    (
        "spec",
        "Harness sections, builtins, stored results, notes, memory, playbooks, MCP servers.",
        "docs/spec.md",
    ),
    (
        "architecture",
        "For changing hiveloom itself: the package map, data flow, and design invariants.",
        "docs/architecture.md",
    ),
    (
        "models",
        "Builtin model providers, pricing, caching, and custom model entries.",
        "docs/models.md",
    ),
    (
        "extending",
        "Extension packs, providers, hooks, skills, trust, and SDK use.",
        "docs/extending.md",
    ),
    (
        "evaluating",
        "Local eval documents, dataset loaders, scorers, and the native runner.",
        "docs/evaluating.md",
    ),
    (
        "improving",
        "Improving a harness: signal, evolve, the review queue, assess, memory, autopilot.",
        "docs/improving.md",
    ),
    (
        "research",
        "Evolving autonomously (evolve --research): a director runs measured rounds unattended.",
        "docs/research.md",
    ),
    (
        "journal",
        "Run journals, integrity checks, forks, lineage, and model swaps.",
        "docs/journal.md",
    ),
    (
        "workbench",
        "Development UI, live run control, traces, versions, and proposals.",
        "docs/workbench.md",
    ),
    (
        "deploying",
        "Docker, HTTP and linked servers, and how a deployed harness keeps improving.",
        "docs/deploying.md",
    ),
    (
        "sync-protocol",
        "Cloud link, trace sync, versioning, and trust model.",
        "docs/sync-protocol.md",
    ),
)

#: Topic names of earlier releases, and where their content is now.
TOPIC_ALIASES = {"signal": "improving"}


def agent_docs_dir() -> Path:
    """The directory holding the packaged guidance, skills, and references."""
    packaged = Path(__file__).resolve().parent / "agent_docs"
    if (packaged / ENTRY_DOC).exists():
        return packaged
    repo_root = Path(__file__).resolve().parents[2]
    if (repo_root / ENTRY_DOC).exists():
        return repo_root
    raise SpecError(
        "agent guidance is not available in this installation "
        f"(looked in {packaged} and {repo_root})"
    )


def list_topics() -> list[dict[str, str]]:
    """Every readable entry, reference, and lifecycle-skill topic."""
    base = agent_docs_dir()
    topics = [
        {
            "name": "agents",
            "description": "Entry point: ground rules, exit codes, task-to-skill map.",
            "path": ENTRY_DOC,
        }
    ]
    if (base / COMPACT_DOC).exists():
        topics.append(
            {
                "name": "all",
                "description": "The compact all-in-one skill (every lifecycle stage in one file).",
                "path": COMPACT_DOC,
            }
        )
    for name, description, path in REFERENCE_TOPICS:
        if (base / path).exists():
            topics.append({"name": name, "description": description, "path": path})
    for skill_dir in sorted((base / SKILLS_DIR).glob(f"{_SKILL_PREFIX}*")):
        skill_file = skill_dir / "SKILL.md"
        if not skill_file.exists():
            continue
        meta = parse_frontmatter(skill_file.read_text(encoding="utf-8"), str(skill_file))
        topics.append(
            {
                "name": skill_dir.name.removeprefix(_SKILL_PREFIX),
                "description": " ".join(str(meta.get("description", "")).split()),
                "path": f"{SKILLS_DIR}/{skill_dir.name}/SKILL.md",
            }
        )
    return topics


def read_topic(name: str) -> str:
    """Return the full markdown for one topic name (see :func:`list_topics`)."""
    topics = {t["name"]: t["path"] for t in list_topics()}
    name = TOPIC_ALIASES.get(name, name)
    if name not in topics:
        raise SpecError(f"unknown guide topic '{name}' (available: {', '.join(topics)})")
    return (agent_docs_dir() / topics[name]).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# Sections: every heading of a topic is addressable as <topic>#<anchor>
# --------------------------------------------------------------------------- #

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_FENCE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")
_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_SLUG_DROP = re.compile(r"[^\w\- ]", re.UNICODE)


def split_pointer(pointer: str) -> tuple[str, str | None]:
    """``"improving#autopilot"`` -> ``("improving", "autopilot")``."""
    topic, sep, anchor = pointer.partition("#")
    anchor = anchor.strip().lstrip("#")
    return topic.strip(), (anchor if sep and anchor else None)


def slugify(title: str) -> str:
    """The anchor GitHub gives a heading: lowercase, punctuation dropped, spaces to hyphens.

    Matching GitHub exactly (hyphens are not collapsed) keeps one spelling for a
    browser link and for a guide pointer.
    """
    text = _MD_LINK.sub(r"\1", title).strip().lower()
    return _SLUG_DROP.sub("", text).replace(" ", "-")


def _headings(markdown: str) -> list[tuple[int, int, str]]:
    """``(line_index, level, title)`` per heading, ignoring front matter and code fences."""
    lines = markdown.splitlines()
    start = 0
    if lines and lines[0].strip() == "---":  # a skill's YAML front matter
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                start = index + 1
                break
    found: list[tuple[int, int, str]] = []
    fence: str | None = None
    for index in range(start, len(lines)):
        line = lines[index]
        marker = _FENCE.match(line)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token[0] * 3
            elif token.startswith(fence):
                fence = None
            continue
        if fence is not None:
            continue
        heading = _HEADING.match(line)
        if heading:
            found.append((index, len(heading.group(1)), heading.group(2).strip()))
    return found


def outline(markdown: str) -> list[dict[str, Any]]:
    """The addressable sections of a markdown document, in document order.

    Each entry carries ``anchor``, ``title``, ``level`` (1-6), ``line``
    (1-based) and ``lines`` (the section's length, subsections included). A
    repeated heading gets GitHub's ``-1``, ``-2`` suffixes.
    """
    total = len(markdown.splitlines())
    headings = _headings(markdown)
    seen: dict[str, int] = {}
    sections: list[dict[str, Any]] = []
    for position, (line_index, level, title) in enumerate(headings):
        base = slugify(title)
        count = seen.get(base, 0)
        seen[base] = count + 1
        end = total
        for later_index, later_level, _ in headings[position + 1 :]:
            if later_level <= level:
                end = later_index
                break
        sections.append(
            {
                "anchor": base if count == 0 else f"{base}-{count}",
                "title": title,
                "level": level,
                "line": line_index + 1,
                "lines": end - line_index,
            }
        )
    return sections


def list_sections(name: str) -> list[dict[str, Any]]:
    """The sections of one topic (see :func:`outline`), each with its
    ``pointer``: ``<topic>#<anchor>``."""
    name = TOPIC_ALIASES.get(name, name)
    return [
        {"anchor": s["anchor"], "pointer": f"{name}#{s['anchor']}", **s}
        for s in outline(read_topic(name))
    ]


def read_section(name: str, anchor: str) -> dict[str, Any]:
    """One section of a topic: its heading through the line before the next
    heading of the same or a higher level. Returns the section entry from
    :func:`list_sections` plus ``markdown``."""
    wanted = anchor.strip().lstrip("#").lower()
    sections = list_sections(name)
    for section in sections:
        if section["anchor"] == wanted:
            lines = read_topic(name).splitlines()
            start = section["line"] - 1
            body = "\n".join(lines[start : start + section["lines"]]).rstrip() + "\n"
            return {**section, "markdown": body}
    anchors = [section["anchor"] for section in sections]
    close = [a for a in anchors if wanted and wanted in a][:3]
    close = close or difflib.get_close_matches(wanted, anchors, n=3, cutoff=0.5)
    hint = f" Did you mean: {', '.join(close)}?" if close else ""
    raise SpecError(
        f"guide topic '{name}' has no section '{wanted}'.{hint} "
        f"List them with `hiveloom guide {name} --toc`."
    )
