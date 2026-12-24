"""Shared helpers for the managed browser tool runtime.

Page snapshot text formatting, locator resolution, and timing constants live
here so per-action modules and :mod:`on_core._internal_browser_use.tool` can
share them without importing each other.
"""

from __future__ import annotations

import re
from typing import Any

ACTION_TIMEOUT_MS = 10_000
GOTO_TIMEOUT_MS = 15_000
SNAPSHOT_TIMEOUT_MS = 10_000
NEW_TAB_LOAD_TIMEOUT_MS = 3_000
POPUP_WAIT_S = 0.25
TYPE_TIMEOUT_MAX_MS = 120_000
EXCEPTION_MAX_CHARS = 400

INTERACTIVE_LANDMARK_RE = re.compile(
    r"^\s*(?:-\s*)?(?:heading|navigation|main|banner|dialog|form|alert|status|region)\b",
    re.IGNORECASE,
)

CARET_TO_END_JS = """(el) => {
    if (el.isContentEditable) {
        const range = document.createRange();
        range.selectNodeContents(el);
        range.collapse(false);
        const selection = window.getSelection();
        if (selection) {
            selection.removeAllRanges();
            selection.addRange(range);
        }
    } else if (typeof el.setSelectionRange === 'function') {
        try {
            const len = typeof el.value === 'string' ? el.value.length : 0;
            el.setSelectionRange(len, len);
        } catch (_) {
            // Input types like email/number reject setSelectionRange.
        }
    }
}"""


def locator_for_ref(page: Any, ref: str) -> Any:
    """Resolve a snapshot ref to a Playwright locator."""
    get_by_ref = getattr(page, "get_by_ref", None)
    if callable(get_by_ref):
        return get_by_ref(ref)
    return page.locator(f"aria-ref={ref}")


def exception_message(exc: Exception) -> str:
    message = " ".join(str(exc).split())
    if not message:
        return type(exc).__name__
    if len(message) > EXCEPTION_MAX_CHARS:
        return message[: EXCEPTION_MAX_CHARS - 3] + "..."
    return message


async def read_snapshot(page: Any) -> tuple[str, str, str, str]:
    url = str(getattr(page, "url", "") or "")
    try:
        title = str(await page.title() or "")
    except Exception:  # noqa: BLE001 - title is best-effort
        title = ""
    mode = "aria"
    try:
        try:
            snapshot = await page.aria_snapshot(mode="ai", timeout=SNAPSHOT_TIMEOUT_MS)
        except TypeError:
            # Older Playwright releases may not accept the mode keyword.
            snapshot = await page.aria_snapshot()
    except Exception as exc:  # noqa: BLE001 - fall back to visible text
        try:
            snapshot = await page.inner_text("body", timeout=SNAPSHOT_TIMEOUT_MS)
        except Exception:  # noqa: BLE001
            raise RuntimeError(f"Could not read page snapshot: {exc}") from exc
        mode = "plain_text_fallback"
    return url, title, str(snapshot or ""), mode


def _line_indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def filter_snapshot(
    snapshot: str,
    *,
    interactive_only: bool = False,
    query: str | None = None,
) -> str:
    """Filter snapshot text by interactive elements and/or keyword query."""
    if not snapshot or (not interactive_only and not query):
        return snapshot
    lines = snapshot.splitlines()
    if interactive_only:
        kept: list[str] = []
        ref_indent: int | None = None
        for line in lines:
            indent = _line_indent(line)
            if ref_indent is not None and indent > ref_indent:
                # Keep metadata/options nested under an interactive element
                # (for example link /url and combobox option lines).
                kept.append(line)
                continue
            ref_indent = None
            if "[ref=" in line:
                kept.append(line)
                ref_indent = indent
            elif INTERACTIVE_LANDMARK_RE.match(line):
                kept.append(line)
        lines = kept
        if not lines:
            return "(no interactive elements or landmarks found)"
    if query:
        needle = query.lower()
        hits = [idx for idx, line in enumerate(lines) if needle in line.lower()]
        if not hits:
            return f'(no snapshot lines matched query "{query}")'
        selected: set[int] = set()
        for idx in hits:
            start = max(0, idx - 2)
            end = min(len(lines), idx + 3)
            selected.update(range(start, end))
        out: list[str] = []
        prev: int | None = None
        for idx in sorted(selected):
            if prev is not None and idx > prev + 1:
                out.append("...")
            out.append(lines[idx])
            prev = idx
        lines = out
    return "\n".join(lines)


