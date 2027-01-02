"""Let a harness give a task back to whoever routed it there.

``hiveloom serve`` puts a router in front of a project (see
:mod:`hiveloom.serve.router`). The router picks from what each harness says it
does, so it can pick wrong, and a task can turn out bigger than it looked. A
run the router started therefore carries one extra tool, ``hand_back``: the
model names the reason and the run ends there, with status ``handed_back``.
What happens next is decided in code by the router. Harnesses never call each
other, so limits and loops are handled in one place.

The tool exists only in a routed run. It is not part of a spec, and a run
started any other way behaves exactly as if this module did not exist.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from hiveloom.tools.registry import Tool, ToolError, ToolResult

HAND_BACK_TOOL = "hand_back"
#: The status of a run that gave its task back. Neither a success nor a failure.
HANDED_BACK = "handed_back"
REASONS = ("not_mine", "too_big")

_NOTE_CHARS = 500


@dataclass(frozen=True)
class Peer:
    """Another harness of the project: its slug and what it says it does."""

    slug: str
    description: str


class HandBackTool(Tool):
    """Ends the run without an answer, for a reason the router understands."""

    name = HAND_BACK_TOOL
    tags = ["meta"]

    def __init__(self, peers: Sequence[Peer] = ()) -> None:
        #: Set once the model used the tool; the loop ends the run on it.
        self.given: dict[str, str] | None = None
        self._peers = [peer.slug for peer in peers]
        others = "".join(f"\n- {peer.slug}: {peer.description}" for peer in peers)
        self.description = (
            "Give this task back when it is not yours to do. Use it before you change "
            "anything, and only when the task clearly falls outside what you are for "
            "(not_mine) or needs more than you can do (too_big). A question about your "
            "own work, or a task that only misses some information, is yours: answer it."
            + (f"\nOthers who may take it:{others}" if others else "")
        )
        properties: dict[str, Any] = {
            "reason": {"type": "string", "enum": list(REASONS)},
            "note": {
                "type": "string",
                "description": "One sentence: what the task needs that you cannot do.",
            },
        }
        if self._peers:
            properties["to"] = {
                "type": "string",
                "enum": self._peers,
                "description": "Who should take it, when one of them clearly fits.",
            }
        self.input_schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": properties,
            "required": ["reason", "note"],
        }

    def run(self, reason: str = "", note: str = "", to: str = "", **_: Any) -> ToolResult:
        if reason not in REASONS:
            raise ToolError(f"reason must be one of {', '.join(REASONS)}")
        self.given = {
            "reason": reason,
            "note": str(note).strip()[:_NOTE_CHARS],
            "to": to if to in self._peers else "",
        }
        return ToolResult(content="Handed back.")
