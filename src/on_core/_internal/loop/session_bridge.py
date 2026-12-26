"""Session bridge injected into a public Session once at startup.

``SessionBridge.emit(event)`` passes typed session events (``on_core.events``)
directly to ``on_event``. Request/response interactions (``on_confirm``,
``on_ask_user``, ``on_local_command``) stay awaitable callables on the bridge.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ...events import SessionEvent


async def _deny_confirmation(name: str, args: dict[str, object]) -> bool:
    return False


@dataclass(frozen=True)
class SessionBridge:
    """Everything the core needs from its host, in one object."""

    session_id: str
    on_event: Callable[[SessionEvent], None] | None = None
    on_confirm: Callable[[str, dict[str, object]], Awaitable[bool | str]] = _deny_confirmation
    on_confirm_request: (
        Callable[[str, dict[str, object], str, str, str, bool], Awaitable[bool | str]] | None
    ) = None
    on_ask_user: Callable[[dict[str, object]], Awaitable[dict[str, object]]] | None = None
    on_local_command: Callable[[str], Awaitable[bool]] | None = None

    def emit(self, event: SessionEvent) -> None:
        """Deliver one typed event to the bound sink."""
        if self.on_event is not None:
            self.on_event(event)

    def listens(self, event_type: type[SessionEvent]) -> bool:
        """Whether a sink is attached (one sink receives every event type)."""
        return self.on_event is not None

    async def confirm(
        self,
        name: str,
        args: dict[str, object],
        *,
        reason: str = "",
        stage: str = "",
        rule_id: str = "",
        memorizable: bool = True,
    ) -> bool | str:
        """Ask the host to approve one tool call, passing decision metadata when supported."""
        if self.on_confirm_request is not None:
            return await self.on_confirm_request(name, args, reason, stage, rule_id, memorizable)
        return await self.on_confirm(name, args)


def make_session_bridge(
    *,
    session_id: str = "",
    on_event: Callable[[SessionEvent], None] | None = None,
    on_confirm: (Callable[[str, dict[str, object]], Awaitable[bool | str]] | None) = None,
    on_confirm_request: (
        Callable[[str, dict[str, object], str, str, str, bool], Awaitable[bool | str]] | None
    ) = None,
    on_ask_user: (Callable[[dict[str, object]], Awaitable[dict[str, object]]] | None) = None,
    on_local_command: Callable[[str], Awaitable[bool]] | None = None,
) -> SessionBridge:
    """Build a session bridge; omitted ``on_confirm`` denies confirmation-required tools."""
    return SessionBridge(
        session_id=session_id,
        on_event=on_event,
        on_confirm=on_confirm if on_confirm is not None else _deny_confirmation,
        on_confirm_request=on_confirm_request,
        on_ask_user=on_ask_user,
        on_local_command=on_local_command,
    )


def silent_bridge(session_id: str = "") -> SessionBridge:
    """Build a silent session bridge for isolated work that reports only its final result."""
    return make_session_bridge(session_id=session_id)
