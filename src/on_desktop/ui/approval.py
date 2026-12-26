"""Approval dialog content: raw arguments plus a side-by-side file diff.

No synthesized preview replaces the model's data: the exact JSON arguments are
shown directly. For write/edit/multi_edit, a two-column diff (current vs after)
makes the actual change readable without prefixes or a unified-diff hunk format.
"""

from __future__ import annotations

import difflib
from pathlib import Path

import flet as ft

from ..formatting import format_tool_args, format_workspace
from .theme import MONO_FONT, Palette, mono_style
from .widgets import tag

_DIALOG_WIDTH = 760
_DIALOG_HEIGHT = 440
_MAX_PREVIEW_BYTES = 1_000_000
_DIFF_ROW_LIMIT = 80


def approval_title(name: str) -> str:
    if name == "mcp_call":
        return "Allow MCP tool?"
    if name == "memory_write":
        return "Change long-term memory?"
    return {
        "shell": "Run this command?",
        "write": "Write this file?",
        "edit": "Edit this file?",
        "multi_edit": "Apply multiple edits to this file?",
    }.get(name, "Allow this action?")


def _icon(name: str) -> ft.IconData:
    if name == "mcp_call":
        return ft.Icons.HUB_ROUNDED
    if name == "memory_write":
        return ft.Icons.PSYCHOLOGY_ALT_OUTLINED
    if name == "shell":
        return ft.Icons.TERMINAL_ROUNDED
    if name in ("write", "edit", "multi_edit"):
        return ft.Icons.EDIT_NOTE_ROUNDED
    return ft.Icons.BUILD_ROUNDED


def _description(name: str, args: dict[str, object]) -> str:
    if name == "mcp_call":
        server = str(args.get("server") or "unknown")
        tool = str(args.get("tool") or "unknown")
        return f"Calls '{tool}' on external MCP server '{server}'."
    if name == "memory_write":
        action = str(args.get("action") or "").strip().lower()
        if action == "create":
            return "Saves a new long-term memory for future conversations."
        if action == "update":
            return "Updates an existing long-term memory."
        if action == "delete":
            return "Deletes a long-term memory permanently."
        return "Changes the user's long-term memories."
    if name == "shell":
        return "Runs a command in the local shell."
    if name == "write":
        return "Writes a file on disk."
    if name == "edit":
        return "Applies an edit to a file on disk."
    if name == "multi_edit":
        raw_edits = args.get("edits")
        count = len(raw_edits) if isinstance(raw_edits, list) else 0
        return f"Applies {count} edit{'s' if count != 1 else ''} to a file on disk."
    return f"Uses the {name} tool."


def _resolve(value: object, workspace: Path) -> Path | None:
    try:
        path = Path(str(value)).expanduser()
        if not path.is_absolute():
            path = workspace / path
        return path.resolve()
    except (OSError, ValueError):
        return None


def _outside_paths(name: str, args: dict[str, object], workspace: Path) -> list[Path]:
    keys = (
        ("workdir",)
        if name == "shell"
        else ("path",)
        if name in ("read", "write", "edit", "multi_edit", "glob", "grep")
        else ()
    )
    workspace = workspace.resolve()
    outside: list[Path] = []
    for key in keys:
        value = args.get(key)
        if not value:
            continue
        path = _resolve(value, workspace)
        if path is not None and not path.is_relative_to(workspace):
            if path not in outside:
                outside.append(path)
    return outside


def _normalize_newlines(text: str) -> str:
    # Mirrors the edit tool's matching behavior.
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _read_text(path: Path | None) -> str | None:
    """Read the current file for a diff preview; None when unavailable."""
    if path is None:
        return None
    try:
        if not path.is_file() or path.stat().st_size > _MAX_PREVIEW_BYTES:
            return None
        return _normalize_newlines(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


def _warning(text: str, color: str, palette: Palette) -> ft.Container:
    return ft.Container(
        content=ft.Row(
            [
                ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=16, color=color),
                ft.Text(
                    text,
                    size=palette.fs(11.5),
                    color=palette.text,
                    style=ft.TextStyle(height=1.48),
                    expand=True,
                ),
            ],
            spacing=9,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        bgcolor=ft.Colors.with_opacity(0.09, color),
        border=ft.Border.only(left=ft.BorderSide(3, color)),
        border_radius=ft.BorderRadius.only(top_right=7, bottom_right=7),
        padding=ft.Padding.symmetric(horizontal=12, vertical=9),
    )


def _label(text: str, palette: Palette) -> ft.Text:
    return ft.Text(
        text.upper(),
        size=palette.fs(10),
        weight=ft.FontWeight.W_600,
        color=palette.text_tertiary,
        style=ft.TextStyle(letter_spacing=0.9),
    )


def _section(label: str, control: ft.Control, palette: Palette) -> ft.Column:
    return ft.Column(
        [_label(label, palette), control],
        spacing=6,
        tight=True,
    )


def _mono(
    text: str,
    palette: Palette,
    *,
    color: str | None = None,
) -> ft.Text:
    return ft.Text(
        text,
        size=palette.fs(11),
        color=color or palette.text_secondary,
        font_family=MONO_FONT,
        style=mono_style(
            palette,
            size=11,
            color=color or palette.text_secondary,
            height=1.48,
        ),
        selectable=True,
    )


def _code_block(text: str, palette: Palette) -> ft.Container:
    # One Text control, not one per line: a large raw JSON payload should not
    # create thousands of controls in the dialog tree.
    return ft.Container(
        content=ft.Text(
            text,
            size=palette.fs(11),
            color=palette.text_secondary,
            font_family=MONO_FONT,
            style=mono_style(palette, size=11, color=palette.text_secondary, height=1.48),
            selectable=True,
        ),
        bgcolor=palette.code_bg,
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=13, vertical=10),
    )


