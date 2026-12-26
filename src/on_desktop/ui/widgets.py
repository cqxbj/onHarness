"""Shared flat primitives used across desktop views and settings."""

from __future__ import annotations

import functools
from collections.abc import Callable, Sequence

import flet as ft

from .theme import (
    HOVER_ANIM,
    MONO_FONT,
    RADIUS_CARD,
    RADIUS_CONTROL,
    RADIUS_SMALL,
    Palette,
    mono_style,
)

# Crisp 24x24 vector brand marks for each connection provider preset.
# Sources & attribution:
# - OpenCode: derived from OpenCode brand mark (opencode.ai/brand)
# - DeepSeek: from lobehub/lobe-icons (MIT), official brand color #4D6BFE
# - OpenAI: from Simple Icons (CC0), official monochrome black/white
# - Custom: built-in neutral sliders glyph
# Third-party logos are trademarks of their respective owners and are used
# solely to identify the corresponding provider endpoints.
_OPENCODE_PATHS = (
    '<path fill="{inner}" d="M8 10h8v8H8z"/>'
    '<path fill="{outer}" fill-rule="evenodd" d="M4 2h16v20H4zM8 6v12h8V6z"/>'
)
_DEEPSEEK_BRAND_COLOR = "#4D6BFE"
_DEEPSEEK_PATH = (
    "M23.748 4.482c-.254-.124-.364.113-.512.234-.051.039-.094.09-.137.136"
    "-.372.397-.806.657-1.373.626-.829-.046-1.537.214-2.163.848-.133-.782"
    "-.575-1.248-1.247-1.548-.352-.156-.708-.311-.955-.65-.172-.241-.219"
    "-.51-.305-.774-.055-.16-.11-.323-.293-.35-.2-.031-.278.136-.356.276"
    "-.313.572-.434 1.202-.422 1.84.027 1.436.633 2.58 1.838 3.393.137.093"
    ".172.187.129.323-.082.28-.18.552-.266.833-.055.179-.137.217-.329.14"
    "a5.526 5.526 0 01-1.736-1.18c-.857-.828-1.631-1.742-2.597-2.458"
    "a11.365 11.365 0 00-.689-.471c-.985-.957.13-1.743.388-1.836.27-.098"
    ".093-.432-.779-.428-.872.004-1.67.295-2.687.684a3.055 3.055 0 01-.465"
    ".137 9.597 9.597 0 00-2.883-.102c-1.885.21-3.39 1.102-4.497 2.623"
    "C.082 8.606-.231 10.684.152 12.85c.403 2.284 1.569 4.175 3.36 5.653"
    " 1.858 1.533 3.997 2.284 6.438 2.14 1.482-.085 3.133-.284 4.994-1.86"
    ".47.234.962.327 1.78.397.63.059 1.236-.03 1.705-.128.735-.156.684"
    "-.837.419-.961-2.155-1.004-1.682-.595-2.113-.926 1.096-1.296 2.746"
    "-2.642 3.392-7.003.05-.347.007-.565 0-.845-.004-.17.035-.237.23-.256"
    "a4.173 4.173 0 001.545-.475c1.396-.763 1.96-2.015 2.093-3.517.02-.23"
    "-.004-.467-.247-.588zM11.581 18c-2.089-1.642-3.102-2.183-3.52-2.16"
    "-.392.024-.321.471-.235.763.09.288.207.486.371.739.114.167.192.416"
    "-.113.603-.673.416-1.842-.14-1.897-.167-1.361-.802-2.5-1.86-3.301"
    "-3.307-.774-1.393-1.224-2.887-1.298-4.482-.02-.386.093-.522.477-.592"
    "a4.696 4.696 0 011.529-.039c2.132.312 3.946 1.265 5.468 2.774.868.86"
    " 1.525 1.887 2.202 2.891.72 1.066 1.494 2.082 2.48 2.914.348.292.625"
    ".514.891.677-.802.09-2.14.11-3.054-.614zm1-6.44a.306.306 0 01.415"
    "-.287.302.302 0 01.2.288.306.306 0 01-.31.307.303.303 0 01-.304"
    "-.308zm3.11 1.596c-.2.081-.399.151-.59.16a1.245 1.245 0 01-.798-.254"
    "c-.274-.23-.47-.358-.552-.758a1.73 1.73 0 01.016-.588c.07-.327-.008"
    "-.537-.239-.727-.187-.156-.426-.199-.688-.199a.559.559 0 01-.254"
    "-.078c-.11-.054-.2-.19-.114-.358.028-.054.16-.186.192-.21.356-.202"
    ".767-.136 1.146.016.352.144.618.408 1.001.782.391.451.462.576.685"
    ".914.176.265.336.537.445.848.067.195-.019.354-.25.452z"
)
_OPENAI_PATH = (
    "M22.282 9.821a6 6 0 0 0-.516-4.91a6.05 6.05 0 0 0-6.51-2.9A6.065 6.065"
    " 0 0 0 4.981 4.18a6 6 0 0 0-3.998 2.9a6.05 6.05 0 0 0 .743 7.097a5.98"
    " 5.98 0 0 0 .51 4.911a6.05 6.05 0 0 0 6.515 2.9A6 6 0 0 0 13.26 24"
    "a6.06 6.06 0 0 0 5.772-4.206a6 6 0 0 0 3.997-2.9a6.06 6.06 0 0 0-.747"
    "-7.073M13.26 22.43a4.48 4.48 0 0 1-2.876-1.04l.141-.081l4.779-2.758"
    "a.8.8 0 0 0 .392-.681v-6.737l2.02 1.168a.07.07 0 0 1 .038.052v5.583"
    "a4.504 4.504 0 0 1-4.494 4.494M3.6 18.304a4.47 4.47 0 0 1-.535-3.014"
    "l.142.085l4.783 2.759a.77.77 0 0 0 .78 0l5.843-3.369v2.332a.08.08 0"
    " 0 1-.033.062L9.74 19.95a4.5 4.5 0 0 1-6.14-1.646M2.34 7.896a4.5 4.5"
    " 0 0 1 2.366-1.973V11.6a.77.77 0 0 0 .388.677l5.815 3.354l-2.02 1.168"
    "a.08.08 0 0 1-.071 0l-4.83-2.786A4.504 4.504 0 0 1 2.34 7.872zm16.597"
    " 3.855l-5.833-3.387L15.119 7.2a.08.08 0 0 1 .071 0l4.83 2.791a4.494"
    " 4.494 0 0 1-.676 8.105v-5.678a.79.79 0 0 0-.407-.667m2.01-3.023"
    "l-.141-.085l-4.774-2.782a.78.78 0 0 0-.785 0L9.409 9.23V6.897a.07.07"
    " 0 0 1 .028-.061l4.83-2.787a4.5 4.5 0 0 1 6.68 4.66zm-12.64 4.135"
    "l-2.02-1.164a.08.08 0 0 1-.038-.057V6.075a4.5 4.5 0 0 1 7.375-3.453"
    "l-.142.08L8.704 5.46a.8.8 0 0 0-.393.681zm1.097-2.365l2.602-1.5"
    "l2.607 1.5v2.999l-2.597 1.5l-2.607-1.5Z"
)
_CUSTOM_PATH = (
    "M3 6.25a1 1 0 0 1 1-1h4.18a3 3 0 0 1 5.64 0H20a1 1 0 1 1 0 2h-6.18"
    "a3 3 0 0 1-5.64 0H4a1 1 0 0 1-1-1zm8-1a1 1 0 1 0 0 2 1 1 0 0 0 0-2z"
    "M3 12a1 1 0 0 1 1-1h9.18a3 3 0 0 1 5.64 0H20a1 1 0 1 1 0 2h-1.18"
    "a3 3 0 0 1-5.64 0H4a1 1 0 0 1-1-1zm13-1a1 1 0 1 0 0 2 1 1 0 0 0 0-2z"
    "M3 17.75a1 1 0 0 1 1-1h2.18a3 3 0 0 1 5.64 0H20a1 1 0 1 1 0 2h-8.18"
    "a3 3 0 0 1-5.64 0H4a1 1 0 0 1-1-1zm6-1a1 1 0 1 0 0 2 1 1 0 0 0 0-2z"
)


