"""browser action: hover."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ..support import ACTION_TIMEOUT_MS, locator_for_ref, with_ref_hint
from ._base import (
    BrowserActionSpec,
    _bool_arg,
    _normalize_ref,
)

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


def parse(raw: Mapping[str, object]) -> dict[str, object]:
    return {
        "ref": _normalize_ref(raw.get("ref")),
        "include_snapshot": _bool_arg(raw, "include_snapshot", False),
    }


async def handle(runtime: "BrowserToolRuntime", params: dict[str, object]) -> str:
    ref = str(params["ref"])
    include_snapshot = bool(params["include_snapshot"])
    async with runtime._lock:
        page = await runtime._page(launch=False)
        try:
            await locator_for_ref(page, ref).hover(timeout=ACTION_TIMEOUT_MS)
        except Exception as exc:
            raise with_ref_hint(exc, ref) from exc
        await runtime._sync()
        await runtime._settle_page(page)
        if include_snapshot:
            return await runtime._format_action_result(
                f"Hovered [{ref}].",
                page,
                include_snapshot=True,
            )
        runtime._settle_note = ""
        return f"Hovered [{ref}]."


SPEC = BrowserActionSpec(
    name="hover",
    description="Hover [ref].",
    params=("ref", "include_snapshot"),
    required=("ref",),
    read_only=False,
    parse=parse,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {
    "ref": {
        "type": "string",
        "description": "Element ref from snapshot (e.g. e12)",
    },
    "include_snapshot": {
        "type": "boolean",
        "description": (
            "Include compact interactive preview (default true for mutating "
            "actions except type without submit and hover)"
        ),
    },
}