def _side_cell(
    text: str | None,
    tint: str | None,
    palette: Palette,
    *,
    color: str | None = None,
) -> ft.Container:
    return ft.Container(
        content=ft.Text(
            text if text is not None else "",
            size=palette.fs(11),
            color=color or palette.text_secondary,
            font_family=MONO_FONT,
            style=mono_style(
                palette,
                size=11,
                color=color or palette.text_secondary,
                height=1.42,
            ),
            selectable=True,
        ),
        bgcolor=ft.Colors.with_opacity(0.11, tint) if tint else None,
        border=(ft.Border.only(left=ft.BorderSide(2, tint)) if tint else None),
        border_radius=4,
        padding=ft.Padding.symmetric(horizontal=7, vertical=3),
        expand=True,
    )


def _side_row(
    left: str | None,
    right: str | None,
    palette: Palette,
    *,
    left_tint: str | None = None,
    right_tint: str | None = None,
) -> ft.Row:
    return ft.Row(
        [
            _side_cell(
                left,
                left_tint,
                palette,
                color=palette.red if left_tint else None,
            ),
            _side_cell(
                right,
                right_tint,
                palette,
                color=palette.green if right_tint else None,
            ),
        ],
        spacing=6,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )


def _side_by_side(
    old_text: str,
    new_text: str,
    palette: Palette,
    *,
    left_label: str,
    right_label: str,
) -> ft.Control:
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    rows: list[ft.Control] = []
    hidden = 0

    def add(
        left: str | None,
        right: str | None,
        left_tint: str | None,
        right_tint: str | None,
    ) -> None:
        nonlocal hidden
        if len(rows) >= _DIFF_ROW_LIMIT:
            hidden += 1
            return
        rows.append(
            _side_row(
                left,
                right,
                palette,
                left_tint=left_tint,
                right_tint=right_tint,
            )
        )

    matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
    groups = list(matcher.get_grouped_opcodes(3))
    for index, group in enumerate(groups):
        if index and rows:
            rows.append(ft.Divider(height=6, thickness=1, color=palette.border))
        for op, i1, i2, j1, j2 in group:
            if op == "equal":
                for left, right in zip(old_lines[i1:i2], new_lines[j1:j2]):
                    add(left, right, None, None)
            elif op == "replace":
                for offset in range(max(i2 - i1, j2 - j1)):
                    left = old_lines[i1 + offset] if i1 + offset < i2 else None
                    right = new_lines[j1 + offset] if j1 + offset < j2 else None
                    add(left, right, palette.red, palette.green)
            elif op == "delete":
                for line in old_lines[i1:i2]:
                    add(line, None, palette.red, None)
            elif op == "insert":
                for line in new_lines[j1:j2]:
                    add(None, line, None, palette.green)

    if hidden:
        rows.append(
            ft.Text(
                f"… {hidden} more diff rows",
                size=palette.fs(11),
                color=palette.text_tertiary,
                style=mono_style(palette, size=11, color=palette.text_tertiary),
            )
        )
    header = ft.Container(
        content=ft.Row(
            [
                ft.Container(
                    content=_label(left_label, palette),
                    expand=True,
                ),
                ft.Container(
                    content=_label(right_label, palette),
                    expand=True,
                ),
            ],
            spacing=8,
        ),
        bgcolor=palette.surface_raised,
        border=ft.Border.only(bottom=ft.BorderSide(1, palette.border)),
        padding=ft.Padding.symmetric(horizontal=12, vertical=7),
    )
    body_content: ft.Control = (
        ft.Column(rows, spacing=2, tight=True) if rows else _mono("(no changes)", palette)
    )
    return ft.Container(
        content=ft.Column(
            [
                header,
                ft.Container(
                    content=body_content,
                    padding=ft.Padding.all(10),
                ),
            ],
            spacing=0,
            tight=True,
        ),
        bgcolor=palette.code_bg,
        border_radius=8,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
    )


