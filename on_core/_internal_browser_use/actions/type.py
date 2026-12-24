"""browser action: type."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ..support import (
    ACTION_TIMEOUT_MS,
    CARET_TO_END_JS,
    TYPE_TIMEOUT_MAX_MS,
    exception_message,
    locator_for_ref,
    with_ref_hint,
)
from ._base import (
    TYPE_DELAY_MAX_MS,
    BrowserActionSpec,
    _bool_arg,
    _int_arg,
    _normalize_ref,
    _str_arg,
)

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


def parse(raw: Mapping[str, object]) -> dict[str, object]:
    submit = _bool_arg(raw, "submit", False)
    return {
        "ref": _normalize_ref(raw.get("ref")),
        "text": _str_arg(raw, "text", allow_empty=True),
        "clear": _bool_arg(raw, "clear", True),
        "delay_ms": _int_arg(
            raw, "delay_ms", 0, minimum=0, maximum=TYPE_DELAY_MAX_MS
        ),
        "submit": submit,
        "include_snapshot": _bool_arg(raw, "include_snapshot", submit),
    }


async def handle(runtime: "BrowserToolRuntime", params: dict[str, object]) -> str:
    ref = str(params["ref"])
    text = str(params["text"])
    clear = bool(params["clear"])
    delay_ms = int(params["delay_ms"])
    submit = bool(params["submit"])
    include_snapshot = bool(params["include_snapshot"])
    async with runtime._lock:
        page = await runtime._page(launch=False)
        pages_before = runtime._live_pages()
        locator = locator_for_ref(page, ref)
        type_timeout_ms = min(
            TYPE_TIMEOUT_MAX_MS,
            ACTION_TIMEOUT_MS + max(0, delay_ms) * len(text),
        )
        watch = runtime._watch_new_pages()
        try:
            try:
                if clear and delay_ms == 0:
                    await locator.fill(text, timeout=ACTION_TIMEOUT_MS)
                else:
                    if clear:
                        await locator.fill("", timeout=ACTION_TIMEOUT_MS)
                    else:
                        await locator.focus(timeout=ACTION_TIMEOUT_MS)
                        await locator.evaluate(
                            CARET_TO_END_JS,
                            timeout=ACTION_TIMEOUT_MS,
                        )
                    if text:
                        if delay_ms > 0:
                            await locator.press_sequentially(
                                text,
                                delay=delay_ms,
                                timeout=type_timeout_ms,
                            )
                        else:
                            await locator.press_sequentially(
                                text, timeout=type_timeout_ms
                            )
            except Exception as exc:
                raise with_ref_hint(exc, ref) from exc
            if submit:
                try:
                    await page.keyboard.press("Enter")
                except Exception as exc:
                    raise RuntimeError(
                        f"Could not submit with Enter: {exception_message(exc)}"
                    ) from exc
            current = await runtime._finish_action(
                page,
                pages_before=pages_before,
                detect_tab=submit,
                watch=watch,
                settle=True,
            )
        finally:
            runtime._close_watch(watch)
        action = (
            f"Typed {len(text)} character"
            f"{'s' if len(text) != 1 else ''} into [{ref}]"
        )
        if submit:
            action += " and submitted"
        return await runtime._format_action_result(
            f"{action}.",
            current,
            include_snapshot=include_snapshot,
        )


SPEC = BrowserActionSpec(
    name="type",
    description=(
        "Type into [ref]; clear replaces, delay_ms slows keys, submit presses Enter."
    ),
    params=("ref", "text", "clear", "delay_ms", "submit", "include_snapshot"),
    required=("ref", "text"),
    read_only=False,
    parse=parse,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {
    "ref": {
        "type": "string",
        "description": "Element ref from snapshot (e.g. e12)",
    },
    "text": {
        "type": "string",
        "description": "Text to type or wait for",
    },
    "clear": {
        "type": "boolean",
        "description": "Clear existing value first (default true)",
    },
    "delay_ms": {
        "type": "integer",
        "minimum": 0,
        "maximum": TYPE_DELAY_MAX_MS,
        "description": f"Per-char delay ms (default 0; max {TYPE_DELAY_MAX_MS})",
    },
    "submit": {
        "type": "boolean",
        "description": "Press Enter after typing (default false)",
    },
    "include_snapshot": {
        "type": "boolean",
        "description": (
            "Include compact interactive preview (default true for mutating "
            "actions except type without submit and hover)"
        ),
    },
}
