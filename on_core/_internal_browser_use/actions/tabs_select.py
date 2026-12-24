"""browser action: tabs_select."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ._base import (
    BrowserActionSpec,
    _bool_arg,
    _require_index,
)

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


def parse(raw: Mapping[str, object]) -> dict[str, object]:
    return {
        "index": _require_index(raw, "tabs_select"),
        "include_snapshot": _bool_arg(raw, "include_snapshot", True),
    }


async def handle(runtime: "BrowserToolRuntime", params: dict[str, object]) -> str:
    index = int(params["index"])
    async with runtime._lock:
        await runtime._sync_active_page()
        pages = tuple(getattr(runtime._manager, "pages", ()) or ())
        if not pages:
            raise RuntimeError("No built-in browser tabs are open.")
        if index > len(pages):
            raise ValueError(f"index {index} is out of range (1-{len(pages)})")
        activated = await runtime._manager.activate_tab(index - 1)
        if activated is False:
            raise RuntimeError(f"Tab {index} is no longer open.")
        live = runtime._live_pages()
        page = (
            runtime._manager.active_page
            or (live[index - 1] if index <= len(live) else None)
        )
        if page is None:
            raise RuntimeError(f"Tab {index} is no longer open.")
        return await runtime._format_action_result(
            f"Selected tab {index}.",
            page,
            include_snapshot=bool(params["include_snapshot"]),
        )


SPEC = BrowserActionSpec(
    name="tabs_select",
    description="Switch to tab index; returns preview.",
    params=("index", "include_snapshot"),
    required=("index",),
    read_only=False,
    parse=parse,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {
    "index": {
        "type": "integer",
        "minimum": 1,
        "description": "1-based tab index",
    },
    "include_snapshot": {
        "type": "boolean",
        "description": (
            "Include compact interactive preview (default true for mutating "
            "actions except type without submit and hover)"
        ),
    },
}
