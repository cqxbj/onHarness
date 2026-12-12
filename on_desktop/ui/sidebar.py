"""Sidebar: workspace-grouped conversation navigation and the settings entry.

Telemetry (context usage, activity, shell backend) lives in the bottom status
bar, so this column stays navigation-only and has room for many sessions.
"""

from __future__ import annotations

from collections.abc import Callable

import flet as ft

from ..formatting import format_age
from ..state.ui_state import SessionTab
from .theme import SIDEBAR_WIDTH, Palette


def _hover_on(event: object) -> bool:
    data = getattr(event, "data", None)
    if isinstance(data, bool):
        return data
    return str(data).lower() == "true"


@ft.component
def SidebarToggleButton(
    palette: Palette,
    *,
    sidebar_open: bool,
    on_click: Callable[[], None],
):
    """Refined 28x28 left-sidebar glyph button (macOS / Linear style)."""
    hovered, set_hovered = ft.use_state(False)

    def hover(event: object) -> None:
        value = _hover_on(event)
        if value != hovered:
            set_hovered(value)

    stroke = palette.text if hovered else palette.text_secondary
    left_fill = (
        ft.Colors.with_opacity(0.22 if hovered else 0.16, stroke)
        if sidebar_open
        else "transparent"
    )
    # Crisp 16x13 rounded frame with a 5px left pane + 1.3px vertical divider.
    glyph = ft.Container(
        width=16,
        height=13,
        border=ft.Border.all(1.35, stroke),
        border_radius=3.5,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        content=ft.Row(
            [
                ft.Container(
                    width=5,
                    bgcolor=left_fill,
                    border=ft.Border.only(
                        right=ft.BorderSide(1.25, stroke)
                    ),
                ),
                ft.Container(expand=True),
            ],
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.STRETCH,
        ),
    )
    return ft.Container(
        data="collapse-sidebar" if sidebar_open else "expand-sidebar",
        width=28,
        height=28,
        border_radius=7,
        alignment=ft.Alignment.CENTER,
        bgcolor=palette.surface_hover if hovered else "transparent",
        border=ft.Border.all(1, palette.border) if hovered else None,
        content=glyph,
        tooltip="Hide sidebar · ⌘B" if sidebar_open else "Show sidebar · ⌘B",
        ink=True,
        on_hover=hover,
        on_click=lambda _e: on_click(),
    )


def _status_indicator(tab: SessionTab, palette: Palette) -> ft.Control:
    # A fixed 13px slot keeps titles aligned whether the row shows a spinner
    # or a status dot.
    if tab.busy:
        content: ft.Control = ft.ProgressRing(
            width=13,
            height=13,
            stroke_width=2,
            color=palette.accent,
        )
        tooltip = "Running"
    else:
        content = ft.Container(
            width=7,
            height=7,
            bgcolor=palette.green if tab.unseen else palette.text_tertiary,
            border_radius=4,
        )
        tooltip = "Finished" if tab.unseen else "Idle"
    return ft.Container(
        width=13,
        height=13,
        alignment=ft.Alignment.CENTER,
        content=content,
        tooltip=tooltip,
    )


