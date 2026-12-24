"""browser action: tabs_list."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._base import BrowserActionSpec, _parse_empty

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


async def handle(runtime: "BrowserToolRuntime", _params: dict[str, object]) -> str:
    async with runtime._lock:
        await runtime._sync_active_page()
        pages = tuple(getattr(runtime._manager, "pages", ()) or ())
        if not pages:
            return "No built-in browser tabs are open."
        active = getattr(runtime._manager, "active_page", None)
        lines: list[str] = []
        for index, page in enumerate(pages, start=1):
            url = str(getattr(page, "url", "") or "")
            try:
                title = str(await page.title() or "")
            except Exception:  # noqa: BLE001
                title = ""
            marker = " (active)" if page is active else ""
            lines.append(
                f"{index}. {url or '(no url)'} — "
                f"{title or '(untitled)'}{marker}"
            )
        return "\n".join(lines)


SPEC = BrowserActionSpec(
    name="tabs_list",
    description="List tabs (1-based; active marked).",
    params=(),
    required=(),
    read_only=True,
    parse=_parse_empty,
    plain_target=True,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {}