@functools.lru_cache(maxsize=32)
def _provider_svg_bytes(provider_key: str, *, is_dark: bool, custom_color: str) -> bytes:
    if provider_key == "opencode":
        outer = "#f2f4f8" if is_dark else "#211e1e"
        inner = "#6b7280" if is_dark else "#cfcecd"
        body = _OPENCODE_PATHS.format(outer=outer, inner=inner)
    elif provider_key == "deepseek":
        body = f'<path fill="{_DEEPSEEK_BRAND_COLOR}" fill-rule="evenodd" d="{_DEEPSEEK_PATH}"/>'
    elif provider_key == "openai":
        fg = "#ffffff" if is_dark else "#000000"
        body = f'<path fill="{fg}" d="{_OPENAI_PATH}"/>'
    else:
        body = f'<path fill="{custom_color}" d="{_CUSTOM_PATH}"/>'
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body}</svg>'
    return svg.encode("utf-8")


def provider_logo(
    provider: str,
    palette: Palette,
    *,
    size: float = 15,
) -> ft.Image:
    """Official-color SVG brand mark for ``opencode``, ``deepseek``, ``openai``, or ``custom``."""
    raw = (provider or "").strip().lower()
    key = raw if raw in ("opencode", "deepseek", "openai", "custom") else "custom"
    return ft.Image(
        data=f"provider-logo:{key}",
        src=_provider_svg_bytes(
            key,
            is_dark=palette.is_dark,
            custom_color=palette.text_secondary,
        ),
        width=size,
        height=size,
        fit=ft.BoxFit.CONTAIN,
        gapless_playback=True,
        exclude_from_semantics=True,
        error_content=ft.Icon(
            ft.Icons.TUNE_ROUNDED,
            size=size,
            color=palette.text_secondary,
        ),
    )


