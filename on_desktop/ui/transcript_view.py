"""Transcript widgets: pure functions of (state, palette).

There is no manual ``page.update`` and no ``apply_palette`` registry: a palette
change is just a prop change that re-renders the tree. Streaming text renders
as plain Text, finalized answers as Markdown.
"""

from __future__ import annotations

from collections.abc import Callable

import flet as ft

from ..formatting import format_tool_args, preview, tool_summary
from ..state.transcript import (
    AssistantItem,
    Item,
    NoteItem,
    Segment,
    ToolCall,
    ToolGroup,
    UserItem,
)
from .sidebar import _hover_on, _use_hover
from .theme import (
    DEFAULT_CONTENT_WIDTH,
    HOVER_ANIM,
    MONO_FALLBACK,
    MONO_FONT,
    Palette,
    mono_style,
)
from .widgets import brand_mark

# Transcript rhythm: turns breathe. A tool run lives inside the merged
# assistant block, so it needs no transcript gap of its own.
GAP_TURN = 28

# A folded change card shows a clipped taste of the diff and cannot scroll;
# opening it reveals the whole diff in a taller, scrollable pane.
CHANGE_PREVIEW_COLLAPSED = 12
CHANGE_MAX_HEIGHT_COLLAPSED = 216
CHANGE_MAX_HEIGHT_EXPANDED = 420
# Arguments/results scroll inside the card once they pass this height. The
# arguments section opens as a short preview and grows on demand.
DETAIL_MAX_HEIGHT = 280
DETAIL_PREVIEW_HEIGHT = 96


def _tool_visual(name: str, palette: Palette) -> tuple[ft.IconData, str, str]:
    """Return ``(icon, fg, bg)`` tuned to each tool category (pure flat)."""
    if name == "shell":
        return (
            ft.Icons.TERMINAL_ROUNDED,
            palette.yellow,
            ft.Colors.with_opacity(0.13, palette.yellow),
        )
    if name in ("write", "edit"):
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
    return (
        ft.Icons.BUILD_ROUNDED,
        palette.text_secondary,
        palette.surface_hover if not palette.is_dark else palette.surface_raised,
    )


def _markdown_control(text: str, palette: Palette) -> ft.Markdown:
    """Render one answer body as crisp flat editorial Markdown."""
    style = ft.MarkdownStyleSheet(
        p_text_style=ft.TextStyle(
            color=palette.text,
            size=14,
            height=1.65,
        ),
        h1_text_style=ft.TextStyle(
            color=palette.text,
            size=21,
            weight=ft.FontWeight.W_700,
            letter_spacing=-0.45,
            height=1.3,
        ),
        h1_padding=ft.Padding.only(top=12, bottom=4),
        h2_text_style=ft.TextStyle(
            color=palette.text,
            size=17.5,
            weight=ft.FontWeight.W_600,
            letter_spacing=-0.25,
            height=1.35,
        ),
        h2_padding=ft.Padding.only(top=10, bottom=4),
        h3_text_style=ft.TextStyle(
            color=palette.text,
            size=15,
            weight=ft.FontWeight.W_600,
            letter_spacing=-0.1,
            height=1.4,
        ),
        h3_padding=ft.Padding.only(top=8, bottom=2),
        strong_text_style=ft.TextStyle(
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
            size=14,
        ),
        block_spacing=12,
        code_text_style=ft.TextStyle(
            color=palette.text,
            bgcolor=palette.code_bg,
            font_family=MONO_FONT,
            font_family_fallback=MONO_FALLBACK,
            size=12.5,
        ),
        codeblock_decoration=ft.BoxDecoration(
            bgcolor=palette.code_bg,
            border_radius=ft.BorderRadius.all(8),
        ),
        codeblock_padding=14,
        blockquote_text_style=ft.TextStyle(
            color=palette.text_secondary,
            size=13.5,
            height=1.58,
        ),
        blockquote_padding=ft.Padding.only(left=14, right=14, top=8, bottom=8),
        blockquote_decoration=ft.BoxDecoration(
            bgcolor=palette.code_bg,
            border=ft.Border.only(
                left=ft.BorderSide(2.5, palette.accent)
            ),
            border_radius=ft.BorderRadius.only(top_right=6, bottom_right=6),
        ),
        horizontal_rule_decoration=ft.BoxDecoration(
            border=ft.Border.only(top=ft.BorderSide(1, palette.border)),
        ),
        table_head_text_style=ft.TextStyle(
            color=palette.text,
            size=12.5,
            weight=ft.FontWeight.W_600,
        ),
        table_body_text_style=ft.TextStyle(
            color=palette.text,
            size=12.5,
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
                            color=(
                                palette.accent
                                if hovered
                                else palette.text_tertiary
                            ),
                        ),
                        ft.Text(
                            "Reasoning",
                            size=11.5,
                            weight=ft.FontWeight.W_500,
                            color=(
                                palette.text
                                if hovered
                                else palette.text_secondary
                            ),
                        ),
                        ft.Icon(
                            ft.Icons.EXPAND_LESS
                            if open_
                            else ft.Icons.EXPAND_MORE,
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
                    size=12.5,
                    color=palette.text_secondary,
                    style=ft.TextStyle(height=1.58),
                    selectable=True,
                ),
                border=ft.Border.only(
                    left=ft.BorderSide(2, palette.border_strong)
                ),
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
                size=14,
                color=palette.text,
                style=ft.TextStyle(height=1.65),
                selectable=True,
            )
        )
        controls.append(body)
    return ft.Column(controls, spacing=10, tight=True)


