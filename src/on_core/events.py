"""Public event types shared by core, frontends, and hook handlers.

All events are frozen dataclasses and follow one naming scheme:

* Session events delivered to ``Session.start(on_event=...)`` are named
  ``<Name>SessionEvent`` (e.g. ``TextDeltaSessionEvent``); the union is
  ``SessionEvent``.
* Hook payloads delivered to handlers registered with ``Engine.add_hook(...)``
  are named ``<HookName>HookEvent`` (e.g. ``PreToolUseHookEvent``); the union
  is ``HookEvent``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar

from .views import ChecklistItemOutput, ChecklistStatus, ContextUsageOutput, TaskOutput

__all__ = [
    "ChecklistUpdatedSessionEvent",
    "HookEvent",
    "NoticeSessionEvent",
    "PostToolUseHookEvent",
    "PreCompactHookEvent",
    "PreToolUseHookEvent",
    "SessionEvent",
    "SessionStartHookEvent",
    "SessionStopHookEvent",
    "StopHookEvent",
    "TasksUpdatedSessionEvent",
    "TextDeltaSessionEvent",
    "ThinkingDeltaSessionEvent",
    "ToolCallSessionEvent",
    "ToolResultSessionEvent",
    "ToolStreamSessionEvent",
    "TurnFinishedSessionEvent",
    "TurnStartedSessionEvent",
    "UsageUpdatedSessionEvent",
]

# ---------------------------------------------------------------------------
# Session events (Session -> frontend, one-way)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TextDeltaSessionEvent:
    text: str
    EVENT_NAME: ClassVar[str] = "text"


@dataclass(frozen=True, slots=True)
class ThinkingDeltaSessionEvent:
    text: str
    EVENT_NAME: ClassVar[str] = "thinking"


@dataclass(frozen=True, slots=True)
class ToolCallSessionEvent:
    name: str
    args: dict[str, object]
    tool_call_id: str | None
    EVENT_NAME: ClassVar[str] = "tool_call"


@dataclass(frozen=True, slots=True)
class ToolStreamSessionEvent:
    name: str
    arguments: str
    EVENT_NAME: ClassVar[str] = "tool_stream"


@dataclass(frozen=True, slots=True)
class ToolResultSessionEvent:
    name: str
    result: str
    tool_call_id: str | None
    EVENT_NAME: ClassVar[str] = "tool_result"


@dataclass(frozen=True, slots=True)
class NoticeSessionEvent:
    text: str
    EVENT_NAME: ClassVar[str] = "notice"


@dataclass(frozen=True, slots=True)
class UsageUpdatedSessionEvent:
    usage: ContextUsageOutput
    EVENT_NAME: ClassVar[str] = "usage"


@dataclass(frozen=True, slots=True)
class ChecklistUpdatedSessionEvent:
    checklist: tuple[ChecklistItemOutput, ...]
    EVENT_NAME: ClassVar[str] = "checklist"


@dataclass(frozen=True, slots=True)
class TasksUpdatedSessionEvent:
    tasks: tuple[TaskOutput, ...]
    EVENT_NAME: ClassVar[str] = "tasks"


def _make_usage_updated(
    *,
    last_prompt_tokens: int,
    last_completion_tokens: int,
    total_cached_tokens: int,
    cache_hit_ratio: float | None,
    context_tokens: int,
    context_window: int,
    context_ratio: float,
    estimated: bool,
) -> UsageUpdatedSessionEvent:
    return UsageUpdatedSessionEvent(
        usage=ContextUsageOutput(
            last_prompt_tokens=last_prompt_tokens,
            last_completion_tokens=last_completion_tokens,
            total_cached_tokens=total_cached_tokens,
            cache_hit_ratio=cache_hit_ratio,
            context_tokens=context_tokens,
            context_window=context_window,
            context_ratio=context_ratio,
            estimated=estimated,
        )
    )


def _make_checklist_updated(
    items: Sequence[tuple[str, ChecklistStatus]],
) -> ChecklistUpdatedSessionEvent:
    return ChecklistUpdatedSessionEvent(
        checklist=tuple(
            ChecklistItemOutput(content=content, status=status) for content, status in items
        )
    )


def _make_tasks_updated(
    items: Sequence[tuple[str, str, str, float]],
) -> TasksUpdatedSessionEvent:
    return TasksUpdatedSessionEvent(
        tasks=tuple(
            TaskOutput(id=task_id, kind=kind, label=label, started_at=started_at)
            for task_id, kind, label, started_at in items
        )
    )


@dataclass(frozen=True, slots=True)
class TurnStartedSessionEvent:
    user_messages: tuple[str, ...]
    EVENT_NAME: ClassVar[str] = "turn_started"


@dataclass(frozen=True, slots=True)
class TurnFinishedSessionEvent:
    cancelled: bool
    error: str | None
    EVENT_NAME: ClassVar[str] = "turn_finished"


SessionEvent = (
    TextDeltaSessionEvent
    | ThinkingDeltaSessionEvent
    | ToolCallSessionEvent
    | ToolStreamSessionEvent
    | ToolResultSessionEvent
    | NoticeSessionEvent
    | UsageUpdatedSessionEvent
    | ChecklistUpdatedSessionEvent
    | TasksUpdatedSessionEvent
    | TurnStartedSessionEvent
    | TurnFinishedSessionEvent
)


# ---------------------------------------------------------------------------
# Hook events (Engine extension point)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SessionStartHookEvent:
    session_id: str
    workspace: str
    parent_session_id: str | None = None
    EVENT_NAME: ClassVar[str] = "session_start"


@dataclass(frozen=True, slots=True)
class SessionStopHookEvent:
    session_id: str
    reason: str
    parent_session_id: str | None = None
    EVENT_NAME: ClassVar[str] = "session_stop"


@dataclass(frozen=True, slots=True)
class PreToolUseHookEvent:
    session_id: str
    name: str
    args: dict[str, object]
    tool_call_id: str | None
    parent_session_id: str | None = None
    EVENT_NAME: ClassVar[str] = "pre_tool_use"


@dataclass(frozen=True, slots=True)
class PostToolUseHookEvent:
    session_id: str
    name: str
    args: dict[str, object]
    tool_call_id: str | None
    result: str
    executed: bool
    parent_session_id: str | None = None
    EVENT_NAME: ClassVar[str] = "post_tool_use"


@dataclass(frozen=True, slots=True)
class PreCompactHookEvent:
    session_id: str
    parent_session_id: str | None = None
    EVENT_NAME: ClassVar[str] = "pre_compact"


@dataclass(frozen=True, slots=True)
class StopHookEvent:
    session_id: str
    steps: int
    answer: str | None
    error: str | None
    parent_session_id: str | None = None
    EVENT_NAME: ClassVar[str] = "stop"


HookEvent = (
    SessionStartHookEvent
    | SessionStopHookEvent
    | PreToolUseHookEvent
    | PostToolUseHookEvent
    | PreCompactHookEvent
    | StopHookEvent
)
