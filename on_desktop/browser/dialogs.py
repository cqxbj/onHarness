"""Browser-specific modal dialog builders."""

from __future__ import annotations

from collections.abc import Callable

import flet as ft

from ..ui.dialogs import filled_button, modal_dialog, outlined_button
from ..ui.theme import Palette


def build_clear_browser_dialog(
    palette: Palette,
    *,
    profile_size: str = "",
    running: bool = False,
    agent_active: bool = False,
    on_cancel: Callable[[], None],
    on_confirm: Callable[[], None],
) -> ft.AlertDialog:
    """Confirm wiping the isolated Chromium profile (cookies, logins, cache)."""
    details = (
        "Deletes cookies, login sessions, cache, and site data from the "
        "isolated Chromium profile. This cannot be undone."
    )
    if agent_active:
        details = (
            "An agent is using the browser right now; clearing data will "
            "interrupt it. " + details
        )
    if running:
        details = "Chromium will close first. " + details
    if profile_size:
        details += f" Currently using {profile_size}."
    body = ft.Container(
        width=420,
        content=ft.Column(
            [
                ft.Text(
                    details,
                    size=palette.fs(13),
                    color=palette.text_secondary,
                    style=ft.TextStyle(height=1.5),
                ),
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Icon(
                                ft.Icons.INFO_OUTLINE_ROUNDED,
                                size=14,
                                color=palette.text_tertiary,
                            ),
                            ft.Text(
                                "Your system browsers and the downloaded "
                                "Chromium binary are not affected.",
                                size=palette.fs(11.5),
                                color=palette.text_secondary,
                                expand=True,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    bgcolor=palette.code_bg,
                    border=ft.Border.all(1, palette.border),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=11, vertical=9),
                ),
            ],
            spacing=12,
            tight=True,
        ),
    )
    return modal_dialog(
        palette,
        title="Clear all Chromium data?",
        content=body,
        actions=[
            outlined_button(palette, "Cancel", lambda _e: on_cancel(), subtle=True),
            filled_button(
                palette,
                "Clear data",
                lambda _e: on_confirm(),
                danger=True,
            ),
        ],
        on_dismiss=lambda _e: on_cancel(),
    )


def build_close_browser_dialog(
    palette: Palette,
    *,
    agent_label: str,
    on_cancel: Callable[[], None],
    on_confirm: Callable[[], None],
) -> ft.AlertDialog:
    """Confirm closing Chromium while a conversation is actively using it."""
    owner = agent_label.strip() or "A conversation"
    message = (
        f"{owner} is using the built-in browser right now. Closing Chromium "
        "will interrupt its current browser action; the next browser call "
        "will need to relaunch it."
    )
    body = ft.Container(
        width=420,
        content=ft.Text(
            message,
            size=palette.fs(13),
            color=palette.text_secondary,
            style=ft.TextStyle(height=1.5),
        ),
    )
    return modal_dialog(
        palette,
        title="Close Chromium while an agent is browsing?",
        content=body,
        actions=[
            outlined_button(palette, "Cancel", lambda _e: on_cancel(), subtle=True),
            filled_button(
                palette,
                "Close anyway",
                lambda _e: on_confirm(),
                danger=True,
            ),
        ],
        on_dismiss=lambda _e: on_cancel(),
    )


def build_browser_setup_dialog(
    palette: Palette,
    *,
    playwright_available: bool,
    on_later: Callable[[], None],
    on_download: Callable[[], None],
) -> ft.AlertDialog:
    """Prompt the user to download managed Chromium when enabling Browser."""
    if playwright_available:
        title = "Download Chromium to use Browser"
        message = (
            "Browser Use is enabled for this conversation. Download the "
            "managed Chromium runtime to let the agent browse."
        )
    else:
        title = "Playwright is not installed"
        message = (
            "Browser Use requires Playwright. Install the Playwright package "
            "in this Python environment, then enable Browser Use again."
        )
    body = ft.Container(
        width=420,
        content=ft.Text(
            message,
            size=palette.fs(13),
            color=palette.text_secondary,
            style=ft.TextStyle(height=1.5),
        ),
    )
    actions: list[ft.Control] = [
        outlined_button(palette, "Not now", lambda _e: on_later(), subtle=True),
    ]
    if playwright_available:
        actions.append(
            filled_button(palette, "Download Chromium", lambda _e: on_download())
        )
    return modal_dialog(
        palette,
        title=title,
        content=body,
        actions=actions,
        on_dismiss=lambda _e: on_later(),
    )
