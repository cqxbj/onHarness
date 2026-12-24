"""browser action: tabs_new."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ._base import (
    BrowserActionSpec,
    _bool_arg,
    _normalize_tool_url,
)

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


def parse(raw: Mapping[str, object]) -> dict[str, object]:
    raw_url = raw.get("url")
    return {
        "url": _normalize_tool_url("about:blank" if raw_url is None else raw_url),
        "include_snapshot": _bool_arg(raw, "include_snapshot", True),
    }


async def handle(runtime: "BrowserToolRuntime", params: dict[str, object]) -> str:
    async with runtime._lock:
        await runtime._sync_active_page()
        url = str(params["url"])
        page = await runtime._manager.new_tab(url)
        if page is None:
            raise RuntimeError(
                runtime._manager_error() or "Could not open a new browser tab."
            )
        error = runtime._manager_error()
        if error:
            raise RuntimeError(error)
        return await runtime._format_action_result(
            "Opened new tab.",
            page,
            include_snapshot=bool(params["include_snapshot"]),
        )


SPEC = BrowserActionSpec(
    name="tabs_new",
    description="Open new tab (default about:blank); returns preview.",
    params=("url", "include_snapshot"),
    required=(),
    read_only=False,
    parse=parse,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {
    "url": {
        "type": "string",
        "description": "http(s) URL or about:blank",
    },
    "include_snapshot": {
        "type": "boolean",
        "description": (
            "Include compact interactive preview (default true for mutating "
            "actions except type without submit and hover)"
        ),
    },
}
