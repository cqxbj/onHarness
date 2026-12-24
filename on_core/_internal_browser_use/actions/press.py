"""browser action: press."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ..support import exception_message
from ._base import (
    BrowserActionSpec,
    _bool_arg,
    _str_arg,
)

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


def parse(raw: Mapping[str, object]) -> dict[str, object]:
    key = _str_arg(raw, "key")
    if len(key) > 64:
        raise ValueError("key is too long")
    return {
        "key": key,
        "include_snapshot": _bool_arg(raw, "include_snapshot", True),
    }


async def handle(runtime: "BrowserToolRuntime", params: dict[str, object]) -> str:
    key = str(params["key"])
    include_snapshot = bool(params["include_snapshot"])
    async with runtime._lock:
        page = await runtime._page(launch=False)
        pages_before = runtime._live_pages()
        watch = runtime._watch_new_pages()
        try:
            try:
                await page.keyboard.press(key)
            except Exception as exc:
                raise RuntimeError(
                    f"Could not press {key!r}: {exception_message(exc)}"
                ) from exc
            current = await runtime._finish_action(
                page,
                pages_before=pages_before,
                watch=watch,
                settle=True,
            )
        finally:
            runtime._close_watch(watch)
        return await runtime._format_action_result(
            f"Pressed {key}.",
            current,
            include_snapshot=include_snapshot,
        )


SPEC = BrowserActionSpec(
    name="press",
    description="Press a key on the focused element (e.g. Enter, Escape).",
    params=("key", "include_snapshot"),
    required=("key",),
    read_only=False,
    parse=parse,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {
    "key": {
        "type": "string",
        "minLength": 1,
        "description": "Key name (e.g. Enter, Escape)",
    },
    "include_snapshot": {
        "type": "boolean",
        "description": (
            "Include compact interactive preview (default true for mutating "
            "actions except type without submit and hover)"
        ),
    },
}
