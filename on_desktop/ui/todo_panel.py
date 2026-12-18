"""Composer todo entry and expanded read-only checklist panel."""

from __future__ import annotations

from collections.abc import Callable, Mapping

import flet as ft

from ..formatting import truncate
from .sidebar import _use_hover
from .theme import (
    DEFAULT_CONTENT_WIDTH,
    HOVER_ANIM,
    MONO_FONT,
    Palette,
    mono_style,
    popover_shadow,
)


@ft.component
def TodoTrigger(
    palette: Palette,
    *,
    todos: tuple[Mapping[str, str], ...],
    expanded: bool,
    on_toggle: Callable[[], None],
    compact: bool = False,
):
    """Compact Todo entry for the composer top-right utility slot."""
    hovered, hover = _use_hover()
    total = len(todos)
    completed = sum(
        1 for item in todos if str(item.get("status") or "") == "completed"
    )
    active = next(
        (
            str(item.get("content") or "")
            for item in todos
            if str(item.get("status") or "") == "in_progress"
        ),
        "",
    )
    pending = next(
        (
            str(item.get("content") or "")
            for item in todos
            if str(item.get("status") or "") == "pending"
        ),
        "",
    )
    all_done = total > 0 and completed == total
    if active:
        summary = active
    elif all_done:
        summary = "All done"
    elif pending:
        summary = f"Next: {pending}"
    else:
        summary = ""
    icon_color = palette.green if all_done else palette.accent
    controls: list[ft.Control] = [
        ft.Icon(
            ft.Icons.CHECK_CIRCLE_ROUNDED
            if all_done
            else ft.Icons.CHECKLIST_ROUNDED,
            size=13.5,
            color=icon_color,
        ),
        ft.Text(
            "Todo",
            size=palette.fs(11.5),
            weight=ft.FontWeight.W_600,
            color=palette.text,
        ),
        ft.Text(
            f"{completed}/{total}",
            size=palette.fs(11),
            font_family=MONO_FONT,
            style=mono_style(
                palette,
                size=11,
                weight=ft.FontWeight.W_500,
                color=palette.text_secondary,
            ),
        ),
    ]
    if summary and not compact:
        controls.extend(
            [
                ft.Text(
                    "·",
                    size=palette.fs(11),
                    color=palette.text_tertiary,
                ),
                ft.Text(
                    truncate(summary, 30),
                    size=palette.fs(11.5),
                    color=palette.text_secondary,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
            ]
        )
    controls.append(
        ft.Icon(
            ft.Icons.EXPAND_LESS if expanded else ft.Icons.EXPAND_MORE,
            size=15,
            color=palette.accent if hovered else palette.text_tertiary,
        )
    )
    return ft.Container(
        data="todo-trigger",
        content=ft.Row(
            controls,
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=palette.accent_soft if hovered else palette.surface_raised,
        border_radius=7,
        padding=ft.Padding.only(left=9, right=6, top=4.5, bottom=4.5),
        animate=HOVER_ANIM,
        ink=True,
        tooltip="Collapse todo list" if expanded else "Expand todo list",
        on_hover=hover,
        on_click=lambda _e: on_toggle(),
    )


@ft.component
def TodoPanel(
    palette: Palette,
    *,
    todos: tuple[Mapping[str, str], ...],
    content_width: int = DEFAULT_CONTENT_WIDTH,
    on_close: Callable[[], None] | None = None,
):
    """Expanded read-only checklist card, right-aligned under the trigger."""
    total = len(todos)
    completed = sum(
        1 for item in todos if str(item.get("status") or "") == "completed"
    )
    all_done = total > 0 and completed == total
    rows: list[ft.Control] = []
    line_height = round(17 * palette.font_scale)
    estimated_height = 0
    for index, item in enumerate(todos):
        content = str(item.get("content") or "")
        status = str(item.get("status") or "")
        if status == "completed":
            icon = ft.Icon(
                ft.Icons.CHECK_CIRCLE_ROUNDED,
                size=14,
                color=palette.text_tertiary,
            )
            text_color = palette.text_tertiary
            decoration: ft.TextDecoration | None = (
                ft.TextDecoration.LINE_THROUGH
            )
            weight = ft.FontWeight.W_400
        elif status == "in_progress":
            icon = ft.Icon(
                ft.Icons.RADIO_BUTTON_CHECKED_ROUNDED,
                size=14,
                color=palette.accent,
            )
            text_color = palette.text
            decoration = None
            weight = ft.FontWeight.W_600
        else:
            icon = ft.Icon(
                ft.Icons.RADIO_BUTTON_UNCHECKED_ROUNDED,
                size=14,
                color=palette.text_tertiary,
            )
            text_color = palette.text_secondary
            decoration = None
            weight = ft.FontWeight.W_400
        wrapped_lines = max(1, (len(content) + 37) // 38)
        estimated_height += wrapped_lines * line_height + (6 if index else 0)
        rows.append(
            ft.Row(
                [
                    ft.Container(
                        content=icon,
                        padding=ft.Padding.only(top=1.5),
                    ),
                    ft.Text(
                        content,
                        size=palette.fs(12),
                        color=text_color,
                        weight=weight,
                        style=(
                            ft.TextStyle(decoration=decoration)
                            if decoration is not None
                            else None
                        ),
                        expand=True,
                    ),
                ],
                spacing=8,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.START,
            )
        )
    header_controls: list[ft.Control] = [
        ft.Icon(
            ft.Icons.CHECK_CIRCLE_ROUNDED
            if all_done
            else ft.Icons.CHECKLIST_ROUNDED,
            size=14,
            color=palette.green if all_done else palette.accent,
        ),
        ft.Text(
            "Todo",
            size=palette.fs(11.5),
            weight=ft.FontWeight.W_600,
            color=palette.text,
        ),
        ft.Text(
            f"{completed}/{total}",
            size=palette.fs(11),
            font_family=MONO_FONT,
            style=mono_style(
                palette,
                size=11,
                weight=ft.FontWeight.W_500,
                color=palette.green if all_done else palette.text_secondary,
            ),
            expand=True,
        ),
    ]
    if on_close is not None:
        header_controls.append(
            ft.IconButton(
                data="todo-panel-close",
                icon=ft.Icons.CLOSE_ROUNDED,
                icon_size=14,
                icon_color=palette.text_tertiary,
                tooltip="Close todo list",
                style=ft.ButtonStyle(
                    padding=ft.Padding.all(2),
                    overlay_color=palette.surface_hover,
                ),
                width=22,
                height=22,
                on_click=lambda _e: on_close(),
            )
        )
    list_height = 220 if estimated_height > 220 else None
    return ft.Container(
        data="todo-panel",
        width=min(380, content_width),
        bgcolor=palette.surface_raised if palette.is_dark else palette.surface,
        border=ft.Border.all(1, palette.border_strong),
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=12, vertical=9),
        shadow=popover_shadow(palette),
        content=ft.Column(
            [
                ft.Row(
                    header_controls,
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Divider(height=1, thickness=1, color=palette.border),
                ft.Column(
                    rows,
                    spacing=6,
                    tight=True,
                    scroll=ft.ScrollMode.AUTO,
                    height=list_height,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            ],
            spacing=8,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        ),
    )
