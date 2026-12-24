"""browser action: navigate."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ..support import (
    GOTO_TIMEOUT_MS,
    exception_message,
    format_snapshot,
    read_snapshot,
)
from ._base import (
    ACTION_PREVIEW_CHARS,
    BrowserActionSpec,
    _bool_arg,
    _normalize_tool_url,
)

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


def parse(raw: Mapping[str, object]) -> dict[str, object]:
    return {
        "url": _normalize_tool_url(raw.get("url")),
        "new_tab": _bool_arg(raw, "new_tab", False),
    }


async def handle(runtime: "BrowserToolRuntime", params: dict[str, object]) -> str:
    url = str(params["url"])
    new_tab = bool(params["new_tab"])
    async with runtime._lock:
        if new_tab:
            page = await runtime._manager.new_tab(url)
            if page is None:
                raise RuntimeError(
                    runtime._manager_error() or "Could not open a new browser tab."
                )
            error = runtime._manager_error()
            if error:
                raise RuntimeError(error)
        else:
            page = await runtime._page()
            try:
                await page.goto(
                    url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS
                )
            except Exception as exc:
                raise RuntimeError(
                    f"Could not navigate to {url}: {exception_message(exc)}"
                ) from exc
            await runtime._sync()
        page_url, title, snapshot, mode = await read_snapshot(page)
    return format_snapshot(
        page_url,
        title,
        snapshot,
        offset=0,
        max_chars=ACTION_PREVIEW_CHARS,
        mode=mode,
        preview=True,
    )


SPEC = BrowserActionSpec(
    name="navigate",
    description=(
        "Open an http(s) URL or about:blank in the active/new tab; returns preview."
    ),
    params=("url", "new_tab"),
    required=("url",),
    read_only=False,
    parse=parse,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {
    "url": {
        "type": "string",
        "description": "http(s) URL or about:blank",
    },
    "new_tab": {
        "type": "boolean",
        "description": "Open in new tab (default false)",
    },
}
