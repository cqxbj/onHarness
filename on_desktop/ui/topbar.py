"""Top bar widget: sidebar toggle, back button, and the conversation title."""

from __future__ import annotations

from collections.abc import Callable

import flet as ft

from .sidebar import SidebarToggleButton
from .theme import DEFAULT_CONTENT_WIDTH, Palette


@ft.component
def TopBarView(
    palette: Palette,
    *,
    content_width: int = DEFAULT_CONTENT_WIDTH,
    title: str,
    subtitle: str,
    show_back: bool,
    on_back: Callable[[], None],
    sidebar_open: bool = True,
    on_toggle_sidebar: Callable[[], None] | None = None,
):
    # Only show the expand button in the top bar while the sidebar is collapsed;
    # when open, the collapse button lives inside the sidebar header itself.
    show_expand = (not sidebar_open) and (on_toggle_sidebar is not None)
    toggle_button: ft.Control = (
        SidebarToggleButton(
            palette,
            sidebar_open=False,
            on_click=on_toggle_sidebar,
        )
        if show_expand and on_toggle_sidebar is not None
        else ft.Container(width=28)
    )
    title_row = ft.Row(
        width=content_width,
        controls=[
            ft.IconButton(
                icon=ft.Icons.ARROW_BACK,
                icon_size=20,
                icon_color=palette.text_secondary,
                visible=show_back,
                tooltip="Back",
                on_click=lambda _e: on_back(),
            ),
            ft.Column(
                [
                    ft.Text(
                        title,
                        size=16,
                        weight=ft.FontWeight.W_600,
                        color=palette.text,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    ft.Text(
                        subtitle,
                        size=11,
                        color=palette.text_tertiary,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                ],
                spacing=0,
                tight=True,
                expand=True,
            ),
        ],
        spacing=10,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )
    return ft.Container(
        height=60,
        padding=ft.Padding.symmetric(horizontal=12),
        border=ft.Border.only(
            bottom=ft.BorderSide(width=1, color=palette.border)
        ),
        content=ft.Row(
            controls=[
                toggle_button,
                ft.Container(
                    content=title_row,
                    alignment=ft.Alignment.CENTER,
                    expand=True,
                ),
                # Mirror the left toggle slot so the title aligns with the
                # centered transcript/composer column below.
                ft.Container(width=28),
            ],
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )
