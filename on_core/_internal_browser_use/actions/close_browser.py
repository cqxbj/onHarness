"""browser action: close_browser."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._base import BrowserActionSpec, _parse_empty

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


async def handle(runtime: "BrowserToolRuntime", _params: dict[str, object]) -> str:
    async with runtime._lock:
        snapshot = getattr(runtime._manager, "snapshot", None)
        was_running = bool(
            runtime._live_pages() or getattr(snapshot, "running", False)
        )
        await runtime._manager.close_browser()
        if not was_running:
            return "The built-in browser is already closed."
        return "Closed the built-in browser (profile kept intact)."


SPEC = BrowserActionSpec(
    name="close_browser",
    description=(
        "Close Chromium window/process (keeps profile; use tabs_close for one tab)."
    ),
    params=(),
    required=(),
    read_only=False,
    parse=_parse_empty,
    plain_target=True,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {}
