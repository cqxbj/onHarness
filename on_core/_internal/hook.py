"""Lifecycle hooks for the agent core: app-global registry and dispatch.

The Engine owns one HookDispatcher and passes it to every SessionOrchestrator.
Sessions emit events but never create, register, remove, or clear handlers.

- SessionStartEvent(session_id, workspace)
- SessionStopEvent(session_id, reason)
- PreToolUseEvent(session_id, name, args, tool_call_id)
- PostToolUseEvent(session_id, name, args, tool_call_id, result, executed)
- PreCompactEvent(session_id)
- StopEvent(session_id, steps, answer, error)

PreToolUseEvent and PreCompactEvent are veto events: handlers run in
registration order, the first truthy return stops the chain and becomes the
result, and falsy values pass to the next handler. All other events are
notifications: every handler runs and return values are ignored.
``prepend=True`` inserts a handler before the existing ones (most recent
prepend runs first).

A handler exception is recorded in ``errors``. For a veto event it stops the
chain and becomes an Error string; for a notification it is recorded and the
remaining handlers still run. Hooks must never break the agent.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

Handler = Callable[..., Awaitable[object] | object]


@dataclass(frozen=True, slots=True)
class SessionStartEvent:
    session_id: str
    workspace: str


@dataclass(frozen=True, slots=True)
class SessionStopEvent:
    session_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class PreToolUseEvent:
    session_id: str
    name: str
    args: dict[str, object]
    tool_call_id: str | None


@dataclass(frozen=True, slots=True)
class PostToolUseEvent:
    session_id: str
    name: str
    args: dict[str, object]
    tool_call_id: str | None
    result: str
    executed: bool


@dataclass(frozen=True, slots=True)
class PreCompactEvent:
    session_id: str


@dataclass(frozen=True, slots=True)
class StopEvent:
    session_id: str
    steps: int
    answer: str | None
    error: str | None


HookPayload = (
    SessionStartEvent
    | SessionStopEvent
    | PreToolUseEvent
    | PostToolUseEvent
    | PreCompactEvent
    | StopEvent
)

# Only these events stop at the first truthy handler result. Notification
# events always run every handler; their return values are ignored.
_VETO_EVENT_TYPES = frozenset({PreToolUseEvent, PreCompactEvent})


class HookDispatcher:
    """App-global payload-class registry shared by every SessionOrchestrator."""

    def __init__(self):
        self._handlers: dict[type[HookPayload], list[Handler]] = {}
        # Human-readable handler failures; hooks must never break the agent.
        self._errors: list[str] = []

    @property
    def errors(self) -> list[str]:
        """Recorded handler failures, as a read-only copy."""
        return list(self._errors)

    def on(
        self,
        event_type: type[HookPayload],
        handler: Handler | None = None,
        *,
        prepend: bool = False,
    ) -> Handler | Callable[[Handler], Handler]:
        """Register a handler, or return a decorator when called with one arg."""
        if handler is None:

            def decorator(func: Handler) -> Handler:
                return self.on(event_type, func, prepend=prepend)

            return decorator

        handlers = self._handlers.setdefault(event_type, [])
        if prepend:
            handlers.insert(0, handler)
        else:
            handlers.append(handler)
        return handler

    def off(
        self,
        event_type: type[HookPayload],
        handler: Handler | None = None,
    ) -> None:
        """Remove one handler, or every handler for the event when omitted."""
        if handler is None:
            self._handlers.pop(event_type, None)
            return
        handlers = self._handlers.get(event_type)
        if not handlers:
            return
        try:
            handlers.remove(handler)
        except ValueError:
            return
        if not handlers:
            self._handlers.pop(event_type, None)

    def clear(self) -> None:
        """Remove every registered handler and the recorded errors."""
        self._handlers.clear()
        self._errors.clear()

    async def emit(self, payload: HookPayload) -> object | None:
        """Dispatch one event payload to its registered handlers.

        Veto events return the first truthy handler result; notification
        events return None.
        """
        event_type = type(payload)
        veto = event_type in _VETO_EVENT_TYPES
        for handler in tuple(self._handlers.get(event_type, ())):
            try:
                result = handler(payload)
                if inspect.isawaitable(result):
                    result = await result
            except Exception as exc:
                error = (
                    f"{event_type.__name__}: {type(exc).__name__}: {exc}"
                )
                self._errors.append(error)
                if veto:
                    return f"Error: {error}"
                continue
            if veto and result:
                return result
        return None