def provider_badge(
    provider: str,
    palette: Palette,
    *,
    size: int = 28,
) -> ft.Container:
    """Flat neutral hairline tile holding one official-color provider logo."""
    radius = round(size * 0.27)
    logo_size = round(size * 0.58, 1)
    return ft.Container(
        width=size,
        height=size,
        border_radius=radius,
        bgcolor=palette.surface_raised if palette.is_dark else palette.surface,
        border=ft.Border.all(1, palette.border),
        alignment=ft.Alignment.CENTER,
        content=provider_logo(provider, palette, size=logo_size),
    )


BRAND_TAGLINE = "Harness the model. Own the loop."

# Exact vector silhouette matching src/assets/icon.png & src/assets/icon_macos.png
# (5-point rounded-fillet star, ~64.5% tile width, optically centered in 100x100).
_BRAND_STAR_PATH = (
    "M45.94,21.80 A4.53,4.53 0 0,1 54.06,21.80 "
    "L60.85,35.54 A3.15,3.15 0 0,0 63.22,37.26 "
    "L78.39,39.47 A4.53,4.53 0 0,1 80.90,47.20 "
    "L69.92,57.89 A3.15,3.15 0 0,0 69.02,60.68 "
    "L71.61,75.79 A4.53,4.53 0 0,1 65.03,80.57 "
    "L51.47,73.43 A3.15,3.15 0 0,0 48.53,73.43 "
    "L34.97,80.57 A4.53,4.53 0 0,1 28.39,75.79 "
    "L30.98,60.68 A3.15,3.15 0 0,0 30.08,57.89 "
    "L19.10,47.20 A4.53,4.53 0 0,1 21.61,39.47 "
    "L36.78,37.26 A3.15,3.15 0 0,0 39.15,35.54 Z"
)


@functools.lru_cache(maxsize=4)
def _brand_star_svg_bytes(*, is_dark: bool) -> bytes:
    top, bottom = ("#b49bff", "#8b66ff") if is_dark else ("#7c5aff", "#613df0")
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        "<defs>"
        '<linearGradient id="g" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="{top}"/>'
        f'<stop offset="100%" stop-color="{bottom}"/>'
        "</linearGradient>"
        "</defs>"
        f'<path fill="url(#g)" d="{_BRAND_STAR_PATH}"/>'
        "</svg>"
    )
    return svg.encode("utf-8")