def _header(palette: Palette, name: str, args: dict[str, object]) -> ft.Container:
    tint = palette.yellow if name == "shell" else palette.accent
    tint_bg = ft.Colors.with_opacity(0.13, tint) if name == "shell" else palette.accent_soft
    return ft.Container(
        content=ft.Row(
            [
                ft.Container(
                    width=36,
                    height=36,
                    bgcolor=tint_bg,
                    border_radius=8,
                    alignment=ft.Alignment.CENTER,
                    content=ft.Icon(_icon(name), size=18, color=tint),
                ),
                ft.Column(
                    [
                        ft.Text(
                            _description(name, args),
                            size=palette.fs(12.5),
                            weight=ft.FontWeight.W_500,
                            color=palette.text,
                        ),
                        ft.Text(
                            f"{name} tool",
                            size=palette.fs(11),
                            font_family=MONO_FONT,
                            style=mono_style(palette, size=11, color=palette.text_tertiary),
                        ),
                    ],
                    spacing=2,
                    tight=True,
                    expand=True,
                ),
                tag(name, tint, tint_bg, palette=palette),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=palette.surface_raised,
        border_radius=9,
        padding=ft.Padding.all(12),
    )


def _write_diff(
    args: dict[str, object], workspace: Path, palette: Palette
) -> tuple[ft.Control, list[ft.Control]]:
    path = args.get("path")
    target = _resolve(path, workspace) if path else None
    exists = target is not None and target.exists()
    existing = _read_text(target)
    content = str(args.get("content") or "")
    warnings: list[ft.Control] = []
    if exists and existing is None:
        warnings.append(
            _warning(
                "The existing file could not be read; the diff shows an empty current side.",
                palette.yellow,
                palette,
            )
        )
        left_label = "Current (unreadable)"
        left_text = ""
    elif existing is not None:
        left_label = "Current file"
        left_text = existing
    else:
        left_label = "New file"
        left_text = ""
    diff = _side_by_side(
        left_text,
        content,
        palette,
        left_label=left_label,
        right_label="After write",
    )
    return diff, warnings


def _edit_diff(
    args: dict[str, object], workspace: Path, palette: Palette
) -> tuple[ft.Control, list[ft.Control]]:
    old = str(args.get("oldString") or "")
    new = str(args.get("newString") or "")
    old_norm = _normalize_newlines(old)
    new_norm = _normalize_newlines(new)
    path = args.get("path")
    target = _resolve(path, workspace) if path else None
    file_text = _read_text(target)
    replace_all = bool(args.get("replaceAll"))
    warnings: list[ft.Control] = []
    count = file_text.count(old_norm) if file_text is not None and old_norm else 0
    if path and file_text is None:
        warnings.append(
            _warning(
                "Could not read the target file; the diff shows the requested replacement only.",
                palette.yellow,
                palette,
            )
        )
        left_text, right_text = old_norm, new_norm
        left_label, right_label = "Requested text", "Replacement"
    elif count == 0:
        warnings.append(
            _warning(
                "The requested text was not found in the current file; "
                "it may have changed since the model read it.",
                palette.yellow,
                palette,
            )
        )
        left_text, right_text = old_norm, new_norm
        left_label, right_label = "Requested text", "Replacement"
    elif count > 1 and not replace_all:
        warnings.append(
            _warning(
                f"The requested text appears {count} times; the edit requires a unique match.",
                palette.yellow,
                palette,
            )
        )
        left_text, right_text = old_norm, new_norm
        left_label, right_label = "Requested text", "Replacement"
    else:
        left_text = file_text
        right_text = (
            file_text.replace(old_norm, new_norm)
            if replace_all
            else file_text.replace(old_norm, new_norm, 1)
        )
        left_label, right_label = "Current file", "After edit"
    diff = _side_by_side(
        left_text,
        right_text,
        palette,
        left_label=left_label,
        right_label=right_label,
    )
    return diff, warnings


def _requested_multi_edit_text(edits: list[object]) -> tuple[str, str]:
    """Joined old/new text fallback when the current file is unavailable."""
    removed: list[str] = []
    added: list[str] = []
    for raw in edits:
        if not isinstance(raw, dict):
            continue
        removed.append(_normalize_newlines(str(raw.get("oldString") or "")))
        added.append(_normalize_newlines(str(raw.get("newString") or "")))
    return "\n\n".join(removed), "\n\n".join(added)


def _apply_multi_edit_preview(
    file_text: str,
    edits: list[object],
) -> tuple[str | None, str | None]:
    """Mirror the multi_edit tool over text; return (after, first_error)."""
    text = file_text
    for index, raw in enumerate(edits):
        label = f"Edit {index + 1}"
        if not isinstance(raw, dict):
            return None, f"{label} is not an object."
        old_raw = raw.get("oldString")
        new_raw = raw.get("newString")
        replace_all = raw.get("replaceAll", False)
        if not isinstance(old_raw, str) or not isinstance(new_raw, str):
            return None, f"{label} has a non-string oldString or newString."
        if not isinstance(replace_all, bool):
            return None, f"{label} has a non-boolean replaceAll."
        old = _normalize_newlines(old_raw)
        new = _normalize_newlines(new_raw)
        if old == "":
            return None, f"{label} has an empty oldString."
        if old == new:
            return None, f"{label} makes no change (oldString equals newString)."
        count = text.count(old)
        if count == 0:
            return None, f"{label}: the requested text was not found in the current file."
        if count > 1 and not replace_all:
            return (
                None,
                f"{label}: the requested text appears {count} times; "
                "the edit requires a unique match.",
            )
        text = text.replace(old, new) if replace_all else text.replace(old, new, 1)
    return text, None


def _multi_edit_diff(
    args: dict[str, object], workspace: Path, palette: Palette
) -> tuple[ft.Control, list[ft.Control]]:
    raw_edits = args.get("edits")
    edits = raw_edits if isinstance(raw_edits, list) else []
    path = args.get("path")
    target = _resolve(path, workspace) if path else None
    file_text = _read_text(target)
    warnings: list[ft.Control] = []

    if not edits:
        warnings.append(_warning("No edits were supplied.", palette.yellow, palette))
        return _mono("(no edits)", palette), warnings
    if file_text is None:
        warnings.append(
            _warning(
                "Could not read the target file; the diff shows the requested replacements only.",
                palette.yellow,
                palette,
            )
        )
        left_text, right_text = _requested_multi_edit_text(edits)
        left_label, right_label = "Requested text", "Replacements"
    else:
        after, error = _apply_multi_edit_preview(file_text or "", edits)
        if error is not None or after is None:
            warnings.append(
                _warning(
                    f"This call will fail: {error or 'an edit could not be applied'}.",
                    palette.yellow,
                    palette,
                )
            )
            left_text, right_text = _requested_multi_edit_text(edits)
            left_label, right_label = "Requested text", "Replacements"
        else:
            left_text = file_text or ""
            right_text = after
            count = len(edits)
            left_label = "Current file"
            right_label = f"After {count} edit{'s' if count != 1 else ''}"
    diff = _side_by_side(
        left_text,
        right_text,
        palette,
        left_label=left_label,
        right_label=right_label,
    )
    return diff, warnings


def approval_content(
    palette: Palette,
    name: str,
    args: dict[str, object],
    workspace: Path,
) -> ft.Control:
    sections: list[ft.Control] = [_header(palette, name, args)]

    for path in _outside_paths(name, args, workspace):
        sections.append(
            _warning(
                f"Targets a path outside the workspace: {format_workspace(path)}",
                palette.yellow,
                palette,
            )
        )
    if name == "mcp_call":
        sections.append(
            _warning(
                "Runs on an external MCP server outside the local workspace.",
                palette.yellow,
                palette,
            )
        )
    if name == "shell":
        sections.append(
            _warning(
                "Runs directly in the local shell; this command can access "
                "files outside the workspace.",
                palette.red,
                palette,
            )
        )
    if name == "write":
        diff, warnings = _write_diff(args, workspace, palette)
        sections.extend(warnings)
        sections.append(
            _section("Raw arguments", _code_block(format_tool_args(args), palette), palette)
        )
        sections.append(_section("Diff", diff, palette))
    elif name in ("edit", "multi_edit"):
        if name == "edit":
            diff, warnings = _edit_diff(args, workspace, palette)
        else:
            diff, warnings = _multi_edit_diff(args, workspace, palette)
        sections.extend(warnings)
        sections.append(
            _section("Raw arguments", _code_block(format_tool_args(args), palette), palette)
        )
        sections.append(_section("Diff", diff, palette))
    else:
        sections.append(
            _section("Raw arguments", _code_block(format_tool_args(args), palette), palette)
        )

    return ft.Container(
        width=_DIALOG_WIDTH,
        height=_DIALOG_HEIGHT,
        content=ft.Column(
            sections,
            spacing=14,
            tight=True,
            scroll=ft.ScrollMode.AUTO,
        ),
    )