def line_aware_end(text: str, offset: int, max_chars: int) -> int:
    """Prefer ending a snapshot slice at a newline within ``max_chars``."""
    total = len(text)
    end = min(offset + max_chars, total)
    if end >= total or end <= offset:
        return end
    boundary = text.rfind("\n", offset, end)
    if boundary > offset:
        return boundary + 1
    return end


def format_snapshot(
    url: str,
    title: str,
    snapshot: str,
    *,
    offset: int,
    max_chars: int,
    mode: str = "aria",
    interactive_only: bool = False,
    query: str | None = None,
    preview: bool = False,
) -> str:
    raw_total = len(snapshot)
    if preview and mode == "aria":
        interactive_only = True
    filtered = filter_snapshot(
        snapshot,
        interactive_only=interactive_only,
        query=query,
    )
    empty_marker = filtered.startswith(
        ("(no interactive elements", "(no snapshot lines matched")
    )
    total = 0 if empty_marker else len(filtered)
    if offset > total:
        raise ValueError(f"offset {offset} is beyond snapshot length {total}")
    end = 0 if empty_marker else line_aware_end(filtered, offset, max_chars)
    body = filtered if empty_marker and offset == 0 else filtered[offset:end]
    lines = [
        f"URL: {url or '(none)'}",
        f"Title: {title or '(untitled)'}",
    ]
    if mode != "aria":
        lines.append("Snapshot mode: plain_text_fallback (no element refs available)")
    if preview:
        if mode == "aria":
            lines.append("Preview: interactive elements/landmarks only")
    else:
        filter_parts: list[str] = []
        if interactive_only:
            filter_parts.append("interactive_only=true")
        if query:
            filter_parts.append(f'query="{query}"')
        if filter_parts:
            lines.append(f"Filter: {', '.join(filter_parts)}")
    counted = f"{offset}-{end} of {total}"
    if interactive_only or query:
        counted += " filtered"
        if raw_total != total:
            counted += f" ({raw_total} total)"
    lines.append(f"Snapshot characters: {counted}")
    if preview and mode == "aria":
        # ARIA previews are filtered to interactive elements, so the unseen
        # page text is not addressable by an offset. Point at snapshot even
        # when the preview happened to fit or found no interactive elements.
        lines.append("Call snapshot for full page text.")
    elif end < total:
        lines.append(f"Continue with offset={end} for more.")
    lines.append("")
    if not body:
        if total > 0:
            body = "(end of snapshot)"
        elif (url or "").strip().lower() == "about:blank":
            body = "(blank page — call navigate with an http(s) URL first)"
        else:
            body = "(no accessible text or interactive elements)"
    lines.append(body)
    return "\n".join(lines)


def with_ref_hint(exc: Exception, ref: str) -> RuntimeError:
    """Attach a concise snapshot-refresh hint when a ref interaction fails."""
    message = exception_message(exc)
    return RuntimeError(
        f"{message}\nTip: element [{ref}] may have changed or disappeared; "
        'call browser(action="snapshot") to refresh element refs.'
    )


async def page_status(page: Any) -> str:
    url = str(getattr(page, "url", "") or "")
    try:
        title = str(await page.title() or "")
    except Exception:  # noqa: BLE001
        title = ""
    lines = [f"URL: {url or '(none)'}"]
    if title:
        lines.append(f"Title: {title}")
    return "\n".join(lines)
