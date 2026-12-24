"""Presentation helpers for ``browser`` tool calls in the desktop transcript.

Pure display formatting only: browser action validation and execution belong
to the core browser package. These helpers keep tool cards readable for both
Browser Use conversations and older restored transcripts.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = [
    "browser_action_label",
    "browser_action_summary",
    "browser_action_target",
]

_PLAIN_TARGET_ACTIONS = frozenset(
    {"back", "forward", "reload", "tabs_list", "close_browser", "snapshot"}
)


def _truncate(text: str, limit: int) -> str:
    cleaned = " ".join(text.split())
    return cleaned if len(cleaned) <= limit else f"{cleaned[: limit - 1]}…"


def browser_action_label(action: str) -> str:
    """Human-readable action label used by card titles."""
    return action.replace("_", " ")


def browser_action_summary(args: Mapping[str, Any]) -> str:
    """Short human summary for one browser tool call's arguments."""
    action = args.get("action")
    if not isinstance(action, str) or not action:
        return ""
    if action == "navigate":
        url = _truncate(str(args.get("url") or ""), 64)
        return f"{url} · new tab" if args.get("new_tab") else url
    if action in ("back", "forward", "reload"):
        return action
    if action == "tabs_list":
        return "list"
    if action == "tabs_new":
        url = args.get("url")
        return f"new · {_truncate(str(url), 48)}" if url else "new"
    if action in ("tabs_select", "tabs_close"):
        index = args.get("index")
        verb = "select" if action == "tabs_select" else "close"
        return f"{verb} #{index}" if index is not None else verb
    if action == "close_browser":
        return "close browser"
    if action == "snapshot":
        offset = args.get("offset")
        has_offset = isinstance(offset, int) and offset > 0
        full_text = args.get("interactive_only") is False
        label = "full page" if full_text else "interactive elements"
        return f"{label} from char {offset}" if has_offset else label
    if action == "scroll":
        ref = args.get("ref")
        if ref:
            return f"to {ref}"
        return f"{args.get('direction', 'down')} {args.get('amount', 1)}"
    if action == "wait":
        text = args.get("text")
        ref = args.get("ref")
        if text:
            return f"text {_truncate(str(text), 40)}"
        if ref:
            return f"ref {ref}"
        return f"{args.get('timeout_ms', 5000)}ms"
    if action == "click":
        ref = str(args.get("ref") or "")
        return f"{ref} · double" if args.get("double") else ref
    if action == "type":
        ref = str(args.get("ref") or "")
        text = str(args.get("text") or "")
        return f"{ref} · {_truncate(text, 48)}" if text else ref
    if action == "press":
        return str(args.get("key") or "")
    if action == "hover":
        return str(args.get("ref") or "")
    if action == "select":
        ref = str(args.get("ref") or "")
        raw_values = args.get("values")
        if isinstance(raw_values, list):
            label = ", ".join(str(value) for value in raw_values)
        else:
            label = str(args.get("value") or "")
        return f"{ref} · {_truncate(label, 40)}" if label else ref
    return action


def browser_action_target(args: Mapping[str, Any]) -> str:
    """Compact running-tool target for one browser tool call."""
    action = args.get("action")
    if not isinstance(action, str) or not action:
        return ""
    label = browser_action_label(action)
    if action in _PLAIN_TARGET_ACTIONS:
        return _truncate(label, 38)
    summary = browser_action_summary(args)
    if summary:
        action_tail = action.rsplit("_", 1)[-1]
        first, _, _rest = summary.partition(" ")
        if "_" in action and label.endswith(action_tail) and first == action_tail:
            rest = summary[len(action_tail):].lstrip(" ·")
            combined = f"{label} · {rest}" if rest else label
            return _truncate(combined, 38)
        if summary != action and summary != label:
            return _truncate(f"{label} · {summary}", 38)
    return _truncate(summary or label, 38)
