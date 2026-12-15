"""Imperative page-overlay autocomplete dropdown for /command and @file."""

from __future__ import annotations

from collections.abc import Callable

import flet as ft

from ..state.ui_state import Suggestions
from .theme import (
    MONO_FONT,
    SIDEBAR_WIDTH,
    Palette,
    content_width_for,
    mono_style,
    popover_shadow,
)


def build_autocomplete_dropdown(
    palette: Palette,
    *,
    suggestions: Suggestions,
    highlight: int,
    page_width: float,
    sidebar_open: bool,
    composer_text: str,
    on_pick: Callable[[str], None],
) -> ft.Container:
    """Build the positioned overlay card placed directly above the composer."""
    sidebar_w = SIDEBAR_WIDTH if sidebar_open else 0
    left_frame = 0 if sidebar_open else 8
    right_frame = 8
    if page_width > sidebar_w + left_frame + right_frame:
        main_width = page_width - sidebar_w - left_frame - right_frame
        column = content_width_for(page_width, sidebar_open=sidebar_open)
        side = max(24.0, (main_width - column) / 2)
        left = sidebar_w + left_frame + side
        right = right_frame + side
    else:
        left = sidebar_w + left_frame + 24
        right = right_frame + 24
    lines = min(8, max(1, composer_text.count("\n") + 1))
    bottom = 152 + (lines - 1) * 21
    is_command = suggestions.mode == "command"
    mode_icon = (
        ft.Icons.TERMINAL_ROUNDED
        if is_command
        else ft.Icons.INSERT_DRIVE_FILE_OUTLINED
    )
    header = ft.Container(
        content=ft.Row(
            [
                ft.Text(
                    "COMMANDS" if is_command else "WORKSPACE FILES",
                    size=palette.fs(9.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text_tertiary,
                    style=ft.TextStyle(letter_spacing=1.0),
                    expand=True,
                ),
                ft.Text(
                    "↑↓ navigate · ↵ select",
                    size=palette.fs(9.5),
                    font_family=MONO_FONT,
                    style=mono_style(
                        palette, size=9.5, color=palette.text_tertiary
                    ),
                ),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        padding=ft.Padding.only(left=10, right=10, top=6, bottom=6),
        border=ft.Border.only(bottom=ft.BorderSide(1, palette.border)),
    )
    rows = []
    for index, item in enumerate(suggestions.items):
        selected = index == highlight
        if is_command and "  ·  " in item.label:
            cmd_part, desc_part = item.label.split("  ·  ", 1)
            label_controls: list[ft.Control] = [
                ft.Text(
                    cmd_part,
                    size=palette.fs(12),
                    font_family=MONO_FONT,
                    style=mono_style(
                        palette,
                        size=12,
                        weight=ft.FontWeight.W_600,
                        color=palette.accent if selected else palette.text,
                    ),
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
                ft.Text(
                    desc_part,
                    size=palette.fs(11.5),
                    color=palette.text_tertiary,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
            ]
        else:
            label_controls = [
                ft.Text(
                    item.label,
                    size=palette.fs(12),
                    font_family=MONO_FONT,
                    style=mono_style(
                        palette,
                        size=12,
                        weight=(
                            ft.FontWeight.W_600
                            if selected
                            else ft.FontWeight.W_400
                        ),
                        color=(
                            palette.text
                            if selected
                            else palette.text_secondary
                        ),
                    ),
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                )
            ]
        rows.append(
            ft.Container(
                content=ft.Row(
                    [
                        ft.Container(
                            width=2.5,
                            height=14,
                            border_radius=2,
                            bgcolor=(
                                palette.accent if selected else "transparent"
                            ),
                        ),
                        ft.Icon(
                            mode_icon,
                            size=14,
                            color=(
                                palette.accent
                                if selected
                                else palette.text_tertiary
                            ),
                        ),
                        *label_controls,
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding.only(left=6, right=10, top=7, bottom=7),
                border_radius=7,
                ink=True,
                bgcolor=palette.accent_soft if selected else None,
                on_click=lambda _e, v=item.value: on_pick(v),
            )
        )
    return ft.Container(
        content=ft.Column(
            [
                header,
                ft.Container(
                    content=ft.Column(
                        rows,
                        spacing=2,
                        tight=True,
                        scroll=ft.ScrollMode.AUTO,
                        height=min(len(rows) * 35 + 4, 320),
                    ),
                    padding=ft.Padding.all(5),
                ),
            ],
            spacing=0,
            tight=True,
        ),
        left=left,
        right=right,
        bottom=bottom,
        bgcolor=palette.surface_raised if palette.is_dark else palette.surface,
        border=ft.Border.all(1, palette.border_strong),
        border_radius=10,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        shadow=popover_shadow(palette),
    )
