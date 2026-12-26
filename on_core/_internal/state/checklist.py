"""Checklist data model, validation, checkpoint, and result helpers (pure stdlib)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

CHECKLIST_TOOL_NAME = "checklist"

ChecklistStatus = Literal["pending", "in_progress", "completed"]

CHECKLIST_STATUSES: tuple[ChecklistStatus, ...] = (
    "pending",
    "in_progress",
    "completed",
)

CHECKLIST_MAX_ITEMS = 50

CHECKLIST_MAX_CONTENT_CHARS = 200

CHECKLIST_CHECKPOINT_CALL_THRESHOLD = 6

CHECKLIST_CHECKPOINT_REPLY_THRESHOLD = 2

CHECKLIST_CHECKPOINT_MAX_NOTICES = 3

CHECKLIST_CHECKPOINT_MAX_CALL_THRESHOLD = 24

CHECKLIST_CHECKPOINT_MAX_REPLY_THRESHOLD = 8

_CHECKLIST_SUCCESS_PREFIXES = ("Updated checklist", "Cleared checklist.")


@dataclass(frozen=True, slots=True)
class ChecklistItemInternal:
    """One normalized item in the session's checklist."""

    content: str
    status: ChecklistStatus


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
    if len(text) > CHECKLIST_MAX_CONTENT_CHARS:
        raise ValueError(
            f"{label}.content must be at most {CHECKLIST_MAX_CONTENT_CHARS} characters"
        )
    return text


def _normalize_status(value: object, *, label: str) -> ChecklistStatus:
    if not isinstance(value, str) or value not in CHECKLIST_STATUSES:
        allowed = ", ".join(CHECKLIST_STATUSES)
        raise ValueError(f"{label}.status must be one of: {allowed}")
    return cast(ChecklistStatus, value)


