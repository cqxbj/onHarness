"""todo tool: validate and format the session's structured task checklist."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from ..agent import ToolCapability
from ._base import SessionToolView, Tool, ToolSchedule
from ._todo_model import (
    TODO_MAX_CONTENT_CHARS,
    TODO_MAX_ITEMS,
    TODO_TOOL_NAME,
    TodoItem,
    TodoStatus,
    _check_fields,
    _completed_count,
    _normalize_content,
    _normalize_status,
    _require_index,
    parse_todo_items,
)


def apply_todo_delta(
    current: Sequence[TodoItem],
    *,
    updates: object = None,
    add: object = None,
    remove: object = None,
) -> tuple[TodoItem, ...]:
    """Apply incremental edits to an existing list without partial writes.

    Indices are 1-based and always refer to ``current`` as it existed at the
    start of this call. Raises ValueError when any entry is invalid.
    """
    if updates is None and add is None and remove is None:
        raise ValueError("provide at least one of updates, add, remove")

    patches: dict[int, tuple[TodoStatus | None, str | None]] = {}
    if updates is not None:
        if not isinstance(updates, list):
            raise ValueError(
                "updates must be an array of {index, status?, content?} "
                "objects"
            )
        for position, entry in enumerate(updates):
            label = f"updates[{position}]"
            if not isinstance(entry, Mapping):
                raise ValueError(f"{label} must be an object")
            _check_fields(
                entry,
                {"index", "status", "content"},
                label=label,
            )
            if "index" not in entry:
                raise ValueError(f"{label}.index is required")
            index = _require_index(entry["index"], label=f"{label}.index")
            if index > len(current):
                raise ValueError(
                    f"{label}.index {index} is out of range; the list has "
                    f"{len(current)} item(s)"
                )
            if index in patches:
                raise ValueError(
                    f"{label}.index {index} is updated more than once"
                )
            has_status = "status" in entry
            has_content = "content" in entry
            if not has_status and not has_content:
                raise ValueError(
                    f"{label} must include status and/or content"
                )
            status = (
                _normalize_status(entry["status"], label=label)
                if has_status
                else None
            )
            content = (
                _normalize_content(entry["content"], label=label)
                if has_content
                else None
            )
            patches[index] = (status, content)

    removed: set[int] = set()
    if remove is not None:
        if not isinstance(remove, list):
            raise ValueError(
                "remove must be an array of 1-based integer indices"
            )
        for position, entry in enumerate(remove):
            label = f"remove[{position}]"
            index = _require_index(entry, label=label)
            if index > len(current):
                raise ValueError(
                    f"{label} index {index} is out of range; the list has "
                    f"{len(current)} item(s)"
                )
            if index in removed:
                raise ValueError(f"{label} duplicates index {index}")
            if index in patches:
                raise ValueError(
                    f"item {index} cannot be both updated and removed"
                )
            removed.add(index)

    added: list[TodoItem] = []
    if add is not None:
        if not isinstance(add, list):
            raise ValueError(
                "add must be an array of {content, status?} objects"
            )
        for position, entry in enumerate(add):
            label = f"add[{position}]"
            if not isinstance(entry, Mapping):
                raise ValueError(f"{label} must be an object")
            _check_fields(entry, {"content", "status"}, label=label)
            if "content" not in entry:
                raise ValueError(f"{label}.content is required")
            content = _normalize_content(entry["content"], label=label)
            status = (
                _normalize_status(entry["status"], label=label)
                if "status" in entry
                else "pending"
            )
            added.append(TodoItem(content, status))

    if not patches and not removed and not added:
        raise ValueError("no todo changes were provided")

    result: list[TodoItem] = []
    for position, item in enumerate(current, start=1):
        if position in removed:
            continue
        patch = patches.get(position)
        if patch is None:
            result.append(item)
            continue
        status, content = patch
        result.append(
            TodoItem(
                content if content is not None else item.content,
                status if status is not None else item.status,
            )
        )
    result.extend(added)
    # Reuse the full-list validator for length, content and the single
    # in_progress invariant so both modes enforce identical rules.
    return parse_todo_items(
        [
            {"content": item.content, "status": item.status}
            for item in result
        ]
    )

def _numbered_lines(items: Sequence[TodoItem]) -> list[str]:
    return [
        f"{index}. [{item.status}] {item.content}"
        for index, item in enumerate(items, start=1)
    ]

def _next_item_index(items: Sequence[TodoItem]) -> int | None:
    """Return the 1-based index of the item to work on next, if any."""
    for status in ("in_progress", "pending"):
        for index, item in enumerate(items, start=1):
            if item.status == status:
                return index
    return None

def format_todo_result(items: Sequence[TodoItem]) -> str:
    """Render the model-facing tool result after changing the list."""
    if not items:
        return "Cleared todo list."
    completed = _completed_count(items)
    in_progress = sum(1 for item in items if item.status == "in_progress")
    lines = [
        f"Updated todo list ({completed}/{len(items)} completed, "
        f"{in_progress} in progress):"
    ]
    lines.extend(_numbered_lines(items))
    next_index = _next_item_index(items)
    if next_index is not None:
        item = items[next_index - 1]
        lines.append(f"Next: {next_index}. [{item.status}] {item.content}")
    return "\n".join(lines)

def todo(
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
        raise ValueError(
            "do not combine todos with updates/add/remove; "
            "use one mode per call"
        )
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
        raise ValueError(
            "provide todos (full list) or at least one of "
            "updates, add, remove"
        )
    view.apply_todos(items)
    return format_todo_result(items)

TODO_TOOL = Tool(
    name=TODO_TOOL_NAME,
    description=(
        "Create or update the conversation's structured task checklist "
        "(allowed in plan mode too). Two modes, never mixed in one call: "
        "(1) pass `todos` with the complete list to create, replace, "
        "reorder, or clear it (an empty array clears); (2) make incremental "
        "edits with `updates` (1-based index referencing the list before "
        "this call; each entry changes status and/or content), `add` "
        "(append new items, status defaults to pending), and/or `remove` "
        "(delete by 1-based index). Prefer incremental updates for progress "
        "changes so you do not resend the whole list. Keep at most one item "
        "in_progress across the resulting list. Constraints: at most "
        f"{TODO_MAX_ITEMS} items, each with only `content` (single line, at "
        f"most {TODO_MAX_CONTENT_CHARS} characters) and `status` (`pending`, "
        "`in_progress`, or `completed`). May be called in the same reply "
        "alongside other tools. Each call returns the updated full list, "
        "progress, and the next item to work on. <agent status> includes the "
        "list only as a snapshot at the start of each user turn when "
        "non-empty."
    ),
    parameters={
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "maxItems": TODO_MAX_ITEMS,
                "description": (
                    "Full replacement mode: the complete task list, in "
                    "order. Replaces any existing list; an empty array clears "
                    "it. Do not combine with updates/add/remove."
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
                                "Short, single-line description of the task "
                                f"step (max {TODO_MAX_CONTENT_CHARS} chars)."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                            "description": (
                                "Task state; at most one item may be "
                                "in_progress."
                            ),
                        },
                    },
                    "required": ["content", "status"],
                },
            },
            "updates": {
                "type": "array",
                "maxItems": TODO_MAX_ITEMS,
                "description": (
                    "Incremental mode: change existing items by 1-based "
                    "index (as numbered in the current list). Indices refer "
                    "to the list before this call. Do not combine with "
                    "todos."
                ),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "index": {
                            "type": "integer",
                            "minimum": 1,
                            "description": (
                                "1-based item number in the current list."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                            "description": (
                                "New task state; at most one item may be "
                                "in_progress."
                            ),
                        },
                        "content": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": TODO_MAX_CONTENT_CHARS,
                            "description": (
                                "Optional replacement task text (single "
                                f"line, max {TODO_MAX_CONTENT_CHARS} chars)."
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
                    "Incremental mode: new items appended to the end of the "
                    "list; status defaults to pending. Do not combine with "
                    "todos."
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
                                "Short, single-line description of the new "
                                f"task step (max {TODO_MAX_CONTENT_CHARS} "
                                "chars)."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                            "description": (
                                "Task state; defaults to pending; at most "
                                "one item may be in_progress."
                            ),
                        },
                    },
                    "required": ["content"],
                },
            },
            "remove": {
                "type": "array",
                "maxItems": TODO_MAX_ITEMS,
                "description": (
                    "Incremental mode: 1-based indices of existing items to "
                    "delete; indices refer to the list before this call. Do "
                    "not combine with todos."
                ),
                "items": {
                    "type": "integer",
                    "minimum": 1,
                },
            },
        },
    },
    func=todo,
    needs_view=True,
    capability=ToolCapability.TODO,
    schedule=ToolSchedule.SERIAL,
)
