"""UI callbacks injected into a public Session once at startup."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass


def _noop(*_args: object) -> None:
    return None


@dataclass(frozen=True)
class UIBridge:
    """Everything the core needs from the UI, in one object."""

    on_text: Callable[[str], None]
    on_tool: Callable[[str, dict[str, object], str | None], None]
    on_confirm: Callable[[str, dict[str, object]], Awaitable[bool | str]]
    on_tool_result: Callable[[str, str, str | None], None]
    on_thinking: Callable[[str], None] | None = None
    on_tool_stream: Callable[[str, str], None] | None = None
    on_notice: Callable[[str], None] | None = None
    on_usage: Callable[[dict[str, object]], None] | None = None
    on_ask_user: (
        Callable[[dict[str, object]], Awaitable[dict[str, object]]] | None
    ) = None
    on_todos: Callable[[tuple[dict[str, str], ...]], None] | None = None
    # Queue-mode lifecycle callbacks. Direct ``submit()`` remains a blocking
    # API and does not invoke these.
    on_turn_started: Callable[[tuple[str, ...]], None] | None = None
    on_turn_finished: Callable[[bool, str | None], None] | None = None
    on_local_command: Callable[[str], Awaitable[bool]] | None = None


async def _deny_confirmation(name: str, args: dict[str, object]) -> bool:
    return False


def make_ui_bridge(
    *,
    on_text: Callable[[str], None] | None = None,
    on_tool: Callable[[str, dict[str, object], str | None], None] | None = None,
    on_confirm: (
        Callable[[str, dict[str, object]], Awaitable[bool | str]] | None
    ) = None,
    on_tool_result: Callable[[str, str, str | None], None] | None = None,
    on_thinking: Callable[[str], None] | None = None,
    on_tool_stream: Callable[[str, str], None] | None = None,
    on_notice: Callable[[str], None] | None = None,
    on_usage: Callable[[dict[str, object]], None] | None = None,
    on_ask_user: (
        Callable[[dict[str, object]], Awaitable[dict[str, object]]] | None
    ) = None,
    on_todos: Callable[[tuple[dict[str, str], ...]], None] | None = None,
    on_turn_started: Callable[[tuple[str, ...]], None] | None = None,
    on_turn_finished: Callable[[bool, str | None], None] | None = None,
    on_local_command: Callable[[str], Awaitable[bool]] | None = None,
) -> UIBridge:
    """Build a UI bridge with silent/deny defaults for omitted callbacks."""
    return UIBridge(
        on_text=on_text or _noop,
        on_tool=on_tool or _noop,
        on_confirm=on_confirm or _deny_confirmation,
        on_tool_result=on_tool_result or _noop,
        on_thinking=on_thinking,
        on_tool_stream=on_tool_stream,
        on_notice=on_notice,
        on_usage=on_usage,
        on_ask_user=on_ask_user,
        on_todos=on_todos,
        on_turn_started=on_turn_started,
        on_turn_finished=on_turn_finished,
        on_local_command=on_local_command,
    )


def silent_ui() -> UIBridge:
    """Build a UI bridge for isolated work that reports only its final result."""
    return make_ui_bridge()