def brand_mark(
    palette: Palette,
    *,
    size: int = 26,
    variant: str = "solid",
) -> ft.Container:
    """Single-star onHarness emblem matching the app icon geometry and gradient."""
    radius = round(size * 0.27)
    if variant == "solid":
        bg = palette.surface
        gradient = (
            None
            if palette.is_dark
            else ft.LinearGradient(
                begin=ft.Alignment.TOP_CENTER,
                end=ft.Alignment.BOTTOM_CENTER,
                colors=["#ffffff", "#f6f4ff"],
            )
        )
        border = ft.Border.all(1, palette.border)
        shadow = ft.BoxShadow(
            blur_radius=4,
            color=palette.shadow,
            offset=ft.Offset(0, 1),
        )
    else:
        bg = palette.accent_soft
        gradient = None
        border = None
        shadow = None
    return ft.Container(
        width=size,
        height=size,
        border_radius=radius,
        bgcolor=bg,
        gradient=gradient,
        border=border,
        shadow=shadow,
        alignment=ft.Alignment.CENTER,
        content=ft.Image(
            data="brand-mark-star",
            src=_brand_star_svg_bytes(is_dark=palette.is_dark),
            width=size,
            height=size,
            fit=ft.BoxFit.CONTAIN,
            gapless_playback=True,
            exclude_from_semantics=True,
            error_content=ft.Icon(
                ft.Icons.STAR_ROUNDED,
                size=round(size * 0.64, 1),
                color=palette.accent,
            ),
        ),
    )


