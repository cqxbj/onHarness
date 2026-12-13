"""Top bar widget: sidebar toggle, back button, and the conversation title."""

from __future__ import annotations

from collections.abc import Callable

import flet as ft

from .sidebar import SidebarToggleButton, _use_hover
from .theme import DEFAULT_CONTENT_WIDTH, HOVER_ANIM, Palette


@ft.component
def _BackButton(palette: Palette, on_click: Callable[[], None]):
    """Compact 28x28 hoverable back button matching SidebarToggleButton."""
    hovered, hover = _use_hover()
    return ft.Container(
        width=28,
        height=28,
        border_radius=7,
        alignment=ft.Alignment.CENTER,
        bgcolor=palette.surface_hover if hovered else "transparent",
        animate=HOVER_ANIM,
        content=ft.Icon(
            ft.Icons.ARROW_BACK_ROUNDED,
            size=17,
            color=palette.text if hovered else palette.text_secondary,
        ),
        tooltip="Back to conversation",
        ink=True,
        on_hover=hover,
        on_click=lambda _e: on_click(),
    )


@ft.component
def _NewSessionIconButton(
    palette: Palette,
    *,
    workspace_name: str,
    on_click: Callable[[], None],
):
    """Compact 28x28 new-session trigger shown when the sidebar is collapsed."""
    hovered, hover = _use_hover()
    return ft.Container(
        data="topbar-new-session",
        width=28,
        height=28,
        border_radius=7,
        alignment=ft.Alignment.CENTER,
        bgcolor=palette.accent_soft if hovered else "transparent",
        animate=HOVER_ANIM,
        content=ft.Icon(
            ft.Icons.EDIT_SQUARE,
            size=15.5,
            color=palette.accent if hovered else palette.text_secondary,
        ),
        tooltip=(
            f"New session in {workspace_name} · ⌘N"
            if workspace_name
            else "New session · ⌘N"
        ),
        ink=True,
        on_hover=hover,
        on_click=lambda _e: on_click(),
    )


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
    on_new_chat: Callable[[], None] | None = None,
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
    # Mirror the left 28px slot so the centered title stays aligned; when the
    # sidebar is collapsed on a chat page, surface a project-scoped trigger.
    trailing_action: ft.Control = (
        _NewSessionIconButton(
            palette,
            workspace_name="" if show_back else subtitle,
            on_click=on_new_chat,
        )
        if (not sidebar_open) and (not show_back) and on_new_chat is not None
        else ft.Container(width=28)
    )
    subtitle_control: ft.Control = (
        ft.Text(
            subtitle,
            size=11.5,
            color=palette.text_tertiary,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        if show_back or not subtitle
        else ft.Row(
            [
                ft.Icon(
                    ft.Icons.FOLDER_OUTLINED,
                    size=12,
                    color=palette.text_tertiary,
                ),
                ft.Text(
                    subtitle,
                    size=11.5,
                    weight=ft.FontWeight.W_500,
                    color=palette.text_tertiary,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
    )
    row_items: list[ft.Control] = []
    if show_back:
        row_items.append(_BackButton(palette, on_back))
    row_items.append(
        ft.Column(
            [
                ft.Text(
                    title,
                    size=14.5,
                    weight=ft.FontWeight.W_600,
                    color=palette.text,
                    style=ft.TextStyle(letter_spacing=-0.2),
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
                subtitle_control,
            ],
            spacing=2,
            tight=True,
            expand=True,
        )
    )
    title_row = ft.Row(
        width=content_width,
        controls=row_items,
        spacing=10,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )
    return ft.Container(
        height=52,
        padding=ft.Padding.symmetric(horizontal=12),
        bgcolor=palette.bg,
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
                trailing_action,
            ],
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )
