"""Public Browser Use session handle.

Thin facade over the standalone Browser Use runtime. Exposes only the
operations Browser Use actually supports; no workspace, agents, skills,
memories, MCP, todos, or persistence APIs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Literal

from . import _internal, views
from ._internal_browser_use import BrowserSession as _BrowserSessionRuntime
from .events import SessionEvent

_messages = _internal.messages

__all__ = ["BrowserSession"]


class BrowserSession:
    """Host-facing handle for one standalone Browser Use conversation.

    Created through :meth:`Engine.create_browser_session`. Call :meth:`start`
    once with an event sink, drive turns with :meth:`submit`, and release with
    :meth:`close` (or let ``Engine.shutdown`` close it). History is in-memory
    only and is never written to the normal session store.
    """

    def __init__(self, runtime: _BrowserSessionRuntime) -> None:
        self._runtime = runtime

    @property
    def session_id(self) -> str:
        """Stable opaque identifier for this Browser Use session."""
        return self._runtime.session_id

    @property
    def state(self) -> Literal["created", "started", "closed"]:
        """Lifecycle state of the Browser Use session."""
        return self._runtime.state

    @property
    def busy(self) -> bool:
        """``True`` while a prompt turn or compaction is executing."""
        return self._runtime.busy

    @property
    def pending_inputs(self) -> tuple[str, ...]:
        """Raw prompts waiting behind the active turn, in FIFO order."""
        return self._runtime.pending_inputs

    async def start(
        self,
        *,
        on_event: Callable[[SessionEvent], None] | None = None,
    ) -> None:
        """Bind the event sink and start this session (``created -> started``)."""
        await self._runtime.start(on_event=on_event)

    async def close(self) -> None:
        """Stop the session and release its provider client (idempotent)."""
        await self._runtime.close()

    def submit(self, text: str) -> asyncio.Future[str | None]:
        """Queue a prompt and return a future for the turn result."""
        return self._runtime.submit(text)

    def stop_current_turn(self, *, discard_pending: bool = False) -> None:
        """Cancel only the current turn; optionally discard queued prompts."""
        self._runtime.stop_current_turn(discard_pending=discard_pending)

    async def wait_until_idle(self) -> None:
        """Wait until no active operation or queued prompt remains."""
        await self._runtime.wait_until_idle()

    def set_connection(
        self,
        connection_name: str,
        *,
        model: str | None = None,
        context_window: int | None = None,
    ) -> None:
        """Switch this Browser Use session to a saved connection."""
        self._runtime.set_connection(
            connection_name,
            model=model,
            context_window=context_window,
        )

    def set_reasoning_effort(self, effort: views.ReasoningEffort | str) -> None:
        """Set reasoning effort for subsequent turns."""
        self._runtime.set_reasoning_effort(effort)

    def clear_conversation(self) -> None:
        """Clear the in-memory conversation while keeping the session settings."""
        self._runtime.clear_conversation()

    async def compact(self) -> views.CompactionOutput:
        """Summarize earlier messages to free context budget."""
        raw = await self._runtime.compact()
        message = _messages.format_compaction_result(raw) or "Nothing to compact"
        return views.CompactionOutput(
            changed=raw.changed,
            summarized_messages=raw.summarized_messages,
            summary=raw.summary,
            error=raw.error,
            message=message,
        )

    def status(self) -> views.SessionStatusOutput:
        """Return lifecycle and queue status for this Browser Use session."""
        return self._runtime.status()

    def snapshot(self) -> views.BrowserSessionSnapshotOutput:
        """Return the live connection/model/reasoning-effort selection."""
        return self._runtime.snapshot()

    def context_usage(self) -> views.ContextUsageOutput:
        """Return token usage and context-capacity statistics."""
        return self._runtime.context_usage()
