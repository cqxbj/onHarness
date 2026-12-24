"""Top bar widget: unified drag bar, sidebar toggle, back navigation, and title."""

from __future__ import annotations

from collections.abc import Callable

import flet as ft

from .sidebar import SidebarToggleButton, _use_hover
from .theme import (
    DEFAULT_CONTENT_WIDTH,
    HOVER_ANIM,
    RADIUS_CONTROL,
    Palette,
)

# Horizontal clearance for the native macOS traffic lights when the sidebar is
# collapsed inside the framed inset canvas under a hidden titlebar.
_MACOS_TRAFFIC_LIGHTS_INSET = 64


@ft.component
def _BackButton(
    palette: Palette,
    on_click: Callable[[], None],
    *,
    tooltip: str = "Back to conversation",
):
    """Compact 28x28 hoverable back button matching SidebarToggleButton."""
    hovered, hover = _use_hover()
    return ft.Container(
        data="topbar-back",
        width=28,
        height=28,
        border_radius=RADIUS_CONTROL,
        alignment=ft.Alignment.CENTER,
        bgcolor=palette.surface_hover if hovered else "transparent",
        animate=HOVER_ANIM,
        content=ft.Icon(
            ft.Icons.ARROW_BACK_ROUNDED,
            size=16,
            color=palette.text if hovered else palette.text_secondary,
        ),
        tooltip=tooltip,
        ink=True,
        on_hover=hover,
        on_click=lambda _e: on_click(),
    )


@ft.component
def _NewSessionButton(palette: Palette, on_click: Callable[[], None]):
    """Compact 28x28 hoverable new-session button."""
    hovered, hover = _use_hover()
    return ft.Container(
        data="topbar-new-session",
        width=28,
        height=28,
        border_radius=RADIUS_CONTROL,
        alignment=ft.Alignment.CENTER,
        bgcolor=palette.surface_hover if hovered else "transparent",
        animate=HOVER_ANIM,
        content=ft.Icon(
            ft.Icons.ADD_COMMENT_ROUNDED,
            size=17,
            color=palette.text if hovered else palette.text_secondary,
        ),
        tooltip="New session · ⌘N",
        ink=True,
        on_hover=hover,
        on_click=lambda _e: on_click(),
    )


