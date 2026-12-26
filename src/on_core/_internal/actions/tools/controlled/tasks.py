"""tasks tool: list, non-blocking check, or cancel session background tasks."""

from __future__ import annotations

import time

from ....primitives.tasks import TaskResult
from ....state.types import ToolCapability
from .._base import SessionToolView, Tool

TASKS_TOOL_NAME = "tasks"
_LABEL_LIMIT = 100


def _short_label(text: str) -> str:
    single = " ".join(text.split())
    return single if len(single) <= _LABEL_LIMIT else single[: _LABEL_LIMIT - 1] + "…"


def _elapsed_seconds(item: TaskResult) -> int:
    end = item.finished_at if item.finished_at > 0 else time.time()
    return max(0, int(end - item.started_at))


def _missing_task_error(task_id: str) -> str:
    return (
        f"Error: no active background task '{task_id}' "
        "(unknown id, or already delivered/cancelled)."
    )


def _format_task_list(items: tuple[TaskResult, ...]) -> str:
    if not items:
        return "No running or pending background tasks."
    lines = ["Background tasks:"]
    for item in items:
        elapsed = _elapsed_seconds(item)
        label = _short_label(item.label)
        if item.status == "running":
            lines.append(f"- {item.id} [{item.kind}] running ({elapsed}s) — {label}")
        else:
            lines.append(
                f"- {item.id} [{item.kind}] {item.status} ({elapsed}s, result ready; "
                f'call tasks(id="{item.id}") to read) — {label}'
            )
    return "\n".join(lines)


def _format_task_result(item: TaskResult) -> str:
    elapsed = _elapsed_seconds(item)
    label = _short_label(item.label)
    if item.status == "running":
        return (
            f"Background task {item.id} ({item.kind}) is still running "
            f"({elapsed}s): {label}\nIt will report automatically when finished."
        )
    header = f"Background task {item.id} ({item.kind}) {item.status} ({elapsed}s): {label}"
    body = item.output.rstrip()
    return f"{header}\n\n{body}" if body else header


async def run_tasks(
    id: str | None = None,
    cancel: bool = False,
    *,
    view: SessionToolView,
) -> str:
    """List background tasks, perform a non-blocking lookup, or cancel one task."""
    registry = view.tasks
    if registry is None:
        return "Error: background tasks are not available in this session."
    if not isinstance(cancel, bool):
        raise ValueError("cancel must be a boolean")
    if id is not None:
        if not isinstance(id, str) or not id.strip():
            raise ValueError("id must be a non-empty string")
        task_id = id.strip()
    else:
        task_id = None

    if cancel and task_id is None:
        return "Error: tasks.id is required when cancel=true."

    if task_id is None:
        return _format_task_list(registry.active())

    if cancel:
        outcome, result = registry.cancel(task_id)
        if outcome == "cancelled" and result is not None:
            if view.on_task_claimed is not None:
                view.on_task_claimed(task_id)
            return (
                f"Cancelled background task {task_id} ({result.kind}): "
                f"{_short_label(result.label)}."
            )
        if outcome == "finished" and result is not None:
            elapsed = _elapsed_seconds(result)
            return (
                f"Background task {task_id} ({result.kind}) already finished with "
                f"status '{result.status}' ({elapsed}s); "
                f'call tasks(id="{task_id}") to read its result.'
            )
        return _missing_task_error(task_id)

    result = registry.query(task_id)
    if result is None:
        return _missing_task_error(task_id)
    if result.status != "running" and view.on_task_claimed is not None:
        view.on_task_claimed(task_id)
    return _format_task_result(result)


TASKS_TOOL = Tool(
    name=TASKS_TOOL_NAME,
    description=(
        "Use to list, check once, or cancel background tasks (started via "
        "shell/subagent mode='background')—never poll `tasks(id)` in a loop, "
        "since finished tasks report back automatically once. Omit `id` to "
        "list active tasks; pass `id` for a non-blocking check; pass `id` and "
        "`cancel=true` to cancel a running task."
    ),
    parameters={
        "type": "object",
        "properties": {
            "id": {
                "type": "string",
                "minLength": 1,
                "description": "Background task id (for example 't1'). Omit to list active tasks.",
            },
            "cancel": {
                "type": "boolean",
                "description": (
                    "Set true with `id` to cancel a running background task (default false)."
                ),
            },
        },
    },
    func=run_tasks,
    needs_view=True,
    controlled=True,
    capability=ToolCapability.READ,
)
