"""browser action: click."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ..support import ACTION_TIMEOUT_MS, locator_for_ref, with_ref_hint
from ._base import (
    _CLICK_MODIFIERS,
    BrowserActionSpec,
    _bool_arg,
    _modifiers_arg,
    _normalize_ref,
)

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


def parse(raw: Mapping[str, object]) -> dict[str, object]:
    button = raw.get("button", "left")
    if button is None:
        button = "left"
    if not isinstance(button, str) or button not in ("left", "right", "middle"):
        raise ValueError("button must be left, right, or middle")
    return {
        "ref": _normalize_ref(raw.get("ref")),
        "button": button,
        "double": _bool_arg(raw, "double", False),
        "modifiers": _modifiers_arg(raw),
        "include_snapshot": _bool_arg(raw, "include_snapshot", True),
    }


async def handle(runtime: "BrowserToolRuntime", params: dict[str, object]) -> str:
    ref = str(params["ref"])
    button = str(params["button"])
    double = bool(params["double"])
    raw_modifiers = params.get("modifiers")
    modifiers = (
        [str(item) for item in raw_modifiers]
        if isinstance(raw_modifiers, list)
        else []
    )
    include_snapshot = bool(params["include_snapshot"])
    async with runtime._lock:
        page = await runtime._page(launch=False)
        pages_before = runtime._live_pages()
        locator = locator_for_ref(page, ref)
        click_kwargs: dict[str, object] = {
            "button": button,
            "click_count": 2 if double else 1,
            "timeout": ACTION_TIMEOUT_MS,
        }
        if modifiers:
            click_kwargs["modifiers"] = modifiers
        popup_expected = (
            button == "middle"
            or bool(modifiers)
            or await runtime._may_open_popup(locator)
        )
        watch = runtime._watch_new_pages()
        try:
            try:
                await locator.click(**click_kwargs)
            except Exception as exc:
                raise with_ref_hint(exc, ref) from exc
            current = await runtime._finish_action(
                page,
                pages_before=pages_before,
                watch=watch,
                popup_expected=popup_expected,
                settle=True,
            )
        finally:
            runtime._close_watch(watch)
        return await runtime._format_action_result(
            f"Clicked [{ref}].",
            current,
            include_snapshot=include_snapshot,
        )


SPEC = BrowserActionSpec(
    name="click",
    description="Click [ref]; button/double/modifiers optional.",
    params=("ref", "button", "double", "modifiers", "include_snapshot"),
    required=("ref",),
    read_only=False,
    parse=parse,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {
    "ref": {
        "type": "string",
        "description": "Element ref from snapshot (e.g. e12)",
    },
    "button": {
        "type": "string",
        "enum": ["left", "right", "middle"],
        "description": "Mouse button (default left)",
    },
    "modifiers": {
        "type": "array",
        "items": {
            "type": "string",
            "enum": list(_CLICK_MODIFIERS),
        },
        "description": "Held modifier keys (optional)",
    },
    "double": {
        "type": "boolean",
        "description": "Double-click when true",
    },
    "include_snapshot": {
        "type": "boolean",
        "description": (
            "Include compact interactive preview (default true for mutating "
            "actions except type without submit and hover)"
        ),
    },
}
