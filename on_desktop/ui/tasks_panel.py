"""Composer background-tasks entry and expanded read-only running-tasks panel."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import flet as ft

from ..formatting import format_elapsed, truncate
from .sidebar import _use_hover
from .theme import (
    DEFAULT_CONTENT_WIDTH,
    HOVER_ANIM,
    MONO_FONT,
    Palette,
    mono_style,
    popover_shadow,
)


def _short_label(text: str, limit: int = 38) -> str:
    return truncate(" ".join(str(text).split()), limit)


@ft.component
def TasksTrigger(
    palette: Palette,
    *,
    tasks: tuple[Any, ...],
    expanded: bool,
    on_toggle: Callable[[], None],
    compact: bool = False,
):
    """Compact running-tasks entry for the composer top-right utility slot."""
    hovered, hover = _use_hover()
    count = len(tasks)
    controls: list[ft.Control] = [
        ft.ProgressRing(
            width=11,
            height=11,
            stroke_width=1.8,
            color=palette.accent,
        ),
        ft.Text(
            "Tasks",
            size=palette.fs(11.5),
            weight=ft.FontWeight.W_600,
            color=palette.text,
        ),
        ft.Text(
            str(count),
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
    if tasks and not compact:
        controls.extend(
            [
                ft.Text(
                    "·",
                    size=palette.fs(11),
                    color=palette.text_tertiary,
                ),
                ft.Text(
                    _short_label(tasks[0].label, 24),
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
        data="tasks-trigger",
        content=ft.Row(
            controls,
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=palette.accent_soft if hovered else palette.surface_raised,
        border_radius=8,
        padding=ft.Padding.only(left=8, right=5, top=4.5, bottom=4.5),
        animate=HOVER_ANIM,
        ink=True,
        tooltip="Collapse background tasks" if expanded else "Expand background tasks",
        on_hover=hover,
        on_click=lambda _e: on_toggle(),
    )


@ft.component
def TasksPanel(
    palette: Palette,
    *,
    tasks: tuple[Any, ...],
    now: int = 0,
    content_width: int = DEFAULT_CONTENT_WIDTH,
    on_close: Callable[[], None] | None = None,
):
    """Expanded read-only running-tasks card overlaid above the composer."""
    clock = now if now > 0 else int(time.time())
    rows: list[ft.Control] = []
    for item in tasks:
        elapsed = format_elapsed(max(0, clock - float(item.started_at)))
        rows.append(
            ft.Row(
                [
                    ft.Container(
                        content=ft.ProgressRing(
                            width=12,
                            height=12,
                            stroke_width=1.8,
                            color=palette.accent,
                        ),
                        padding=ft.Padding.only(top=2.5),
                    ),
                    ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Text(
                                        item.id,
                                        size=palette.fs(11),
                                        font_family=MONO_FONT,
                                        style=mono_style(
                                            palette,
                                            size=11,
                                            weight=ft.FontWeight.W_600,
                                            color=palette.accent,
                                        ),
                                    ),
                                    ft.Text(
                                        item.kind,
                                        size=palette.fs(11),
                                        color=palette.text_tertiary,
                                    ),
                                    ft.Container(expand=True),
                                    ft.Text(
                                        elapsed,
                                        size=palette.fs(11),
                                        font_family=MONO_FONT,
                                        style=mono_style(
                                            palette,
                                            size=11,
                                            weight=ft.FontWeight.W_500,
                                            color=palette.text_secondary,
                                        ),
                                    ),
                                ],
                                spacing=6,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Text(
                                _short_label(item.label, 80),
                                size=palette.fs(12),
                                color=palette.text,
                                max_lines=2,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                        ],
                        spacing=2,
                        tight=True,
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
            ft.Icons.WORK_HISTORY_ROUNDED,
            size=14,
            color=palette.accent,
        ),
        ft.Text(
            "Tasks",
            size=palette.fs(11.5),
            weight=ft.FontWeight.W_600,
            color=palette.text,
        ),
        ft.Text(
            f"{len(tasks)} running",
            size=palette.fs(11),
            font_family=MONO_FONT,
            style=mono_style(
                palette,
                size=11,
                weight=ft.FontWeight.W_500,
                color=palette.text_secondary,
            ),
            expand=True,
        ),
    ]
    if on_close is not None:
        header_controls.append(
            ft.IconButton(
                data="tasks-panel-close",
                icon=ft.Icons.CLOSE_ROUNDED,
                icon_size=14,
                icon_color=palette.text_tertiary,
                tooltip="Close background tasks",
                style=ft.ButtonStyle(
                    padding=ft.Padding.all(2),
                    overlay_color=palette.surface_hover,
                ),
                width=22,
                height=22,
                on_click=lambda _e: on_close(),
            )
        )
    list_height = 220 if len(rows) > 4 else None
    return ft.Container(
        data="tasks-panel",
        width=min(380, content_width),
        bgcolor=palette.surface_raised if palette.is_dark else palette.surface,
        border=ft.Border.all(1, palette.border_strong),
        border_radius=12,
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
                    spacing=8,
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