def _require_index(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a 1-based integer index (first item is 1)")
    return value


def parse_checklist_items(raw: object) -> tuple[ChecklistItemInternal, ...]:
    """Validate and normalize a full checklist from tool input or archive data.

    Raises:
        ValueError: If the list shape, limits, statuses, or the single
            ``in_progress`` invariant are violated.
    """
    if not isinstance(raw, list):
        raise ValueError("items must be an array of {content, status} objects")
    if len(raw) > CHECKLIST_MAX_ITEMS:
        raise ValueError(f"items must contain at most {CHECKLIST_MAX_ITEMS} entries")
    items: list[ChecklistItemInternal] = []
    for index, entry in enumerate(raw):
        label = f"items[{index}]"
        if not isinstance(entry, Mapping):
            raise ValueError(f"{label} must be an object")
        _check_fields(entry, {"content", "status"}, label=label)
        content = _normalize_content(entry.get("content"), label=label)
        status = _normalize_status(entry.get("status"), label=label)
        items.append(ChecklistItemInternal(content, status))
    in_progress = [
        index for index, item in enumerate(items, start=1) if item.status == "in_progress"
    ]
    if len(in_progress) > 1:
        positions = ", ".join(str(index) for index in in_progress)
        raise ValueError(f"at most one checklist item may be in_progress (items {positions})")
    return tuple(items)


def _completed_count(items: Sequence[ChecklistItemInternal]) -> int:
    return sum(1 for item in items if item.status == "completed")


def is_checklist_success_result(text: object) -> bool:
    """Whether a tool result reports a successful checklist update."""
    return isinstance(text, str) and text.startswith(_CHECKLIST_SUCCESS_PREFIXES)


def format_checklist_checkpoint(
    items: Sequence[ChecklistItemInternal],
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
            f"CHECKLIST CHECKPOINT: {tool_calls_since_update} tool call(s) since "
            f"the last checklist update, and {unfinished} item(s) are unfinished."
        )
    else:
        summary = (
            "CHECKLIST CHECKPOINT: the checklist has not been updated recently, "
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
            "Current checklist:",
            *numbered,
            "Update the checklist with a `checklist` call now using `updates` by "
            "the 1-based item number shown above (item `2.` -> `index: 2`; "
            "mark finished items completed, set the next item in_progress; "
            "no need to resend the full list), in the same reply as your "
            "next action if possible. If the plan itself changed, call "
            "`checklist` with the complete revised `items` list instead (do not "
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


class ChecklistCheckpointTracker:
    """Per-turn counters that decide when to nudge the model toward ``checklist``.

    Owns only the checkpoint policy state (counters, thresholds, backoff).
    Call :meth:`observe` after each tool round with that round's raw tool
    calls, the messages it appended, and the current checklist; it returns a
    reminder when the model has gone too long without updating an unfinished
    list. ``enabled=False`` (plan mode) suppresses reminders while keeping
    the counters current.
    """

    def __init__(self) -> None:
        self._calls_since_update = 0
        self._replies_since_update = 0
        self._notices_sent = 0
        self._call_threshold = CHECKLIST_CHECKPOINT_CALL_THRESHOLD
        self._reply_threshold = CHECKLIST_CHECKPOINT_REPLY_THRESHOLD

    def observe(
        self,
        tool_calls: Sequence[Mapping[str, object]],
        new_messages: Sequence[Mapping[str, object]],
        checklist: Sequence[ChecklistItemInternal],
        *,
        enabled: bool = True,
    ) -> str | None:
        """Record one tool round and return an optional checkpoint notice."""
        checklist_call_ids = {
            call.get("id")
            for call in tool_calls
            if _tool_call_name(call) == CHECKLIST_TOOL_NAME
        }
        updated = any(
            message.get("role") == "tool"
            and message.get("tool_call_id") in checklist_call_ids
            and is_checklist_success_result(message.get("content"))
            for message in new_messages
        )
        if updated:
            self._calls_since_update = 0
            self._replies_since_update = 0
            self._call_threshold = CHECKLIST_CHECKPOINT_CALL_THRESHOLD
            self._reply_threshold = CHECKLIST_CHECKPOINT_REPLY_THRESHOLD
            return None

        non_checklist_calls = sum(
            1 for call in tool_calls if _tool_call_name(call) != CHECKLIST_TOOL_NAME
        )
        self._calls_since_update += non_checklist_calls
        self._replies_since_update += 1
        has_unfinished = any(item.status != "completed" for item in checklist)
        if (
            enabled
            and has_unfinished
            and self._notices_sent < CHECKLIST_CHECKPOINT_MAX_NOTICES
            and (
                self._calls_since_update >= self._call_threshold
                or self._replies_since_update >= self._reply_threshold
            )
        ):
            notice = format_checklist_checkpoint(
                checklist,
                tool_calls_since_update=self._calls_since_update,
            )
            self._calls_since_update = 0
            self._replies_since_update = 0
            self._notices_sent += 1
            self._call_threshold = min(
                self._call_threshold * 2,
                CHECKLIST_CHECKPOINT_MAX_CALL_THRESHOLD,
            )
            self._reply_threshold = min(
                self._reply_threshold * 2,
                CHECKLIST_CHECKPOINT_MAX_REPLY_THRESHOLD,
            )
            return notice
        return None


def apply_checklist_delta(
    current: Sequence[ChecklistItemInternal],
    *,
    updates: object = None,
    add: object = None,
    remove: object = None,
) -> tuple[ChecklistItemInternal, ...]:
    """Apply incremental edits to an existing list without partial writes.

    Indices are 1-based and always refer to ``current`` as it existed at the
    start of this call. Raises ValueError when any entry is invalid.
    """
    if updates is None and add is None and remove is None:
        raise ValueError("provide at least one of updates, add, remove")

    patches: dict[int, tuple[ChecklistStatus | None, str | None]] = {}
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

    added: list[ChecklistItemInternal] = []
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
            added.append(ChecklistItemInternal(content, status))

    if not patches and not removed and not added:
        raise ValueError("no checklist changes were provided")

    result: list[ChecklistItemInternal] = []
    for position, item in enumerate(current, start=1):
        if position in removed:
            continue
        patch = patches.get(position)
        if patch is None:
            result.append(item)
            continue
        status, content = patch
        result.append(
            ChecklistItemInternal(
                content if content is not None else item.content,
                status if status is not None else item.status,
            )
        )
    result.extend(added)
    return parse_checklist_items(
        [{"content": item.content, "status": item.status} for item in result]
    )


def _numbered_lines(items: Sequence[ChecklistItemInternal]) -> list[str]:
    return [f"{index}. [{item.status}] {item.content}" for index, item in enumerate(items, start=1)]


def _next_item_index(items: Sequence[ChecklistItemInternal]) -> int | None:
    """Return the 1-based index of the item to work on next, if any."""
    for status in ("in_progress", "pending"):
        for index, item in enumerate(items, start=1):
            if item.status == status:
                return index
    return None


def format_checklist_result(items: Sequence[ChecklistItemInternal]) -> str:
    """Render the model-facing tool result after changing the list."""
    if not items:
        return "Cleared checklist."
    completed = _completed_count(items)
    in_progress = sum(1 for item in items if item.status == "in_progress")
    lines = [f"Updated checklist ({completed}/{len(items)} completed, {in_progress} in progress):"]
    lines.extend(_numbered_lines(items))
    next_index = _next_item_index(items)
    if next_index is not None:
        item = items[next_index - 1]
        lines.append(f"Next: {next_index}. [{item.status}] {item.content}")
    return "\n".join(lines)
