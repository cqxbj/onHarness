"""browser action: tabs_close."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ._base import (
    BrowserActionSpec,
    _require_index,
)

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


def parse(raw: Mapping[str, object]) -> dict[str, object]:
    return {"index": _require_index(raw, "tabs_close")}


async def handle(runtime: "BrowserToolRuntime", params: dict[str, object]) -> str:
    index = int(params["index"])
    async with runtime._lock:
        await runtime._sync_active_page()
        pages = tuple(getattr(runtime._manager, "pages", ()) or ())
        if not pages:
            raise RuntimeError("No built-in browser tabs are open.")
        if index > len(pages):
            raise ValueError(f"index {index} is out of range (1-{len(pages)})")
        closed = await runtime._manager.close_tab(index - 1)
        if closed is False:
            raise RuntimeError(
                f"Tab {index} could not be closed or is no longer open."
            )
        return f"Closed tab {index}."


SPEC = BrowserActionSpec(
    name="tabs_close",
    description="Close tab at index.",
    params=("index",),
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
}