@ft.component
def _TopBarMenu(palette: Palette, items: list[ft.Control]):
    """Subtle icon-only menu trigger in the top bar."""
    hovered, hover = _use_hover()
    return ft.PopupMenuButton(
        content=ft.Container(
            data="topbar-more",
            width=28,
            height=28,
            border_radius=RADIUS_CONTROL,
            alignment=ft.Alignment.CENTER,
            bgcolor=palette.surface_hover if hovered else "transparent",
            animate=HOVER_ANIM,
            on_hover=hover,
            content=ft.Icon(
                ft.Icons.MORE_VERT_ROUNDED,
                size=20,
                color=palette.text if hovered else palette.text_secondary,
            ),
        ),
        bgcolor=(palette.surface_raised if palette.is_dark else palette.surface),
        elevation=4,
        padding=0,
        menu_position=ft.PopupMenuPosition.UNDER,
        shape=ft.RoundedRectangleBorder(radius=10),
        tooltip="Menu · Browser Use & Settings",
        items=items,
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
    back_tooltip: str = "Back to conversation",
    is_chat: bool | None = None,
    sidebar_open: bool = True,
    on_toggle_sidebar: Callable[[], None] | None = None,
    on_open_settings: Callable[[], None] | None = None,
    on_open_browser: Callable[[], None] | None = None,
    on_new_session: Callable[[], None] | None = None,
    macos_inset: bool = False,
    full_width: bool = False,
):
    chat_mode = (not show_back) if is_chat is None else is_chat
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
        else ft.Container(width=0 if full_width else 28)
    )
    menu_items: list[ft.Control] = []
    if on_open_browser is not None:
        menu_items.append(
            ft.PopupMenuItem(
                data="topbar-browser",
                height=34,
                on_click=lambda _e: on_open_browser(),
                content=ft.Row(
                    [
                        ft.Icon(
                            ft.Icons.AUTO_AWESOME_ROUNDED,
                            size=15,
                            color=palette.text_secondary,
                        ),
                        ft.Text(
                            "Browser Use",
                            size=palette.fs(12),
                            weight=ft.FontWeight.W_500,
                            color=palette.text,
                        ),
                    ],
                    spacing=8,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
        )
    if on_open_settings is not None:
        menu_items.append(
            ft.PopupMenuItem(
                height=34,
                on_click=lambda _e: on_open_settings(),
                content=ft.Row(
                    [
                        ft.Icon(
                            ft.Icons.SETTINGS_OUTLINED,
                            size=15,
                            color=palette.text_secondary,
                        ),
                        ft.Text(
                            "Settings",
                            size=palette.fs(12),
                            weight=ft.FontWeight.W_500,
                            color=palette.text,
                        ),
                    ],
                    spacing=8,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
        )
    trailing_controls: list[ft.Control] = []
    if on_new_session is not None:
        trailing_controls.append(_NewSessionButton(palette, on_new_session))
    if menu_items:
        trailing_controls.append(_TopBarMenu(palette, menu_items))
    trailing_slot: ft.Control = (
        ft.Container(
            padding=ft.Padding.only(right=20),
            content=ft.Row(
                trailing_controls,
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        if trailing_controls
        else ft.Container(width=28)
    )

    row_items: list[ft.Control] = []
    if show_back:
        row_items.append(_BackButton(palette, on_back, tooltip=back_tooltip))

    if not chat_mode:
        settings_title: ft.Control = ft.Row(
            [
                ft.Text(
                    title,
                    size=palette.fs(14.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text,
                    style=ft.TextStyle(letter_spacing=-0.3),
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
                *(
                    [
                        ft.Text(
                            "·",
                            size=palette.fs(12),
                            color=palette.text_tertiary,
                        ),
                        ft.Text(
                            subtitle,
                            size=palette.fs(12),
                            color=palette.text_tertiary,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                            expand=True,
                        ),
                    ]
                    if subtitle
                    else []
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            expand=True,
        )
        row_items.append(
            ft.WindowDragArea(content=settings_title, expand=True)
            if macos_inset
            else settings_title
        )
    else:
        chat_title_controls: list[ft.Control] = [
            ft.Text(
                title,
                size=palette.fs(14.5),
                weight=ft.FontWeight.W_600,
                color=palette.text,
                style=ft.TextStyle(letter_spacing=-0.3),
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
                expand=True,
            )
        ]
        chat_title: ft.Control = ft.Row(
            chat_title_controls,
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            expand=True,
        )
        row_items.append(
            ft.WindowDragArea(content=chat_title, expand=True)
            if macos_inset and show_back
            else chat_title
        )

    title_row = ft.Row(
        width=None if full_width else content_width,
        controls=row_items,
        spacing=10,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )
    center_slot: ft.Control = ft.Container(
        content=title_row,
        alignment=(ft.Alignment.CENTER_LEFT if full_width else ft.Alignment.CENTER),
        expand=True,
    )
    if macos_inset and not show_back:
        center_slot = ft.WindowDragArea(content=center_slot, expand=True)

    # Clear the native traffic lights only when the sidebar is hidden on macOS,
    # and mirror the inset on the right so the title stays centered with the
    # transcript and composer column below.
    needs_traffic_inset = macos_inset and not sidebar_open
    bar_controls: list[ft.Control] = [
        *(
            [ft.WindowDragArea(content=ft.Container(width=_MACOS_TRAFFIC_LIGHTS_INSET, height=44))]
            if needs_traffic_inset
            else []
        ),
        toggle_button,
        center_slot,
        *(
            [ft.WindowDragArea(content=ft.Container(width=_MACOS_TRAFFIC_LIGHTS_INSET, height=44))]
            if needs_traffic_inset
            else []
        ),
        trailing_slot,
    ]
    return ft.Container(
        height=44,
        padding=ft.Padding.symmetric(horizontal=12),
        bgcolor=palette.bg,
        content=ft.Row(
            controls=bar_controls,
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )
