"""UI callbacks injected into a public Session once at startup."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass


def _noop(*_args: object) -> None:
    return None


async def _noop_async(*_args: object) -> None:
    return None


@dataclass(frozen=True)
class UIBridge:
    """Everything the core needs from the UI, in one object."""

    on_content: Callable[[str], None]
    on_tool: Callable[[str, dict[str, object], str | None], Awaitable[None]]
    on_confirm: Callable[[str, dict[str, object]], Awaitable[bool]]
    on_tool_result: Callable[[str, str, str | None], None]
    on_thinking: Callable[[str], None] | None = None
    on_note: Callable[[str], None] | None = None
    on_usage: Callable[[], None] | None = None


async def _deny_confirmation(name: str, args: dict[str, object]) -> bool:
    return False


def silent_ui() -> UIBridge:
    """Build a UI bridge for isolated work that reports only its final result."""
    return UIBridge(
        on_content=_noop,
        on_tool=_noop_async,
        on_confirm=_deny_confirmation,
        on_tool_result=_noop,
    )
