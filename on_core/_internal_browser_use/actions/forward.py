"""browser action: forward."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..support import GOTO_TIMEOUT_MS, exception_message, page_status
from ._base import (
    BrowserActionSpec,
    _parse_page,
)

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


async def handle(runtime: "BrowserToolRuntime", params: dict[str, object]) -> str:
    include_snapshot = bool(params["include_snapshot"])
    async with runtime._lock:
        target = await runtime._page(launch=False)
        previous_url = str(getattr(target, "url", "") or "")
        response = None
        try:
            response = await target.go_forward(
                wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS
            )
        except Exception as exc:
            raise RuntimeError(
                f"Browser forward failed: {exception_message(exc)}"
            ) from exc
        await runtime._sync()
        current_url = str(getattr(target, "url", "") or "")
        if response is None and current_url == previous_url:
            return f"No forward history available.\n{await page_status(target)}"
        return await runtime._format_action_result(
            "Browser forward complete.",
            target,
            include_snapshot=include_snapshot,
        )


SPEC = BrowserActionSpec(
    name="forward",
    description="History forward.",
    params=("include_snapshot",),
    required=(),
    read_only=False,
    parse=_parse_page,
    plain_target=True,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {
    "include_snapshot": {
        "type": "boolean",
        "description": (
            "Include compact interactive preview (default true for mutating "
            "actions except type without submit and hover)"
        ),
    },
}
