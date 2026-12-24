"""browser action: snapshot."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ..support import format_snapshot, read_snapshot
from ._base import (
    SNAPSHOT_DEFAULT_CHARS,
    SNAPSHOT_MAX_CHARS,
    SNAPSHOT_MIN_CHARS,
    BrowserActionSpec,
    _bool_arg,
    _int_arg,
    _str_arg,
)

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


def parse(raw: Mapping[str, object]) -> dict[str, object]:
    params: dict[str, object] = {
        "offset": _int_arg(raw, "offset", 0, minimum=0),
        "max_chars": _int_arg(
            raw,
            "max_chars",
            SNAPSHOT_DEFAULT_CHARS,
            minimum=SNAPSHOT_MIN_CHARS,
            maximum=SNAPSHOT_MAX_CHARS,
        ),
        "interactive_only": _bool_arg(raw, "interactive_only", True),
    }
    if raw.get("query") is not None:
        params["query"] = _str_arg(raw, "query").strip()
    return params


async def handle(runtime: "BrowserToolRuntime", params: dict[str, object]) -> str:
    offset = int(params["offset"])
    max_chars = int(params["max_chars"])
    interactive_only = bool(params["interactive_only"])
    raw_query = params.get("query")
    query = str(raw_query) if raw_query is not None else None
    async with runtime._lock:
        page = await runtime._page(launch=False)
        url, title, snapshot, mode = await read_snapshot(page)
    return format_snapshot(
        url,
        title,
        snapshot,
        offset=offset,
        max_chars=max_chars,
        mode=mode,
        interactive_only=interactive_only,
        query=query,
    )


SPEC = BrowserActionSpec(
    name="snapshot",
    description=(
        "Read page accessibility snapshot with [ref=eN]; interactive/landmark "
        "only by default; pass interactive_only=false for full text."
    ),
    params=("offset", "max_chars", "interactive_only", "query"),
    required=(),
    read_only=True,
    parse=parse,
    plain_target=True,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {
    "offset": {
        "type": "integer",
        "minimum": 0,
        "description": "Snapshot char offset (default 0)",
    },
    "max_chars": {
        "type": "integer",
        "minimum": SNAPSHOT_MIN_CHARS,
        "maximum": SNAPSHOT_MAX_CHARS,
        "description": f"Snapshot chars (default {SNAPSHOT_DEFAULT_CHARS})",
    },
    "interactive_only": {
        "type": "boolean",
        "description": (
            "Only refs/landmarks (default true; false for full page text)"
        ),
    },
    "query": {
        "type": "string",
        "description": "Case-insensitive line filter",
    },
}
