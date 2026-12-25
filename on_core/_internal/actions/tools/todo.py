"""todo tool: model-facing adapter for the session's structured task checklist."""

from __future__ import annotations

from ...state.todo import (
    TODO_MAX_CONTENT_CHARS,
    TODO_MAX_ITEMS,
    TODO_TOOL_NAME,
    apply_todo_delta,
    format_todo_result,
    parse_todo_items,
)
from ...state.types import ToolCapability
from ._base import SessionToolView, Tool, ToolSchedule


async def todo(
    *,
    view: SessionToolView,
    todos: list[dict[str, object]] | None = None,
    updates: list[dict[str, object]] | None = None,
    add: list[dict[str, object]] | None = None,
    remove: list[int] | None = None,
) -> str:
    """Apply a full replacement or an incremental todo list edit."""
    has_delta = any(value is not None for value in (updates, add, remove))
    if todos is not None and has_delta:
        raise ValueError("do not combine todos with updates/add/remove; use one mode per call")
    if todos is not None:
        items = parse_todo_items(todos)
    elif has_delta:
        items = apply_todo_delta(
            view.current_todos(),
            updates=updates,
            add=add,
            remove=remove,
        )
    else:
        raise ValueError("provide todos (full list) or at least one of updates, add, remove")
    view.apply_todos(items)
    return format_todo_result(items)


TODO_TOOL = Tool(
    name=TODO_TOOL_NAME,
    description=(
        "Create or update the conversation's todo checklist (allowed in plan "
        "mode). Two modes, never mixed in one call: (1) `todos` replaces the "
        "whole ordered list (empty clears); (2) incremental edits via "
        "`updates` (1-based item number from the latest list/checkpoint—item "
        "`1.` is `index: 1`, never 0-based or an array offset; numbers refer "
        "to the pre-call list; changes status and/or content), `add` "
        "(appends; default pending), and/or `remove` (same 1-based numbers). "
        "Prefer incremental `updates` over resending the list. Keep at most "
        f"one item in_progress; max {TODO_MAX_ITEMS} items with only `content` "
        f"(single line, max {TODO_MAX_CONTENT_CHARS} chars) and `status` "
        "(`pending`, `in_progress`, `completed`). May run alongside other "
        "tools. Returns the updated list, progress, and next item. <agent "
        "status> shows it only as a non-empty snapshot at user-turn start."
    ),
    parameters={
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "maxItems": TODO_MAX_ITEMS,
                "description": (
                    "Complete ordered replacement list (empty clears); don't "
                    "combine with updates/add/remove."
                ),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "content": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": TODO_MAX_CONTENT_CHARS,
                            "description": (
                                "Single-line task step "
                                f"(max {TODO_MAX_CONTENT_CHARS} chars)."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                            "description": "Task state; max one in_progress.",
                        },
                    },
                    "required": ["content", "status"],
                },
            },
            "updates": {
                "type": "array",
                "maxItems": TODO_MAX_ITEMS,
                "description": (
                    "Change existing items by 1-based number from the "
                    "latest list/checkpoint (never 0-based/array offset; "
                    "pre-call numbering); don't combine with todos."
                ),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "index": {
                            "type": "integer",
                            "minimum": 1,
                            "description": (
                                "1-based item number from the latest list "
                                "(`1.` -> 1), not 0-based or offset inside updates."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                            "description": "New task state; max one in_progress.",
                        },
                        "content": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": TODO_MAX_CONTENT_CHARS,
                            "description": (
                                "Replacement task text (single line, "
                                f"max {TODO_MAX_CONTENT_CHARS} chars)."
                            ),
                        },
                    },
                    "required": ["index"],
                },
            },
            "add": {
                "type": "array",
                "maxItems": TODO_MAX_ITEMS,
                "description": (
                    "New items appended to the end (status defaults to "
                    "pending); don't combine with todos."
                ),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "content": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": TODO_MAX_CONTENT_CHARS,
                            "description": (
                                "Single-line new task step "
                                f"(max {TODO_MAX_CONTENT_CHARS} chars)."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                            "description": "Task state; defaults to pending; max one in_progress.",
                        },
                    },
                    "required": ["content"],
                },
            },
            "remove": {
                "type": "array",
                "maxItems": TODO_MAX_ITEMS,
                "description": (
                    "1-based numbers of existing items to delete "
                    "(pre-call numbering); don't combine with todos."
                ),
                "items": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "1-based item number from the latest list.",
                },
            },
        },
    },
    func=todo,
    needs_view=True,
    capability=ToolCapability.READ,
    schedule=ToolSchedule.SERIAL,
)
