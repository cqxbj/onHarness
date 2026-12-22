"""Todo data model, validation, checkpoint, and result helpers (pure stdlib)."""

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
class TodoInternal:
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
        raise ValueError(f"{label}.content must be at most {TODO_MAX_CONTENT_CHARS} characters")
    return text


def _normalize_status(value: object, *, label: str) -> TodoStatus:
    if not isinstance(value, str) or value not in TODO_STATUSES:
        allowed = ", ".join(TODO_STATUSES)
        raise ValueError(f"{label}.status must be one of: {allowed}")
    return cast(TodoStatus, value)


def _require_index(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a 1-based integer index (first item is 1)")
    return value


def parse_todo_items(raw: object) -> tuple[TodoInternal, ...]:
    """Validate and normalize a full todo list from tool input or archive data.

    Raises:
        ValueError: If the list shape, limits, statuses, or the single
            ``in_progress`` invariant are violated.
    """
    if not isinstance(raw, list):
        raise ValueError("todos must be an array of {content, status} objects")
    if len(raw) > TODO_MAX_ITEMS:
        raise ValueError(f"todos must contain at most {TODO_MAX_ITEMS} items")
    items: list[TodoInternal] = []
    for index, entry in enumerate(raw):
        label = f"todos[{index}]"
        if not isinstance(entry, Mapping):
            raise ValueError(f"{label} must be an object")
        _check_fields(entry, {"content", "status"}, label=label)
        content = _normalize_content(entry.get("content"), label=label)
        status = _normalize_status(entry.get("status"), label=label)
        items.append(TodoInternal(content, status))
    in_progress = [
        index for index, item in enumerate(items, start=1) if item.status == "in_progress"
    ]
    if len(in_progress) > 1:
        positions = ", ".join(str(index) for index in in_progress)
        raise ValueError(f"at most one todo item may be in_progress (items {positions})")
    return tuple(items)


def _completed_count(items: Sequence[TodoInternal]) -> int:
    return sum(1 for item in items if item.status == "completed")


def is_todo_success_result(text: object) -> bool:
    """Whether a tool result reports a successful todo list update."""
    return isinstance(text, str) and text.startswith(_TODO_SUCCESS_PREFIXES)


def format_todo_checkpoint(
    items: Sequence[TodoInternal],
    *,
    tool_calls_since_update: int,
) -> str:
    """Render the mid-turn reminder appended to the latest tool result."""
    completed = _completed_count(items)
    unfinished = len(items) - completed
    current_index = next(
        (index for index, item in enumerate(items, start=1) if item.status == "in_progress"),
        None,
    )
    pending_index = next(
        (index for index, item in enumerate(items, start=1) if item.status == "pending"),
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
    numbered = _numbered_lines(items)
    return "\n".join(
        [
            "<harness-notice>",
            summary,
            f"{progress}.",
            "Current todo list:",
            *numbered,
            "Update the todo list with a todo call now using `updates` by "
            "the 1-based item number shown above (item `2.` -> `index: 2`; "
            "mark finished items completed, set the next item in_progress; "
            "no need to resend the full list), in the same reply as your "
            "next action if possible. If the plan itself changed, call "
            "`todo` with the complete revised `todos` list instead (do not "
            "mix modes).",
            "</harness-notice>",
        ]
    )


def _tool_call_name(call: Mapping[str, object]) -> str:
    function = call.get("function")
    if isinstance(function, Mapping):
        name = function.get("name")
        if isinstance(name, str):
            return name
    return ""


class TodoCheckpointTracker:
    """Per-turn counters that decide when to nudge the model toward ``todo``.

    Owns only the checkpoint policy state (counters, thresholds, backoff).
    Call :meth:`observe` after each tool round with that round's raw tool
    calls, the messages it appended, and the current todo list; it returns a
    reminder when the model has gone too long without updating an unfinished
    list. ``enabled=False`` (plan mode) suppresses reminders while keeping
    the counters current.
    """

    def __init__(self) -> None:
        self._calls_since_update = 0
        self._replies_since_update = 0
        self._notices_sent = 0
        self._call_threshold = TODO_CHECKPOINT_CALL_THRESHOLD
        self._reply_threshold = TODO_CHECKPOINT_REPLY_THRESHOLD

    def observe(
        self,
        tool_calls: Sequence[Mapping[str, object]],
        new_messages: Sequence[Mapping[str, object]],
        todos: Sequence[TodoInternal],
        *,
        enabled: bool = True,
    ) -> str | None:
        """Record one tool round and return an optional checkpoint notice."""
        todo_call_ids = {
            call.get("id") for call in tool_calls if _tool_call_name(call) == TODO_TOOL_NAME
        }
        updated = any(
            message.get("role") == "tool"
            and message.get("tool_call_id") in todo_call_ids
            and is_todo_success_result(message.get("content"))
            for message in new_messages
        )
        if updated:
            self._calls_since_update = 0
            self._replies_since_update = 0
            self._call_threshold = TODO_CHECKPOINT_CALL_THRESHOLD
            self._reply_threshold = TODO_CHECKPOINT_REPLY_THRESHOLD
            return None

        non_todo_calls = sum(1 for call in tool_calls if _tool_call_name(call) != TODO_TOOL_NAME)
        self._calls_since_update += non_todo_calls
        self._replies_since_update += 1
        has_unfinished = any(item.status != "completed" for item in todos)
        if (
            enabled
            and has_unfinished
            and self._notices_sent < TODO_CHECKPOINT_MAX_NOTICES
            and (
                self._calls_since_update >= self._call_threshold
                or self._replies_since_update >= self._reply_threshold
            )
        ):
            notice = format_todo_checkpoint(
                todos,
                tool_calls_since_update=self._calls_since_update,
            )
            self._calls_since_update = 0
            self._replies_since_update = 0
            self._notices_sent += 1
            self._call_threshold = min(
                self._call_threshold * 2,
                TODO_CHECKPOINT_MAX_CALL_THRESHOLD,
            )
            self._reply_threshold = min(
                self._reply_threshold * 2,
                TODO_CHECKPOINT_MAX_REPLY_THRESHOLD,
            )
            return notice
        return None


def apply_todo_delta(
    current: Sequence[TodoInternal],
    *,
    updates: object = None,
    add: object = None,
    remove: object = None,
) -> tuple[TodoInternal, ...]:
    """Apply incremental edits to an existing list without partial writes.

    Indices are 1-based and always refer to ``current`` as it existed at the
    start of this call. Raises ValueError when any entry is invalid.
    """
    if updates is None and add is None and remove is None:
        raise ValueError("provide at least one of updates, add, remove")

    patches: dict[int, tuple[TodoStatus | None, str | None]] = {}
    if updates is not None:
        if not isinstance(updates, list):
            raise ValueError("updates must be an array of {index, status?, content?} objects")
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
                    f"{label}.index {index} is out of range; the list has {len(current)} item(s)"
                )
            if index in patches:
                raise ValueError(f"{label}.index {index} is updated more than once")
            has_status = "status" in entry
            has_content = "content" in entry
            if not has_status and not has_content:
                raise ValueError(f"{label} must include status and/or content")
            status = _normalize_status(entry["status"], label=label) if has_status else None
            content = _normalize_content(entry["content"], label=label) if has_content else None
            patches[index] = (status, content)

    removed: set[int] = set()
    if remove is not None:
        if not isinstance(remove, list):
            raise ValueError("remove must be an array of 1-based integer indices")
        for position, entry in enumerate(remove):
            label = f"remove[{position}]"
            index = _require_index(entry, label=label)
            if index > len(current):
                raise ValueError(
                    f"{label} index {index} is out of range; the list has {len(current)} item(s)"
                )
            if index in removed:
                raise ValueError(f"{label} duplicates index {index}")
            if index in patches:
                raise ValueError(f"item {index} cannot be both updated and removed")
            removed.add(index)

    added: list[TodoInternal] = []
    if add is not None:
        if not isinstance(add, list):
            raise ValueError("add must be an array of {content, status?} objects")
        for position, entry in enumerate(add):
            label = f"add[{position}]"
            if not isinstance(entry, Mapping):
                raise ValueError(f"{label} must be an object")
            _check_fields(entry, {"content", "status"}, label=label)
            if "content" not in entry:
                raise ValueError(f"{label}.content is required")
            content = _normalize_content(entry["content"], label=label)
            status = (
                _normalize_status(entry["status"], label=label) if "status" in entry else "pending"
            )
            added.append(TodoInternal(content, status))

    if not patches and not removed and not added:
        raise ValueError("no todo changes were provided")

    result: list[TodoInternal] = []
    for position, item in enumerate(current, start=1):
        if position in removed:
            continue
        patch = patches.get(position)
        if patch is None:
            result.append(item)
            continue
        status, content = patch
        result.append(
            TodoInternal(
                content if content is not None else item.content,
                status if status is not None else item.status,
            )
        )
    result.extend(added)
    # Reuse the full-list validator for length, content and the single
    # in_progress invariant so both modes enforce identical rules.
    return parse_todo_items([{"content": item.content, "status": item.status} for item in result])


def _numbered_lines(items: Sequence[TodoInternal]) -> list[str]:
    return [f"{index}. [{item.status}] {item.content}" for index, item in enumerate(items, start=1)]


def _next_item_index(items: Sequence[TodoInternal]) -> int | None:
    """Return the 1-based index of the item to work on next, if any."""
    for status in ("in_progress", "pending"):
        for index, item in enumerate(items, start=1):
            if item.status == status:
                return index
    return None


def format_todo_result(items: Sequence[TodoInternal]) -> str:
    """Render the model-facing tool result after changing the list."""
    if not items:
        return "Cleared todo list."
    completed = _completed_count(items)
    in_progress = sum(1 for item in items if item.status == "in_progress")
    lines = [f"Updated todo list ({completed}/{len(items)} completed, {in_progress} in progress):"]
    lines.extend(_numbered_lines(items))
    next_index = _next_item_index(items)
    if next_index is not None:
        item = items[next_index - 1]
        lines.append(f"Next: {next_index}. [{item.status}] {item.content}")
    return "\n".join(lines)
