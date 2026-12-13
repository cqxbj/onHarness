"""Shared flat primitives used across desktop views and settings."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import flet as ft

from .theme import HOVER_ANIM, MONO_FONT, Palette, mono_style


def brand_mark(
    palette: Palette,
    *,
    size: int = 26,
    variant: str = "solid",
) -> ft.Container:
    """Classic On Harness sparkle emblem inside a pure flat rounded square."""
    radius = round(size * 0.27)
    icon_size = round(size * 0.56, 1)
    if variant == "solid":
        bg = palette.accent
        fg = palette.accent_text
    else:
        bg = palette.accent_soft
        fg = palette.accent
    return ft.Container(
        width=size,
        height=size,
        border_radius=radius,
        bgcolor=bg,
        alignment=ft.Alignment.CENTER,
        content=ft.Icon(
            ft.Icons.AUTO_AWESOME_ROUNDED,
            size=icon_size,
            color=fg,
        ),
    )


def kbd_badge(text: str, palette: Palette, *, active: bool = False) -> ft.Container:
    """Flat borderless shortcut label (e.g. ``⌘N``, ``⌘O``)."""
    return ft.Container(
        content=ft.Text(
            text,
            size=10,
            weight=ft.FontWeight.W_500,
            color=palette.accent if active else palette.text_tertiary,
            style=mono_style(
                palette,
                size=10,
                color=palette.accent if active else palette.text_tertiary,
            ),
        ),
        bgcolor=palette.accent_soft if active else palette.surface_hover,
        border_radius=5,
        padding=ft.Padding.symmetric(horizontal=5, vertical=1.5),
    )


def compact_input(
    palette: Palette,
    name: str,
    value: str,
    *,
    hint: str = "",
    multiline: bool = False,
    mono: bool = False,
    password: bool = False,
) -> ft.TextField:
    """Compact full-width input without oversized Material floating labels."""
    return ft.TextField(
        data=name,
        value=value,
        hint_text=hint,
        hint_style=ft.TextStyle(size=11.5, color=palette.text_tertiary),
        password=password,
        can_reveal_password=password,
        dense=True,
        multiline=multiline,
        min_lines=2 if multiline else 1,
        max_lines=4 if multiline else 1,
        text_size=12,
        text_style=(
            mono_style(palette, size=11.5, color=palette.text)
            if (mono or multiline)
            else ft.TextStyle(size=12, color=palette.text)
        ),
        filled=True,
        fill_color=palette.code_bg if palette.is_dark else palette.surface,
        border_radius=7,
        border_color="transparent",
        border_width=1,
        focused_border_color=palette.accent,
        focused_border_width=1.4,
        content_padding=ft.Padding.symmetric(horizontal=11, vertical=9),
        # No state update on change: Flet keeps the live instance's .value
        # synced for save handlers without re-rendering (and remounting).
        on_change=lambda _e: None,
    )


def labeled_field(
    palette: Palette,
    label: str,
    control: ft.Control,
    *,
    hint: str = "",
    expand: int | bool = True,
) -> ft.Column:
    """Stack a small label above ``control`` for compact inline forms."""
    header: list[ft.Control] = [
        ft.Text(
            label,
            size=11.5,
            weight=ft.FontWeight.W_600,
            color=palette.text_secondary,
        )
    ]
    if hint:
        header.append(
            ft.Text(
                hint,
                size=10.5,
                color=palette.text_tertiary,
                font_family=MONO_FONT,
            )
        )
    return ft.Column(
        [
            ft.Row(
                header,
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            control,
        ],
        spacing=5,
        tight=True,
        expand=expand,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )


def action_button(
    palette: Palette,
    label: str,
    *,
    icon: ft.IconData | None = None,
    primary: bool = False,
    disabled: bool = False,
    on_click: Callable[..., object] | None = None,
) -> ft.Container:
    """Flat hairline button; ``data`` carries the label for lookups."""
    fg = palette.accent_text if primary else palette.text_secondary
    bg = (
        palette.accent
        if primary
        else palette.surface_raised
    )
    controls: list[ft.Control] = []
    if icon is not None:
        controls.append(ft.Icon(icon, size=14.5, color=fg))
    controls.append(
        ft.Text(
            label,
            size=12,
            weight=ft.FontWeight.W_600 if primary else ft.FontWeight.W_500,
            color=fg,
        )
    )
    return ft.Container(
        data=label,
        content=ft.Row(
            controls,
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=bg,
        border_radius=7,
        padding=ft.Padding.symmetric(horizontal=12, vertical=6.5),
        animate=HOVER_ANIM,
        opacity=0.45 if disabled else 1.0,
        ink=not disabled,
        on_click=None if disabled else on_click,
    )


def tag(text: str, color: str, bg: str) -> ft.Container:
    """Pure flat borderless status label used on cards."""
    return ft.Container(
        content=ft.Text(
            text,
            size=10.5,
            weight=ft.FontWeight.W_600,
            color=color,
            style=ft.TextStyle(letter_spacing=0.15),
        ),
        bgcolor=bg,
        border_radius=5,
        padding=ft.Padding.symmetric(horizontal=7, vertical=2),
    )


def compact_toggle(
    palette: Palette,
    label: str,
    value: bool,
    on_change: Callable[[bool], None],
    *,
    disabled: bool = False,
) -> ft.Row:
    """Label + scaled switch for dense form footers."""
    return ft.Row(
        [
            ft.Switch(
                value=value,
                scale=0.72,
                active_color=palette.accent,
                disabled=disabled,
                on_change=lambda e: on_change(bool(e.control.value)),
            ),
            ft.Text(
                label,
                size=11.5,
                weight=ft.FontWeight.W_500,
                color=palette.text_secondary,
            ),
        ],
        spacing=2,
        tight=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def pill_tabs(
    palette: Palette,
    selected: str,
    options: Sequence[tuple[str, str]],
    on_select: Callable[[str], None],
    *,
    disabled: bool = False,
    data_prefix: str = "",
) -> ft.Container:
    """Flat recessed segmented selector for small enums (transport, provider)."""
    items: list[ft.Control] = []
    for key, label in options:
        active = key == selected
        items.append(
            ft.Container(
                data=f"{data_prefix}{key}" if data_prefix else None,
                content=ft.Text(
                    label,
                    size=11.5,
                    weight=(
                        ft.FontWeight.W_600 if active else ft.FontWeight.W_500
                    ),
                    color=palette.text if active else palette.text_tertiary,
                ),
                bgcolor=(
                    (palette.surface_raised if palette.is_dark else palette.surface)
                    if active
                    else "transparent"
                ),
                border_radius=6,
                padding=ft.Padding.symmetric(horizontal=10, vertical=4.5),
                animate=HOVER_ANIM,
                ink=not active and not disabled,
                on_click=(
                    None
                    if disabled or active
                    else (lambda _e, k=key: on_select(k))
                ),
                opacity=0.45 if disabled else 1.0,
            )
        )
    return ft.Container(
        content=ft.Row(items, spacing=2, wrap=True, tight=True),
        bgcolor=palette.code_bg,
        border_radius=8,
        padding=ft.Padding.all(3),
    )


def empty_status() -> tuple[str, bool]:
    """Wide-typed initial status; a literal tuple would infer Literal types."""
    return "", False
