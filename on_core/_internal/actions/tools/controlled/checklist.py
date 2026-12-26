"""checklist tool: track multi-step work in the session's checklist."""

from __future__ import annotations

from ....state.checklist import (
    CHECKLIST_MAX_CONTENT_CHARS,
    CHECKLIST_MAX_ITEMS,
    CHECKLIST_TOOL_NAME,
    apply_checklist_delta,
    format_checklist_result,
    parse_checklist_items,
)
from ....state.types import ToolCapability
from .._base import SessionToolView, Tool


async def checklist(
    *,
    view: SessionToolView,
    items: list[dict[str, object]] | None = None,
    updates: list[dict[str, object]] | None = None,
    add: list[dict[str, object]] | None = None,
    remove: list[int] | None = None,
) -> str:
    """Apply a full replacement or an incremental checklist edit."""
    has_delta = any(value is not None for value in (updates, add, remove))
    if items is not None and has_delta:
        raise ValueError("do not combine items with updates/add/remove; use one mode per call")
    if items is not None:
        parsed = parse_checklist_items(items)
    elif has_delta:
        parsed = apply_checklist_delta(
            view.current_checklist(),
            updates=updates,
            add=add,
            remove=remove,
        )
    else:
        raise ValueError("provide items (full list) or at least one of updates, add, remove")
    view.apply_checklist(parsed)
    return format_checklist_result(parsed)


CHECKLIST_TOOL = Tool(
    name=CHECKLIST_TOOL_NAME,
    description=(
        "Plan and track complex work when outlining a list upfront helps avoid "
        "missed items or preserves progress across long turns and compaction. "
        "Use your judgment (skip simple Q&A or straightforward tasks); keep at "
        "most one item `in_progress` and update as items finish (allowed in "
        "plan mode). "
        "Two modes, never mixed in one call: `items` replaces the full ordered "
        "list (empty clears); or edit incrementally via `updates` / `add` / "
        "`remove` using 1-based numbers from the latest list (pre-call "
        "numbering; prefer incremental updates). Max "
        f"{CHECKLIST_MAX_ITEMS} items (`content`: single "
        f"line, max {CHECKLIST_MAX_CONTENT_CHARS} chars; `status`: `pending`, "
        "`in_progress`, `completed`). Returns the updated list, progress, and "
        "next item. `<agent status>` shows a snapshot only at turn start."
    ),
    parameters={
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "maxItems": CHECKLIST_MAX_ITEMS,
                "description": (
                    "Full ordered replacement list (empty clears); do not mix "
                    "with updates/add/remove."
                ),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "content": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": CHECKLIST_MAX_CONTENT_CHARS,
                            "description": (
                                "Single-line item text "
                                f"(max {CHECKLIST_MAX_CONTENT_CHARS} chars)."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                            "description": "Item status; max one in_progress.",
                        },
                    },
                    "required": ["content", "status"],
                },
            },
            "updates": {
                "type": "array",
                "maxItems": CHECKLIST_MAX_ITEMS,
                "description": (
                    "Edit existing items by 1-based number from the latest "
                    "list (pre-call numbering); do not mix with items."
                ),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "index": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "1-based item number from the latest list (`1.` -> 1).",
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                            "description": "New item status; max one in_progress.",
                        },
                        "content": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": CHECKLIST_MAX_CONTENT_CHARS,
                            "description": (
                                "Replacement item text (single line, "
                                f"max {CHECKLIST_MAX_CONTENT_CHARS} chars)."
                            ),
                        },
                    },
                    "required": ["index"],
                },
            },
            "add": {
                "type": "array",
                "maxItems": CHECKLIST_MAX_ITEMS,
                "description": (
                    "Append new items (status defaults to pending); do not mix with items."
                ),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "content": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": CHECKLIST_MAX_CONTENT_CHARS,
                            "description": (
                                "Single-line new item text "
                                f"(max {CHECKLIST_MAX_CONTENT_CHARS} chars)."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                            "description": (
                                "Item status (defaults to pending); max one in_progress."
                            ),
                        },
                    },
                    "required": ["content"],
                },
            },
            "remove": {
                "type": "array",
                "maxItems": CHECKLIST_MAX_ITEMS,
                "description": (
                    "1-based numbers of items to remove (pre-call numbering); "
                    "do not mix with items."
                ),
                "items": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "1-based item number from the latest list.",
                },
            },
        },
    },
    func=checklist,
    needs_view=True,
    controlled=True,
    capability=ToolCapability.READ,
)
