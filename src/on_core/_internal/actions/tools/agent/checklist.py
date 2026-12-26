"""checklist tool: replace the session's multi-step checklist."""

from __future__ import annotations

from ....state.checklist import (
    CHECKLIST_MAX_CONTENT_CHARS,
    CHECKLIST_MAX_ITEMS,
    CHECKLIST_TOOL_NAME,
    format_checklist_result,
    parse_checklist_items,
)
from ....state.types import ToolCapability
from .._base import SessionToolView, Tool, ToolMode


async def checklist(
    items: list[dict[str, object]],
    *,
    view: SessionToolView,
) -> str:
    """Replace the session checklist with ``items`` (empty list clears)."""
    parsed = parse_checklist_items(items)
    view.apply_checklist(parsed)
    return format_checklist_result(parsed)


CHECKLIST_TOOL = Tool(
    name=CHECKLIST_TOOL_NAME,
    description=(
        "Replace the session checklist to track multi-step work (allowed in "
        "plan mode). Pass the full ordered `items` list (empty clears); keep "
        f"at most one item `in_progress`. Max {CHECKLIST_MAX_ITEMS} items, "
        f"single-line `content` <= {CHECKLIST_MAX_CONTENT_CHARS} chars."
    ),
    parameters={
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "maxItems": CHECKLIST_MAX_ITEMS,
                "description": "Full ordered replacement list (empty clears).",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "content": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": CHECKLIST_MAX_CONTENT_CHARS,
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                        },
                    },
                    "required": ["content", "status"],
                },
            },
        },
        "required": ["items"],
    },
    func=checklist,
    needs_view=True,
    capability=ToolCapability.READ,
    modes=(ToolMode.SERIAL,),
)
