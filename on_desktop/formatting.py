"""Pure formatting helpers shared by desktop widgets and tests."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from .state.ui_state import ActivitySnapshot


def preview(text: str, limit: int) -> str:
    """Trim a tool result for the collapsed card."""
    text = text.rstrip()
    if limit <= 0 or len(text) <= limit:
        return text
    hidden = len(text) - limit
    return f"{text[:limit]} … ({len(text)} chars total, {hidden} hidden)"


def format_args(args: dict[str, Any]) -> str:
    """One-line argument summary for a tool card header."""
    parts = []
    for key, value in args.items():
        text = str(value).replace("\n", "\\n")
        if len(text) > 60:
            text = text[:57] + "..."
        parts.append(f'{key}="{text}"')
    return " ".join(parts)


def _short_path(path: str, limit: int = 54) -> str:
    """Keep only the tail of a long path so a header stays one line."""
    if len(path) <= limit:
        return path
    parts = Path(path).parts
    if len(parts) <= 2:
        return f"…{path[-(limit - 1):]}"
    return f"…/{Path(*parts[-3:])}"


def truncate(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _line_count(text: str) -> int:
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def tool_summary(name: str, args: dict[str, Any]) -> str:
    """Tool-aware one-line summary for a tool card header."""
    if name == "mcp_call":
        server = str(args.get("server") or "")
        tool = str(args.get("tool") or "")
        label = f"{server} / {tool}" if server and tool else server or tool
        raw_args = args.get("arguments")
        formatted = format_args(raw_args) if isinstance(raw_args, dict) and raw_args else ""
        return f"{label} · {formatted}" if (label and formatted) else label or format_args(args)
    if name == "mcp_list":
        parts = [
            f"{k}={args[k]}"
            for k in ("server", "tool", "query")
            if args.get(k)
        ]
        return " · ".join(parts) if parts else "all servers"
    path = args.get("path")
    path_text = _short_path(str(path)) if path else ""
    if name in ("read", "list"):
        offset = args.get("offset")
        if isinstance(offset, int) and offset > 1:
            return f"{path_text} · from line {offset}"
        return path_text or "."
    if name == "write":
        lines = _line_count(str(args.get("content") or ""))
        return f"{path_text} · {lines} line{'s' if lines != 1 else ''}"
    if name == "edit":
        removed = _line_count(str(args.get("oldString") or ""))
        added = _line_count(str(args.get("newString") or ""))
        return f"{path_text} · −{removed} +{added}"
    if name in ("glob", "grep"):
        pattern = truncate(str(args.get("pattern") or ""), 42)
        return f'"{pattern}" · {path_text}'
    if name == "shell":
        return truncate(str(args.get("command") or ""), 72)
    if name == "skill":
        bundled = args.get("file")
        skill_name = str(args.get("name") or "")
        return f"{skill_name} · {bundled}" if bundled else skill_name
    if name == "subagent":
        return truncate(str(args.get("description") or "Delegated task"), 60)
    if name == "ask_user":
        return truncate(str(args.get("question") or "Question"), 72)
    if name == "todo":
        raw = args.get("todos")
        if isinstance(raw, list):
            total = len(raw)
            if total == 0:
                return "clear list"
            completed = sum(
                1
                for item in raw
                if isinstance(item, dict)
                and item.get("status") == "completed"
            )
            active = next(
                (
                    str(item.get("content") or "")
                    for item in raw
                    if isinstance(item, dict)
                    and item.get("status") == "in_progress"
                ),
                "",
            )
            label = (
                f"{total} item{'s' if total != 1 else ''} · "
                f"{completed}/{total} completed"
            )
            return f"{label} · {truncate(active, 36)}" if active else label
        parts: list[str] = []
        updates = args.get("updates")
        if isinstance(updates, list) and updates:
            completed = sum(
                1
                for item in updates
                if isinstance(item, dict)
                and item.get("status") == "completed"
            )
            label = (
                f"update {len(updates)} "
                f"item{'s' if len(updates) != 1 else ''}"
            )
            if completed:
                label += f" · {completed} completed"
            parts.append(label)
        added = args.get("add")
        if isinstance(added, list) and added:
            parts.append(f"add {len(added)}")
        removed = args.get("remove")
        if isinstance(removed, list) and removed:
            parts.append(f"remove {len(removed)}")
        return " · ".join(parts) if parts else format_args(args)
    return format_args(args)


def format_elapsed(seconds: int | float | None) -> str:
    """MM:SS clock for a running activity."""
    total = max(0, int(seconds or 0))
    minutes, rest = divmod(total, 60)
    return f"{minutes:02d}:{rest:02d}"


def format_age(timestamp: float, now: float | None = None) -> str:
    """Relative last-activity label for a conversation row."""
    if not timestamp:
        return ""
    delta = max(0, int((time.time() if now is None else now) - timestamp))
    if delta < 45:
        return "now"
    if delta < 3600:
        return f"{delta // 60}m ago"
    if delta < 86_400:
        return f"{delta // 3600}h ago"
    return f"{delta // 86_400}d ago"


def compact_tokens(value: int) -> str:
    """Keep status counts short: 1,938 -> 1.9K, 1,000,000 -> 1M."""
    for threshold, suffix in (
        (1_000_000_000, "B"),
        (1_000_000, "M"),
        (1_000, "K"),
    ):
        if value >= threshold:
            scaled = f"{value / threshold:.1f}".rstrip("0").rstrip(".")
            return f"{scaled}{suffix}"
    return f"{value:,}"


def format_tool_args(args: dict[str, Any]) -> str:
    """Readable full arguments for the approval dialog."""
    try:
        return json.dumps(args, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return repr(args)


# Partial JSON path extraction while a tool call's arguments still stream in.
_PARTIAL_PATH_RE = re.compile(r'"path"\s*:\s*"((?:[^"\\]|\\.)*)"')


def partial_tool_path(raw_args: str) -> str:
    """Best-effort short ``path`` from in-flight JSON tool arguments."""
    match = _PARTIAL_PATH_RE.search(raw_args)
    if match is None:
        return ""
    raw = match.group(1)
    try:
        value = json.loads(f'"{raw}"')
    except ValueError:
        value = raw
    return _short_path(str(value), 34)


def tool_target(name: str, args: dict[str, Any]) -> str:
    """Short human target for a running tool (path, command, task)."""
    if name == "subagent":
        return truncate(str(args.get("description") or "Delegated task"), 34)
    if name == "shell":
        return truncate(str(args.get("command") or ""), 34)
    if name in ("glob", "grep"):
        pattern = str(args.get("pattern") or "")
        path = args.get("path")
        path_text = _short_path(str(path), 30) if path else ""
        return truncate(f"{pattern} · {path_text}" if path_text else pattern, 34)
    if name == "skill":
        return str(args.get("name") or "")
    path = args.get("path")
    return _short_path(str(path), 34) if path else ""


def format_bytes(count: int) -> str:
    """Compact byte size: ``820 B``, ``1.2 KB``, ``3.4 MB``."""
    size = max(0, int(count))
    if size < 1024:
        return f"{size} B"
    kb = size / 1024
    if kb < 100:
        return f"{kb:.1f} KB"
    if kb < 1024:
        return f"{kb:.0f} KB"
    return f"{kb / 1024:.1f} MB"


def activity_headline(activity: ActivitySnapshot) -> tuple[str, str]:
    """Short ``(label, detail)`` pair for the live work indicator."""
    if activity.waiting:
        if activity.phase == "Waiting for your answer":
            return "Waiting for your answer", ""
        if activity.phase.endswith("requires confirmation"):
            return (
                "Waiting for approval",
                activity.phase.removesuffix(" requires confirmation"),
            )
        return "Waiting for approval", ""
    if activity.stream_tool:
        tool = activity.stream_tool
        path = activity.stream_path
        if tool == "write":
            label = f"Writing {path or 'file'}"
        elif tool == "edit":
            label = f"Editing {path or 'file'}"
        else:
            label = f"Preparing {tool}" + (f" {path}" if path else "")
        detail = (
            format_bytes(activity.stream_chars)
            if tool in ("write", "edit") and activity.stream_chars
            else ""
        )
        return label, detail
    if len(activity.running_tools) > 1:
        return f"Running {len(activity.running_tools)} tools", ""
    if activity.running_tools:
        return f"Running {activity.running_tools[0]}", activity.running_detail
    return activity.phase or "Working", ""


TITLE_MAX_CHARS = 52


def title_from_text(text: str) -> str:
    """The one tab-title rule: flattened to a single line, bounded length."""
    return text.replace("\n", " ")[:TITLE_MAX_CHARS]


def format_workspace(workspace: Path | str) -> str:
    """Workspace path with the home directory shortened to ``~``."""
    try:
        return str(workspace).replace(str(Path.home()), "~")
    except (OSError, ValueError):
        return str(workspace)
