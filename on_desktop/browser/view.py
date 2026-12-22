"""Managed Chromium workbench and control center for the Playwright runtime.

All platforms (macOS, Windows, Linux) share the same dedicated Chromium binary
downloaded on demand into ``<config_dir>/browsers/`` and isolated user profile
stored in ``<config_dir>/browser-profile/``. No system-browser switching is
offered: onHarness strictly manages its own Chromium instance so browsing,
cleanup, and future AI browser automation stay deterministic everywhere.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import cast

import flet as ft

from ..formatting import format_workspace
from ..state.ui_state import BrowserSnapshot, BrowserTab
from ..ui.sidebar import use_hover
from ..ui.theme import (
    DEFAULT_CONTENT_WIDTH,
    HOVER_ANIM,
    RADIUS_CARD,
    Palette,
    mono_style,
)
from ..ui.widgets import card_surface, setting_switch
from .urls import (
    DEFAULT_BROWSER_URL,
    display_browser_host,
    format_bytes,
    normalize_browser_url,
)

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
    hovered, hover = use_hover()

    async def _handle(_e: object = None) -> None:
        await _invoke(on_click)

    return ft.Semantics(
        button=True,
        label=tooltip,
        content=ft.Container(
            data=data,
            width=28,
            height=28,
            border_radius=7,
            alignment=ft.Alignment.CENTER,
            bgcolor=(palette.surface_hover if hovered and not disabled else "transparent"),
            animate=HOVER_ANIM,
            opacity=0.35 if disabled else 1.0,
            content=ft.Icon(
                icon,
                size=16,
                color=(palette.text if hovered and not disabled else palette.text_secondary),
            ),
            tooltip=tooltip,
            ink=not disabled,
            on_hover=hover,
            on_click=None if disabled else _handle,
        ),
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
    hovered, hover = use_hover()

    async def _handle(_e: object = None) -> None:
        await _invoke(on_click)

    if variant == "primary":
        bg = palette.accent
        fg = palette.accent_text
    elif variant == "danger":
        bg = (
            ft.Colors.with_opacity(0.11, palette.red)
            if hovered and not disabled
            else ft.Colors.with_opacity(0.07, palette.red)
        )
        fg = palette.red
    else:
        bg = palette.surface_hover if hovered and not disabled else palette.surface_raised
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

    return ft.Semantics(
        button=True,
        label=label,
        content=ft.Container(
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
            ink=not disabled and variant != "primary",
            on_hover=hover,
            on_click=None if disabled else _handle,
        ),
    )


@ft.component
def _AddressField(
    seed_text: str,
    palette: Palette,
    disabled: bool,
    on_change: Callable[[str], None],
    on_submit: Callable[..., object],
    on_focus: Callable[[], None] | None = None,
    on_blur: Callable[[], None] | None = None,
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
        on_focus=(lambda _e: on_focus()) if on_focus is not None else None,
        on_blur=(lambda _e: on_blur()) if on_blur is not None else None,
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
    hovered, hover = use_hover()

    async def _activate(_e: object = None) -> None:
        await _invoke(on_activate, tab.index)

    async def _close(_e: object = None) -> None:
        await _invoke(on_close, tab.index)

    row_bg = (
        palette.accent_soft
        if tab.active
        else (palette.surface_hover if hovered else "transparent")
    )
    dot_color = palette.accent if tab.active else palette.text_tertiary
    tab_label = tab.title or display_browser_host(tab.url)

    return ft.Container(
        data=f"browser-tab-{tab.index}",
        bgcolor=row_bg,
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=12, vertical=9),
        animate=HOVER_ANIM,
        tooltip=f"{tab_label} — {tab.url or 'about:blank'}",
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
                        ft.Row(
                            [
                                ft.Text(
                                    tab.title or display_browser_host(tab.url),
                                    size=palette.fs(13),
                                    weight=(
                                        ft.FontWeight.W_600 if tab.active else ft.FontWeight.W_400
                                    ),
                                    color=palette.text,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                    expand=True,
                                ),
                                *(
                                    [
                                        ft.Container(
                                            padding=ft.Padding.symmetric(
                                                horizontal=6,
                                                vertical=1.5,
                                            ),
                                            border_radius=5,
                                            bgcolor=palette.accent,
                                            content=ft.Text(
                                                "Active",
                                                size=palette.fs(10),
                                                weight=ft.FontWeight.W_600,
                                                color=palette.accent_text,
                                                no_wrap=True,
                                            ),
                                        )
                                    ]
                                    if tab.active
                                    else []
                                ),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Text(
                            tab.url or "about:blank",
                            style=mono_style(palette, size=11, color=palette.text_tertiary),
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
                    icon_size=15,
                    icon_color=palette.text_tertiary,
                    tooltip=f"Close {tab_label}",
                    width=28,
                    height=28,
                    padding=0,
                    on_click=_close,
                ),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )


def _card(palette: Palette, children: Sequence[ft.Control]) -> ft.Container:
    return ft.Container(
        content=ft.Column(list(children), spacing=10, tight=True),
        bgcolor=card_surface(palette),
        border=ft.Border.all(1, palette.border),
        border_radius=RADIUS_CARD,
        padding=ft.Padding.symmetric(horizontal=16, vertical=14),
    )


def _status_badge(palette: Palette, label: str, color: str) -> ft.Container:
    return ft.Container(
        content=ft.Row(
            [
                ft.Container(width=6, height=6, border_radius=3, bgcolor=color),
                ft.Text(
                    label,
                    size=palette.fs(10.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text,
                    no_wrap=True,
                ),
            ],
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=palette.surface_hover,
        border=ft.Border.all(1, ft.Colors.with_opacity(0.30, color)),
        border_radius=999,
        padding=ft.Padding.symmetric(horizontal=8, vertical=3),
    )


def _card_title(palette: Palette, title: str) -> ft.Text:
    return ft.Text(
        title,
        size=palette.fs(14),
        weight=ft.FontWeight.W_600,
        color=palette.text,
    )


def _data_row(
    palette: Palette,
    *,
    label: str,
    path: str,
    size_label: str,
    data: str,
    open_tooltip: str,
    on_open: Callable[..., object] | None,
) -> ft.Row:
    async def _open(_e: object = None) -> None:
        await _invoke(on_open)

    open_button = ft.IconButton(
        ft.Icons.FOLDER_OPEN_ROUNDED,
        data=data,
        icon_size=16,
        icon_color=palette.text_secondary,
        tooltip=open_tooltip,
        disabled=on_open is None,
        width=28,
        height=28,
        padding=0,
        on_click=None if on_open is None else _open,
    )
    numeric_size = size_label[:1].isdigit()
    size_text: ft.Control = (
        ft.Text(
            size_label,
            style=mono_style(palette, size=11, color=palette.text_tertiary),
        )
        if numeric_size
        else ft.Text(
            size_label,
            size=palette.fs(11),
            color=palette.text_tertiary,
        )
    )
    return ft.Row(
        [
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text(
                                label,
                                size=palette.fs(12.5),
                                weight=ft.FontWeight.W_600,
                                color=palette.text,
                            ),
                            size_text,
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Text(
                        path,
                        style=mono_style(palette, size=11, color=palette.text_tertiary),
                        selectable=True,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        tooltip=path,
                    ),
                ],
                spacing=2,
                expand=True,
            ),
            open_button,
        ],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def _friendly_notice(notice: str) -> str:
    """Human-facing banner copy; model-facing event strings stay unchanged."""
    if notice.startswith("[Download blocked] "):
        rest = notice[len("[Download blocked] ") :]
        return f"Download blocked: {rest}" if rest else "Download blocked"
    if notice.startswith("[Dialog dismissed] "):
        rest = notice[len("[Dialog dismissed] ") :]
        kind, separator, message = rest.partition(": ")
        if separator and kind:
            return f"{kind.capitalize()} dismissed: {message}"
        return f"Dialog dismissed: {rest}" if rest else "Dialog dismissed"
    if notice.startswith("[") and "] " in notice:
        tag, rest = notice[1:].split("] ", 1)
        if rest:
            return f"{tag.capitalize()}: {rest}"
    return notice


def _banner(
    palette: Palette,
    *,
    key: str,
    message: str,
    color: str,
    icon: ft.IconData,
    dismiss_tooltip: str,
    on_dismiss: Callable[..., object] | None,
) -> ft.Container:
    async def _dismiss(_e: object = None) -> None:
        await _invoke(on_dismiss)

    return ft.Container(
        key=key,
        bgcolor=palette.surface_hover,
        border=ft.Border.only(left=ft.BorderSide(3, color)),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        content=ft.Row(
            [
                ft.Icon(icon, size=15, color=color),
                ft.Text(
                    message,
                    size=palette.fs(12),
                    color=palette.text,
                    max_lines=2,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
                *(
                    [
                        ft.IconButton(
                            ft.Icons.CLOSE_ROUNDED,
                            icon_size=14,
                            icon_color=palette.text_secondary,
                            tooltip=dismiss_tooltip,
                            width=26,
                            height=26,
                            padding=0,
                            on_click=_dismiss,
                        )
                    ]
                    if on_dismiss is not None
                    else []
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )


@ft.component
def BrowserView(
    palette: Palette,
    *,
    snapshot: BrowserSnapshot,
    content_width: int = DEFAULT_CONTENT_WIDTH,
    browser_use_enabled: bool = False,
    on_toggle_browser_use: Callable[[bool], object] | None = None,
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
    agent_label: str = "",
    agent_active: bool = False,
    on_stop_agent: Callable[[], object] | None = None,
):
    """Managed Chromium workbench: navigate, control AI access, runtime, and data."""
    active_url = snapshot.current_url or DEFAULT_BROWSER_URL
    display_url = active_url if snapshot.running else ""
    seed, set_seed = ft.use_state((0, display_url))
    draft_ref: ft.Ref[str] = ft.use_ref(display_url)
    latest_url_ref: ft.Ref[str] = ft.use_ref(display_url)
    latest_url_ref.current = display_url
    editing_ref: ft.Ref[bool] = ft.use_ref(False)
    dirty_ref: ft.Ref[bool] = ft.use_ref(False)

    def _sync_seed() -> None:
        # Never clobber an in-progress edit when the page URL changes (agent
        # navigation, redirects, SPA history updates, background tab events).
        if editing_ref.current or dirty_ref.current:
            return
        draft_ref.current = display_url
        set_seed(lambda prev: prev if prev[1] == display_url else (prev[0] + 1, display_url))

    ft.use_effect(_sync_seed, [display_url])

    def handle_draft_change(text: str) -> None:
        draft_ref.current = text
        dirty_ref.current = True

    def handle_focus() -> None:
        editing_ref.current = True

    def handle_blur() -> None:
        editing_ref.current = False
        current = str(latest_url_ref.current or "")
        if not dirty_ref.current:
            # Focused but unedited while the page URL changed externally:
            # resync the now-stale displayed URL.
            if draft_ref.current != current:
                draft_ref.current = current
                set_seed(lambda prev: (prev[0] + 1, current))
            return
        # Abandoned edit: snap back to the browser's current URL.
        dirty_ref.current = False
        draft_ref.current = current
        set_seed(lambda prev: (prev[0] + 1, current))

    async def handle_submit(e: object = None) -> None:
        event_data = getattr(e, "data", None)
        raw = str(
            event_data
            if isinstance(event_data, str) and event_data.strip()
            else (draft_ref.current or "")
        )
        editing_ref.current = False
        dirty_ref.current = False
        await _invoke(on_navigate, raw)
        normalized = normalize_browser_url(raw)
        draft_ref.current = normalized
        set_seed(lambda prev: (prev[0] + 1, normalized))

    busy = snapshot.installing or snapshot.launching or snapshot.clearing
    can_nav = snapshot.installed and not busy
    navigating = bool(getattr(snapshot, "navigating", False))

    is_https = snapshot.running and active_url.lower().startswith("https://")
    leading_indicator: ft.Control = (
        ft.ProgressRing(width=12, height=12, stroke_width=1.8, color=palette.accent)
        if snapshot.launching or (navigating and snapshot.running)
        else ft.Icon(
            ft.Icons.LOCK_OUTLINE_ROUNDED if is_https else ft.Icons.PUBLIC_ROUNDED,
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
                            handle_focus,
                            handle_blur,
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
            icon=ft.Icons.HOME_ROUNDED,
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
        notice_kind = getattr(snapshot, "notice_kind", "success")
        if notice_kind == "warning":
            notice_color = palette.yellow
            notice_icon = ft.Icons.WARNING_AMBER_ROUNDED
        elif notice_kind == "info":
            notice_color = palette.accent
            notice_icon = ft.Icons.INFO_OUTLINE_ROUNDED
        else:
            notice_color = palette.green
            notice_icon = ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED
        banners.append(
            _banner(
                palette,
                key="browser-notice",
                message=_friendly_notice(snapshot.notice),
                color=notice_color,
                icon=notice_icon,
                dismiss_tooltip="Dismiss message",
                on_dismiss=on_dismiss_message,
            )
        )
    if snapshot.error:
        banners.append(
            _banner(
                palette,
                key="browser-error",
                message=snapshot.error,
                color=palette.red,
                icon=ft.Icons.ERROR_OUTLINE_ROUNDED,
                dismiss_tooltip="Dismiss error",
                on_dismiss=on_dismiss_message,
            )
        )

    installed = bool(snapshot.installed)
    installing = bool(snapshot.installing)
    launching = bool(snapshot.launching)
    running = bool(snapshot.running)
    navigating = bool(getattr(snapshot, "navigating", False))
    clearing = bool(snapshot.clearing)
    playwright_ok = bool(snapshot.playwright_available)
    version_label = (
        f"Chromium {snapshot.chromium_version}"
        if snapshot.chromium_version
        else "Managed Chromium"
    )

    if not playwright_ok:
        status_label, status_color = "Setup needed", palette.red
        status_detail = "Install Playwright in this Python environment, then restart"
    elif installing:
        status_label, status_color = "Downloading", palette.yellow
        status_detail = snapshot.download_detail or "Downloading Chromium…"
    elif clearing:
        status_label, status_color = "Clearing data", palette.yellow
        status_detail = "Wiping the isolated profile"
    elif launching:
        status_label, status_color = "Starting", palette.yellow
        status_detail = "Launching Chromium…"
    elif navigating and running:
        where = (
            display_browser_host(snapshot.current_url)
            if snapshot.current_url
            else "page"
        )
        status_label, status_color = "Loading", palette.yellow
        status_detail = f"Loading {where}…"
    elif running:
        count = len(snapshot.tabs)
        tabs_label = f"{count} tab{'s' if count != 1 else ''}"
        where = (
            display_browser_host(snapshot.current_url)
            if snapshot.current_url
            else "about:blank"
        )
        status_label, status_color = "Running", palette.green
        status_detail = f"{tabs_label} · {where}"
    elif installed:
        status_label, status_color = "Ready", palette.accent
        status_detail = f"{version_label} · Isolated profile ready"
    else:
        status_label, status_color = "Not installed", palette.text_tertiary
        status_detail = "Download managed Chromium to start"

    sections: list[ft.Control] = []

    # -- Overview + runtime actions ------------------------------------------

    overview: list[ft.Control] = [
        ft.Row(
            [
                ft.Container(
                    width=34,
                    height=34,
                    border_radius=9,
                    bgcolor=palette.accent_soft,
                    alignment=ft.Alignment.CENTER,
                    content=ft.Icon(
                        ft.Icons.WEB_ASSET_ROUNDED,
                        size=18,
                        color=palette.accent,
                    ),
                ),
                ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Text(
                                    "Managed Chromium",
                                    size=palette.fs(14),
                                    weight=ft.FontWeight.W_600,
                                    color=palette.text,
                                ),
                                _status_badge(palette, status_label, status_color),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Text(
                            status_detail,
                            size=palette.fs(11.5),
                            color=palette.text_secondary,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                    ],
                    spacing=2,
                    expand=True,
                ),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
    ]

    if agent_active and agent_label:
        overview.append(
            ft.Container(
                data="browser-agent-status",
                bgcolor=palette.accent_soft,
                border=ft.Border.all(
                    1, ft.Colors.with_opacity(0.25, palette.accent)
                ),
                border_radius=8,
                padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                content=ft.Row(
                    [
                        ft.ProgressRing(
                            width=12,
                            height=12,
                            stroke_width=1.8,
                            color=palette.accent,
                        ),
                        ft.Text(
                            f"Agent browsing · {agent_label}",
                            size=palette.fs(12),
                            weight=ft.FontWeight.W_500,
                            color=palette.text,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                            expand=True,
                        ),
                        _ActionButton(
                            palette,
                            label="Stop",
                            icon=ft.Icons.STOP_ROUNDED,
                            variant="danger",
                            disabled=on_stop_agent is None,
                            data="browser-stop-agent",
                            on_click=on_stop_agent,
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
        )

    if not playwright_ok:
        overview.append(
            ft.Container(
                bgcolor=palette.code_bg,
                border=ft.Border.all(1, palette.border),
                border_radius=8,
                padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                content=ft.Row(
                    [
                        ft.Icon(
                            ft.Icons.TERMINAL_ROUNDED,
                            size=14,
                            color=palette.text_tertiary,
                        ),
                        ft.Text(
                            "pip install playwright",
                            style=mono_style(
                                palette, size=11.5, color=palette.text_secondary
                            ),
                            selectable=True,
                            expand=True,
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
        )
    elif playwright_ok and installing:
        raw_progress = snapshot.download_progress
        progress = (
            float(raw_progress)
            if isinstance(raw_progress, (int, float)) and 0.0 <= raw_progress <= 1.0
            else None
        )
        overview.append(
            ft.Row(
                [
                    ft.Container(
                        expand=True,
                        content=ft.ProgressBar(
                            value=progress,
                            color=palette.accent,
                            bgcolor=palette.surface_hover,
                            bar_height=4,
                            border_radius=2,
                        ),
                    ),
                    _ActionButton(
                        palette,
                        label="Cancel",
                        icon=ft.Icons.CLOSE_ROUNDED,
                        variant="tonal",
                        disabled=on_cancel_install is None,
                        data="browser-cancel-download",
                        on_click=on_cancel_install,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        )
    elif playwright_ok and not installed:
        install_label = "Retry download" if snapshot.error else "Download Chromium"
        overview.append(
            ft.Row(
                [
                    _ActionButton(
                        palette,
                        label=install_label,
                        icon=ft.Icons.DOWNLOAD_ROUNDED,
                        variant="primary",
                        disabled=on_install is None,
                        data="browser-download",
                        on_click=on_install,
                    )
                ],
                spacing=8,
            )
        )
    elif playwright_ok and installed:
        actions: list[ft.Control] = []
        if running:
            actions.extend(
                [
                    _ActionButton(
                        palette,
                        label="Focus window",
                        icon=ft.Icons.PRESENT_TO_ALL_ROUNDED,
                        variant="primary",
                        disabled=busy or on_focus is None,
                        data="browser-focus",
                        on_click=on_focus,
                    ),
                    _ActionButton(
                        palette,
                        label="Close Chromium",
                        icon=ft.Icons.STOP_CIRCLE_ROUNDED,
                        variant="danger",
                        disabled=busy or on_close_browser is None,
                        data="browser-stop",
                        on_click=on_close_browser,
                    ),
                ]
            )
        else:
            actions.append(
                _ActionButton(
                    palette,
                    label="Launch Chromium",
                    icon=ft.Icons.LAUNCH_ROUNDED,
                    variant="primary",
                    disabled=busy or on_launch is None,
                    data="browser-launch",
                    on_click=on_launch,
                )
            )
        overview.append(ft.Row(actions, spacing=8, wrap=True))
    sections.append(_card(palette, overview))

    # -- Browser Use toggle ---------------------------------------------------

    effective_ready = playwright_ok and installed
    if not playwright_ok:
        use_hint = "Install Playwright first, then retry."
    elif not installed:
        use_hint = "Download Chromium first."
    elif browser_use_enabled:
        use_hint = (
            "On — new chats get the Browser Use chip; turn it on per chat "
            "to let the agent browse (no extra approval outside Plan)."
        )
    else:
        use_hint = "Off — enable to make Browser Use available to new chats."

    can_enable_master = installed and not busy and playwright_ok
    master_disabled = on_toggle_browser_use is None or (
        not browser_use_enabled and not can_enable_master
    )

    async def _toggle_browser_use(event: object) -> None:
        control = getattr(event, "control", None)
        await _invoke(
            on_toggle_browser_use,
            bool(getattr(control, "value", False)),
        )

    if browser_use_enabled:
        use_badge_text = "On" if effective_ready else "On · setup"
        use_badge_color = palette.green if effective_ready else palette.yellow
    else:
        use_badge_text = "Off"
        use_badge_color = palette.text_tertiary
    sections.append(
        _card(
            palette,
            [
                ft.Row(
                    [
                        ft.Column(
                            [
                                ft.Row(
                                    [
                                        _card_title(palette, "Browser Use"),
                                        _status_badge(
                                            palette,
                                            use_badge_text,
                                            use_badge_color,
                                        ),
                                    ],
                                    spacing=8,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                ft.Text(
                                    use_hint,
                                    size=palette.fs(11.5),
                                    color=palette.text_secondary,
                                    style=ft.TextStyle(height=1.4),
                                ),
                            ],
                            spacing=3,
                            expand=True,
                        ),
                        ft.Semantics(
                            label="Browser Use",
                            toggled=browser_use_enabled,
                            content=setting_switch(
                                palette,
                                value=browser_use_enabled,
                                scale=0.9,
                                disabled=master_disabled,
                                data="browser-use-toggle-btn",
                                on_change=_toggle_browser_use,
                            ),
                        ),
                    ],
                    spacing=12,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            ],
        )
    )

    # -- Open tabs ------------------------------------------------------------

    if running and snapshot.tabs:
        sections.append(
            _card(
                palette,
                [
                    _card_title(palette, f"Open tabs ({len(snapshot.tabs)})"),
                    ft.Column(
                        [
                            _TabRow(
                                palette,
                                tab,
                                on_activate=on_activate_tab,
                                on_close=on_close_tab,
                                key=f"tab-{tab.index}",
                            )
                            for tab in snapshot.tabs
                        ],
                        spacing=4,
                    ),
                ],
            )
        )

    # -- Data & storage -------------------------------------------------------

    profile_path = (
        format_workspace(snapshot.profile_dir)
        if snapshot.profile_dir
        else ".on-harness/browser-profile"
    )
    binaries_path = (
        format_workspace(snapshot.browsers_dir)
        if snapshot.browsers_dir
        else ".on-harness/browsers"
    )
    profile_size = (
        format_bytes(snapshot.profile_bytes)
        if snapshot.profile_bytes > 0
        else "Empty"
    )
    binaries_size = (
        format_bytes(snapshot.browsers_bytes)
        if snapshot.browsers_bytes > 0
        else ("Installed" if installed else "Not downloaded")
    )
    clear_row = ft.Row(
        [
            ft.Column(
                [
                    ft.Text(
                        "Clear browser data",
                        size=palette.fs(12.5),
                        weight=ft.FontWeight.W_600,
                        color=palette.text,
                    ),
                    ft.Text(
                        "Removes cookies, logins, cache and site data.",
                        size=palette.fs(11),
                        color=palette.text_secondary,
                    ),
                ],
                spacing=2,
                expand=True,
            ),
            _ActionButton(
                palette,
                label="Clearing…" if clearing else "Clear data",
                icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                variant="danger",
                disabled=busy or on_clear_data is None,
                data="browser-clear-btn",
                on_click=on_clear_data,
            ),
        ],
        spacing=10,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )
    sections.append(
        _card(
            palette,
            [
                _card_title(palette, "Data & storage"),
                _data_row(
                    palette,
                    label="Isolated profile",
                    path=profile_path,
                    size_label=profile_size,
                    data="browser-open-profile",
                    open_tooltip="Open profile folder",
                    on_open=on_open_profile_folder,
                ),
                ft.Divider(height=1, thickness=1, color=palette.border),
                _data_row(
                    palette,
                    label="Chromium binaries",
                    path=binaries_path,
                    size_label=binaries_size,
                    data="browser-open-browsers",
                    open_tooltip="Open Chromium binary folder",
                    on_open=on_open_browsers_folder,
                ),
                ft.Divider(height=1, thickness=1, color=palette.border),
                clear_row,
            ],
        )
    )

    body = ft.Container(
        expand=True,
        alignment=ft.Alignment.TOP_CENTER,
        padding=ft.Padding.symmetric(horizontal=24, vertical=24),
        content=ft.Container(
            width=content_width,
            content=ft.Column(
                sections,
                spacing=16,
                scroll=ft.ScrollMode.AUTO,
                expand=True,
            ),
        ),
    )

    return ft.Column(
        [
            toolbar,
            ft.Column(banners, spacing=8, tight=True, key="browser-banners"),
            body,
        ],
        expand=True,
        spacing=0,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
