"""Transcript widgets: pure functions of (state, palette).

There is no manual ``page.update`` and no ``apply_palette`` registry: a palette
change is just a prop change that re-renders the tree. Streaming text renders
as plain Text, finalized answers as Markdown.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import flet as ft

from ..formatting import (
    activity_headline,
    format_elapsed,
    format_tool_args,
    preview,
    tool_summary,
)
from ..state.transcript import (
    AssistantItem,
    Item,
    NoteItem,
    Segment,
    ToolCall,
    ToolGroup,
    UserItem,
)
from ..state.ui_state import ActivitySnapshot
from .checklist_panel import ChecklistPanel
from .dialogs import build_tool_detail_dialog
from .sidebar import _hover_on, _use_hover
from .tasks_panel import TasksPanel
from .theme import (
    DEFAULT_CONTENT_WIDTH,
    HOVER_ANIM,
    MONO_FALLBACK,
    MONO_FONT,
    RADIUS_CARD,
    RADIUS_CONTROL,
    UI_FONT_FALLBACK,
    Palette,
    mono_style,
)
from .widgets import BRAND_TAGLINE, brand_mark

# Transcript rhythm: turns breathe. A tool run lives inside the merged
# assistant block, so it needs no transcript gap of its own.
GAP_TURN = 28


def _tool_visual(name: str, palette: Palette) -> tuple[ft.IconData, str, str]:
    """Return ``(icon, fg, bg)`` tuned to each tool category (pure flat)."""
    if name == "shell":
        return (
            ft.Icons.TERMINAL_ROUNDED,
            palette.yellow,
            ft.Colors.with_opacity(0.13, palette.yellow),
        )
    if name in ("write", "edit", "multi_edit"):
        return (
            ft.Icons.EDIT_NOTE_ROUNDED,
            palette.accent,
            palette.accent_soft,
        )
    if name in ("read", "list"):
        return (
            ft.Icons.DESCRIPTION_OUTLINED,
            palette.text_secondary,
            palette.surface_hover if not palette.is_dark else palette.surface_raised,
        )
    if name in ("glob", "grep"):
        return (
            ft.Icons.SEARCH_ROUNDED,
            palette.text_secondary,
            palette.surface_hover if not palette.is_dark else palette.surface_raised,
        )
    if name in ("web_search", "web_fetch"):
        return (
            ft.Icons.PUBLIC_ROUNDED,
            palette.accent,
            palette.accent_soft,
        )
    if name in ("mcp_list", "mcp_call"):
        return (
            ft.Icons.HUB_ROUNDED,
            palette.accent,
            palette.accent_soft,
        )
    if name == "skill":
        return (
            ft.Icons.AUTO_AWESOME_ROUNDED,
            palette.accent,
            palette.accent_soft,
        )
    if name == "subagent":
        return (
            ft.Icons.ACCOUNT_TREE_ROUNDED,
            palette.accent,
            palette.accent_soft,
        )
    if name == "checklist":
        return (
            ft.Icons.CHECKLIST_ROUNDED,
            palette.accent,
            palette.accent_soft,
        )
    return (
        ft.Icons.BUILD_ROUNDED,
        palette.text_secondary,
        palette.surface_hover if not palette.is_dark else palette.surface_raised,
    )


def _markdown_control(text: str, palette: Palette) -> ft.Markdown:
    """Render one answer body as crisp flat editorial Markdown."""
    style = ft.MarkdownStyleSheet(
        p_text_style=ft.TextStyle(
            font_family_fallback=UI_FONT_FALLBACK,
            color=palette.text,
            size=palette.fs(14),
            height=1.65,
        ),
        h1_text_style=ft.TextStyle(
            font_family_fallback=UI_FONT_FALLBACK,
            color=palette.text,
            size=palette.fs(21),
            weight=ft.FontWeight.W_700,
            letter_spacing=-0.45,
            height=1.3,
        ),
        h1_padding=ft.Padding.only(top=12, bottom=4),
        h2_text_style=ft.TextStyle(
            font_family_fallback=UI_FONT_FALLBACK,
            color=palette.text,
            size=palette.fs(17.5),
            weight=ft.FontWeight.W_600,
            letter_spacing=-0.25,
            height=1.35,
        ),
        h2_padding=ft.Padding.only(top=10, bottom=4),
        h3_text_style=ft.TextStyle(
            font_family_fallback=UI_FONT_FALLBACK,
            color=palette.text,
            size=palette.fs(15),
            weight=ft.FontWeight.W_600,
            letter_spacing=-0.1,
            height=1.4,
        ),
        h3_padding=ft.Padding.only(top=8, bottom=2),
        strong_text_style=ft.TextStyle(
            font_family_fallback=UI_FONT_FALLBACK,
            color=palette.text,
            weight=ft.FontWeight.W_600,
        ),
        em_text_style=ft.TextStyle(italic=True),
        a_text_style=ft.TextStyle(
            color=palette.accent,
            decoration=ft.TextDecoration.UNDERLINE,
            decoration_color=ft.Colors.with_opacity(0.45, palette.accent),
        ),
        list_bullet_text_style=ft.TextStyle(
            color=palette.text_tertiary,
            size=palette.fs(14),
        ),
        block_spacing=12,
        code_text_style=ft.TextStyle(
            color=palette.text,
            bgcolor=palette.code_bg,
            font_family=MONO_FONT,
            font_family_fallback=MONO_FALLBACK,
            size=palette.fs(12.5),
        ),
        codeblock_decoration=ft.BoxDecoration(
            bgcolor=palette.code_bg,
            border_radius=ft.BorderRadius.all(8),
        ),
        codeblock_padding=14,
        blockquote_text_style=ft.TextStyle(
            font_family_fallback=UI_FONT_FALLBACK,
            color=palette.text_secondary,
            size=palette.fs(13.5),
            height=1.58,
        ),
        blockquote_padding=ft.Padding.only(left=14, right=14, top=8, bottom=8),
        blockquote_decoration=ft.BoxDecoration(
            bgcolor=palette.code_bg,
            border=ft.Border.only(left=ft.BorderSide(2.5, palette.accent)),
            border_radius=ft.BorderRadius.only(top_right=6, bottom_right=6),
        ),
        horizontal_rule_decoration=ft.BoxDecoration(
            border=ft.Border.only(top=ft.BorderSide(1, palette.border)),
        ),
        table_head_text_style=ft.TextStyle(
            font_family_fallback=UI_FONT_FALLBACK,
            color=palette.text,
            size=palette.fs(12.5),
            weight=ft.FontWeight.W_600,
        ),
        table_body_text_style=ft.TextStyle(
            font_family_fallback=UI_FONT_FALLBACK,
            color=palette.text,
            size=palette.fs(12.5),
        ),
        table_cells_decoration=ft.BoxDecoration(
            border=ft.Border.all(0.5, palette.border),
        ),
        table_cells_padding=ft.Padding.symmetric(horizontal=11, vertical=7),
    )
    return ft.Markdown(
        text,
        selectable=True,
        extension_set=ft.MarkdownExtensionSet.GITHUB_FLAVORED,
        code_theme=(
            ft.MarkdownCodeTheme.ATOM_ONE_DARK
            if palette.is_dark
            else ft.MarkdownCodeTheme.ATOM_ONE_LIGHT
        ),
        auto_follow_links=True,
        soft_line_break=True,
        fit_content=True,
        shrink_wrap=True,
        md_style_sheet=style,
    )


@ft.component
def ReasoningPane(text: str, palette: Palette):
    open_, set_open = ft.use_state(True)
    hovered, hover = _use_hover()
    return ft.Column(
        [
            ft.Container(
                content=ft.Row(
                    [
                        ft.Icon(
                            ft.Icons.PSYCHOLOGY_OUTLINED,
                            size=14,
                            color=(palette.accent if hovered else palette.text_tertiary),
                        ),
                        ft.Text(
                            "Reasoning",
                            size=palette.fs(11.5),
                            weight=ft.FontWeight.W_500,
                            color=(palette.text if hovered else palette.text_secondary),
                        ),
                        ft.Icon(
                            ft.Icons.EXPAND_LESS if open_ else ft.Icons.EXPAND_MORE,
                            size=15,
                            color=palette.text_tertiary,
                        ),
                    ],
                    spacing=5,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=palette.surface_hover if hovered else "transparent",
                on_hover=hover,
                on_click=lambda _e: set_open(not open_),
                padding=ft.Padding.symmetric(horizontal=6, vertical=3),
                border_radius=6,
                animate=HOVER_ANIM,
                ink=True,
            ),
            ft.Container(
                content=ft.Text(
                    text,
                    size=palette.fs(12.5),
                    color=palette.text_secondary,
                    italic=True,
                    style=ft.TextStyle(height=1.58, italic=True),
                    selectable=True,
                ),
                border=ft.Border.only(left=ft.BorderSide(2, palette.border_strong)),
                padding=ft.Padding.only(left=12, top=2, bottom=2),
                margin=ft.Margin.only(left=6),
                visible=open_,
            ),
        ],
        spacing=5,
        tight=True,
    )


@ft.component
def SegmentView(seg: Segment, palette: Palette, markdown: bool):
    controls: list[ft.Control] = []
    if seg.thinking.strip():
        # key is consumed by @ft.component, absent from the typed signature.
        controls.append(ReasoningPane(seg.thinking, palette, key=seg.id))  # pyright: ignore[reportCallIssue]
    if seg.answer.strip():
        # Streaming stays plain Text; only finalized answers pay for Markdown.
        body = (
            _markdown_control(seg.answer, palette)
            if seg.done and markdown
            else ft.Text(
                seg.answer,
                size=palette.fs(14),
                color=palette.text,
                style=ft.TextStyle(height=1.65),
                selectable=True,
            )
        )
        controls.append(body)
    return ft.Column(controls, spacing=10, tight=True)


def _tool_failed(output: str | None) -> bool:
    return output is not None and output.lstrip().startswith("Error:")


_DIFF_LINE_COUNT_CACHE: dict[int, tuple[str, int]] = {}


def _diff_line_count(text: str) -> int:
    """Count lines like ``str.splitlines()`` without building a list."""
    if not text:
        return 0
    key = id(text)
    cached = _DIFF_LINE_COUNT_CACHE.get(key)
    if cached is not None and cached[0] is text:
        return cached[1]
    breaks = text.count("\n") + text.count("\r") - text.count("\r\n")
    count = breaks + (0 if text.endswith(("\n", "\r")) else 1)
    if len(_DIFF_LINE_COUNT_CACHE) >= 8:
        _DIFF_LINE_COUNT_CACHE.clear()
    _DIFF_LINE_COUNT_CACHE[key] = (text, count)
    return count


def _diff_preview_text(text: str, sign: str, preview_chars: int) -> tuple[str, int]:
    """Return ``(shown, hidden_chars)`` without joining a huge file body.

    The collapsed card only shows the first ``preview_chars`` characters, so
    split/join at most a short prefix of the source instead of the whole file
    on every render (large write calls used to freeze transcript updates).
    """
    if not text:
        return "", 0
    line_count = _diff_line_count(text)
    sample = text[: preview_chars + 2]
    preview = "\n".join(
        f"{sign} {line}" if line else sign for line in sample.splitlines()
    )
    if len(sample) >= len(text):
        if len(preview) > preview_chars:
            return preview[:preview_chars].rstrip(), len(preview) - preview_chars
        return preview.rstrip(), 0
    # Approximate full length; only the hidden-char counter needs it and this
    # avoids rescanning a multi-megabyte body on every render.
    total_chars = len(text) + line_count * (len(sign) + 1) + max(0, line_count - 1)
    return preview[:preview_chars].rstrip(), max(0, total_chars - preview_chars)


def _diff_pane(
    label: str,
    text: str,
    sign: str,
    color: str,
    palette: Palette,
    *,
    preview_chars: int | None,
) -> ft.Container:
    """One side of a change: a char-capped preview, or the complete diff."""
    line_count = _diff_line_count(text)
    if not text:
        body: ft.Control = ft.Text("—", size=palette.fs(11), color=palette.text_tertiary)
        hidden_chars = 0
    else:
        if preview_chars is None:
            shown = "\n".join(
                f"{sign} {line}" if line else sign for line in text.splitlines()
            )
            hidden_chars = 0
        else:
            shown, hidden_chars = _diff_preview_text(text, sign, preview_chars)
        body = ft.Text(
            shown,
            size=palette.fs(11.5),
            color=color,
            font_family=MONO_FONT,
            style=mono_style(palette, size=11.5, color=color, height=1.48),
            selectable=True,
        )
    count = f"{line_count} line{'s' if line_count != 1 else ''}"
    empty = not text
    children: list[ft.Control] = [
        ft.Text(
            f"{label} · {count}" if text else f"{label} · none",
            size=palette.fs(10.5),
            weight=ft.FontWeight.W_600,
            color=palette.text_tertiary if empty else color,
            style=mono_style(
                palette,
                size=10.5,
                weight=ft.FontWeight.W_600,
                color=palette.text_tertiary if empty else color,
            ),
        ),
        body,
    ]
    if hidden_chars:
        children.append(
            ft.Text(
                f"… {hidden_chars} more chars · click card to view all",
                size=palette.fs(10.5),
                color=palette.text_tertiary,
                style=mono_style(palette, size=10.5, color=palette.text_tertiary),
            )
        )
    tint_alpha = 0.10 if palette.is_dark else 0.065
    return ft.Container(
        content=ft.Column(children, spacing=6, tight=True),
        bgcolor=(palette.code_bg if empty else ft.Colors.with_opacity(tint_alpha, color)),
        border_radius=7,
        padding=ft.Padding.symmetric(horizontal=11, vertical=8),
        expand=True,
    )


_MULTI_EDIT_CARD_LIMIT = 3


def _edit_pair_panes(
    removed: str,
    added: str,
    palette: Palette,
    preview_chars: int | None,
) -> list[ft.Control]:
    return [
        _diff_pane(
            "Removed",
            removed,
            "-",
            palette.red,
            palette,
            preview_chars=preview_chars,
        ),
        _diff_pane(
            "Added",
            added,
            "+",
            palette.green,
            palette,
            preview_chars=preview_chars,
        ),
    ]


def _multi_edit_preview(
    call: ToolCall,
    palette: Palette,
    preview_chars: int | None,
) -> ft.Control | None:
    raw_edits = call.args.get("edits")
    if not isinstance(raw_edits, list) or not raw_edits:
        return None
    blocks: list[ft.Control] = []
    for index, item in enumerate(raw_edits):
        if not isinstance(item, dict):
            continue
        removed = str(item.get("oldString") or "")
        added = str(item.get("newString") or "")
        if not removed and not added:
            continue
        row = ft.Row(
            _edit_pair_panes(removed, added, palette, preview_chars),
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        if len(raw_edits) > 1:
            label = ft.Text(
                f"Edit {index + 1}",
                size=palette.fs(10.5),
                weight=ft.FontWeight.W_600,
                color=palette.text_tertiary,
                font_family=MONO_FONT,
            )
            blocks.append(ft.Column([label, row], spacing=4, tight=True))
        else:
            blocks.append(row)
        if preview_chars is not None and len(blocks) >= _MULTI_EDIT_CARD_LIMIT:
            remaining = len(raw_edits) - index - 1
            if remaining > 0:
                blocks.append(
                    ft.Text(
                        f"… {remaining} more edit{'s' if remaining != 1 else ''} — open details",
                        size=palette.fs(11),
                        color=palette.text_tertiary,
                        style=mono_style(palette, size=11, color=palette.text_tertiary),
                    )
                )
            break
    if not blocks:
        return None
    return ft.Column(blocks, spacing=10, tight=True)


def _change_preview(
    call: ToolCall,
    palette: Palette,
    *,
    preview_chars: int | None,
    inset: bool = True,
) -> ft.Control | None:
    """Change preview for write/edit/multi_edit cards."""
    if call.name == "multi_edit":
        preview = _multi_edit_preview(call, palette, preview_chars)
        if preview is None:
            return None
        container = ft.Container(content=preview)
        if inset:
            container.margin = ft.Margin.only(left=34, top=2)
        return container
    if call.name == "write":
        removed = ""
        added = str(call.args.get("content") or "")
    elif call.name == "edit":
        removed = str(call.args.get("oldString") or "")
        added = str(call.args.get("newString") or "")
    else:
        return None
    if not removed and not added:
        return None
    if call.name == "edit":
        panes = _edit_pair_panes(removed, added, palette, preview_chars)
    else:
        # A write is all additions: one full-width pane reads better than an
        # empty Removed column and keeps the wider measure.
        panes = [
            _diff_pane(
                "Added",
                added,
                "+",
                palette.green,
                palette,
                preview_chars=preview_chars,
            )
        ]
    container = ft.Container(
        content=ft.Row(
            panes,
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
    )
    if inset:
        container.margin = ft.Margin.only(left=34, top=2)
    return container


def _tool_status(call: ToolCall, palette: Palette) -> ft.Row:
    """One status cluster per call: spinner, a check, or failure."""
    controls: list[ft.Control]
    if call.output is None:
        controls = [
            ft.ProgressRing(width=12, height=12, stroke_width=1.8, color=palette.accent),
            ft.Text(
                "Running",
                size=palette.fs(11),
                weight=ft.FontWeight.W_600,
                color=palette.accent,
            ),
        ]
    elif _tool_failed(call.output):
        controls = [
            ft.Icon(ft.Icons.ERROR_OUTLINE, size=14.5, color=palette.red),
            ft.Text(
                "Failed",
                size=palette.fs(11),
                weight=ft.FontWeight.W_600,
                color=palette.red,
            ),
        ]
    else:
        controls = [
            ft.Icon(
                ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED,
                size=15,
                color=palette.green,
            )
        ]
    return ft.Row(
        controls,
        spacing=4,
        tight=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def _detail_label(text: str, palette: Palette) -> ft.Text:
    return ft.Text(
        text,
        size=palette.fs(11),
        weight=ft.FontWeight.W_600,
        color=palette.text_tertiary,
    )


def _detail_block(
    text: str,
    palette: Palette,
    *,
    color: str | None = None,
) -> ft.Container:
    """Full code block used inside the dedicated tool-detail modal."""
    fg = color or palette.text_secondary
    return ft.Container(
        content=ft.Text(
            text,
            size=palette.fs(11),
            color=fg,
            font_family=MONO_FONT,
            style=mono_style(palette, size=11, color=fg, height=1.48),
            selectable=True,
        ),
        bgcolor=palette.code_bg,
        border=ft.Border.all(1, palette.border),
        border_radius=RADIUS_CONTROL,
        padding=ft.Padding.symmetric(horizontal=12, vertical=10),
    )


@ft.component
def ToolCallView(call: ToolCall, palette: Palette, preview_chars: int, divided: bool):
    hovered, hover = _use_hover()
    tool_icon, icon_fg, icon_bg = _tool_visual(call.name, palette)
    header: list[ft.Control] = [
        ft.Container(
            width=24,
            height=24,
            border_radius=6,
            bgcolor=icon_bg,
            alignment=ft.Alignment.CENTER,
            content=ft.Icon(tool_icon, size=13, color=icon_fg),
        )
    ]
    if call.name == "subagent":
        description = str(call.args.get("description") or "Delegated task")
        agent = str(call.args.get("agent") or "explore")
        header.extend(
            [
                ft.Text(
                    description,
                    size=palette.fs(12.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
                ft.Container(
                    content=ft.Text(
                        agent,
                        size=palette.fs(10.5),
                        weight=ft.FontWeight.W_600,
                        color=palette.accent,
                        style=mono_style(
                            palette,
                            size=10.5,
                            weight=ft.FontWeight.W_600,
                            color=palette.accent,
                        ),
                    ),
                    bgcolor=palette.accent_soft,
                    border_radius=5,
                    padding=ft.Padding.symmetric(horizontal=7, vertical=2),
                ),
            ]
        )
    else:
        header.extend(
            [
                ft.Text(
                    call.name,
                    size=palette.fs(12.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text,
                ),
                ft.Text(
                    tool_summary(call.name, call.args),
                    size=palette.fs(11.5),
                    color=palette.text_secondary,
                    font_family=MONO_FONT,
                    style=mono_style(palette, size=11.5, color=palette.text_secondary),
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
            ]
        )
    header.append(_tool_status(call, palette))
    header.append(
        ft.Icon(
            ft.Icons.OPEN_IN_FULL_ROUNDED,
            size=14,
            color=palette.accent if hovered else palette.text_tertiary,
        )
    )
    body: list[ft.Control] = [
        ft.Container(
            content=ft.Row(
                header,
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=ft.Colors.with_opacity(0.55, palette.surface_hover)
            if hovered
            else "transparent",
            on_hover=hover,
            on_click=lambda _e: _open_tool_detail(call, palette),
            padding=ft.Padding.symmetric(horizontal=4, vertical=3.5),
            border_radius=8,
            animate=HOVER_ANIM,
            ink=True,
            tooltip="View tool details",
        )
    ]
    change = _change_preview(call, palette, preview_chars=preview_chars)
    if change is not None:
        body.append(change)
    # A failure is the one result that matters while the card is closed: show
    # a short, char-truncated preview; the modal contains the complete result.
    if call.output is not None and _tool_failed(call.output):
        body.append(
            ft.Container(
                content=ft.Text(
                    preview(call.output, preview_chars),
                    size=palette.fs(11),
                    color=palette.red,
                    font_family=MONO_FONT,
                    style=mono_style(palette, size=11, color=palette.red, height=1.45),
                    selectable=True,
                    max_lines=4,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
                bgcolor=ft.Colors.with_opacity(0.09, palette.red),
                border_radius=7,
                padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                margin=ft.Margin.only(left=34, top=2),
            )
        )
    return ft.Container(
        content=ft.Column(body, spacing=8, tight=True),
        padding=ft.Padding.symmetric(horizontal=10, vertical=7),
        border=(
            ft.Border.only(top=ft.BorderSide(width=1, color=palette.border)) if divided else None
        ),
    )


def _group_mix(calls: list[ToolCall]) -> str:
    """First-seen tool mix for a collapsed run: ``read ×2 · grep · shell``."""
    counts: dict[str, int] = {}
    for call in calls:
        label = str(call.args.get("agent") or "agent") if call.name == "subagent" else call.name
        counts[label] = counts.get(label, 0) + 1
    return " · ".join(
        f"{label} ×{count}" if count > 1 else label for label, count in counts.items()
    )


def _tool_detail_title(call: ToolCall, palette: Palette) -> ft.Row:
    tool_icon, icon_fg, icon_bg = _tool_visual(call.name, palette)
    if call.name == "subagent":
        title = str(call.args.get("description") or "Delegated task")
        subtitle = f"{call.args.get('agent') or 'explore'} · delegated task"
    else:
        title = call.name
        subtitle = tool_summary(call.name, call.args)
    return ft.Row(
        [
            ft.Container(
                width=30,
                height=30,
                border_radius=8,
                bgcolor=icon_bg,
                alignment=ft.Alignment.CENTER,
                content=ft.Icon(tool_icon, size=16, color=icon_fg),
            ),
            ft.Column(
                [
                    ft.Text(
                        title,
                        size=palette.fs(16),
                        weight=ft.FontWeight.W_700,
                        color=palette.text,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        style=ft.TextStyle(letter_spacing=-0.2),
                    ),
                    ft.Text(
                        subtitle,
                        size=palette.fs(11.5),
                        color=palette.text_secondary,
                        font_family=MONO_FONT,
                        style=mono_style(
                            palette,
                            size=11.5,
                            color=palette.text_secondary,
                        ),
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                ],
                spacing=2,
                tight=True,
                expand=True,
            ),
            _tool_status(call, palette),
        ],
        spacing=10,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def _tool_detail_body(call: ToolCall, palette: Palette) -> ft.Column:
    controls: list[ft.Control] = []
    change = _change_preview(call, palette, preview_chars=None, inset=False)
    if change is not None:
        controls.append(_detail_label("Change", palette))
        controls.append(change)
    controls.append(_detail_label("Arguments", palette))
    controls.append(_detail_block(format_tool_args(call.args), palette))
    controls.append(_detail_label("Result", palette))
    if call.output is None:
        controls.append(
            ft.Row(
                [
                    ft.ProgressRing(
                        width=12,
                        height=12,
                        stroke_width=1.8,
                        color=palette.accent,
                    ),
                    ft.Text(
                        "Running",
                        size=palette.fs(11.5),
                        color=palette.accent,
                        weight=ft.FontWeight.W_600,
                    ),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        )
    else:
        controls.append(
            _detail_block(
                call.output,
                palette,
                color=palette.red if _tool_failed(call.output) else None,
            )
        )
    return ft.Column(
        controls,
        spacing=10,
        tight=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )


def _open_tool_detail(call: ToolCall, palette: Palette) -> None:
    try:
        page = ft.context.page
    except RuntimeError:
        return
    closed = False

    def close_dialog() -> None:
        nonlocal closed
        if closed:
            return
        closed = True
        page.pop_dialog()

    page.show_dialog(
        build_tool_detail_dialog(
            palette,
            title=_tool_detail_title(call, palette),
            content=_tool_detail_body(call, palette),
            on_close=close_dialog,
        )
    )


@ft.component
def ToolGroupView(group: ToolGroup, palette: Palette, preview_chars: int):
    if not group.calls:
        return ft.Container()
    card_bg = palette.surface if palette.is_dark else palette.surface_raised
    cards = [
        ft.Container(
            content=ToolCallView(
                call,
                palette,
                preview_chars,
                False,
                key=call.id or f"call{index}",  # pyright: ignore[reportCallIssue]
            ),
            bgcolor=card_bg,
            border=ft.Border.all(1, palette.border),
            border_radius=RADIUS_CARD,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        )
        for index, call in enumerate(group.calls)
    ]
    if len(cards) == 1:
        return cards[0]
    return ft.Column(cards, spacing=8, tight=True)


def _split_turn(
    items: tuple[AssistantItem, ...],
) -> tuple[list[Segment | ToolGroup], Segment | None, int | None]:
    """Partition an assistant turn into ``(process_parts, answer_segment, duration)``.

    Everything inside a ``loop`` item (intermediate reasoning, pre-tool prose,
    and tool runs) belongs to ``process_parts``. On the trailing non-loop item
    (the final reply candidate), its ``thinking`` also stays in ``process_parts``
    while its ``answer`` surfaces outside the fold so the final response reads
    directly in the transcript.
    """
    process_parts: list[Segment | ToolGroup] = []
    answer_segment: Segment | None = None
    saved_duration = next(
        (it.duration_seconds for it in items if it.duration_seconds is not None),
        None,
    )
    for index, item in enumerate(items):
        is_trailing_reply = (not item.loop) and index == len(items) - 1
        if not is_trailing_reply:
            for part in item.body:
                if isinstance(part, Segment):
                    if part.thinking.strip() or part.answer.strip():
                        process_parts.append(part)
                else:
                    process_parts.append(part)
            if item.live is not None and (
                item.live.thinking.strip() or item.live.answer.strip()
            ):
                process_parts.append(item.live)
            continue

        all_parts: list[Segment | ToolGroup] = list(item.body)
        if item.live is not None:
            all_parts.append(item.live)
        last_seg_idx = next(
            (
                i
                for i in range(len(all_parts) - 1, -1, -1)
                if isinstance(all_parts[i], Segment)
            ),
            None,
        )
        for part_idx, part in enumerate(all_parts):
            if isinstance(part, ToolGroup):
                process_parts.append(part)
                continue
            if part_idx != last_seg_idx:
                if part.thinking.strip() or part.answer.strip():
                    process_parts.append(part)
                continue
            if part.thinking.strip():
                process_parts.append(
                    Segment(
                        id=part.id,
                        thinking=part.thinking,
                        answer="",
                        done=part.done,
                    )
                )
            if part.answer.strip():
                answer_segment = Segment(
                    id=part.id,
                    thinking="",
                    answer=part.answer,
                    done=part.done,
                )
    return process_parts, answer_segment, saved_duration


def _process_summary(
    parts: list[Segment | ToolGroup],
    *,
    active: bool,
    waiting: bool,
    phase: str,
    live_detail: str = "",
) -> tuple[str, str, int, bool]:
    """Return ``(title, detail, failed_count, has_tools)`` for ``WorkFoldView``."""
    all_calls = [
        call
        for part in parts
        if isinstance(part, ToolGroup)
        for call in part.calls
    ]
    has_tools = bool(all_calls)
    running = [call for call in all_calls if call.output is None]
    failed_count = sum(1 for call in all_calls if _tool_failed(call.output))
    has_thinking = any(
        isinstance(part, Segment) and bool(part.thinking.strip())
        for part in parts
    )

    if waiting:
        return (
            "Waiting for approval",
            phase or "Confirmation required",
            failed_count,
            has_tools,
        )
    if active:
        if running:
            if len(running) > 1:
                subagents_only = all(c.name == "subagent" for c in running)
                live = (
                    f"{len(running)} agents running"
                    if subagents_only
                    else f"Running {len(running)} tools"
                )
            elif running[0].name == "subagent":
                live = f"Running {running[0].args.get('agent') or 'agent'}"
            else:
                live = f"Running {running[0].name}"
            if len(all_calls) > len(running):
                detail = f"{live} · {len(all_calls)} tools"
            else:
                detail = live
        elif live_detail:
            detail = live_detail
        elif has_thinking or has_tools:
            if has_tools:
                count_label = (
                    f"{len(all_calls)} tool{'s' if len(all_calls) != 1 else ''}"
                )
                detail = f"Thinking · {count_label}"
            else:
                detail = "Thinking"
        else:
            detail = ""
        return ("Working", detail, failed_count, has_tools)

    if has_tools:
        count_label = (
            f"{len(all_calls)} tool{'s' if len(all_calls) != 1 else ''}"
        )
        return (
            "Worked",
            f"{count_label} · {_group_mix(all_calls)}",
            failed_count,
            True,
        )
    return ("Thought", "", failed_count, False)


def _duration_pill(
    seconds: int,
    palette: Palette,
    *,
    active: bool,
    waiting: bool,
) -> ft.Container:
    """Tabular monospace duration badge anchored next to the fold title."""
    fg = (
        palette.yellow
        if waiting
        else (palette.accent if active else palette.text_tertiary)
    )
    bg = (
        ft.Colors.with_opacity(0.12, palette.yellow)
        if waiting
        else (
            palette.accent_soft
            if active
            else (
                palette.surface_raised if palette.is_dark else palette.code_bg
            )
        )
    )
    return ft.Container(
        data="work-fold-duration",
        content=ft.Text(
            format_elapsed(seconds),
            size=palette.fs(11),
            weight=ft.FontWeight.W_500,
            font_family=MONO_FONT,
            style=mono_style(
                palette,
                size=11,
                weight=ft.FontWeight.W_500,
                color=fg,
            ),
        ),
        bgcolor=bg,
        border_radius=5,
        padding=ft.Padding.symmetric(horizontal=6, vertical=1.5),
    )


def _process_segment(
    seg: Segment, palette: Palette, markdown: bool
) -> ft.Control:
    """Render one thinking/pre-tool segment cleanly inside the work thread.

    Omits ReasoningPane's own vertical bar and toggle header so the expanded
    WorkFoldView keeps a single clean left thread rail with zero double lines.
    """
    controls: list[ft.Control] = []
    if seg.thinking.strip():
        controls.append(
            ft.Text(
                seg.thinking,
                size=palette.fs(12.5),
                color=palette.text_secondary,
                italic=True,
                style=ft.TextStyle(height=1.58, italic=True),
                selectable=True,
            )
        )
    if seg.answer.strip():
        controls.append(
            _markdown_control(seg.answer, palette)
            if seg.done and markdown
            else ft.Text(
                seg.answer,
                size=palette.fs(13),
                color=palette.text,
                style=ft.TextStyle(height=1.58),
                selectable=True,
            )
        )
    if len(controls) == 1:
        return controls[0]
    return ft.Column(controls, spacing=8, tight=True)


@ft.component
def WorkFoldView(
    parts: list[Segment | ToolGroup],
    palette: Palette,
    *,
    markdown: bool,
    preview_chars: int,
    active: bool = False,
    waiting: bool = False,
    phase: str = "",
    live_detail: str = "",
    duration_seconds: int | None = None,
    expanded: bool | None = None,
    on_toggle: Callable[[], None] | None = None,
):
    """Turn-level collapsible thread for reasoning and tool calls.

    Collapsed by default so active turns read as one calm working bar with
    live elapsed time. Expanded without an outer box: a single left thread
    rail aligns directly under the status icon. While streaming, collapse
    stays available on the clickable header and left rail; once settled, a
    static bottom Collapse row closes long turns cleanly.
    """
    local_expanded, set_local_expanded = ft.use_state(False)
    is_expanded = local_expanded if expanded is None else expanded
    hovered, hover = _use_hover()
    rail_hovered, set_rail_hovered = ft.use_state(False)
    footer_hovered, set_footer_hovered = ft.use_state(False)
    has_content = bool(parts)
    is_open = is_expanded and has_content

    def on_rail_hover(event: object) -> None:
        value = _hover_on(event)
        if value != rail_hovered:
            set_rail_hovered(value)

    def on_footer_hover(event: object) -> None:
        value = _hover_on(event)
        if value != footer_hovered:
            set_footer_hovered(value)

    def collapse(_e: object = None) -> None:
        set_rail_hovered(False)
        set_footer_hovered(False)
        if expanded is None:
            set_local_expanded(False)
        elif is_expanded and on_toggle is not None:
            on_toggle()

    def toggle(_e: object = None) -> None:
        if is_expanded:
            collapse()
        elif expanded is None:
            set_local_expanded(True)
        elif on_toggle is not None:
            on_toggle()

    title, detail, failed_count, has_tools = _process_summary(
        parts,
        active=active,
        waiting=waiting,
        phase=phase,
        live_detail=live_detail,
    )

    if waiting:
        indicator: ft.Control = ft.Icon(ft.Icons.SHIELD_OUTLINED, size=14.5, color=palette.yellow)
    elif active:
        indicator = ft.ProgressRing(
            key="work-spinner",
            width=13,
            height=13,
            stroke_width=1.8,
            color=palette.accent,
        )
    elif has_tools:
        indicator = ft.Icon(
            ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED,
            size=15,
            color=palette.green,
        )
    else:
        indicator = ft.Icon(
            ft.Icons.PSYCHOLOGY_OUTLINED,
            size=14.5,
            color=palette.text_tertiary,
        )

    title_color = (
        palette.yellow if waiting else (palette.text if active else palette.text_secondary)
    )
    header_controls: list[ft.Control] = [
        ft.Container(
            width=16,
            height=16,
            alignment=ft.Alignment.CENTER,
            content=indicator,
        ),
        ft.Text(
            title,
            size=palette.fs(12.5),
            weight=ft.FontWeight.W_600,
            color=title_color,
        ),
    ]
    if duration_seconds is not None:
        header_controls.append(
            _duration_pill(
                duration_seconds,
                palette,
                active=active,
                waiting=waiting,
            )
        )
    if detail:
        use_mono_detail = (not active) and (not waiting) and has_tools
        header_controls.extend(
            [
                ft.Text(
                    "·",
                    size=palette.fs(11.5),
                    color=palette.text_tertiary,
                ),
                ft.Text(
                    detail,
                    size=palette.fs(11 if use_mono_detail else 11.5),
                    color=palette.text_tertiary,
                    font_family=MONO_FONT if use_mono_detail else None,
                    style=(
                        mono_style(palette, size=11, color=palette.text_tertiary)
                        if use_mono_detail
                        else None
                    ),
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
            ]
        )
    else:
        header_controls.append(ft.Container(expand=True))

    if failed_count and not active and not waiting:
        header_controls.append(
            ft.Text(
                f"{failed_count} failed",
                size=palette.fs(11),
                weight=ft.FontWeight.W_600,
                color=palette.red,
            )
        )
    if has_content:
        header_controls.append(
            ft.Icon(
                ft.Icons.EXPAND_LESS if is_open else ft.Icons.EXPAND_MORE,
                size=15,
                color=palette.text if hovered else palette.text_tertiary,
            )
        )

    if hovered and has_content:
        header_bg = palette.surface_hover
    elif waiting:
        header_bg = ft.Colors.with_opacity(0.10, palette.yellow)
    elif active:
        header_bg = palette.surface if palette.is_dark else palette.surface_raised
    else:
        header_bg = "transparent"

    # Optical grid: left=6 + 16px icon -> icon center at x=14px; spacing=8 ->
    # title/body/footer text all share the exact x=30px left axis.
    header = ft.Container(
        data="work-fold-header",
        content=ft.Row(
            header_controls,
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=header_bg,
        border_radius=8,
        padding=ft.Padding.only(left=6, right=10, top=6.5, bottom=6.5),
        animate=HOVER_ANIM,
        ink=has_content,
        on_hover=hover if has_content else None,
        on_click=toggle if has_content else None,
    )

    sections: list[ft.Control] = [header]
    if is_open:
        # Lazy-mount expanded body only while open so collapsed 20Hz streaming
        # skips hidden reasoning/tool subtrees completely.
        body_controls: list[ft.Control] = []
        for part_index, part in enumerate(parts):
            if isinstance(part, Segment):
                body_controls.append(_process_segment(part, palette, markdown))
            else:
                body_controls.append(
                    ToolGroupView(
                        part,
                        palette,
                        preview_chars,
                        key=f"grp-{part_index}",  # pyright: ignore[reportCallIssue]
                    )
                )

        rail_active = rail_hovered or footer_hovered
        if rail_active:
            rail_color = palette.accent
        elif waiting:
            rail_color = ft.Colors.with_opacity(0.55, palette.yellow)
        elif active:
            rail_color = ft.Colors.with_opacity(0.45, palette.accent)
        else:
            rail_color = palette.border

        body_content = ft.Container(
            data="work-fold-body",
            content=ft.Column(
                body_controls,
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=ft.Padding.only(left=30, top=6, bottom=8),
        )
        # Clickable vertical thread rail spanning the full expanded height so
        # users can collapse mid-trace without scrolling to either end. No
        # size animation: height tracks streaming lines on the exact frame.
        rail_strip = ft.Container(
            data="work-fold-rail",
            left=13,
            top=2,
            bottom=2,
            width=14,
            border=ft.Border.only(
                left=ft.BorderSide(
                    2 if rail_active else 1.5,
                    rail_color,
                )
            ),
            tooltip="Collapse",
            on_hover=on_rail_hover,
            on_click=collapse,
        )
        sections.append(
            ft.Stack(
                [body_content, rail_strip],
                fit=ft.StackFit.PASS_THROUGH,
            )
        )

        # Inline footer renders only once streaming stops: placing a button
        # directly beneath live text inside an auto-scrolling ListView causes
        # it to bounce on every wrapped line. While live, TranscriptView pins
        # a motionless floating Collapse pill at the bottom of the viewport.
        if not active and not waiting:
            footer_pill = ft.Container(
                data="work-fold-footer",
                content=ft.Row(
                    [
                        ft.Container(
                            width=16,
                            height=16,
                            alignment=ft.Alignment.CENTER,
                            content=ft.Icon(
                                ft.Icons.EXPAND_LESS,
                                size=15,
                                color=palette.accent,
                            ),
                        ),
                        ft.Text(
                            "Collapse",
                            size=palette.fs(11.5),
                            weight=ft.FontWeight.W_500,
                            color=(palette.text if rail_active else palette.text_secondary),
                        ),
                    ],
                    spacing=8,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=(palette.surface_hover if footer_hovered else "transparent"),
                border_radius=7,
                padding=ft.Padding.only(left=6, right=10, top=4.5, bottom=4.5),
                margin=ft.Margin.only(top=2),
                animate=HOVER_ANIM,
                ink=True,
                tooltip="Collapse",
                on_hover=on_footer_hover,
                on_click=collapse,
            )
            sections.append(
                ft.Row(
                    [footer_pill],
                    alignment=ft.MainAxisAlignment.START,
                )
            )

    return ft.Column(
        sections,
        data="work-fold",
        spacing=0,
        tight=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )


def _inline_busy_strip(activity: ActivitySnapshot, palette: Palette) -> ft.Container:
    """Compact non-assistant progress row (e.g. during /compact)."""
    elapsed = activity.elapsed_seconds if activity.elapsed_seconds is not None else 0
    return ft.Container(
        data="inline-busy-strip",
        content=ft.Row(
            [
                ft.ProgressRing(
                    width=13,
                    height=13,
                    stroke_width=1.8,
                    color=palette.accent,
                ),
                ft.Text(
                    activity.phase or "Working",
                    size=palette.fs(12),
                    weight=ft.FontWeight.W_500,
                    color=palette.text_secondary,
                ),
                _duration_pill(elapsed, palette, active=True, waiting=activity.waiting),
            ],
            spacing=8,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        margin=ft.Margin.only(left=38),
    )


@ft.component
def AssistantTurnView(
    items: tuple[AssistantItem, ...],
    palette: Palette,
    markdown: bool,
    preview_chars: int,
    live_activity: ActivitySnapshot | None = None,
    turn_key: str = "",
    expanded: bool | None = None,
    on_toggle_turn: Callable[[str], None] | None = None,
):
    """One assistant identity for a whole turn, including its tool loop.

    The turn's thinking, intermediate replies, and tool runs fold into one
    collapsible ``WorkFoldView`` above the final answer; only the header is
    shared, so a long run does not repeat the avatar and name at every step.
    """
    process_parts, answer_segment, saved_duration = _split_turn(items)
    is_busy = bool(live_activity is not None and live_activity.active)
    # Keep the process fold actively spinning for the whole turn. Intermediate
    # answer prose can be a preamble before a long tool call, and tool-argument
    # streaming emits no UI events, so only busy state guarantees the user
    # keeps seeing live progress until the turn actually finishes.
    fold_active = is_busy
    fold_waiting = fold_active and bool(live_activity is not None and live_activity.waiting)
    if fold_active and live_activity is not None:
        duration_seconds = live_activity.elapsed_seconds
    else:
        duration_seconds = saved_duration

    on_toggle_fold = (
        (lambda k=turn_key, cb=on_toggle_turn: cb(k))
        if on_toggle_turn is not None and turn_key
        else None
    )

    # Streaming tool-call arguments have no transcript entry yet, so surface
    # their live label (e.g. "Writing app.py · 48 KB") in the fold header.
    # Once reply prose is streaming, the process is no longer merely thinking.
    live_detail = ""
    if fold_active:
        if live_activity is not None and live_activity.stream_tool:
            label, meta = activity_headline(live_activity)
            live_detail = f"{label} · {meta}" if meta else label
        elif answer_segment is not None and answer_segment.answer.strip():
            live_detail = "Responding"

    body: list[ft.Control] = []
    if fold_active or process_parts:
        body.append(
            WorkFoldView(
                process_parts,
                palette,
                markdown=markdown,
                preview_chars=preview_chars,
                active=fold_active and not fold_waiting,
                waiting=fold_waiting,
                phase=live_activity.phase if live_activity is not None else "",
                live_detail=live_detail,
                duration_seconds=duration_seconds,
                expanded=expanded,
                on_toggle=on_toggle_fold,
                key="work-fold",  # pyright: ignore[reportCallIssue]
            )
        )
    if answer_segment is not None:
        body.append(
            SegmentView(
                answer_segment,
                palette,
                markdown,
                key=f"ans-{answer_segment.id}",  # pyright: ignore[reportCallIssue]
            )
        )
    return ft.Row(
        [
            brand_mark(palette, size=26, variant="solid"),
            ft.Column(
                [
                    ft.Text(
                        "onHarness",
                        size=palette.fs(12.5),
                        weight=ft.FontWeight.W_600,
                        color=palette.text_secondary,
                        style=ft.TextStyle(letter_spacing=-0.15),
                    ),
                    *body,
                ],
                spacing=9,
                tight=True,
                expand=True,
            ),
        ],
        spacing=12,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )


@ft.component
def _pending_user_message(text: str, palette: Palette) -> ft.Control:
    """Transient user bubble for a queued message not yet started as a turn."""
    return ft.Row(
        [
            ft.Container(
                data="pending-user-message",
                content=ft.Column(
                    [
                        ft.Text(
                            text,
                            size=palette.fs(14),
                            color=palette.text,
                            style=ft.TextStyle(height=1.55),
                            selectable=True,
                        ),
                        ft.Text(
                            "Queued",
                            size=palette.fs(10.5),
                            weight=ft.FontWeight.W_500,
                            color=palette.text_tertiary,
                        ),
                    ],
                    spacing=4,
                    tight=True,
                ),
                bgcolor=palette.accent_soft,
                border=ft.Border.all(1, ft.Colors.with_opacity(0.22, palette.accent)),
                border_radius=RADIUS_CARD,
                padding=ft.Padding.symmetric(horizontal=15, vertical=10),
                max_width=600,
                opacity=0.72,
                tooltip="Queued for the next turn",
            )
        ],
        alignment=ft.MainAxisAlignment.END,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )


@ft.component
def ItemView(item: UserItem | NoteItem, palette: Palette):
    if isinstance(item, UserItem):
        return ft.Row(
            [
                ft.Container(
                    content=ft.Text(
                        item.text,
                        size=palette.fs(14),
                        color=palette.text,
                        style=ft.TextStyle(height=1.55),
                        selectable=True,
                    ),
                    bgcolor=palette.accent_soft,
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.22, palette.accent)),
                    border_radius=RADIUS_CARD,
                    padding=ft.Padding.symmetric(horizontal=15, vertical=10),
                    max_width=600,
                )
            ],
            alignment=ft.MainAxisAlignment.END,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
    # Long or multi-line notices (e.g. a compaction summary) read better as
    # a flat left-accented strip; short notices stay a borderless tonal pill.
    if "\n" in item.text or len(item.text) > 100:
        return ft.Container(
            content=ft.Text(
                item.text,
                size=palette.fs(12),
                color=palette.text_secondary,
                style=ft.TextStyle(height=1.55),
                selectable=True,
            ),
            bgcolor=palette.surface_raised,
            border=ft.Border(
                left=ft.BorderSide(2.5, palette.border_strong),
                top=ft.BorderSide(1, palette.border),
                right=ft.BorderSide(1, palette.border),
                bottom=ft.BorderSide(1, palette.border),
            ),
            border_radius=ft.BorderRadius.only(top_right=RADIUS_CARD, bottom_right=RADIUS_CARD),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            margin=ft.Margin.symmetric(vertical=4),
        )
    return ft.Row(
        [
            ft.Container(
                content=ft.Row(
                    [
                        ft.Container(
                            width=5,
                            height=5,
                            bgcolor=palette.text_tertiary,
                            border_radius=3,
                        ),
                        ft.Text(
                            item.text,
                            size=palette.fs(11),
                            weight=ft.FontWeight.W_500,
                            color=palette.text_secondary,
                        ),
                    ],
                    spacing=7,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=palette.surface_raised,
                border=ft.Border.all(1, palette.border),
                border_radius=999,
                padding=ft.Padding.symmetric(horizontal=11, vertical=4.5),
            )
        ],
        alignment=ft.MainAxisAlignment.CENTER,
    )


MemoItem = ft.memo(ItemView)
MemoAssistantTurn = ft.memo(AssistantTurnView)


@ft.component
def EmptyStateView(
    palette: Palette,
    workspace_name: str,
    on_prompt: Callable[[str], None],
    configured: bool = True,
    on_connect: Callable[[], None] | None = None,
    content_width: int = DEFAULT_CONTENT_WIDTH,
    on_open_project: Callable[[], None] | None = None,
    on_create_project: Callable[[], None] | None = None,
    has_projects: bool = False,
):
    # The workspace name already lives in the top bar and composer strip.
    _ = on_prompt
    hero = brand_mark(palette, size=34, variant="solid")

    if not configured:
        connect = None
        if on_connect is not None:
            connect = ft.FilledButton(
                "Connect a model",
                icon=ft.Icons.KEY_ROUNDED,
                bgcolor=palette.accent,
                color=palette.accent_text,
                style=ft.ButtonStyle(
                    elevation=0,
                    overlay_color=ft.Colors.TRANSPARENT,
                    shape=ft.RoundedRectangleBorder(radius=RADIUS_CONTROL),
                    padding=ft.Padding.symmetric(horizontal=20, vertical=12),
                    text_style=ft.TextStyle(size=palette.fs(13), weight=ft.FontWeight.W_600),
                ),
                on_click=lambda _e, open_settings=on_connect: open_settings(),
            )
        return ft.Container(
            expand=True,
            alignment=ft.Alignment.CENTER,
            padding=ft.Padding.symmetric(horizontal=24, vertical=32),
            content=ft.Column(
                [
                    ft.Row(
                        [
                            hero,
                            ft.Text(
                                "Connect a model to get started",
                                size=palette.fs(22),
                                weight=ft.FontWeight.W_600,
                                color=palette.text,
                                style=ft.TextStyle(letter_spacing=-0.35, height=1.2),
                            ),
                        ],
                        spacing=12,
                        tight=True,
                        alignment=ft.MainAxisAlignment.CENTER,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    *([connect] if connect is not None else []),
                ],
                width=content_width,
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=22,
            ),
        )

    if not workspace_name and not has_projects:
        actions: list[ft.Control] = []
        if on_open_project is not None:
            actions.append(
                ft.FilledButton(
                    "Open project",
                    icon=ft.Icons.FOLDER_OPEN_ROUNDED,
                    bgcolor=palette.accent,
                    color=palette.accent_text,
                    style=ft.ButtonStyle(
                        elevation=0,
                        overlay_color=ft.Colors.TRANSPARENT,
                        shape=ft.RoundedRectangleBorder(radius=RADIUS_CONTROL),
                        padding=ft.Padding.symmetric(horizontal=20, vertical=12),
                        text_style=ft.TextStyle(size=palette.fs(13), weight=ft.FontWeight.W_600),
                    ),
                    on_click=lambda _e, open_proj=on_open_project: open_proj(),
                )
            )
        if on_create_project is not None:
            actions.append(
                ft.OutlinedButton(
                    "New project",
                    icon=ft.Icons.CREATE_NEW_FOLDER_OUTLINED,
                    style=ft.ButtonStyle(
                        color=palette.text,
                        side=ft.BorderSide(1, palette.border_strong),
                        overlay_color=palette.surface_hover,
                        shape=ft.RoundedRectangleBorder(radius=RADIUS_CONTROL),
                        padding=ft.Padding.symmetric(horizontal=18, vertical=12),
                        text_style=ft.TextStyle(size=palette.fs(13), weight=ft.FontWeight.W_500),
                    ),
                    on_click=lambda _e, create_proj=on_create_project: create_proj(),
                )
            )
        return ft.Container(
            expand=True,
            alignment=ft.Alignment.CENTER,
            padding=ft.Padding.symmetric(horizontal=24, vertical=32),
            content=ft.Column(
                [
                    ft.Row(
                        [
                            hero,
                            ft.Text(
                                "Choose a project to get started",
                                size=palette.fs(22),
                                weight=ft.FontWeight.W_600,
                                color=palette.text,
                                style=ft.TextStyle(letter_spacing=-0.35, height=1.2),
                            ),
                        ],
                        spacing=12,
                        tight=True,
                        alignment=ft.MainAxisAlignment.CENTER,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    *(
                        [
                            ft.Row(
                                actions,
                                spacing=10,
                                tight=True,
                                alignment=ft.MainAxisAlignment.CENTER,
                            )
                        ]
                        if actions
                        else []
                    ),
                ],
                width=content_width,
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=22,
            ),
        )

    return ft.Container(
        expand=True,
        alignment=ft.Alignment.CENTER,
        padding=ft.Padding.symmetric(horizontal=24, vertical=32),
        content=ft.Text(
            BRAND_TAGLINE,
            size=palette.fs(23),
            weight=ft.FontWeight.W_600,
            color=palette.text,
            text_align=ft.TextAlign.CENTER,
            style=ft.TextStyle(letter_spacing=-0.35, height=1.2),
        ),
    )


@ft.component
def TranscriptView(
    items: list[Item],
    palette: Palette,
    *,
    content_width: int = DEFAULT_CONTENT_WIDTH,
    markdown: bool,
    preview_chars: int,
    workspace_name: str,
    on_prompt: Callable[[str], None],
    configured: bool = True,
    on_connect: Callable[[], None] | None = None,
    on_open_project: Callable[[], None] | None = None,
    on_create_project: Callable[[], None] | None = None,
    has_projects: bool = False,
    busy: bool = False,
    activity: ActivitySnapshot | None = None,
    checklist: tuple[Any, ...] = (),
    pending_inputs: tuple[str, ...] = (),
    checklist_expanded: bool = False,
    on_close_checklist: Callable[[], None] | None = None,
    tasks: tuple[Any, ...] = (),
    tasks_now: int = 0,
    tasks_expanded: bool = False,
    on_close_tasks: Callable[[], None] | None = None,
    show_work: bool = True,
):
    # Per-turn manual overrides relative to the `show_work` default:
    # `show_work=True` expands turns by default, `False` collapses them, and
    # clicking any turn flips its state either way.
    toggled_turns, set_toggled_turns = ft.use_state(frozenset[str]())
    on_toggle_turn = ft.use_callback(
        lambda turn_key: set_toggled_turns(lambda cur: cur ^ {turn_key}),
        [],
    )

    def _reset_overrides() -> None:
        set_toggled_turns(lambda cur: frozenset() if cur else cur)

    ft.use_effect(_reset_overrides, [show_work])

    if not items and not busy and not pending_inputs:
        empty_view = EmptyStateView(
            palette,
            workspace_name,
            on_prompt,
            configured,
            on_connect,
            content_width,
            on_open_project,
            on_create_project,
            has_projects,
        )
        if not ((checklist and checklist_expanded) or (tasks and tasks_expanded)):
            return empty_view
        main_view: ft.Control = empty_view
    else:
        # Group consecutive AssistantItems into turns keyed by the immediately
        # preceding non-assistant boundary id (0 at transcript start). A pending
        # turn waiting for its first token uses the exact same key so transitioning
        # waiting -> streaming -> done never remounts or loses expand state.
        groups: list[tuple[str, object, int | str]] = []
        turn: list[AssistantItem] = []
        boundary_id: int | str = 0

        def flush_turn() -> None:
            if not turn:
                return
            groups.append(("turn", tuple(turn), boundary_id))
            turn.clear()

        for item in items:
            if isinstance(item, AssistantItem):
                turn.append(item)
                continue
            flush_turn()
            groups.append(("item", item, item.id))
            boundary_id = item.id
        flush_turn()

        live_activity = (
            (
                activity
                if (activity is not None and activity.active)
                else ActivitySnapshot(active=True, elapsed_seconds=0, work_seconds=0)
            )
            if busy
            else None
        )
        trailing_is_turn = bool(groups and groups[-1][0] == "turn")
        trailing_is_note = bool(
            groups and groups[-1][0] == "item" and isinstance(groups[-1][1], NoteItem)
        )

        children: list[ft.Control] = []
        for index, (kind, payload, key_id) in enumerate(groups):
            if kind == "turn":
                turn_key = f"turn-after-{key_id}"
                is_expanded = (turn_key in toggled_turns) != show_work
                # Only the active trailing turn receives the ticking ActivitySnapshot;
                # historical turns always receive None so ft.memo skips them on tick.
                is_active_turn = live_activity is not None and index == len(groups) - 1
                children.append(
                    MemoAssistantTurn(
                        payload,  # type: ignore[arg-type]
                        palette,
                        markdown,
                        preview_chars,
                        live_activity if is_active_turn else None,
                        turn_key,
                        is_expanded,
                        on_toggle_turn,
                        key=turn_key,
                    )
                )
            else:
                children.append(MemoItem(payload, palette, key=key_id))

        if live_activity is not None and not trailing_is_turn:
            if trailing_is_note:
                children.append(_inline_busy_strip(live_activity, palette))
            else:
                turn_key = f"turn-after-{boundary_id}"
                children.append(
                    MemoAssistantTurn(
                        (),
                        palette,
                        markdown,
                        preview_chars,
                        live_activity,
                        turn_key,
                        (turn_key in toggled_turns) != show_work,
                        on_toggle_turn,
                        key=turn_key,
                    )
                )

        if pending_inputs:
            children.append(
                ft.Column(
                    [_pending_user_message(text, palette) for text in pending_inputs],
                    spacing=8,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                )
            )

        main_view = ft.ListView(
            [
                ft.Row(
                    [
                        ft.Column(
                            children,
                            width=content_width,
                            spacing=GAP_TURN,
                            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                        )
                    ],
                    alignment=ft.MainAxisAlignment.CENTER,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                )
            ],
            expand=True,
            auto_scroll=True,
            # Jump instead of the default 1s ease animation: entering a session
            # must already be at the bottom rather than visibly scrolling there.
            auto_scroll_animation=0,
            padding=ft.Padding.only(
                left=24,
                right=24,
                top=24,
                bottom=24,
            ),
        )

    stack_controls: list[ft.Control] = [main_view]
    if checklist and checklist_expanded:
        if on_close_checklist is not None:
            stack_controls.append(
                ft.Container(
                    data="checklist-backdrop",
                    expand=True,
                    bgcolor="transparent",
                    on_click=lambda _e: on_close_checklist(),
                )
            )
        # Expanded checklist floats above the composer, overlaid on the
        # transcript's bottom-right so opening it never shifts layout.
        stack_controls.append(
            ft.Row(
                [
                    ft.Container(
                        width=content_width,
                        content=ft.Row(
                            [
                                ChecklistPanel(
                                    palette,
                                    checklist=checklist,
                                    content_width=content_width,
                                    on_close=on_close_checklist,
                                )
                            ],
                            alignment=ft.MainAxisAlignment.END,
                        ),
                    )
                ],
                alignment=ft.MainAxisAlignment.CENTER,
                left=0,
                right=0,
                bottom=12,
            )
        )
    elif tasks and tasks_expanded:
        if on_close_tasks is not None:
            stack_controls.append(
                ft.Container(
                    data="tasks-backdrop",
                    expand=True,
                    bgcolor="transparent",
                    on_click=lambda _e: on_close_tasks(),
                )
            )
        stack_controls.append(
            ft.Row(
                [
                    ft.Container(
                        width=content_width,
                        content=ft.Row(
                            [
                                TasksPanel(
                                    palette,
                                    tasks=tasks,
                                    now=tasks_now,
                                    content_width=content_width,
                                    on_close=on_close_tasks,
                                )
                            ],
                            alignment=ft.MainAxisAlignment.END,
                        ),
                    )
                ],
                alignment=ft.MainAxisAlignment.CENTER,
                left=0,
                right=0,
                bottom=12,
            )
        )
    return ft.Stack(
        stack_controls,
        expand=True,
        fit=ft.StackFit.EXPAND,
    )
