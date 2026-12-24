"""browser action: scroll."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ..support import (
    ACTION_TIMEOUT_MS,
    exception_message,
    locator_for_ref,
    with_ref_hint,
)
from ._base import (
    SCROLL_MAX_AMOUNT,
    BrowserActionSpec,
    _int_arg,
    _normalize_ref,
)

if TYPE_CHECKING:
    from ..tool import BrowserToolRuntime


def parse(raw: Mapping[str, object]) -> dict[str, object]:
    raw_ref = raw.get("ref")
    if raw_ref is not None:
        if raw.get("direction") is not None or raw.get("amount") is not None:
            raise ValueError(
                "scroll accepts either ref (scroll element into view) or "
                "direction/amount (scroll page), not both"
            )
        return {"ref": _normalize_ref(raw_ref)}
    direction = raw.get("direction", "down")
    if direction is None:
        direction = "down"
    if direction not in ("up", "down", "top", "bottom"):
        raise ValueError("direction must be one of: up, down, top, bottom")
    return {
        "direction": direction,
        "amount": _int_arg(
            raw, "amount", 1, minimum=1, maximum=SCROLL_MAX_AMOUNT
        ),
    }


async def handle(runtime: "BrowserToolRuntime", params: dict[str, object]) -> str:
    async with runtime._lock:
        page = await runtime._page(launch=False)
        if "ref" in params:
            ref = str(params["ref"])
            locator = locator_for_ref(page, ref)
            try:
                await locator.scroll_into_view_if_needed(timeout=ACTION_TIMEOUT_MS)
            except Exception as exc:
                raise with_ref_hint(exc, ref) from exc
            return f"Scrolled [{ref}] into view."
        direction = str(params["direction"])
        amount = int(params["amount"])
        delta = 0
        if direction == "down":
            delta = amount
        elif direction == "up":
            delta = -amount
        try:
            result = await page.evaluate(
                """(spec) => {
                    const height = Math.max(
                        document.documentElement.scrollHeight,
                        document.body ? document.body.scrollHeight : 0
                    );
                    const viewport = window.innerHeight || 0;
                    const before = window.scrollY;
                    if (spec.direction === 'top') {
                        window.scrollTo({top: 0, behavior: 'instant'});
                    } else if (spec.direction === 'bottom') {
                        window.scrollTo({top: height, behavior: 'instant'});
                    } else {
                        window.scrollBy({
                            top: spec.delta * viewport,
                            behavior: 'instant'
                        });
                    }
                    return {
                        before,
                        y: window.scrollY,
                        height,
                        viewport
                    };
                }""",
                {"direction": direction, "delta": delta},
            )
        except Exception as exc:
            raise RuntimeError(
                f"Could not scroll page: {exception_message(exc)}"
            ) from exc
        current_y = int(result.get("y", 0)) if isinstance(result, Mapping) else 0
        height = int(result.get("height", 0)) if isinstance(result, Mapping) else 0
        viewport = int(result.get("viewport", 0)) if isinstance(result, Mapping) else 0
        raw_before = result.get("before") if isinstance(result, Mapping) else None
        before = (
            int(raw_before)
            if isinstance(raw_before, (int, float)) and not isinstance(raw_before, bool)
            else None
        )
        at_top = current_y <= 0
        at_bottom = height > 0 and viewport > 0 and current_y + viewport >= height - 1
        edge = "top" if at_top else ("bottom" if at_bottom else "")
        state = f"y={current_y}, page height={height}"
        if viewport:
            state += f", viewport={viewport}"
        if direction in ("up", "down"):
            label = (
                f"Scrolled {direction} {amount} viewport"
                f"{'s' if amount != 1 else ''}"
            )
            if before is not None and before == current_y:
                if at_top:
                    return f"{label}: no movement (already at top; {state})."
                if at_bottom:
                    return f"{label}: no movement (already at bottom; {state})."
                return (
                    f"{label}: no movement ({state}). The page body did not "
                    "scroll; content may scroll in an inner pane or the page "
                    "is already at its edge. Try scrolling a [ref] into view "
                    "or call snapshot."
                )
            suffix = f", {edge}" if edge else ""
            return f"{label} ({state}{suffix})."
        if before is not None and before == current_y:
            if direction == "top" and at_top:
                return f"Scrolled to top: already at top ({state})."
            if direction == "bottom" and at_bottom:
                return f"Scrolled to bottom: already at bottom ({state})."
        suffix = f", {edge}" if edge else ""
        return f"Scrolled to {direction} ({state}{suffix})."


SPEC = BrowserActionSpec(
    name="scroll",
    description="Scroll page by viewports or scroll element [ref] into view.",
    params=("direction", "amount", "ref"),
    required=(),
    read_only=True,
    parse=parse,
)

PARAMS_SCHEMA: dict[str, dict[str, object]] = {
    "direction": {
        "type": "string",
        "enum": ["up", "down", "top", "bottom"],
        "description": "Page scroll direction (default down; not with ref)",
    },
    "amount": {
        "type": "integer",
        "minimum": 1,
        "maximum": SCROLL_MAX_AMOUNT,
        "description": "Viewport heights to scroll (default 1; not with ref)",
    },
    "ref": {
        "type": "string",
        "description": "Element ref from snapshot (e.g. e12)",
    },
}
