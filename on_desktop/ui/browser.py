"""Flat browser workbench for the Playwright-managed Chromium runtime.

All platforms (macOS, Windows, Linux) share the same dedicated Chromium binary
downloaded on demand into ``<config_dir>/browsers/`` and isolated user profile
stored in ``<config_dir>/browser-profile/``. No system-browser switching is
offered: onHarness strictly manages its own Chromium instance so browsing,
cleanup, and future AI browser automation stay deterministic everywhere.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

import flet as ft

from ..browser_manager import (
    DEFAULT_BROWSER_URL,
    display_browser_host,
    format_bytes,
    normalize_browser_url,
)
from ..state.ui_state import BrowserSnapshot, BrowserTab
from .sidebar import _use_hover
from .theme import DEFAULT_CONTENT_WIDTH, HOVER_ANIM, Palette, mono_style

__all__ = [
    "BrowserView",
    "DEFAULT_BROWSER_URL",
    "display_browser_host",
    "format_bytes",
    "normalize_browser_url",
]


async def _invoke(fn: Callable[..., object] | None, *args: object) -> None:
    """Invoke a sync or async UI callback cleanly."""
    if fn is None:
        return
    result = fn(*args)
    if hasattr(result, "__await__"):
        await result  # type: ignore[misc]


@ft.component
def _NavButton(
    palette: Palette,
    *,
    icon: ft.IconData,
    tooltip: str,
    disabled: bool = False,
    data: str | None = None,
    on_click: Callable[..., object] | None = None,
):
    """Flat borderless 28x28 toolbar icon button."""
    hovered, hover = _use_hover()

    async def _handle(_e: object = None) -> None:
        await _invoke(on_click)

    return ft.Container(
        data=data,
        width=28,
        height=28,
        border_radius=7,
        alignment=ft.Alignment.CENTER,
        bgcolor=(
            palette.surface_hover if hovered and not disabled else "transparent"
        ),
        animate=HOVER_ANIM,
        opacity=0.35 if disabled else 1.0,
        content=ft.Icon(
            icon,
            size=16,
            color=(
                palette.text
                if hovered and not disabled
                else palette.text_secondary
            ),
        ),
        tooltip=tooltip,
        ink=not disabled,
        on_hover=hover,
        on_click=None if disabled else _handle,
    )


@ft.component
def _ActionButton(
    palette: Palette,
    *,
    label: str,
    icon: ft.IconData | None = None,
    variant: str = "tonal",  # "primary" | "tonal" | "danger"
    disabled: bool = False,
    data: str | None = None,
    on_click: Callable[..., object] | None = None,
):
    """Pure flat borderless action pill."""
    hovered, hover = _use_hover()

    async def _handle(_e: object = None) -> None:
        await _invoke(on_click)

    if variant == "primary":
        bg = (
            ft.Colors.with_opacity(0.88, palette.accent)
            if hovered and not disabled
            else palette.accent
        )
        fg = palette.accent_text
    elif variant == "danger":
        bg = (
            ft.Colors.with_opacity(0.16, palette.red)
            if hovered and not disabled
            else ft.Colors.with_opacity(0.09, palette.red)
        )
        fg = palette.red
    else:
        bg = (
            palette.surface_hover
            if hovered and not disabled
            else palette.surface_raised
        )
        fg = palette.text if hovered and not disabled else palette.text_secondary

    children: list[ft.Control] = []
    if icon is not None:
        children.append(ft.Icon(icon, size=14.5, color=fg))
    children.append(
        ft.Text(
            label,
            size=palette.fs(12.5),
            weight=ft.FontWeight.W_500,
            color=fg,
            no_wrap=True,
        )
    )

    return ft.Container(
        data=data,
        height=32,
        padding=ft.Padding.symmetric(horizontal=13, vertical=0),
        border_radius=8,
        bgcolor=bg,
        animate=HOVER_ANIM,
        opacity=0.45 if disabled else 1.0,
        content=ft.Row(
            children,
            spacing=6,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ink=not disabled,
        on_hover=hover,
        on_click=None if disabled else _handle,
    )


@ft.component
def _AddressField(
    seed_text: str,
    palette: Palette,
    disabled: bool,
    on_change: Callable[[str], None],
    on_submit: Callable[..., object],
):
    """Uncontrolled omnibox input so typing and IME composition stay smooth."""
    return ft.TextField(
        data="browser-url-input",
        value=seed_text,
        hint_text="Search or enter URL…",
        multiline=False,
        dense=True,
        filled=False,
        disabled=disabled,
        border=ft.NoInputBorder(),
        text_size=palette.fs(12.5),
        text_style=mono_style(palette, size=12, color=palette.text),
        color=palette.text,
        hint_style=ft.TextStyle(size=palette.fs(12.5), color=palette.text_tertiary),
        content_padding=ft.Padding.symmetric(horizontal=2, vertical=6),
        on_submit=on_submit,
        on_change=lambda e: on_change(str(e.control.value or "")),
    )


@ft.component
def _TabRow(
    palette: Palette,
    tab: BrowserTab,
    *,
    on_activate: Callable[[int], object] | None = None,
    on_close: Callable[[int], object] | None = None,
):
    """Flat borderless open-tab list item."""
    hovered, hover = _use_hover()

    async def _activate(_e: object = None) -> None:
        await _invoke(on_activate, tab.index)

    async def _close(_e: object = None) -> None:
        await _invoke(on_close, tab.index)

    row_bg = (
        palette.surface_raised
        if tab.active
        else (palette.surface_hover if hovered else "transparent")
    )
    dot_color = palette.accent if tab.active else palette.text_tertiary

    return ft.Container(
        data=f"browser-tab-{tab.index}",
        bgcolor=row_bg,
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=12, vertical=9),
        animate=HOVER_ANIM,
        on_hover=hover,
        on_click=_activate,
        ink=True,
        content=ft.Row(
            [
                ft.Container(
                    width=6,
                    height=6,
                    border_radius=3,
                    bgcolor=dot_color,
                ),
                ft.Column(
                    [
                        ft.Text(
                            tab.title or display_browser_host(tab.url),
                            size=palette.fs(13),
                            weight=(
                                ft.FontWeight.W_600
                                if tab.active
                                else ft.FontWeight.W_400
                            ),
                            color=palette.text,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        ft.Text(
                            tab.url or "about:blank",
                            style=mono_style(
                                palette, size=11, color=palette.text_tertiary
                            ),
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                    ],
                    spacing=2,
                    expand=True,
                ),
                ft.IconButton(
                    ft.Icons.CLOSE_ROUNDED,
                    data=f"browser-tab-close-{tab.index}",
                    icon_size=14,
                    icon_color=palette.text_tertiary,
                    tooltip="Close tab",
                    width=24,
                    height=24,
                    padding=0,
                    on_click=_close,
                ),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )


def _section_label(palette: Palette, text: str) -> ft.Control:
    return ft.Text(
        text.upper(),
        size=palette.fs(10.5),
        weight=ft.FontWeight.W_600,
        color=palette.text_tertiary,
        style=ft.TextStyle(letter_spacing=0.8),
    )


def _meta_row(
    palette: Palette,
    label: str,
    value: str,
    *,
    mono: bool = False,
    trailing: ft.Control | None = None,
) -> ft.Control:
    value_control = ft.Text(
        value,
        size=palette.fs(12 if mono else 12.5),
        style=mono_style(palette, size=11.5, color=palette.text_secondary)
        if mono
        else None,
        color=palette.text_secondary,
        max_lines=1,
        overflow=ft.TextOverflow.ELLIPSIS,
        expand=True,
    )
    items: list[ft.Control] = [
        ft.Container(
            width=108,
            content=ft.Text(
                label,
                size=palette.fs(11.5),
                weight=ft.FontWeight.W_500,
                color=palette.text_tertiary,
            ),
        ),
        value_control,
    ]
    if trailing is not None:
        items.append(trailing)
    return ft.Row(
        items,
        spacing=12,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


@ft.component
def BrowserView(
    palette: Palette,
    *,
    snapshot: BrowserSnapshot,
    content_width: int = DEFAULT_CONTENT_WIDTH,
    on_install: Callable[[], object] | None = None,
    on_cancel_install: Callable[[], object] | None = None,
    on_launch: Callable[..., object] | None = None,
    on_navigate: Callable[[str], object] | None = None,
    on_back: Callable[[], object] | None = None,
    on_forward: Callable[[], object] | None = None,
    on_reload: Callable[[], object] | None = None,
    on_home: Callable[[], object] | None = None,
    on_new_tab: Callable[[], object] | None = None,
    on_activate_tab: Callable[[int], object] | None = None,
    on_close_tab: Callable[[int], object] | None = None,
    on_focus: Callable[[], object] | None = None,
    on_close_browser: Callable[[], object] | None = None,
    on_clear_data: Callable[[], object] | None = None,
    on_dismiss_message: Callable[[], object] | None = None,
    on_open_profile_folder: Callable[[], object] | None = None,
    on_open_browsers_folder: Callable[[], object] | None = None,
):
    """Flat Chromium workbench: download, launch, navigate, and wipe profile."""
    active_url = snapshot.current_url or DEFAULT_BROWSER_URL
    seed, set_seed = ft.use_state((0, active_url))
    draft_ref: ft.Ref[str] = ft.use_ref(active_url)

    def _sync_seed() -> None:
        draft_ref.current = active_url
        set_seed(
            lambda prev: (
                prev if prev[1] == active_url else (prev[0] + 1, active_url)
            )
        )

    ft.use_effect(_sync_seed, [active_url])

    def handle_draft_change(text: str) -> None:
        draft_ref.current = text

    async def handle_submit(e: object = None) -> None:
        ctrl = getattr(e, "control", None)
        ctrl_val = getattr(ctrl, "value", None)
        event_data = getattr(e, "data", None)
        raw = str(
            event_data
            if isinstance(event_data, str) and event_data.strip()
            else (
                draft_ref.current
                if draft_ref.current is not None
                else (ctrl_val or active_url)
            )
        )
        await _invoke(on_navigate, raw)

    busy = snapshot.installing or snapshot.launching or snapshot.clearing
    can_nav = snapshot.installed and not busy

    is_https = active_url.lower().startswith("https://")
    leading_indicator: ft.Control = (
        ft.ProgressRing(
            width=12, height=12, stroke_width=1.8, color=palette.accent
        )
        if snapshot.launching
        else ft.Icon(
            ft.Icons.LOCK_OUTLINE_ROUNDED
            if is_https
            else ft.Icons.PUBLIC_ROUNDED,
            size=13.5,
            color=palette.green if is_https else palette.text_tertiary,
        )
    )

    address_bar = ft.Container(
        expand=True,
        height=32,
        bgcolor=palette.surface_raised,
        border_radius=8,
        padding=ft.Padding.only(left=10, right=6),
        opacity=1.0 if can_nav else 0.55,
        content=ft.Row(
            [
                leading_indicator,
                ft.Container(
                    expand=True,
                    content=cast(
                        ft.Control,
                        _AddressField(
                            seed[1],
                            palette,
                            not can_nav,
                            handle_draft_change,
                            handle_submit,
                            key=seed[0],  # pyright: ignore[reportCallIssue]
                        ),
                    ),
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    toolbar_items: list[ft.Control] = [
        _NavButton(
            palette,
            icon=ft.Icons.ARROW_BACK_ROUNDED,
            tooltip="Back",
            disabled=not snapshot.running or busy,
            data="browser-back",
            on_click=on_back,
        ),
        _NavButton(
            palette,
            icon=ft.Icons.ARROW_FORWARD_ROUNDED,
            tooltip="Forward",
            disabled=not snapshot.running or busy,
            data="browser-forward",
            on_click=on_forward,
        ),
        _NavButton(
            palette,
            icon=ft.Icons.REFRESH_ROUNDED,
            tooltip="Reload",
            disabled=not snapshot.running or busy,
            data="browser-reload",
            on_click=on_reload,
        ),
        _NavButton(
            palette,
            icon=ft.Icons.HOME_OUTLINED,
            tooltip="Home",
            disabled=not can_nav,
            data="browser-home",
            on_click=on_home,
        ),
        address_bar,
        _NavButton(
            palette,
            icon=ft.Icons.ADD_ROUNDED,
            tooltip="New tab",
            disabled=not can_nav,
            data="browser-new-tab",
            on_click=on_new_tab,
        ),
        _NavButton(
            palette,
            icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
            tooltip="Clear all Chromium data (cache, cookies, logins)",
            disabled=busy,
            data="browser-clear",
            on_click=on_clear_data,
        ),
    ]

    toolbar = ft.Container(
        key="browser-toolbar",
        height=44,
        bgcolor=palette.bg,
        border=ft.Border.only(bottom=ft.BorderSide(1, palette.border)),
        padding=ft.Padding.symmetric(horizontal=12),
        content=ft.Row(
            toolbar_items,
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    banners: list[ft.Control] = []
    if snapshot.notice:
        banners.append(
            ft.Container(
                key="browser-notice",
                bgcolor=ft.Colors.with_opacity(0.09, palette.green),
                border=ft.Border.only(left=ft.BorderSide(3, palette.green)),
                padding=ft.Padding.symmetric(horizontal=14, vertical=8),
                content=ft.Row(
                    [
                        ft.Icon(
                            ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED,
                            size=15,
                            color=palette.green,
                        ),
                        ft.Text(
                            snapshot.notice,
                            size=palette.fs(12),
                            color=palette.green,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                            expand=True,
                        ),
                        ft.IconButton(
                            ft.Icons.CLOSE_ROUNDED,
                            icon_size=14,
                            icon_color=palette.text_secondary,
                            width=22,
                            height=22,
                            padding=0,
                            on_click=lambda _e: (
                                on_dismiss_message()
                                if on_dismiss_message is not None
                                else None
                            ),
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
        )
    if snapshot.error:
        banners.append(
            ft.Container(
                key="browser-error",
                bgcolor=ft.Colors.with_opacity(0.09, palette.red),
                border=ft.Border.only(left=ft.BorderSide(3, palette.red)),
                padding=ft.Padding.symmetric(horizontal=14, vertical=8),
                content=ft.Row(
                    [
                        ft.Icon(
                            ft.Icons.ERROR_OUTLINE,
                            size=15,
                            color=palette.red,
                        ),
                        ft.Text(
                            snapshot.error,
                            size=palette.fs(12),
                            color=palette.red,
                            max_lines=2,
                            overflow=ft.TextOverflow.ELLIPSIS,
                            expand=True,
                        ),
                        ft.IconButton(
                            ft.Icons.CLOSE_ROUNDED,
                            icon_size=14,
                            icon_color=palette.text_secondary,
                            width=22,
                            height=22,
                            padding=0,
                            on_click=lambda _e: (
                                on_dismiss_message()
                                if on_dismiss_message is not None
                                else None
                            ),
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
        )

    version_label = (
        f"Chromium {snapshot.chromium_version}"
        if snapshot.chromium_version
        else "Managed Chromium"
    )
    sections: list[ft.Control] = []

    if not snapshot.playwright_available:
        sections.append(
            ft.Column(
                [
                    ft.Container(
                        width=40,
                        height=40,
                        border_radius=10,
                        bgcolor=palette.surface_raised,
                        alignment=ft.Alignment.CENTER,
                        content=ft.Icon(
                            ft.Icons.PUBLIC_OFF_ROUNDED,
                            size=20,
                            color=palette.text_tertiary,
                        ),
                    ),
                    ft.Text(
                        "Playwright is not installed",
                        size=palette.fs(18),
                        weight=ft.FontWeight.W_600,
                        color=palette.text,
                    ),
                    ft.Text(
                        "Install playwright to download and run onHarness's "
                        "managed Chromium runtime.",
                        size=palette.fs(13),
                        color=palette.text_secondary,
                    ),
                ],
                spacing=10,
            )
        )
    elif not snapshot.installed:
        download_controls: list[ft.Control] = [
            ft.Row(
                [
                    ft.Container(
                        width=38,
                        height=38,
                        border_radius=10,
                        bgcolor=palette.accent_soft,
                        alignment=ft.Alignment.CENTER,
                        content=ft.Icon(
                            ft.Icons.PUBLIC_ROUNDED,
                            size=20,
                            color=palette.accent,
                        ),
                    ),
                    ft.Column(
                        [
                            ft.Text(
                                "Managed Chromium",
                                size=palette.fs(18),
                                weight=ft.FontWeight.W_600,
                                color=palette.text,
                            ),
                            ft.Text(
                                f"{version_label} · Dedicated isolated runtime",
                                size=palette.fs(12.5),
                                color=palette.text_secondary,
                            ),
                        ],
                        spacing=2,
                        expand=True,
                    ),
                ],
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            ft.Text(
                "onHarness downloads and manages its own Chromium binary "
                "with a fully isolated profile. It never shares cookies, "
                "cache, or logins with your system browsers, and is ready "
                "for direct AI control across macOS, Windows, and Linux.",
                size=palette.fs(13),
                color=palette.text_secondary,
                style=ft.TextStyle(height=1.5),
            ),
        ]
        if snapshot.installing:
            download_controls.append(
                ft.Container(
                    key="browser-download-progress",
                    bgcolor=palette.surface_raised,
                    border_radius=10,
                    padding=ft.Padding.symmetric(horizontal=16, vertical=14),
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.ProgressRing(
                                        width=13,
                                        height=13,
                                        stroke_width=1.8,
                                        color=palette.accent,
                                    ),
                                    ft.Text(
                                        snapshot.download_detail
                                        or "Downloading Chromium…",
                                        size=palette.fs(12.5),
                                        weight=ft.FontWeight.W_500,
                                        color=palette.text,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                        expand=True,
                                    ),
                                    *(
                                        [
                                            _ActionButton(
                                                palette,
                                                label="Cancel",
                                                variant="danger",
                                                data="browser-cancel-download",
                                                on_click=on_cancel_install,
                                            )
                                        ]
                                        if on_cancel_install is not None
                                        else []
                                    ),
                                ],
                                spacing=8,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.ProgressBar(
                                value=(
                                    snapshot.download_progress
                                    if snapshot.download_progress is not None
                                    and snapshot.download_progress > 0
                                    else None
                                ),
                                color=palette.accent,
                                bgcolor=palette.surface_hover,
                                bar_height=4,
                                border_radius=2,
                            ),
                        ],
                        spacing=10,
                    ),
                )
            )
        else:
            download_controls.append(
                ft.Row(
                    [
                        _ActionButton(
                            palette,
                            label="Download Chromium",
                            icon=ft.Icons.DOWNLOAD_ROUNDED,
                            variant="primary",
                            data="browser-download",
                            on_click=on_install,
                        ),
                    ],
                    spacing=8,
                )
            )
        sections.append(ft.Column(download_controls, spacing=16))
    else:
        status_dot_color = (
            palette.green
            if snapshot.running
            else (palette.yellow if busy else palette.accent)
        )
        status_heading = (
            "Clearing browser data…"
            if snapshot.clearing
            else (
                "Launching Chromium…"
                if snapshot.launching
                else (
                    "Chromium is running"
                    if snapshot.running
                    else "Chromium is ready"
                )
            )
        )
        status_subtitle = (
            "Closing Chromium and wiping browser-profile…"
            if snapshot.clearing
            else (
                f"{len(snapshot.tabs)} open "
                f"{'tab' if len(snapshot.tabs) == 1 else 'tabs'} · "
                f"{display_browser_host(active_url)}"
                if snapshot.running
                else f"{version_label} · Isolated profile, ready to browse"
            )
        )

        primary_actions: list[ft.Control]
        if snapshot.running:
            primary_actions = [
                _ActionButton(
                    palette,
                    label="Focus window",
                    icon=ft.Icons.OPEN_IN_BROWSER_ROUNDED,
                    variant="primary",
                    disabled=busy,
                    data="browser-focus",
                    on_click=on_focus,
                ),
                _ActionButton(
                    palette,
                    label="New tab",
                    icon=ft.Icons.ADD_ROUNDED,
                    variant="tonal",
                    disabled=busy,
                    data="browser-new-tab-btn",
                    on_click=on_new_tab,
                ),
                _ActionButton(
                    palette,
                    label="Clear data",
                    icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
                    variant="tonal",
                    disabled=busy,
                    data="browser-clear-btn",
                    on_click=on_clear_data,
                ),
                _ActionButton(
                    palette,
                    label="Close Chromium",
                    icon=ft.Icons.STOP_CIRCLE_OUTLINED,
                    variant="danger",
                    disabled=busy,
                    data="browser-stop",
                    on_click=on_close_browser,
                ),
            ]
        else:
            primary_actions = [
                _ActionButton(
                    palette,
                    label="Open Chromium",
                    icon=ft.Icons.LAUNCH_ROUNDED,
                    variant="primary",
                    disabled=busy,
                    data="browser-launch",
                    on_click=on_launch,
                ),
                _ActionButton(
                    palette,
                    label="Clear data",
                    icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
                    variant="tonal",
                    disabled=busy,
                    data="browser-clear-btn",
                    on_click=on_clear_data,
                ),
            ]

        sections.append(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Container(
                                width=9,
                                height=9,
                                border_radius=5,
                                bgcolor=status_dot_color,
                            ),
                            ft.Column(
                                [
                                    ft.Text(
                                        status_heading,
                                        size=palette.fs(17),
                                        weight=ft.FontWeight.W_600,
                                        color=palette.text,
                                    ),
                                    ft.Text(
                                        status_subtitle,
                                        size=palette.fs(12.5),
                                        color=palette.text_secondary,
                                    ),
                                ],
                                spacing=2,
                                expand=True,
                            ),
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(primary_actions, spacing=8, wrap=True),
                ],
                spacing=14,
            )
        )

        if snapshot.running and snapshot.tabs:
            sections.append(
                ft.Column(
                    [
                        _section_label(
                            palette, f"Open tabs ({len(snapshot.tabs)})"
                        ),
                        ft.Column(
                            [
                                _TabRow(
                                    palette,
                                    tab,
                                    on_activate=on_activate_tab,
                                    on_close=on_close_tab,
                                    key=f"tab-{tab.index}",  # pyright: ignore[reportCallIssue]
                                )
                                for tab in snapshot.tabs
                            ],
                            spacing=4,
                        ),
                    ],
                    spacing=8,
                )
            )

    # Storage & isolation metadata (always visible in pure flat tonal surface).
    profile_size_label = (
        format_bytes(snapshot.profile_bytes)
        if snapshot.profile_bytes > 0
        else "Empty"
    )
    browsers_size_label = (
        format_bytes(snapshot.browsers_bytes)
        if snapshot.browsers_bytes > 0
        else ("Installed" if snapshot.installed else "Not downloaded")
    )
    open_profile_btn: ft.Control | None = (
        ft.IconButton(
            ft.Icons.FOLDER_OPEN_ROUNDED,
            data="browser-open-profile",
            icon_size=15,
            icon_color=palette.text_secondary,
            tooltip="Reveal profile folder",
            width=26,
            height=26,
            padding=0,
            on_click=lambda _e: (
                on_open_profile_folder()
                if on_open_profile_folder is not None
                else None
            ),
        )
        if on_open_profile_folder is not None
        else None
    )
    open_browsers_btn: ft.Control | None = (
        ft.IconButton(
            ft.Icons.FOLDER_OPEN_ROUNDED,
            data="browser-open-browsers",
            icon_size=15,
            icon_color=palette.text_secondary,
            tooltip="Reveal Chromium binaries folder",
            width=26,
            height=26,
            padding=0,
            on_click=lambda _e: (
                on_open_browsers_folder()
                if on_open_browsers_folder is not None
                else None
            ),
        )
        if on_open_browsers_folder is not None
        else None
    )

    sections.append(
        ft.Column(
            [
                _section_label(palette, "Isolated storage"),
                ft.Container(
                    bgcolor=palette.surface,
                    border_radius=10,
                    padding=ft.Padding.symmetric(horizontal=16, vertical=14),
                    content=ft.Column(
                        [
                            _meta_row(
                                palette,
                                "Runtime",
                                f"{version_label} (Chromium only)",
                            ),
                            _meta_row(
                                palette,
                                "Profile",
                                snapshot.profile_dir
                                or ".on-harness/browser-profile",
                                mono=True,
                                trailing=ft.Row(
                                    [
                                        ft.Container(
                                            padding=ft.Padding.symmetric(
                                                horizontal=7, vertical=2
                                            ),
                                            border_radius=5,
                                            bgcolor=palette.surface_raised,
                                            content=ft.Text(
                                                profile_size_label,
                                                style=mono_style(
                                                    palette,
                                                    size=10.5,
                                                    color=palette.text_secondary,
                                                ),
                                            ),
                                        ),
                                        *(
                                            [open_profile_btn]
                                            if open_profile_btn is not None
                                            else []
                                        ),
                                    ],
                                    spacing=4,
                                    tight=True,
                                    vertical_alignment=(
                                        ft.CrossAxisAlignment.CENTER
                                    ),
                                ),
                            ),
                            _meta_row(
                                palette,
                                "Binaries",
                                snapshot.browsers_dir or ".on-harness/browsers",
                                mono=True,
                                trailing=ft.Row(
                                    [
                                        ft.Container(
                                            padding=ft.Padding.symmetric(
                                                horizontal=7, vertical=2
                                            ),
                                            border_radius=5,
                                            bgcolor=palette.surface_raised,
                                            content=ft.Text(
                                                browsers_size_label,
                                                style=mono_style(
                                                    palette,
                                                    size=10.5,
                                                    color=palette.text_secondary,
                                                ),
                                            ),
                                        ),
                                        *(
                                            [open_browsers_btn]
                                            if open_browsers_btn is not None
                                            else []
                                        ),
                                    ],
                                    spacing=4,
                                    tight=True,
                                    vertical_alignment=(
                                        ft.CrossAxisAlignment.CENTER
                                    ),
                                ),
                            ),
                            ft.Text(
                                "Completely isolated from system browsers. "
                                "Clearing wipes cache, localStorage, "
                                "IndexedDB, and all cookies including "
                                "HttpOnly login sessions.",
                                size=palette.fs(11.5),
                                color=palette.text_tertiary,
                                style=ft.TextStyle(height=1.45),
                            ),
                        ],
                        spacing=10,
                    ),
                ),
            ],
            spacing=8,
        )
    )

    body = ft.Container(
        expand=True,
        alignment=ft.Alignment.TOP_CENTER,
        content=ft.Container(
            width=content_width,
            padding=ft.Padding.symmetric(horizontal=24, vertical=28),
            content=ft.Column(
                sections,
                spacing=28,
                scroll=ft.ScrollMode.AUTO,
                expand=True,
            ),
        ),
    )

    return ft.Column(
        [toolbar, *banners, body],
        expand=True,
        spacing=0,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
