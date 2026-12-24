"""browser action: wait."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING

from ..support import exception_message, locator_for_ref, with_ref_hint
from ._base import (
    WAIT_DEFAULT_MS,
    WAIT_MAX_MS,
    BrowserActionSpec,
    _int_arg,
    _normalize_ref,
)

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


def parse(raw: Mapping[str, object]) -> dict[str, object]:
    raw_timeout = raw.get("timeout_ms")
    timeout_ms = _int_arg(
        raw, "timeout_ms", WAIT_DEFAULT_MS, minimum=1, maximum=WAIT_MAX_MS
    )
    raw_text = raw.get("text")
    raw_ref = raw.get("ref")
    raw_url = raw.get("url_contains")
    raw_load = raw.get("load_state")
    raw_state = raw.get("state")
    targets = [
        name
        for name, value in (
            ("text", raw_text),
            ("ref", raw_ref),
            ("url_contains", raw_url),
            ("load_state", raw_load),
        )
        if value is not None
    ]
    if len(targets) > 1:
        raise ValueError(
            "provide at most one of text, ref, url_contains, or load_state"
        )
    if not targets and raw_timeout is None:
        raise ValueError(
            "wait with no target sleeps for timeout_ms; pass an explicit "
            "timeout_ms or wait on text/ref/url_contains/load_state instead"
        )
    params: dict[str, object] = {"timeout_ms": timeout_ms}
    if raw_text is not None:
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise ValueError("text must be a non-empty string")
        params["text"] = raw_text
    if raw_ref is not None:
        params["ref"] = _normalize_ref(raw_ref)
        if raw_state is not None:
            if not isinstance(raw_state, str) or raw_state not in (
                "visible",
                "attached",
                "hidden",
            ):
                raise ValueError("state must be visible, attached, or hidden")
            params["state"] = raw_state
    elif raw_state is not None:
        raise ValueError("state requires ref")
    if raw_url is not None:
        if not isinstance(raw_url, str) or not raw_url.strip():
            raise ValueError("url_contains must be a non-empty string")
        params["url_contains"] = raw_url.strip()
    if raw_load is not None:
        if not isinstance(raw_load, str) or raw_load not in (
            "domcontentloaded",
            "load",
            "networkidle",
        ):
            raise ValueError(
                "load_state must be one of: domcontentloaded, load, networkidle"
            )
        params["load_state"] = raw_load
    return params


async def handle(runtime: "BrowserToolRuntime", params: dict[str, object]) -> str:
    timeout_ms = int(params["timeout_ms"])
    raw_text = params.get("text")
    raw_ref = params.get("ref")
    raw_url = params.get("url_contains")
    raw_load = params.get("load_state")
    raw_state = params.get("state")
    async with runtime._lock:
        page = await runtime._page(launch=False)
        if raw_text is not None:
            text = str(raw_text)
            try:
                locator = page.get_by_text(text, exact=False)
                # Prefer a visible match over a hidden duplicate earlier
                # in DOM order (templates, closed modals, responsive UIs).
                filter_visible = getattr(locator, "filter", None)
                if callable(filter_visible):
                    try:
                        locator = filter_visible(visible=True)
                    except TypeError:
                        pass
                first = getattr(locator, "first", locator)
                await first.wait_for(state="visible", timeout=timeout_ms)
            except Exception as exc:
                raise RuntimeError(
                    f"Text {text!r} did not become visible: "
                    f"{exception_message(exc)}"
                ) from exc
            return f"Found text {text!r}."
        if raw_ref is not None:
            ref = str(raw_ref)
            state = str(raw_state) if raw_state is not None else "visible"
            try:
                await locator_for_ref(page, ref).wait_for(
                    state=state, timeout=timeout_ms
                )
            except Exception as exc:
                raise with_ref_hint(exc, ref) from exc
            return f"Element [{ref}] is {state}."
        if raw_url is not None:
            needle = str(raw_url)
            try:
                await page.wait_for_url(
                    re.compile(re.escape(needle)), timeout=timeout_ms
                )
            except Exception as exc:
                raise RuntimeError(
                    f"URL did not contain {needle!r}: {exception_message(exc)}"
                ) from exc
            return f"URL contains {needle!r}."
        if raw_load is not None:
            load_state = str(raw_load)
            try:
                await page.wait_for_load_state(load_state, timeout=timeout_ms)
            except Exception as exc:
                raise RuntimeError(
                    f"Load state {load_state!r} not reached: "
                    f"{exception_message(exc)}"
                ) from exc
            return f"Reached load state {load_state}."
        await asyncio.sleep(min(timeout_ms, WAIT_MAX_MS) / 1000.0)
        return f"Waited {timeout_ms} ms."


SPEC = BrowserActionSpec(
    name="wait",
    description=(
        "Wait for text, [ref] state, URL substring, or load state; sleep "
        "only with an explicit timeout_ms (previews already wait for DOM "
        "settle, so use wait only when expected content is still missing)."
    ),
    params=("text", "ref", "state", "url_contains", "load_state", "timeout_ms"),
    required=(),
    read_only=True,
    parse=parse,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {
    "text": {
        "type": "string",
        "description": "Text to type or wait for",
    },
    "ref": {
        "type": "string",
        "description": "Element ref from snapshot (e.g. e12)",
    },
    "state": {
        "type": "string",
        "enum": ["visible", "attached", "hidden"],
        "description": "Element state (default visible)",
    },
    "url_contains": {
        "type": "string",
        "description": "Wait for URL substring",
    },
    "load_state": {
        "type": "string",
        "enum": ["domcontentloaded", "load", "networkidle"],
        "description": "Wait for load state",
    },
    "timeout_ms": {
        "type": "integer",
        "minimum": 1,
        "maximum": WAIT_MAX_MS,
        "description": (
            f"Timeout ms (default {WAIT_DEFAULT_MS}; required for a sleep "
            "with no target)"
        ),
    },
}