@ft.component
def SessionRow(
    tab: SessionTab,
    palette: Palette,
    on_select: Callable[[str], None],
    on_close: Callable[[str], None],
):
    hovered, set_hovered = ft.use_state(False)

    def hover(event: object) -> None:
        value = _hover_on(event)
        if value != hovered:
            set_hovered(value)

    meta = (
        "Running"
        if tab.busy
        else "Finished"
        if tab.unseen
        else "New"
        if tab.title == "New conversation"
        else format_age(tab.last_active_at) or "New"
    )
    meta_color = (
        palette.accent
        if tab.busy
        else palette.green
        if tab.unseen
        else palette.text_tertiary
    )
    return ft.Container(
        content=ft.Row(
            [
                _status_indicator(tab, palette),
                ft.Column(
                    [
                        ft.Text(
                            tab.title,
                            size=12,
                            weight=ft.FontWeight.W_500,
                            color=palette.text,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        ft.Text(
                            meta,
                            size=11,
                            color=meta_color,
                            max_lines=1,
                        ),
                    ],
                    spacing=1,
                    tight=True,
                    expand=True,
                ),
                ft.IconButton(
                    ft.Icons.CLOSE,
                    icon_size=12,
                    icon_color=palette.text_tertiary,
                    tooltip="Delete conversation",
                    # Reserve the slot so titles do not shift on hover.
                    opacity=1 if hovered or tab.active else 0,
                    disabled=not (hovered or tab.active),
                    on_click=lambda _e, sid=tab.id: on_close(sid),
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=(
            palette.accent_soft
            if tab.active
            else palette.surface_hover
            if hovered
            else "transparent"
        ),
        border=(
            ft.Border.only(left=ft.BorderSide(2, palette.accent))
            if tab.active
            else None
        ),
        border_radius=8,
        padding=ft.Padding.only(left=8, right=2, top=6, bottom=6),
        on_click=lambda _e, sid=tab.id: on_select(sid),
        on_hover=hover,
        ink=True,
    )


@ft.component
def ProjectHeader(
    name: str,
    path: str,
    count: int,
    active: bool,
    palette: Palette,
    on_new_chat: Callable[[str], None],
):
    """Workspace group header with a per-project '+' button to start a new chat."""
    hovered, set_hovered = ft.use_state(False)

    def hover(event: object) -> None:
        value = _hover_on(event)
        if value != hovered:
            set_hovered(value)

    accent_plus = active or hovered
    add_button = ft.Container(
        data=f"new-chat:{path}",
        width=24,
        height=24,
        border_radius=6,
        alignment=ft.Alignment.CENTER,
        bgcolor=palette.accent_soft if accent_plus else "transparent",
        content=ft.Icon(
            ft.Icons.ADD,
            size=15,
            color=palette.accent if accent_plus else palette.text_tertiary,
        ),
        tooltip=f"New chat in {name} · ⌘N" if active else f"New chat in {name}",
        ink=True,
        on_click=lambda _e, target=path: on_new_chat(target),
    )
    return ft.Container(
        content=ft.Row(
            [
                ft.Icon(
                    ft.Icons.FOLDER_OUTLINED,
                    size=13,
                    color=palette.accent if active else palette.text_tertiary,
                ),
                ft.Text(
                    name,
                    size=11.5,
                    weight=ft.FontWeight.W_600,
                    color=palette.text if active else palette.text_secondary,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
                ft.Text(str(count), size=11, color=palette.text_tertiary),
                add_button,
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=palette.surface_hover if hovered else "transparent",
        border_radius=8,
        padding=ft.Padding.only(left=8, right=4, top=4, bottom=4),
        margin=ft.Margin.only(top=6),
        tooltip=path,
        on_hover=hover,
    )


@ft.component
def _OpenProjectButton(
    palette: Palette,
    on_click: Callable[[], None],
):
    """Top sidebar action for opening or adding another project directory."""
    hovered, set_hovered = ft.use_state(False)

    def hover(event: object) -> None:
        value = _hover_on(event)
        if value != hovered:
            set_hovered(value)

    return ft.Container(
        data="open-project",
        content=ft.Row(
            [
                ft.Icon(
                    ft.Icons.CREATE_NEW_FOLDER_OUTLINED,
                    size=16,
                    color=palette.accent,
                ),
                ft.Text(
                    "Open project",
                    size=12.5,
                    weight=ft.FontWeight.W_500,
                    color=palette.text,
                    expand=True,
                ),
                ft.Text(
                    "⌘O",
                    size=11,
                    color=palette.text_tertiary,
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=palette.surface_hover if hovered else palette.surface,
        border=ft.Border.all(
            1, palette.border_strong if hovered else palette.border
        ),
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=11, vertical=9),
        tooltip="Open project · ⌘O",
        ink=True,
        on_hover=hover,
        on_click=lambda _e: on_click(),
    )


@ft.component
def SidebarView(
    palette: Palette,
    *,
    version: str = "",
    busy: bool,
    settings_selected: bool,
    sessions: tuple[SessionTab, ...],
    on_new_chat: Callable[[str], None],
    on_workspace: Callable[[], None],
    on_settings: Callable[[], None],
    on_select_session: Callable[[str], None],
    on_close_session: Callable[[str], None],
    on_toggle_sidebar: Callable[[], None] | None = None,
):
    query, set_query = ft.use_state("")
    needle = query.strip().lower()
    filtered = [
        tab
        for tab in sessions
        if not needle
        or needle in tab.title.lower()
        or needle in tab.workspace_name.lower()
    ]
    grouped: dict[str, list[SessionTab]] = {}
    for tab in filtered:
        grouped.setdefault(tab.workspace_path or tab.workspace_name, []).append(
            tab
        )

    group_controls: list[ft.Control] = []
    for path, tabs in grouped.items():
        group_controls.append(
            ProjectHeader(
                tabs[0].workspace_name,
                path,
                len(tabs),
                any(tab.active for tab in tabs),
                palette,
                on_new_chat,
                key=f"project-{path}",  # pyright: ignore[reportCallIssue]
            )
        )
        group_controls.extend(
            SessionRow(
                tab,
                palette,
                on_select_session,
                on_close_session,
                key=tab.id,  # pyright: ignore[reportCallIssue]
            )
            for tab in tabs
        )
    if not group_controls:
        group_controls.append(
            ft.Container(
                content=ft.Text(
                    "No matches" if needle else "No conversations yet",
                    size=11,
                    color=palette.text_tertiary,
                ),
                padding=ft.Padding.only(left=8, top=8),
            )
        )

    search = ft.TextField(
        hint_text="Search conversations",
        value="",
        dense=True,
        height=36,
        text_size=12,
        filled=True,
        fill_color=palette.surface,
        border_color=palette.border,
        focused_border_color=palette.accent,
        border_radius=8,
        content_padding=ft.Padding.symmetric(horizontal=10, vertical=6),
        prefix_icon=ft.Icons.SEARCH,
        hint_style=ft.TextStyle(size=12, color=palette.text_tertiary),
        on_change=lambda e: set_query(e.control.value or ""),
    )

    settings_disabled = busy or any(tab.busy for tab in sessions)
    search_row = [search] if len(sessions) > 2 or needle else []
    return ft.Container(
        width=SIDEBAR_WIDTH,
        bgcolor=palette.sidebar,
        border=ft.Border.only(
            right=ft.BorderSide(width=1, color=palette.border)
        ),
        padding=ft.Padding.only(left=14, right=14, top=18, bottom=14),
        content=ft.Column(
            [
                ft.Row(
                    [
                        ft.Container(
                            width=30,
                            height=30,
                            bgcolor=palette.accent,
                            border_radius=9,
                            alignment=ft.Alignment.CENTER,
                            content=ft.Icon(
                                ft.Icons.AUTO_AWESOME,
                                size=17,
                                color=palette.accent_text,
                            ),
                        ),
                        ft.Column(
                            [
                                ft.Text(
                                    "On Harness",
                                    size=16,
                                    weight=ft.FontWeight.W_700,
                                    color=palette.text,
                                ),
                                ft.Text(
                                    version,
                                    size=11,
                                    color=palette.text_tertiary,
                                ),
                            ],
                            spacing=0,
                            tight=True,
                            expand=True,
                        ),
                        *(
                            [
                                SidebarToggleButton(
                                    palette,
                                    sidebar_open=True,
                                    on_click=on_toggle_sidebar,
                                )
                            ]
                            if on_toggle_sidebar is not None
                            else []
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                _OpenProjectButton(palette, on_workspace),
                *search_row,
                ft.Column(
                    group_controls,
                    spacing=2,
                    scroll=ft.ScrollMode.AUTO,
                    expand=True,
                ),
                ft.Divider(height=1, color=palette.border),
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Icon(
                                ft.Icons.SETTINGS,
                                size=18,
                                color=(
                                    palette.accent
                                    if settings_selected
                                    else palette.text_secondary
                                ),
                            ),
                            ft.Text(
                                "Settings",
                                size=13,
                                color=palette.text_secondary,
                            ),
                        ],
                        spacing=10,
                    ),
                    bgcolor=(
                        palette.accent_soft
                        if settings_selected
                        else "transparent"
                    ),
                    border_radius=9,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=9),
                    disabled=settings_disabled,
                    tooltip=(
                        "Settings are locked while a conversation is running"
                        if settings_disabled
                        else None
                    ),
                    on_click=lambda _e: on_settings(),
                    ink=True,
                ),
            ],
            spacing=12,
            expand=True,
        ),
    )