def _tool_failed(output: str | None) -> bool:
    return output is not None and output.lstrip().startswith("Error:")


def _diff_pane(
    label: str,
    lines: list[str],
    sign: str,
    color: str,
    palette: Palette,
    *,
    expanded: bool,
    chars_per_line: int = 45,
) -> ft.Container:
    """One side of a change: a clipped preview, or a scrollable full diff."""
    shown = lines if expanded else lines[:CHANGE_PREVIEW_COLLAPSED]
    hidden = len(lines) - len(shown)
    visual_lines = 0
    if shown:
        text = "\n".join(f"{sign} {line}" if line else sign for line in shown)
        # Estimate wrapped rows for the pane's width so the visible box stays
        # proportional to the content until it reaches its cap.
        visual_lines = (
            sum(
                max(1, (len(line) + chars_per_line - 1) // chars_per_line)
                for line in shown
            )
            or 1
        )
        height = min(
            (
                CHANGE_MAX_HEIGHT_EXPANDED
                if expanded
                else CHANGE_MAX_HEIGHT_COLLAPSED
            ),
            max(24, visual_lines * 17 + 2),
        )
        # One Text, not one control per line: the full file may be long.
        text_control = ft.Text(
            text,
            size=11.5,
            color=color,
            font_family=MONO_FONT,
            style=mono_style(palette, size=11.5, color=color, height=1.48),
            selectable=True,
        )
        if expanded:
            body: ft.Control = ft.Column(
                [text_control],
                spacing=0,
                tight=True,
                scroll=ft.ScrollMode.AUTO,
                height=height,
            )
        else:
            # Folded: no scrolling. The tail stays behind the expand toggle.
            body = ft.Container(
                content=text_control,
                height=height,
                clip_behavior=ft.ClipBehavior.HARD_EDGE,
            )
    else:
        body = ft.Text("—", size=11, color=palette.text_tertiary)
    count = f"{len(lines)} line{'s' if len(lines) != 1 else ''}"
    empty = not lines
    children: list[ft.Control] = [
        ft.Text(
            f"{label} · {count}" if lines else f"{label} · none",
            size=10.5,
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
    if hidden:
        children.append(
            ft.Text(
                f"… {hidden} more lines",
                size=10.5,
                color=palette.text_tertiary,
                style=mono_style(
                    palette, size=10.5, color=palette.text_tertiary
                ),
            )
        )
    elif not expanded and visual_lines * 17 + 2 > CHANGE_MAX_HEIGHT_COLLAPSED:
        # Very long lines can overflow the folded box before the line cap;
        # tell the user the rest is one click away.
        children.append(
            ft.Text(
                "… expand to see the rest",
                size=10.5,
                color=palette.text_tertiary,
                style=mono_style(
                    palette, size=10.5, color=palette.text_tertiary
                ),
            )
        )
    tint_alpha = 0.10 if palette.is_dark else 0.065
    return ft.Container(
        content=ft.Column(children, spacing=6, tight=True),
        bgcolor=(
            palette.code_bg
            if empty
            else ft.Colors.with_opacity(tint_alpha, color)
        ),
        border_radius=7,
        padding=ft.Padding.symmetric(horizontal=11, vertical=8),
        expand=True,
    )


def _change_preview(
    call: ToolCall, palette: Palette, *, expanded: bool
) -> ft.Control | None:
    """Change preview for write/edit cards: edit splits into two panes."""
    if call.name == "write":
        removed: list[str] = []
        added = str(call.args.get("content") or "").splitlines()
    elif call.name == "edit":
        removed = str(call.args.get("oldString") or "").splitlines()
        added = str(call.args.get("newString") or "").splitlines()
    else:
        return None
    if not removed and not added:
        return None
    if call.name == "edit":
        panes: list[ft.Control] = [
            _diff_pane(
                "Removed",
                removed,
                "-",
                palette.red,
                palette,
                expanded=expanded,
            ),
            _diff_pane(
                "Added",
                added,
                "+",
                palette.green,
                palette,
                expanded=expanded,
            ),
        ]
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
                expanded=expanded,
                chars_per_line=100,
            )
        ]
    return ft.Container(
        content=ft.Row(
            panes,
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        margin=ft.Margin.only(left=34, top=2),
    )


def _tool_status(call: ToolCall, palette: Palette) -> ft.Row:
    """One status cluster per call: spinner, a check, or failure."""
    controls: list[ft.Control]
    if call.output is None:
        controls = [
            ft.ProgressRing(
                width=12, height=12, stroke_width=1.8, color=palette.accent
            ),
            ft.Text(
                "Running",
                size=11,
                weight=ft.FontWeight.W_600,
                color=palette.accent,
            ),
        ]
    elif _tool_failed(call.output):
        controls = [
            ft.Icon(ft.Icons.ERROR_OUTLINE, size=14.5, color=palette.red),
            ft.Text(
                "Failed",
                size=11,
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


def _detail_toggle(
    label: str,
    open_: bool,
    on_click: Callable[[], None],
    palette: Palette,
) -> ft.Container:
    """Compact section header that folds its detail block away."""
    return ft.Container(
        content=ft.Row(
            [
                ft.Text(
                    label,
                    size=11,
                    weight=ft.FontWeight.W_600,
                    color=palette.text_tertiary,
                ),
                ft.Container(expand=True),
                ft.Icon(
                    ft.Icons.EXPAND_LESS if open_ else ft.Icons.EXPAND_MORE,
                    size=14,
                    color=palette.text_tertiary,
                ),
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        on_click=lambda _e: on_click(),
        padding=ft.Padding.symmetric(horizontal=6, vertical=4),
        border_radius=6,
        ink=True,
    )


def _detail_block(
    text: str,
    palette: Palette,
    *,
    max_height: int | None = DETAIL_MAX_HEIGHT,
    scroll: bool = True,
) -> ft.Container:
    """Code block for arguments and results.

    ``max_height=None`` lays the text out whole; otherwise the block clips
    when folded and scrolls when opened. Only explicitly opened sections own
    a scroll surface, so the transcript keeps the wheel everywhere else.
    """
    # JSON-escaped write bodies contain few real newlines but wrap in the
    # card; estimate visual lines at roughly 100 monospace chars per row.
    visual_lines = sum(
        max(1, (len(line) + 99) // 100) for line in text.splitlines()
    ) or 1
    height = (
        None
        if max_height is None
        else min(max_height, max(28, visual_lines * 16 + 4))
    )
    text_control = ft.Text(
        text,
        size=11,
        color=palette.text_secondary,
        font_family=MONO_FONT,
        style=mono_style(
            palette, size=11, color=palette.text_secondary, height=1.48
        ),
        selectable=True,
    )
    if scroll:
        body: ft.Control = ft.Column(
            [text_control],
            spacing=0,
            tight=True,
            scroll=ft.ScrollMode.AUTO,
            height=height,
        )
    elif height is None:
        body = text_control
    else:
        body = ft.Container(
            content=text_control,
            height=height,
            clip_behavior=ft.ClipBehavior.HARD_EDGE,
        )
    return ft.Container(
        content=body,
        bgcolor=palette.code_bg,
        border_radius=7,
        padding=ft.Padding.symmetric(horizontal=12, vertical=10),
    )


@ft.component
def ToolCallView(
    call: ToolCall, palette: Palette, preview_chars: int, divided: bool
):
    expanded, set_expanded = ft.use_state(False)
    show_arguments, set_show_arguments = ft.use_state(False)
    hovered, hover = _use_hover()
    details: list[ft.Control] = []
    if expanded:
        # Arguments opens as a short preview so the diff keeps the space;
        # expanding the section is one click away.
        details.extend(
            [
                _detail_toggle(
                    "Arguments",
                    show_arguments,
                    lambda: set_show_arguments(not show_arguments),
                    palette,
                ),
                _detail_block(
                    format_tool_args(call.args),
                    palette,
                    max_height=(
                        DETAIL_MAX_HEIGHT
                        if show_arguments
                        else DETAIL_PREVIEW_HEIGHT
                    ),
                    scroll=show_arguments,
                ),
            ]
        )
        if call.output is not None:
            details.extend(
                [
                    ft.Text(
                        "Result",
                        size=11,
                        weight=ft.FontWeight.W_600,
                        color=palette.text_tertiary,
                    ),
                    _detail_block(
                        preview(call.output, preview_chars),
                        palette,
                        max_height=None,
                        scroll=False,
                    ),
                ]
            )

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
                    size=12.5,
                    weight=ft.FontWeight.W_600,
                    color=palette.text,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
                ft.Container(
                    content=ft.Text(
                        agent,
                        size=10.5,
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
                    size=12.5,
                    weight=ft.FontWeight.W_600,
                    color=palette.text,
                ),
                ft.Text(
                    tool_summary(call.name, call.args),
                    size=11.5,
                    color=palette.text_secondary,
                    font_family=MONO_FONT,
                    style=mono_style(
                        palette, size=11.5, color=palette.text_secondary
                    ),
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
            ]
        )
    header.append(_tool_status(call, palette))
    header.append(
        ft.Icon(
            ft.Icons.EXPAND_LESS if expanded else ft.Icons.EXPAND_MORE,
            size=15,
            color=palette.text_tertiary,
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
            on_click=lambda _e: set_expanded(not expanded),
            padding=ft.Padding.symmetric(horizontal=4, vertical=3.5),
            border_radius=8,
            animate=HOVER_ANIM,
            ink=True,
        )
    ]
    change = _change_preview(call, palette, expanded=expanded)
    if change is not None:
        body.append(change)
    # A failure is the one result that matters while the card is folded: show
    # it without making the user open the card to find out what went wrong.
    if (
        not expanded
        and call.output is not None
        and _tool_failed(call.output)
    ):
        body.append(
            ft.Container(
                content=ft.Text(
                    preview(call.output, preview_chars),
                    size=11,
                    color=palette.red,
                    font_family=MONO_FONT,
                    style=mono_style(
                        palette, size=11, color=palette.red, height=1.45
                    ),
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
    body.append(
        ft.Column(
            details,
            spacing=6,
            visible=expanded,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
    )
    return ft.Container(
        content=ft.Column(body, spacing=8, tight=True),
        padding=ft.Padding.symmetric(horizontal=10, vertical=7),
        border=(
            ft.Border.only(top=ft.BorderSide(width=1, color=palette.border))
            if divided
            else None
        ),
    )


def _group_mix(calls: list[ToolCall]) -> str:
    """First-seen tool mix for a collapsed run: ``read ×2 · grep · shell``."""
    counts: dict[str, int] = {}
    for call in calls:
        label = (
            str(call.args.get("agent") or "agent")
            if call.name == "subagent"
            else call.name
        )
        counts[label] = counts.get(label, 0) + 1
    return " · ".join(
        f"{label} ×{count}" if count > 1 else label
        for label, count in counts.items()
    )


def _group_status(calls: list[ToolCall], palette: Palette) -> ft.Row:
    """Aggregate status for a run: live activity, failures, or all clear."""
    running = [call for call in calls if call.output is None]
    failed = [call for call in calls if _tool_failed(call.output)]
    controls: list[ft.Control] = []
    if running:
        if len(running) > 1:
            label = f"{len(running)} running"
        elif running[0].name == "subagent":
            label = f"Running {running[0].args.get('agent') or 'agent'}"
        else:
            label = f"Running {running[0].name}"
        controls.extend(
            [
                ft.ProgressRing(
                    width=12, height=12, stroke_width=1.8, color=palette.accent
                ),
                ft.Text(
                    label,
                    size=11,
                    weight=ft.FontWeight.W_600,
                    color=palette.accent,
                ),
            ]
        )
    if failed:
        controls.extend(
            [
                ft.Icon(ft.Icons.ERROR_OUTLINE, size=14.5, color=palette.red),
                ft.Text(
                    f"{len(failed)} failed",
                    size=11,
                    weight=ft.FontWeight.W_600,
                    color=palette.red,
                ),
            ]
        )
    if not controls:
        controls.append(
            ft.Icon(
                ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED,
                size=15,
                color=palette.green,
            )
        )
    return ft.Row(
        controls,
        spacing=4,
        tight=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


@ft.component
def ToolGroupView(group: ToolGroup, palette: Palette, preview_chars: int):
    # A run is a summary by default: one live overview line, every call one
    # click away. Expanding is sticky, so it survives streaming updates.
    expanded, set_expanded = ft.use_state(False)
    hovered, hover = _use_hover()
    multiple = len(group.calls) > 1
    subagents_only = all(call.name == "subagent" for call in group.calls)
    header_bg = (
        palette.surface_hover
        if hovered
        else (
            palette.surface_raised
            if expanded
            else "transparent"
        )
    )
    return ft.Container(
        content=ft.Column(
            [
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Icon(
                                (
                                    ft.Icons.ACCOUNT_TREE_ROUNDED
                                    if subagents_only
                                    else ft.Icons.LAYERS_OUTLINED
                                ),
                                size=14.5,
                                color=(
                                    palette.accent
                                    if expanded or hovered
                                    else palette.text_tertiary
                                ),
                            ),
                            ft.Text(
                                (
                                    f"{len(group.calls)} agents"
                                    if subagents_only
                                    else f"{len(group.calls)} tools"
                                ),
                                size=12,
                                weight=ft.FontWeight.W_600,
                                color=palette.text,
                            ),
                            ft.Text(
                                _group_mix(group.calls),
                                size=11,
                                color=palette.text_tertiary,
                                style=mono_style(
                                    palette,
                                    size=11,
                                    color=palette.text_tertiary,
                                ),
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                expand=True,
                            ),
                            _group_status(group.calls, palette),
                            ft.Icon(
                                ft.Icons.EXPAND_LESS
                                if expanded
                                else ft.Icons.EXPAND_MORE,
                                size=15,
                                color=palette.text_tertiary,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    bgcolor=header_bg,
                    on_hover=hover,
                    on_click=lambda _e: set_expanded(not expanded),
                    padding=ft.Padding.symmetric(horizontal=14, vertical=9),
                    visible=multiple,
                    animate=HOVER_ANIM,
                    ink=True,
                ),
                ft.Column(
                    [
                        ToolCallView(
                            call,
                            palette,
                            preview_chars,
                            multiple,
                            key=call.id or f"call{i}",  # pyright: ignore[reportCallIssue]
                        )
                        for i, call in enumerate(group.calls)
                    ],
                    spacing=0,
                    tight=True,
                    visible=expanded or not multiple,
                ),
            ],
            spacing=0,
            tight=True,
        ),
        bgcolor=(
            palette.surface if palette.is_dark else palette.surface_raised
        ),
        border_radius=9,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
    )


@ft.component
def AssistantTurnView(
    items: tuple[AssistantItem, ...],
    palette: Palette,
    markdown: bool,
    preview_chars: int,
):
    """One assistant identity for a whole turn, including its tool loop.

    The turn's intermediate replies, tool runs, and final answer live in the
    same visual block; only the header is shared, so a long run does not repeat
    the avatar and name at every step.
    """
    body: list[ft.Control] = []
    for index, item in enumerate(items):
        if index:
            # Separates the tool loop from the answer without starting a new
            # assistant card.
            body.append(ft.Container(height=6))
        for part_index, part in enumerate(item.body):
            if isinstance(part, Segment):
                # Keyed by segment id: the live reply keeps its key when it
                # commits, so an open reasoning pane survives finalization.
                body.append(
                    SegmentView(part, palette, markdown, key=part.id)  # pyright: ignore[reportCallIssue]
                )
            else:
                body.append(
                    ToolGroupView(
                        part,
                        palette,
                        preview_chars,
                        key=f"grp{index}-{part_index}",  # pyright: ignore[reportCallIssue]
                    )
                )
        if item.live is not None:
            body.append(
                SegmentView(item.live, palette, markdown, key=item.live.id)  # pyright: ignore[reportCallIssue]
            )
    return ft.Row(
        [
            brand_mark(palette, size=26, variant="soft"),
            ft.Column(
                [
                    ft.Text(
                        "On Harness",
                        size=13,
                        weight=ft.FontWeight.W_600,
                        color=palette.text,
                        style=ft.TextStyle(letter_spacing=-0.2),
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
def ItemView(item: UserItem | NoteItem, palette: Palette):
    if isinstance(item, UserItem):
        return ft.Row(
            [
                ft.Container(
                    content=ft.Text(
                        item.text,
                        size=14,
                        color=palette.text,
                        style=ft.TextStyle(height=1.55),
                        selectable=True,
                    ),
                    bgcolor=palette.accent_soft,
                    border_radius=10,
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
                size=12,
                color=palette.text_secondary,
                style=ft.TextStyle(height=1.55),
                selectable=True,
            ),
            bgcolor=palette.surface_raised,
            border=ft.Border.only(
                left=ft.BorderSide(2.5, palette.border_strong)
            ),
            border_radius=ft.BorderRadius.only(top_right=6, bottom_right=6),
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
                            size=11,
                            weight=ft.FontWeight.W_500,
                            color=palette.text_secondary,
                        ),
                    ],
                    spacing=7,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=palette.surface_raised,
                border_radius=999,
                padding=ft.Padding.symmetric(horizontal=11, vertical=4.5),
            )
        ],
        alignment=ft.MainAxisAlignment.CENTER,
    )


MemoItem = ft.memo(ItemView)
MemoAssistantTurn = ft.memo(AssistantTurnView)


_SUGGESTIONS = (
    (
        "EXPLORE",
        ft.Icons.EXPLORE_OUTLINED,
        "Explore this codebase",
        "Get a guided tour of the entry points and core modules.",
        "Give me a tour of this codebase: entry points, core modules, "
        "and how they fit together.",
    ),
    (
        "DEBUG",
        ft.Icons.BUG_REPORT_OUTLINED,
        "Find and fix a bug",
        "Run the tests, inspect the first failure, and propose a fix.",
        "Run the tests, find the first failure, and propose a fix.",
    ),
    (
        "BUILD",
        ft.Icons.ADD_BOX_OUTLINED,
        "Build a feature",
        "Start from a goal and let the agent plan the changes.",
        "Help me add a feature. Start by asking what I want to build.",
    ),
)


@ft.component
def EmptyStateView(
    palette: Palette,
    workspace_name: str,
    on_prompt: Callable[[str], None],
    configured: bool = True,
    on_connect: Callable[[], None] | None = None,
    content_width: int = DEFAULT_CONTENT_WIDTH,
):
    hovered_idx, set_hovered_idx = ft.use_state(-1)

    # Left-aligned workbench identity header anchored to the shared reading rail.
    hero = ft.Row(
        [
            brand_mark(palette, size=40, variant="soft"),
            ft.Container(width=1, height=26, bgcolor=palette.border_strong),
            ft.Column(
                [
                    ft.Text(
                        "ACTIVE WORKSPACE",
                        size=9.5,
                        weight=ft.FontWeight.W_600,
                        color=palette.text_tertiary,
                        style=ft.TextStyle(letter_spacing=1.1),
                    ),
                    ft.Row(
                        [
                            ft.Text(
                                workspace_name or "workspace",
                                size=12.5,
                                style=mono_style(
                                    palette,
                                    size=12.5,
                                    weight=ft.FontWeight.W_600,
                                    color=palette.text,
                                ),
                            ),
                            ft.Container(
                                content=ft.Row(
                                    [
                                        ft.Container(
                                            width=6,
                                            height=6,
                                            bgcolor=(
                                                palette.green
                                                if configured
                                                else palette.yellow
                                            ),
                                            border_radius=3,
                                        ),
                                        ft.Text(
                                            "Ready"
                                            if configured
                                            else "Needs model",
                                            size=10.5,
                                            weight=ft.FontWeight.W_600,
                                            color=(
                                                palette.green
                                                if configured
                                                else palette.yellow
                                            ),
                                        ),
                                    ],
                                    spacing=5,
                                    tight=True,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                bgcolor=ft.Colors.with_opacity(
                                    0.10,
                                    palette.green
                                    if configured
                                    else palette.yellow,
                                ),
                                border_radius=5,
                                padding=ft.Padding.symmetric(
                                    horizontal=7, vertical=2
                                ),
                            ),
                        ],
                        spacing=8,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=2,
                tight=True,
            ),
        ],
        spacing=14,
        tight=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )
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
                    shape=ft.RoundedRectangleBorder(radius=7),
                    padding=ft.Padding.symmetric(horizontal=20, vertical=12),
                    text_style=ft.TextStyle(
                        size=13, weight=ft.FontWeight.W_600
                    ),
                ),
                on_click=lambda _e, open_settings=on_connect: open_settings(),
            )
        return ft.Container(
            expand=True,
            alignment=ft.Alignment.CENTER,
            padding=ft.Padding.symmetric(horizontal=24),
            content=ft.Column(
                [
                    hero,
                    ft.Column(
                        [
                            ft.Text(
                                "Connect a model to get started",
                                size=27,
                                weight=ft.FontWeight.W_700,
                                color=palette.text,
                                style=ft.TextStyle(
                                    letter_spacing=-0.75, height=1.18
                                ),
                            ),
                            ft.Text(
                                "Add a provider connection and API key in "
                                "Settings, then On Harness can read, edit, "
                                f"and run commands in {workspace_name}.",
                                size=13.5,
                                color=palette.text_secondary,
                                style=ft.TextStyle(height=1.55),
                            ),
                        ],
                        spacing=8,
                        horizontal_alignment=ft.CrossAxisAlignment.START,
                    ),
                    *([connect] if connect is not None else []),
                ],
                width=content_width,
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.START,
                spacing=20,
            ),
        )

    cards = []
    for index, (kicker, icon, title, subtitle, prompt) in enumerate(
        _SUGGESTIONS
    ):
        is_hovered = hovered_idx == index

        def make_hover(idx: int):
            def _on_hover(event: object) -> None:
                if _hover_on(event):
                    set_hovered_idx(idx)
                elif hovered_idx == idx:
                    set_hovered_idx(-1)

            return _on_hover

        cards.append(
            ft.Container(
                content=ft.Column(
                    [
                        # Signature 2px flat top accent bar: subtle hairline at
                        # rest, illuminates cleanly to accent on hover.
                        ft.Container(
                            height=2.5,
                            bgcolor=(
                                palette.accent
                                if is_hovered
                                else palette.border
                            ),
                            animate=HOVER_ANIM,
                        ),
                        ft.Container(
                            padding=ft.Padding.all(15),
                            content=ft.Column(
                                [
                                    ft.Row(
                                        [
                                            ft.Row(
                                                [
                                                    ft.Icon(
                                                        icon,
                                                        size=15,
                                                        color=(
                                                            palette.accent
                                                            if is_hovered
                                                            else palette.text_secondary
                                                        ),
                                                    ),
                                                    ft.Text(
                                                        kicker,
                                                        size=10,
                                                        style=mono_style(
                                                            palette,
                                                            size=10,
                                                            weight=ft.FontWeight.W_600,
                                                            letter_spacing=0.9,
                                                            color=(
                                                                palette.accent
                                                                if is_hovered
                                                                else palette.text_tertiary
                                                            ),
                                                        ),
                                                    ),
                                                ],
                                                spacing=6,
                                                tight=True,
                                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                            ),
                                            ft.Icon(
                                                ft.Icons.ARROW_FORWARD_ROUNDED,
                                                size=14.5,
                                                color=(
                                                    palette.accent
                                                    if is_hovered
                                                    else palette.text_tertiary
                                                ),
                                                opacity=1.0
                                                if is_hovered
                                                else 0.32,
                                                animate_opacity=HOVER_ANIM,
                                            ),
                                        ],
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                    ft.Container(
                                        margin=ft.Margin.only(top=11),
                                        content=ft.Column(
                                            [
                                                ft.Text(
                                                    title,
                                                    size=13.5,
                                                    weight=ft.FontWeight.W_600,
                                                    color=palette.text,
                                                    style=ft.TextStyle(
                                                        letter_spacing=-0.2
                                                    ),
                                                ),
                                                ft.Text(
                                                    subtitle,
                                                    size=12,
                                                    color=palette.text_secondary,
                                                    style=ft.TextStyle(
                                                        height=1.45
                                                    ),
                                                ),
                                            ],
                                            spacing=4,
                                            tight=True,
                                        ),
                                    ),
                                ],
                                spacing=0,
                                tight=True,
                                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                            ),
                        ),
                    ],
                    spacing=0,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
                bgcolor=(
                    palette.surface_raised
                    if is_hovered and palette.is_dark
                    else palette.accent_soft
                    if is_hovered and not palette.is_dark
                    else palette.surface
                    if palette.is_dark
                    else palette.surface_raised
                ),
                border_radius=9,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                animate=HOVER_ANIM,
                expand=True,
                on_hover=make_hover(index),
                on_click=lambda _e, p=prompt: on_prompt(p),
                ink=True,
            )
        )
    return ft.Container(
        expand=True,
        alignment=ft.Alignment.CENTER,
        padding=ft.Padding.symmetric(horizontal=24),
        content=ft.Column(
            [
                hero,
                ft.Column(
                    [
                        ft.Text(
                            "What would you like to build?",
                            size=28,
                            weight=ft.FontWeight.W_700,
                            color=palette.text,
                            style=ft.TextStyle(
                                letter_spacing=-0.85, height=1.15
                            ),
                        ),
                        ft.Text(
                            "On Harness can read, edit, and run commands "
                            f"in {workspace_name}.",
                            size=13.5,
                            color=palette.text_secondary,
                            style=ft.TextStyle(height=1.5),
                        ),
                    ],
                    spacing=6,
                    horizontal_alignment=ft.CrossAxisAlignment.START,
                ),
                ft.Row(
                    cards,
                    spacing=12,
                    width=content_width,
                    alignment=ft.MainAxisAlignment.START,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
            ],
            width=content_width,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.START,
            spacing=20,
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
    busy: bool = False,
):
    if not items and not busy:
        return EmptyStateView(
            palette,
            workspace_name,
            on_prompt,
            configured,
            on_connect,
            content_width,
        )
    children: list[ft.Control] = []
    turn: list[AssistantItem] = []

    def flush_turn() -> None:
        if not turn:
            return
        children.append(
            MemoAssistantTurn(
                tuple(turn),
                palette,
                markdown,
                preview_chars,
                key=f"turn-{turn[0].id}",
            )
        )
        turn.clear()

    for item in items:
        if isinstance(item, AssistantItem):
            turn.append(item)
            continue
        flush_turn()
        children.append(MemoItem(item, palette, key=item.id))
    flush_turn()
    # One turn-level spinner: the agent is still working until it gives a final
    # answer (busy clears at end_turn). Not per-tool — covers the whole turn.
    if busy:
        children.append(
            ft.Container(
                content=ft.Row(
                    [
                        ft.ProgressRing(
                            width=13,
                            height=13,
                            stroke_width=1.8,
                            color=palette.accent,
                        ),
                        ft.Text(
                            "Working…",
                            size=12,
                            color=palette.text_tertiary,
                        ),
                    ],
                    spacing=8,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                margin=ft.Margin.only(left=38),
            )
        )
    return ft.ListView(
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
        padding=ft.Padding.symmetric(horizontal=24, vertical=24),
    )
