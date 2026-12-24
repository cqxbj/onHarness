"""browser action: select."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ..support import ACTION_TIMEOUT_MS, exception_message, locator_for_ref
from ._base import (
    BrowserActionSpec,
    _bool_arg,
    _normalize_ref,
)

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


def parse(raw: Mapping[str, object]) -> dict[str, object]:
    ref = _normalize_ref(raw.get("ref"))
    by = raw.get("by", "label")
    if by is None:
        by = "label"
    if not isinstance(by, str) or by not in ("label", "value"):
        raise ValueError("by must be label or value")
    raw_value = raw.get("value")
    raw_values = raw.get("values")
    if raw_value is not None and raw_values is not None:
        raise ValueError("provide either value or values, not both")
    if raw_values is not None:
        if not isinstance(raw_values, list) or not all(
            isinstance(item, str) for item in raw_values
        ):
            raise ValueError("values must be an array of strings")
        options = list(raw_values)
    elif isinstance(raw_value, str):
        options = [raw_value]
    else:
        raise ValueError("value or values is required")
    if not options:
        raise ValueError("at least one option is required")
    params: dict[str, object] = {
        "ref": ref,
        "by": by,
        "include_snapshot": _bool_arg(raw, "include_snapshot", True),
    }
    if len(options) == 1:
        params["value"] = options[0]
    else:
        params["values"] = options
    return params


async def handle(runtime: "BrowserToolRuntime", params: dict[str, object]) -> str:
    ref = str(params["ref"])
    by = str(params["by"])
    raw_values = params.get("values")
    if isinstance(raw_values, list):
        options = [str(item) for item in raw_values]
    else:
        options = [str(params["value"])]
    include_snapshot = bool(params["include_snapshot"])
    async with runtime._lock:
        page = await runtime._page(launch=False)
        locator = locator_for_ref(page, ref)
        argument: object = options[0] if len(options) == 1 else options
        try:
            await locator.select_option(
                **{by: argument}, timeout=ACTION_TIMEOUT_MS
            )
        except Exception as exc:
            raise RuntimeError(
                f"{exception_message(exc)}\n"
                f"Tip: select only works on native <select> elements; if "
                f"[{ref}] is a custom dropdown, click it and then click "
                "the option's ref from a snapshot."
            ) from exc
        await runtime._sync()
        count = len(options)
        prefix = (
            f"Selected {count} option{'s' if count != 1 else ''} in [{ref}] "
            f"by {by}."
        )
        await runtime._settle_page(page)
        if include_snapshot:
            return await runtime._format_action_result(
                prefix,
                page,
                include_snapshot=True,
            )
        runtime._settle_note = ""
        return prefix


SPEC = BrowserActionSpec(
    name="select",
    description=(
        "Select option(s) in native <select> [ref] by label/value; for "
        "custom dropdowns use click."
    ),
    params=("ref", "value", "values", "by", "include_snapshot"),
    required=("ref",),
    read_only=False,
    parse=parse,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {
    "ref": {
        "type": "string",
        "description": "Element ref from snapshot (e.g. e12)",
    },
    "value": {
        "type": "string",
        "description": "Single option label/value",
    },
    "values": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Multi-select option labels/values",
    },
    "by": {
        "type": "string",
        "enum": ["label", "value"],
        "description": "Match mode (default label)",
    },
    "include_snapshot": {
        "type": "boolean",
        "description": (
            "Include compact interactive preview (default true for mutating "
            "actions except type without submit and hover)"
        ),
    },
}
