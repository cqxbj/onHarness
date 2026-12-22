"""Sidebar: workspace-grouped conversation navigation and the settings entry.

Telemetry (context usage, activity, shell backend) lives in the composer status
cluster, so this rail stays pure navigation with room for many projects and
sessions.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import flet as ft

from ..formatting import format_age
from ..state.ui_state import ProjectItem, SessionTab
from .theme import (
    HOVER_ANIM,
    MONO_FONT,
    RADIUS_CONTROL,
    SIDEBAR_WIDTH,
    Palette,
    mono_style,
)
from .widgets import brand_mark, kbd_badge


def _hover_on(event: object) -> bool:
    data = getattr(event, "data", None)
    if isinstance(data, bool):
        return data
    return str(data).lower() == "true"


def _use_hover() -> tuple[bool, Callable[[object], None]]:
    """Track pointer hover for one component; returns (hovered, on_hover)."""
    hovered, set_hovered = ft.use_state(False)

    def on_hover(event: object) -> None:
        value = _hover_on(event)
        if value != hovered:
            set_hovered(value)

    return hovered, on_hover


use_hover = _use_hover


@ft.component
def SidebarToggleButton(
    palette: Palette,
    *,
    sidebar_open: bool,
    on_click: Callable[[], None],
):
    """Flat 28x28 left-sidebar glyph button (macOS / Linear style)."""
    hovered, hover = _use_hover()

    stroke = palette.text if hovered else palette.text_secondary
    left_fill = (
        ft.Colors.with_opacity(0.28 if hovered else 0.18, stroke) if sidebar_open else "transparent"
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
                    border=ft.Border.only(right=ft.BorderSide(1.25, stroke)),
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
        border_radius=RADIUS_CONTROL,
        alignment=ft.Alignment.CENTER,
        bgcolor=palette.surface_hover if hovered else "transparent",
        animate=HOVER_ANIM,
        content=glyph,
        tooltip="Hide sidebar · ⌘B" if sidebar_open else "Show sidebar · ⌘B",
        ink=True,
        on_hover=hover,
        on_click=lambda _e: on_click(),
    )


# Fixed trailing slot: shows the age, and swaps to the delete button on hover.
_TRAILING_WIDTH = 34


def _status_indicator(tab: SessionTab, palette: Palette) -> ft.Control | None:
    """Return a leading status marker only when a row has active/live state."""
    if tab.busy:
        return ft.Container(
            width=12,
            height=12,
            alignment=ft.Alignment.CENTER,
            content=ft.ProgressRing(
                width=11,
                height=11,
                stroke_width=1.8,
                color=palette.accent,
            ),
            tooltip="Running",
        )
    if tab.unseen:
        return ft.Container(
            width=10,
            height=10,
            alignment=ft.Alignment.CENTER,
            content=ft.Container(
                width=6.5,
                height=6.5,
                bgcolor=palette.green,
                border_radius=4,
            ),
            tooltip="Finished",
        )
    if tab.active:
        return ft.Container(
            width=2.5,
            height=12,
            bgcolor=palette.accent,
            border_radius=2,
        )
    return None


@ft.component
def SessionRow(
    tab: SessionTab,
    palette: Palette,
    on_select: Callable[[str], None],
    on_close: Callable[[str], None],
):
    """One single-line conversation row: optional status, title, age / delete."""
    hovered, hover = _use_hover()

    show_close = hovered or tab.active
    trailing: ft.Control = (
        ft.IconButton(
            ft.Icons.CLOSE_ROUNDED,
            icon_size=13,
            icon_color=palette.text_secondary,
            hover_color=ft.Colors.with_opacity(0.12, palette.text_secondary),
            width=20,
            height=20,
            padding=0,
            tooltip="Delete conversation",
            on_click=lambda _e, sid=tab.id: on_close(sid),
        )
        if show_close
        else ft.Text(
            format_age(tab.last_active_at),
            size=palette.fs(10),
            font_family=MONO_FONT,
            color=palette.text_tertiary,
            max_lines=1,
        )
    )
    row_controls: list[ft.Control] = []
    indicator = _status_indicator(tab, palette)
    if indicator is not None:
        row_controls.append(indicator)
    row_controls.extend(
        [
            ft.Text(
                tab.title,
                size=palette.fs(12.5),
                weight=ft.FontWeight.W_600 if tab.active else ft.FontWeight.W_500,
                color=palette.text if (tab.active or hovered) else palette.text_secondary,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
                expand=True,
            ),
            *(
                [
                    ft.Icon(
                        ft.Icons.WEB_ASSET_ROUNDED,
                        size=12,
                        color=palette.text_tertiary,
                        tooltip="Browser Use enabled in this chat",
                    )
                ]
                if getattr(tab, "browser_enabled", False)
                else []
            ),
            ft.Container(
                width=_TRAILING_WIDTH,
                height=20,
                alignment=ft.Alignment.CENTER_RIGHT,
                content=trailing,
            ),
        ]
    )
    active_bg = palette.surface_raised if palette.is_dark else palette.surface
    active_border = palette.border_strong if palette.is_dark else palette.border
    return ft.Container(
        content=ft.Row(
            row_controls,
            spacing=7,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=active_bg if tab.active else "transparent",
        border=ft.Border.all(1, active_border if tab.active else "transparent"),
        border_radius=RADIUS_CONTROL,
        padding=ft.Padding.only(left=8, right=4, top=5, bottom=5),
        animate=HOVER_ANIM,
        tooltip=tab.title,
        on_click=lambda _e, sid=tab.id: on_select(sid),
        on_hover=hover,
        ink=True,
    )


@ft.component
def ProjectHeader(
    name: str,
    path: str,
    raw_path: str,
    count: int,
    active: bool,
    collapsed: bool,
    palette: Palette,
    on_toggle: Callable[[str], None],
    on_new_chat: Callable[[str], None],
    *,
    has_busy: bool = False,
    on_reveal: Callable[[str], None] | None = None,
    on_remove: Callable[[str], None] | None = None,
):
    """Collapsible workspace header with inline new-session and project menu."""
    header_hovered, header_hover = _use_hover()
    add_hovered, add_hover = _use_hover()
    menu_hovered, menu_hover = _use_hover()

    if count > 0 and collapsed:
        leading_icon = ft.Icon(
            ft.Icons.KEYBOARD_ARROW_RIGHT_ROUNDED,
            size=16,
            color=(
                palette.accent
                if header_hovered
                else (palette.text_secondary if active else palette.text_tertiary)
            ),
        )
    elif count > 0 and header_hovered:
        leading_icon = ft.Icon(
            ft.Icons.KEYBOARD_ARROW_DOWN_ROUNDED,
            size=16,
            color=palette.accent,
        )
    else:
        leading_icon = ft.Icon(
            ft.Icons.FOLDER_ROUNDED if active else ft.Icons.FOLDER_OUTLINED,
            size=14,
            color=(palette.accent if (active or header_hovered) else palette.text_tertiary),
        )

    header_items: list[ft.Control] = [
        ft.Container(
            width=16,
            height=16,
            alignment=ft.Alignment.CENTER,
            content=leading_icon,
        ),
        ft.Text(
            name,
            size=palette.fs(13),
            weight=ft.FontWeight.W_600,
            color=(
                palette.accent
                if header_hovered
                else (palette.text if active else palette.text_secondary)
            ),
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
            expand=True,
        ),
    ]
    if count > 0:
        header_items.append(
            ft.Container(
                content=ft.Text(
                    str(count),
                    size=palette.fs(10),
                    style=mono_style(
                        palette,
                        size=10,
                        weight=ft.FontWeight.W_600 if active else ft.FontWeight.W_500,
                        color=palette.accent if active else palette.text_tertiary,
                    ),
                ),
                bgcolor=(
                    palette.accent_soft
                    if active
                    else ft.Colors.with_opacity(0.65, palette.surface_hover)
                ),
                border_radius=999,
                padding=ft.Padding.symmetric(horizontal=5.5, vertical=1),
            )
        )

    toggle_area = ft.Container(
        expand=True,
        content=ft.Row(
            header_items,
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=(
            palette.accent_soft
            if header_hovered
            else (
                (palette.surface_raised if palette.is_dark else palette.surface)
                if active and count == 0
                else "transparent"
            )
        ),
        border=ft.Border.all(
            1,
            (palette.border if active and count == 0 and not header_hovered else "transparent"),
        ),
        border_radius=RADIUS_CONTROL,
        padding=ft.Padding.only(left=5, right=6, top=5, bottom=5),
        animate=HOVER_ANIM,
        tooltip=path,
        ink=True,
        on_hover=header_hover,
        on_click=lambda _e, target=raw_path, empty=count == 0: (
            on_new_chat(target) if empty else on_toggle(target)
        ),
    )

    row_controls: list[ft.Control] = [toggle_area]

    menu_items: list[ft.PopupMenuItem] = []
    if on_reveal is not None:
        menu_items.append(
            ft.PopupMenuItem(
                data=f"reveal-project:{raw_path}",
                height=36,
                padding=ft.Padding.symmetric(horizontal=10, vertical=2),
                content=ft.Row(
                    [
                        ft.Icon(
                            ft.Icons.FOLDER_OPEN_OUTLINED,
                            size=14.5,
                            color=palette.text_secondary,
                        ),
                        ft.Text(
                            "Open in file manager",
                            size=palette.fs(12),
                            weight=ft.FontWeight.W_500,
                            color=palette.text,
                        ),
                    ],
                    spacing=8,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                on_click=lambda _e, target=raw_path: on_reveal(target),
            )
        )
    if on_remove is not None:
        menu_items.append(
            ft.PopupMenuItem(
                data=f"remove-project:{raw_path}",
                height=36,
                disabled=has_busy,
                padding=ft.Padding.symmetric(horizontal=10, vertical=2),
                content=ft.Row(
                    [
                        ft.Icon(
                            ft.Icons.DELETE_OUTLINE_ROUNDED,
                            size=14.5,
                            color=palette.text_tertiary if has_busy else palette.red,
                        ),
                        ft.Text(
                            "Remove project",
                            size=palette.fs(12),
                            weight=ft.FontWeight.W_500,
                            color=palette.text_tertiary if has_busy else palette.red,
                        ),
                    ],
                    spacing=8,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                on_click=lambda _e, target=raw_path: on_remove(target),
            )
        )
    if menu_items:
        row_controls.append(
            ft.PopupMenuButton(
                data=f"project-menu:{raw_path}",
                tooltip="",
                items=menu_items,
                content=ft.Container(
                    width=22,
                    height=22,
                    border_radius=6,
                    alignment=ft.Alignment.CENTER,
                    bgcolor=palette.accent_soft if menu_hovered else "transparent",
                    animate=HOVER_ANIM,
                    content=ft.Icon(
                        ft.Icons.MORE_HORIZ_ROUNDED,
                        size=15,
                        color=(palette.accent if menu_hovered else palette.text_tertiary),
                    ),
                    opacity=1.0 if (header_hovered or menu_hovered) else (0.6 if active else 0.0),
                    animate_opacity=HOVER_ANIM,
                    tooltip="Project options",
                    on_hover=menu_hover,
                ),
            )
        )

    new_chat_btn = ft.Container(
        data=f"new-chat:{raw_path}",
        width=24,
        height=24,
        border_radius=6,
        alignment=ft.Alignment.CENTER,
        bgcolor=palette.accent_soft if add_hovered else "transparent",
        animate=HOVER_ANIM,
        content=ft.Icon(
            ft.Icons.ADD_ROUNDED,
            size=15,
            color=(
                palette.accent
                if add_hovered
                else palette.text_secondary
                if active
                else palette.text_tertiary
            ),
        ),
        tooltip=f"New session in {name} · ⌘N" if active else f"New session in {name}",
        ink=True,
        on_hover=add_hover,
        on_click=lambda _e, target=raw_path: on_new_chat(target),
    )
    row_controls.append(new_chat_btn)

    return ft.Row(
        row_controls,
        spacing=2,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


@ft.component
def _ProjectsHeader(
    palette: Palette,
    on_open_project: Callable[[], None],
    on_create_project: Callable[[], None] | None = None,
):
    """'Projects' section label with a unified add-project action."""
    hovered, hover = _use_hover()

    trigger = ft.Container(
        data="open-project" if on_create_project is None else None,
        width=24,
        height=24,
        border_radius=6,
        alignment=ft.Alignment.CENTER,
        bgcolor=palette.surface_hover if hovered else "transparent",
        animate=HOVER_ANIM,
        content=ft.Icon(
            ft.Icons.CREATE_NEW_FOLDER_OUTLINED,
            size=14.5,
            color=palette.accent if hovered else palette.text_secondary,
        ),
        tooltip="Open folder · ⌘O" if on_create_project is None else "Add project",
        ink=on_create_project is None,
        on_hover=hover,
        on_click=((lambda _e: on_open_project()) if on_create_project is None else None),
    )

    if on_create_project is not None:
        action: ft.Control = ft.PopupMenuButton(
            data="add-project",
            tooltip="",
            content=trigger,
            items=[
                ft.PopupMenuItem(
                    data="open-project",
                    height=38,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=2),
                    content=ft.Container(
                        width=190,
                        content=ft.Row(
                            [
                                ft.Icon(
                                    ft.Icons.FOLDER_OPEN_OUTLINED,
                                    size=15,
                                    color=palette.accent,
                                ),
                                ft.Text(
                                    "Open folder…",
                                    size=palette.fs(12),
                                    weight=ft.FontWeight.W_500,
                                    color=palette.text,
                                    expand=True,
                                ),
                                kbd_badge("⌘O", palette),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ),
                    on_click=lambda _e: on_open_project(),
                ),
                ft.PopupMenuItem(
                    data="create-project",
                    height=38,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=2),
                    content=ft.Container(
                        width=190,
                        content=ft.Row(
                            [
                                ft.Icon(
                                    ft.Icons.CREATE_NEW_FOLDER_OUTLINED,
                                    size=15,
                                    color=palette.accent,
                                ),
                                ft.Text(
                                    "New project…",
                                    size=palette.fs(12),
                                    weight=ft.FontWeight.W_500,
                                    color=palette.text,
                                    expand=True,
                                ),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ),
                    on_click=lambda _e: on_create_project(),
                ),
            ],
        )
    else:
        action = trigger

    return ft.Row(
        [
            ft.Container(
                content=ft.Text(
                    "PROJECTS",
                    size=palette.fs(9.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text_tertiary,
                    style=ft.TextStyle(letter_spacing=0.9),
                ),
                padding=ft.Padding.only(left=6),
                expand=True,
            ),
            action,
        ],
        spacing=4,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def _brand_header(
    palette: Palette,
    on_toggle_sidebar: Callable[[], None] | None,
) -> ft.Row:
    """Compact logo + app name row, with the collapse button."""
    return ft.Row(
        [
            brand_mark(palette, size=26, variant="solid"),
            ft.Text(
                "onHarness",
                size=palette.fs(15),
                weight=ft.FontWeight.W_700,
                color=palette.text,
                style=ft.TextStyle(letter_spacing=-0.35),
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
        spacing=9,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def _macos_chrome_strip(
    palette: Palette,
    on_toggle_sidebar: Callable[[], None] | None,
) -> ft.Control:
    """Unified macOS traffic-light drag strip aligned to TopBarView's 46px height."""
    return ft.Container(
        height=46,
        content=ft.Row(
            [
                ft.WindowDragArea(
                    content=ft.Container(height=46),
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
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )


@ft.component
def _BrowserFooter(
    palette: Palette,
    *,
    selected: bool,
    on_click: Callable[[], None],
    browser_snapshot: Any | None = None,
):
    """Independent Browser entry in the sidebar utility dock."""
    hovered, hover = _use_hover()
    active_bg = palette.surface_raised if palette.is_dark else palette.surface
    installing = bool(getattr(browser_snapshot, "installing", False))
    running = bool(getattr(browser_snapshot, "running", False))
    installed = bool(getattr(browser_snapshot, "installed", True))
    tabs = tuple(getattr(browser_snapshot, "tabs", ()) or ())
    progress = getattr(browser_snapshot, "download_progress", None)

    row_items: list[ft.Control] = [
        ft.Icon(
            ft.Icons.WEB_ASSET_ROUNDED,
            size=15.5,
            color=palette.accent if selected else palette.text_secondary,
        ),
        ft.Text(
            "Browser",
            size=palette.fs(12.5),
            weight=ft.FontWeight.W_600 if selected else ft.FontWeight.W_500,
            color=palette.text if selected else palette.text_secondary,
            expand=True,
        ),
    ]
    tooltip = "Open in-app browser"
    if browser_snapshot is not None:
        if installing:
            pct = (
                f"{int(round(progress * 100))}%"
                if isinstance(progress, (int, float)) and progress > 0
                else ""
            )
            row_items.append(
                ft.Row(
                    [
                        ft.ProgressRing(
                            width=11,
                            height=11,
                            stroke_width=1.6,
                            color=palette.accent,
                        ),
                        *(
                            [
                                ft.Text(
                                    pct,
                                    size=palette.fs(10.5),
                                    color=palette.accent,
                                    weight=ft.FontWeight.W_600,
                                )
                            ]
                            if pct
                            else []
                        ),
                    ],
                    spacing=5,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )
            tooltip = f"Downloading Chromium… {pct}".strip()
        elif running:
            row_items.append(
                ft.Row(
                    [
                        ft.Container(
                            width=6,
                            height=6,
                            border_radius=3,
                            bgcolor=palette.green,
                        ),
                        *(
                            [
                                ft.Text(
                                    str(len(tabs)),
                                    size=palette.fs(10.5),
                                    color=palette.text_tertiary,
                                    weight=ft.FontWeight.W_600,
                                )
                            ]
                            if tabs
                            else []
                        ),
                    ],
                    spacing=5,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )
            count = len(tabs)
            tooltip = (
                f"In-app browser · {count} open {'tab' if count == 1 else 'tabs'}"
                if count
                else "In-app browser · running"
            )
        elif not installed:
            playwright_ok = bool(getattr(browser_snapshot, "playwright_available", True))
            tooltip = (
                "Open in-app browser (Playwright not installed)"
                if not playwright_ok
                else "Open in-app browser (download Chromium)"
            )

    return ft.Container(
        data="open-browser",
        content=ft.Row(
            row_items,
            spacing=9,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=(active_bg if selected else palette.surface_hover if hovered else "transparent"),
        border=ft.Border.all(
            1, palette.border_strong if selected else "transparent"
        ),
        border_radius=RADIUS_CONTROL,
        padding=ft.Padding.symmetric(horizontal=10, vertical=8),
        animate=HOVER_ANIM,
        tooltip=tooltip,
        on_hover=hover,
        on_click=lambda _e: on_click(),
        ink=True,
    )


@ft.component
def _SettingsFooter(
    palette: Palette,
    *,
    version: str,
    selected: bool,
    on_click: Callable[[], None],
):
    """Settings entry pinned to the bottom, with the app version pill."""
    hovered, hover = _use_hover()

    row_controls: list[ft.Control] = [
        ft.Icon(
            ft.Icons.SETTINGS_ROUNDED if selected else ft.Icons.SETTINGS_OUTLINED,
            size=15.5,
            color=palette.accent if selected else palette.text_secondary,
        ),
        ft.Text(
            "Settings",
            size=palette.fs(12.5),
            weight=ft.FontWeight.W_600 if selected else ft.FontWeight.W_500,
            color=palette.text if selected else palette.text_secondary,
            expand=True,
        ),
    ]
    if version:
        row_controls.append(
            ft.Text(
                version,
                size=palette.fs(10),
                style=mono_style(
                    palette,
                    size=10,
                    color=palette.text_tertiary,
                ),
            )
        )

    active_bg = palette.surface_raised if palette.is_dark else palette.surface
    return ft.Container(
        data="sidebar-settings",
        content=ft.Row(
            row_controls,
            spacing=9,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=(active_bg if selected else palette.surface_hover if hovered else "transparent"),
        border=ft.Border.all(1, palette.border if selected else "transparent"),
        border_radius=RADIUS_CONTROL,
        padding=ft.Padding.symmetric(horizontal=10, vertical=8),
        animate=HOVER_ANIM,
        on_hover=hover,
        on_click=lambda _e: on_click(),
        ink=True,
    )


@ft.component
def SidebarView(
    palette: Palette,
    *,
    version: str = "",
    settings_selected: bool,
    browser_selected: bool = False,
    browser_snapshot: Any | None = None,
    projects: tuple[ProjectItem, ...] = (),
    sessions: tuple[SessionTab, ...] = (),
    active_workspace_path: str = "",
    on_new_chat: Callable[[str], None],
    on_workspace: Callable[[], None],
    on_create_project: Callable[[], None] | None = None,
    on_remove_project: Callable[[str], None] | None = None,
    on_reveal_project: Callable[[str], None] | None = None,
    on_browser: Callable[[], None] | None = None,
    on_settings: Callable[[], None],
    on_select_session: Callable[[str], None],
    on_close_session: Callable[[str], None],
    on_toggle_sidebar: Callable[[], None] | None = None,
    macos_inset: bool = False,
    framed: bool = False,
):
    collapsed, set_collapsed = ft.use_state(frozenset[str]())

    def toggle_group(path: str) -> None:
        set_collapsed(collapsed ^ {path})

    if projects:
        project_list = list(projects)
    else:
        # Fallback for direct component callers that only supply ``sessions``.
        grouped: dict[str, list[SessionTab]] = {}
        for tab in sessions:
            grouped.setdefault(tab.workspace_path or tab.workspace_name, []).append(tab)
        project_list = [
            ProjectItem(
                name=tabs[0].workspace_name,
                path=path,
                raw_path=path,
                active=any(tab.active for tab in tabs)
                or (bool(active_workspace_path) and path == active_workspace_path),
                sessions=tuple(tabs),
            )
            for path, tabs in grouped.items()
        ]

    group_controls: list[ft.Control] = []
    for project in project_list:
        raw_path = project.raw_path or project.path
        tabs = project.sessions
        is_collapsed = raw_path in collapsed
        project_parts: list[ft.Control] = [
            ProjectHeader(
                project.name,
                project.path,
                raw_path,
                len(tabs),
                project.active,
                is_collapsed,
                palette,
                toggle_group,
                on_new_chat,
                has_busy=any(tab.busy for tab in tabs),
                on_reveal=on_reveal_project,
                on_remove=on_remove_project,
                key=f"project-{raw_path}",  # pyright: ignore[reportCallIssue]
            )
        ]
        if tabs and not is_collapsed:
            rail_color = (
                palette.border_strong
                if project.active
                else ft.Colors.with_opacity(0.7, palette.border)
            )
            project_parts.append(
                ft.Container(
                    content=ft.Column(
                        [
                            SessionRow(
                                tab,
                                palette,
                                on_select_session,
                                on_close_session,
                                key=tab.id,  # pyright: ignore[reportCallIssue]
                            )
                            for tab in tabs
                        ],
                        spacing=2,
                        tight=True,
                    ),
                    border=ft.Border.only(left=ft.BorderSide(1, rail_color)),
                    padding=ft.Padding.only(left=8, top=1, bottom=1),
                    margin=ft.Margin.only(left=12, top=2),
                    key=f"project-items-{raw_path}",
                )
            )
        group_controls.append(
            ft.Column(
                project_parts,
                spacing=0,
                tight=True,
                key=f"project-group-{raw_path}",
            )
        )
    if not group_controls:
        group_controls.append(
            ft.Container(
                content=ft.Column(
                    [
                        ft.Icon(
                            ft.Icons.FOLDER_OUTLINED,
                            size=16,
                            color=palette.text_tertiary,
                        ),
                        ft.Text(
                            "No projects yet",
                            size=palette.fs(12),
                            weight=ft.FontWeight.W_600,
                            color=palette.text_secondary,
                        ),
                        ft.Text(
                            "Open an existing folder or create a new project to get started.",
                            size=palette.fs(11),
                            color=palette.text_tertiary,
                            style=ft.TextStyle(height=1.45),
                        ),
                    ],
                    spacing=5,
                    tight=True,
                ),
                bgcolor=ft.Colors.with_opacity(0.55 if palette.is_dark else 0.72, palette.bg),
                border_radius=8,
                padding=ft.Padding.all(12),
                margin=ft.Margin.only(top=6),
            )
        )

    top_blocks: list[ft.Control] = (
        [
            _macos_chrome_strip(palette, on_toggle_sidebar),
            ft.WindowDragArea(
                content=_brand_header(palette, None),
            ),
        ]
        if macos_inset
        else [_brand_header(palette, on_toggle_sidebar)]
    )
    footer_items: list[ft.Control] = []
    if on_browser is not None:
        footer_items.append(
            _BrowserFooter(
                palette,
                selected=browser_selected,
                browser_snapshot=browser_snapshot,
                on_click=on_browser,
            )
        )
    footer_items.append(
        _SettingsFooter(
            palette,
            version=version,
            selected=settings_selected,
            on_click=on_settings,
        )
    )
    return ft.Container(
        width=SIDEBAR_WIDTH,
        bgcolor=palette.sidebar,
        border=(
            None if framed else ft.Border.only(right=ft.BorderSide(width=1, color=palette.border))
        ),
        padding=ft.Padding.only(
            left=12,
            right=12,
            top=0 if macos_inset else 14,
            bottom=12,
        ),
        content=ft.Column(
            [
                *top_blocks,
                _ProjectsHeader(palette, on_workspace, on_create_project),
                ft.Column(
                    group_controls,
                    spacing=10,
                    scroll=ft.ScrollMode.AUTO,
                    expand=True,
                ),
                ft.Divider(height=1, thickness=1, color=palette.border),
                ft.Column(footer_items, spacing=2, tight=True),
            ],
            spacing=10,
            expand=True,
        ),
    )
