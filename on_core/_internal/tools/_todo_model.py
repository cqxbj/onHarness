"""Shared todo data model, parsing, and checkpoint helpers (pure stdlib).

Kept separate from ``todo.py`` so ``_base.SessionToolView``, session status,
archive decoding, and the turn loop can import TodoItem/checkpoint helpers
without importing the tool module or creating a cycle.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

TODO_TOOL_NAME = "todo"

TodoStatus = Literal["pending", "in_progress", "completed"]

TODO_STATUSES: tuple[TodoStatus, ...] = (
    "pending",
    "in_progress",
    "completed",
)

TODO_MAX_ITEMS = 50

TODO_MAX_CONTENT_CHARS = 200

TODO_CHECKPOINT_CALL_THRESHOLD = 6

TODO_CHECKPOINT_REPLY_THRESHOLD = 2

TODO_CHECKPOINT_MAX_NOTICES = 3

TODO_CHECKPOINT_MAX_CALL_THRESHOLD = 24

TODO_CHECKPOINT_MAX_REPLY_THRESHOLD = 8

_TODO_SUCCESS_PREFIXES = ("Updated todo list", "Cleared todo list.")

@dataclass(frozen=True, slots=True)
class TodoItem:
    """One normalized task in the tool's model-facing checklist."""

    content: str
    status: TodoStatus

def _check_fields(
    entry: Mapping[str, object],
    allowed: set[str],
    *,
    label: str,
) -> None:
    unknown = set(entry) - allowed
    if unknown:
        names = ", ".join(sorted(str(key) for key in unknown))
        raise ValueError(f"{label} has unknown fields: {names}")

def _normalize_content(value: object, *, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label}.content must be a non-empty string")
    text = " ".join(value.split())
    if not text:
        raise ValueError(f"{label}.content must be a non-empty string")
    if len(text) > TODO_MAX_CONTENT_CHARS:
        raise ValueError(
            f"{label}.content must be at most "
            f"{TODO_MAX_CONTENT_CHARS} characters"
        )
    return text

def _normalize_status(value: object, *, label: str) -> TodoStatus:
    if not isinstance(value, str) or value not in TODO_STATUSES:
        allowed = ", ".join(TODO_STATUSES)
        raise ValueError(f"{label}.status must be one of: {allowed}")
    return cast(TodoStatus, value)

def _require_index(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a 1-based integer index")
    return value

def parse_todo_items(raw: object) -> tuple[TodoItem, ...]:
    """Validate and normalize a full todo list from tool input or archive data.

    Raises:
        ValueError: If the list shape, limits, statuses, or the single
            ``in_progress`` invariant are violated.
    """
    if not isinstance(raw, list):
        raise ValueError("todos must be an array of {content, status} objects")
    if len(raw) > TODO_MAX_ITEMS:
        raise ValueError(f"todos must contain at most {TODO_MAX_ITEMS} items")
    items: list[TodoItem] = []
    for index, entry in enumerate(raw):
        label = f"todos[{index}]"
        if not isinstance(entry, Mapping):
            raise ValueError(f"{label} must be an object")
        _check_fields(entry, {"content", "status"}, label=label)
        content = _normalize_content(entry.get("content"), label=label)
        status = _normalize_status(entry.get("status"), label=label)
        items.append(TodoItem(content, status))
    in_progress = [
        index
        for index, item in enumerate(items, start=1)
        if item.status == "in_progress"
    ]
    if len(in_progress) > 1:
        positions = ", ".join(str(index) for index in in_progress)
        raise ValueError(
            "at most one todo item may be in_progress "
            f"(items {positions})"
        )
    return tuple(items)

def _completed_count(items: Sequence[TodoItem]) -> int:
    return sum(1 for item in items if item.status == "completed")

def is_todo_success_result(text: object) -> bool:
    """Whether a tool result reports a successful todo list update."""
    return isinstance(text, str) and text.startswith(_TODO_SUCCESS_PREFIXES)

def format_todo_checkpoint(
    items: Sequence[TodoItem],
    *,
    tool_calls_since_update: int,
) -> str:
    """Render the mid-turn reminder appended to the latest tool result."""
    completed = _completed_count(items)
    unfinished = len(items) - completed
    current_index = next(
        (
            index
            for index, item in enumerate(items, start=1)
            if item.status == "in_progress"
        ),
        None,
    )
    pending_index = next(
        (
            index
            for index, item in enumerate(items, start=1)
            if item.status == "pending"
        ),
        None,
    )
    if tool_calls_since_update > 0:
        summary = (
            f"TODO CHECKPOINT: {tool_calls_since_update} tool call(s) since "
            f"the last todo update, and {unfinished} item(s) are unfinished."
        )
    else:
        summary = (
            "TODO CHECKPOINT: the todo list has not been updated recently, "
            f"and {unfinished} item(s) are unfinished."
        )
    progress = f"Progress: {completed}/{len(items)} completed"
    if current_index is None:
        progress += "; no item is in_progress"
    else:
        current = items[current_index - 1]
        progress += f"; in_progress: {current_index}. {current.content}"
    if pending_index is not None:
        pending = items[pending_index - 1]
        progress += f"; next pending: {pending_index}. {pending.content}"
    return "\n".join(
        [
            "<harness-notice>",
            summary,
            f"{progress}.",
            "Update the todo list with a todo call now using `updates` by "
            "item index (mark finished items completed, set the next item "
            "in_progress; no need to resend the full list), in the same "
            "reply as your next action if possible.",
            "</harness-notice>",
        ]
    )
