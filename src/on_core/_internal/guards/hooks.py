"""Lifecycle hooks for the agent core: app-global extension registry and dispatch.

The Engine owns one HookDispatcher and passes it to every SessionOrchestrator.
Sessions only emit events; the embedding application registers handlers through
``Engine.add_hook`` / ``Engine.remove_hook`` and inspects them through
``Engine.hook_events`` / ``Engine.hook_errors``.

Event payload dataclasses live in ``on_core.events``. Supported event names
(stable snake_case):

- ``session_start``  (notification)  workspace
- ``session_stop``   (notification)  reason
- ``pre_tool_use``   (veto)          name, args, tool_call_id
- ``post_tool_use``  (notification)  name, args, tool_call_id, result, executed
- ``pre_compact``    (veto)          (no additional fields)
- ``stop``           (notification)  steps, answer, error

Handlers receive the frozen event dataclass from ``on_core.events`` with
``session_id``, ``parent_session_id`` (None for primary sessions, the parent
session id for child subagent sessions), and the event-specific fields, e.g.::

    PreToolUseHookEvent(session_id="...", name="shell",
                        args={"command": "..."}, tool_call_id="call_1",
                        parent_session_id=None)

Veto events (``pre_tool_use``, ``pre_compact``): handlers run in registration
order; the first truthy return stops the chain and becomes the result (a
non-empty string veto reason is recommended). All other events are
notifications: every handler runs and return values are ignored.
``prepend=True`` inserts a handler before the existing ones (the most recent
prepend runs first).

A handler exception is recorded in the bounded ``errors`` ring (oldest entries
are dropped once ``HOOK_ERROR_MAX`` is reached). For a veto event it stops the
chain and becomes an ``Error: <event>: <ExcType>: <message>`` result; for a
notification the remaining handlers still run. Hooks must never break the
agent.
"""

from __future__ import annotations

import inspect
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, fields

from ...events import (
    HookEvent,
    PostToolUseHookEvent,
    PreCompactHookEvent,
    PreToolUseHookEvent,
    SessionStartHookEvent,
    SessionStopHookEvent,
    StopHookEvent,
)
from ..state.constants import HOOK_ERROR_MAX

__all__ = [
    "HOOK_EVENT_SPECS",
    "HookDispatcher",
    "HookEventSpec",
    "PostToolUseHookEvent",
    "PreCompactHookEvent",
    "PreToolUseHookEvent",
    "SessionStartHookEvent",
    "SessionStopHookEvent",
    "StopHookEvent",
]

Handler = Callable[[HookEvent], Awaitable[object] | object]

# Backwards-compatible alias for the union of hook payload dataclasses.
HookPayload = HookEvent

_HOOK_COMMON_FIELDS = ("session_id", "parent_session_id")


def hook_event_fields(event_type: type[HookEvent]) -> tuple[str, ...]:
    """Return the complete field list for one hook event type."""
    specific = tuple(
        field.name
        for field in fields(event_type)
        if field.name not in ("session_id", "parent_session_id")
    )
    return (*_HOOK_COMMON_FIELDS, *specific)


@dataclass(frozen=True, slots=True)
class HookEventSpec:
    """Metadata for one hook event (name, payload type, veto, description)."""

    name: str
    payload_type: type[HookEvent]
    veto: bool
    description: str


HOOK_EVENT_SPECS: dict[str, HookEventSpec] = {
    "session_start": HookEventSpec(
        "session_start",
        SessionStartHookEvent,
        False,
        "A session opened (primary or child subagent).",
    ),
    "session_stop": HookEventSpec(
        "session_stop",
        SessionStopHookEvent,
        False,
        "A session closed.",
    ),
    "pre_tool_use": HookEventSpec(
        "pre_tool_use",
        PreToolUseHookEvent,
        True,
        "Before a validated tool call runs; return a non-empty string to veto it.",
    ),
    "post_tool_use": HookEventSpec(
        "post_tool_use",
        PostToolUseHookEvent,
        False,
        "After a tool call finished or was rejected.",
    ),
    "pre_compact": HookEventSpec(
        "pre_compact",
        PreCompactHookEvent,
        True,
        "Before context compaction; return a non-empty string to skip it.",
    ),
    "stop": HookEventSpec(
        "stop",
        StopHookEvent,
        False,
        "A turn ended (success, failure, or cancellation).",
    ),
}

_PAYLOAD_TO_NAME: dict[type[HookEvent], str] = {
    spec.payload_type: name for name, spec in HOOK_EVENT_SPECS.items()
}


class HookDispatcher:
    """App-global hook registry shared by every SessionOrchestrator."""

    def __init__(self) -> None:
        self._handlers: dict[str, list[Handler]] = {}
        # Human-readable handler failures (bounded; oldest dropped first).
        self._errors: deque[str] = deque(maxlen=HOOK_ERROR_MAX)

    @property
    def errors(self) -> tuple[str, ...]:
        """Recorded handler failures, oldest first (read-only copy)."""
        return tuple(self._errors)

    def event_specs(self) -> tuple[tuple[HookEventSpec, tuple[str, ...]], ...]:
        """Return typed metadata and field lists for every supported hook event."""
        return tuple(
            (spec, hook_event_fields(spec.payload_type))
            for spec in HOOK_EVENT_SPECS.values()
        )

    def register(
        self,
        event_name: str,
        handler: Handler,
        *,
        prepend: bool = False,
    ) -> None:
        """Register one handler for a named hook event."""
        if event_name not in HOOK_EVENT_SPECS:
            available = ", ".join(HOOK_EVENT_SPECS)
            raise ValueError(f"unknown hook event '{event_name}'; available: {available}")
        if not callable(handler):
            raise TypeError("hook handler must be callable")
        handlers = self._handlers.setdefault(event_name, [])
        if prepend:
            handlers.insert(0, handler)
        else:
            handlers.append(handler)

    def unregister(
        self,
        event_name: str,
        handler: Handler | None = None,
    ) -> None:
        """Remove one handler for an event, or every handler when omitted."""
        if event_name not in HOOK_EVENT_SPECS:
            available = ", ".join(HOOK_EVENT_SPECS)
            raise ValueError(f"unknown hook event '{event_name}'; available: {available}")
        if handler is None:
            self._handlers.pop(event_name, None)
            return
        handlers = self._handlers.get(event_name)
        if not handlers:
            return
        try:
            handlers.remove(handler)
        except ValueError:
            return
        if not handlers:
            self._handlers.pop(event_name, None)

    def clear(self) -> None:
        """Remove every registered handler and the recorded errors."""
        self._handlers.clear()
        self._errors.clear()

    async def emit(self, payload: HookEvent) -> object | None:
        """Dispatch one hook event object to its registered handlers.

        Veto events return the first truthy handler result; notification
        events return None.
        """
        name = _PAYLOAD_TO_NAME.get(type(payload))
        if name is None:
            raise TypeError(f"unsupported hook event: {type(payload).__name__}")
        spec = HOOK_EVENT_SPECS[name]
        handlers = tuple(self._handlers.get(name, ()))
        for handler in handlers:
            try:
                result = handler(payload)
                if inspect.isawaitable(result):
                    result = await result
            except Exception as exc:
                error = f"{name}: {type(exc).__name__}: {exc}"
                self._errors.append(error)
                if spec.veto:
                    return f"Error: {error}"
                continue
            if spec.veto and result:
                return result
        return None