def kbd_badge(text: str, palette: Palette, *, active: bool = False) -> ft.Container:
    """Flat borderless shortcut label (e.g. ``⌘N``, ``⌘O``)."""
    return ft.Container(
        content=ft.Text(
            text,
            size=palette.fs(10),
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
    read_only: bool = False,
    key: str | None = None,
    on_change: Callable[[object], None] | None = None,
) -> ft.TextField:
    """Compact full-width input without oversized Material floating labels."""
    text_color = palette.text_secondary if read_only else palette.text
    return ft.TextField(
        key=key,
        data=name,
        value=value,
        hint_text=hint,
        hint_style=ft.TextStyle(size=palette.fs(11.5), color=palette.text_tertiary),
        password=password,
        can_reveal_password=password,
        read_only=read_only,
        dense=True,
        multiline=multiline,
        min_lines=2 if multiline else 1,
        max_lines=4 if multiline else 1,
        text_size=palette.fs(12),
        text_style=(
            mono_style(palette, size=11.5, color=text_color)
            if (mono or multiline)
            else ft.TextStyle(size=palette.fs(12), color=text_color)
        ),
        filled=True,
        fill_color=(palette.code_bg if (read_only or palette.is_dark) else palette.surface),
        border_radius=RADIUS_CONTROL,
        border_color=palette.border if read_only else "transparent",
        border_width=1,
        focused_border_color=palette.border if read_only else palette.accent,
        focused_border_width=1 if read_only else 1.4,
        content_padding=ft.Padding.symmetric(horizontal=11, vertical=9),
        # By default no state update on change: Flet keeps the live instance's
        # .value synced for save handlers without re-rendering (and remounting).
        on_change=on_change or (lambda _e: None),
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
            size=palette.fs(11.5),
            weight=ft.FontWeight.W_600,
            color=palette.text_secondary,
        )
    ]
    if hint:
        header.append(
            ft.Text(
                hint,
                size=palette.fs(10.5),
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
    bg = palette.accent if primary else palette.surface_raised
    controls: list[ft.Control] = []
    if icon is not None:
        controls.append(ft.Icon(icon, size=14.5, color=fg))
    controls.append(
        ft.Text(
            label,
            size=palette.fs(12),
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
        border_radius=RADIUS_CONTROL,
        padding=ft.Padding.symmetric(horizontal=12, vertical=6.5),
        animate=HOVER_ANIM,
        opacity=0.45 if disabled else 1.0,
        # Primary fills keep their accent color on hover; the Material ink
        # overlay washes the solid fill out to a pale/white tone.
        ink=not disabled and not primary,
        on_click=None if disabled else on_click,
    )


def card_surface(palette: Palette) -> str:
    """Standard flat card plane used by every Settings panel."""
    return palette.surface if palette.is_dark else palette.surface_raised


def icon_tile(
    palette: Palette,
    icon: ft.IconData,
    *,
    size: float = 28,
    color: str | None = None,
    fill: str | None = None,
    border: bool = True,
) -> ft.Container:
    """Rounded semantic icon base; one accent hue across the whole app."""
    tone = color or palette.accent
    return ft.Container(
        width=size,
        height=size,
        bgcolor=fill or ft.Colors.with_opacity(0.10, tone),
        border=(ft.Border.all(1, ft.Colors.with_opacity(0.14, tone)) if border else None),
        border_radius=round(size * 0.29),
        alignment=ft.Alignment.CENTER,
        content=ft.Icon(icon, size=round(size * 0.48, 1), color=tone),
    )


def icon_action_button(
    palette: Palette,
    icon: ft.IconData,
    *,
    tooltip: str,
    on_click: Callable[[object], None] | None = None,
    disabled: bool = False,
    color: str | None = None,
    data: str | None = None,
) -> ft.IconButton:
    """Compact rounded icon button shared by Settings lists and headers."""
    return ft.IconButton(
        data=data,
        icon=icon,
        icon_size=14,
        icon_color=color or palette.text_tertiary,
        disabled_color=palette.border_strong,
        tooltip=tooltip,
        disabled=disabled,
        padding=ft.Padding.all(5),
        hover_color=palette.surface_hover,
        style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=RADIUS_CONTROL)),
        visual_density=ft.VisualDensity.COMPACT,
        on_click=on_click,
    )


def section_label(text: str, palette: Palette) -> ft.Text:
    """Quiet uppercase group heading used above lists and form sections."""
    return ft.Text(
        text.upper(),
        size=palette.fs(10.5),
        weight=ft.FontWeight.W_600,
        color=palette.text_tertiary,
        style=ft.TextStyle(letter_spacing=0.7),
    )


def settings_header(
    palette: Palette,
    *,
    icon: ft.IconData,
    title: str,
    description: str,
    meta: str = "",
    actions: Sequence[ft.Control] = (),
    notice: tuple[str, str] | None = None,
    children: Sequence[ft.Control] = (),
) -> ft.Container:
    """Shared Settings header card: quiet inline icon + title + actions."""
    title_row: list[ft.Control] = [
        ft.Icon(icon, size=15, color=palette.accent),
        ft.Text(
            title,
            size=palette.fs(15),
            weight=ft.FontWeight.W_600,
            color=palette.text,
            style=ft.TextStyle(letter_spacing=-0.25),
        ),
    ]
    if meta:
        title_row.append(
            ft.Text(
                meta.upper(),
                size=palette.fs(9.5),
                weight=ft.FontWeight.W_600,
                color=palette.accent,
                style=ft.TextStyle(letter_spacing=0.8),
            )
        )
    header_controls: list[ft.Control] = [
        ft.Column(
            [
                ft.Row(
                    title_row,
                    spacing=7,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Text(
                    description,
                    size=palette.fs(12),
                    color=palette.text_secondary,
                    style=ft.TextStyle(height=1.45),
                ),
            ],
            spacing=4,
            tight=True,
            expand=True,
        ),
    ]
    if actions:
        header_controls.append(
            ft.Row(
                list(actions),
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        )
    rows: list[ft.Control] = [
        ft.Row(
            header_controls,
            spacing=12,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
    ]
    if notice is not None and notice[0]:
        rows.append(
            ft.Text(
                notice[0],
                size=palette.fs(11.5),
                weight=ft.FontWeight.W_500,
                color=notice[1],
            )
        )
    rows.extend(children)
    return ft.Container(
        content=ft.Column(
            rows,
            spacing=12,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        ),
        bgcolor=card_surface(palette),
        border=ft.Border.all(1, palette.border),
        border_radius=RADIUS_CARD,
        padding=ft.Padding.all(20),
    )


def tag(
    text: str,
    color: str,
    bg: str,
    *,
    palette: Palette | None = None,
) -> ft.Container:
    """Pure flat borderless status label used on cards."""
    return ft.Container(
        content=ft.Text(
            text,
            size=palette.fs(10.5) if palette is not None else 10.5,
            weight=ft.FontWeight.W_600,
            color=color,
            style=ft.TextStyle(letter_spacing=0.15),
        ),
        bgcolor=bg,
        border_radius=5,
        padding=ft.Padding.symmetric(horizontal=7, vertical=2),
    )


def setting_switch(
    palette: Palette,
    *,
    value: bool,
    on_change: Callable[[object], object] | None,
    label: str | None = None,
    disabled: bool = False,
    scale: float | None = None,
    label_text_style: ft.TextStyle | None = None,
    data: str | None = None,
    track_on_color: str | None = None,
) -> ft.Switch:
    """One switch style everywhere: theme track, contrasting knob."""
    selected = ft.ControlState.SELECTED
    default = ft.ControlState.DEFAULT
    on_track = track_on_color or palette.accent
    return ft.Switch(
        data=data,
        label=label,
        label_text_style=(
            label_text_style
            if label_text_style is not None
            else ft.TextStyle(
                size=palette.fs(13),
                weight=ft.FontWeight.W_500,
                color=palette.text,
            )
        ),
        value=value,
        scale=scale if scale is not None else 1.0,
        # Knob and track must contrast in the on state: white/ink knob on the
        # accent track, never accent-on-accent.
        active_color=palette.accent_text,
        active_track_color=on_track,
        inactive_thumb_color=palette.text_secondary,
        inactive_track_color=palette.surface_hover,
        thumb_color={
            selected: palette.accent_text,
            default: palette.text_secondary,
        },
        track_color={
            selected: on_track,
            default: palette.surface_hover,
        },
        track_outline_color={
            selected: ft.Colors.TRANSPARENT,
            default: palette.border_strong,
        },
        hover_color=ft.Colors.with_opacity(0.05, on_track),
        disabled=disabled,
        on_change=on_change,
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
            setting_switch(
                palette,
                value=value,
                scale=0.72,
                disabled=disabled,
                on_change=lambda e: on_change(bool(e.control.value)),
            ),
            ft.Text(
                label,
                size=palette.fs(11.5),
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
    icon_for: Callable[[str, bool], ft.Control | None] | None = None,
) -> ft.Container:
    """Flat recessed segmented selector for small enums (transport, provider)."""
    items: list[ft.Control] = []
    for key, label in options:
        active = key == selected
        label_control = ft.Text(
            label,
            size=palette.fs(11.5),
            weight=(ft.FontWeight.W_600 if active else ft.FontWeight.W_500),
            color=palette.text if active else palette.text_tertiary,
        )
        icon = icon_for(key, active) if icon_for is not None else None
        tab_content: ft.Control = (
            ft.Row(
                [icon, label_control],
                spacing=6,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
            if icon is not None
            else label_control
        )
        items.append(
            ft.Container(
                data=f"{data_prefix}{key}" if data_prefix else None,
                content=tab_content,
                bgcolor=(
                    (palette.surface_raised if palette.is_dark else palette.surface)
                    if active
                    else "transparent"
                ),
                border_radius=RADIUS_SMALL,
                padding=ft.Padding.symmetric(horizontal=10, vertical=4.5),
                animate=HOVER_ANIM,
                ink=not active and not disabled,
                on_click=(None if disabled or active else (lambda _e, k=key: on_select(k))),
                opacity=0.45 if disabled else 1.0,
            )
        )
    return ft.Container(
        content=ft.Row(items, spacing=2, wrap=True, tight=True),
        bgcolor=palette.code_bg if palette.is_dark else palette.surface_hover,
        border_radius=RADIUS_CONTROL,
        padding=ft.Padding.all(3),
    )


def empty_status() -> tuple[str, bool]:
    """Wide-typed initial status; a literal tuple would infer Literal types."""
    return "", False
