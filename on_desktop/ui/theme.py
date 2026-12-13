"""Flat, crisp desktop palettes and global Flet theme builder.

Visual hierarchy comes from tonal surface contrast, disciplined typography,
and 1px hairline borders rather than drop shadows or gradients.
"""

from __future__ import annotations

from dataclasses import dataclass

import flet as ft

APPEARANCE_CHOICES: tuple[str, ...] = ("system", "light", "dark")
DEFAULT_APPEARANCE = "system"
DEFAULT_ACCENT = "violet"

SIDEBAR_WIDTH = 248

# Shared micro-interaction timing for flat hover/active transitions.
HOVER_ANIM = ft.Animation(120, ft.AnimationCurve.EASE_OUT)

# The content column scales with the window: about 80% of the area beside the
# sidebar, clamped so small windows stay usable and very wide windows keep a
# readable line length. The views receive the resolved width as a prop.
CONTENT_WIDTH_RATIO = 0.8
CONTENT_MIN_WIDTH = 640
CONTENT_MAX_WIDTH = 1120
DEFAULT_CONTENT_WIDTH = 800


def content_width_for(
    viewport_width: float,
    *,
    sidebar_open: bool = True,
) -> int:
    """Resolve the shared column width from the current window width."""
    sidebar_w = SIDEBAR_WIDTH if sidebar_open else 0
    main_width = max(0.0, float(viewport_width) - sidebar_w)
    if main_width <= 0:
        return DEFAULT_CONTENT_WIDTH
    return round(
        min(
            CONTENT_MAX_WIDTH,
            max(CONTENT_MIN_WIDTH, main_width * CONTENT_WIDTH_RATIO),
        )
    )


def input_max_lines_for(viewport_height: float) -> int:
    """Scale the composer's growth budget with the window height."""
    if viewport_height <= 0:
        return 8
    return max(4, min(12, round(viewport_height / 100)))


@dataclass(frozen=True, slots=True)
class Accent:
    """One accent color with light/dark variants and a soft tint."""

    key: str
    label: str
    light: str
    dark: str
    light_soft: str
    dark_soft: str


ACCENTS: dict[str, Accent] = {
    "violet": Accent(
        key="violet",
        label="Violet",
        light="#6d4aff",
        dark="#a78bfa",
        light_soft="#f0ecff",
        dark_soft="#221c3b",
    ),
    "blue": Accent(
        key="blue",
        label="Blue",
        light="#2563eb",
        dark="#60a5fa",
        light_soft="#eaf1ff",
        dark_soft="#16253c",
    ),
    "teal": Accent(
        key="teal",
        label="Teal",
        light="#0d9488",
        dark="#2dd4bf",
        light_soft="#e4f6f4",
        dark_soft="#112e2c",
    ),
    "green": Accent(
        key="green",
        label="Green",
        light="#16a34a",
        dark="#4ade80",
        light_soft="#e7f7ec",
        dark_soft="#132b1c",
    ),
    "orange": Accent(
        key="orange",
        label="Orange",
        light="#ea580c",
        dark="#fb923c",
        light_soft="#fff0e5",
        dark_soft="#3a2314",
    ),
    "rose": Accent(
        key="rose",
        label="Rose",
        light="#db2777",
        dark="#f472b6",
        light_soft="#fcecf3",
        dark_soft="#381828",
    ),
}

ACCENT_NAMES: tuple[str, ...] = tuple(ACCENTS)


@dataclass(frozen=True, slots=True)
class Palette:
    """Resolved colors for one appearance + accent combination."""

    brightness: str
    bg: str
    sidebar: str
    surface: str
    surface_raised: str
    surface_hover: str
    border: str
    border_strong: str
    text: str
    text_secondary: str
    text_tertiary: str
    accent: str
    accent_text: str
    accent_soft: str
    green: str
    yellow: str
    red: str
    code_bg: str
    shadow: str

    @property
    def is_dark(self) -> bool:
        return self.brightness == "dark"

    @property
    def muted(self) -> str:
        """Backward-compatible alias for secondary text."""
        return self.text_secondary

    @property
    def surface_alt(self) -> str:
        """Backward-compatible alias for the sidebar/chrome surface."""
        return self.sidebar


_LIGHT_BASE = {
    "bg": "#fafafa",
    "sidebar": "#f3f4f6",
    "surface": "#ffffff",
    "surface_raised": "#f4f5f7",
    "surface_hover": "#ebedf0",
    "border": "#e5e7eb",
    "border_strong": "#d1d5db",
    "text": "#111418",
    "text_secondary": "#525a66",
    # Tertiary text carries 11px labels, so it must clear WCAG AA (4.5:1)
    # against bg, surface, and the sidebar alike.
    "text_tertiary": "#646d7a",
    "code_bg": "#f4f5f7",
    "green": "#157347",
    "yellow": "#8a5a00",
    "red": "#c82333",
    "shadow": "#00000014",
}

_DARK_BASE = {
    "bg": "#0e1015",
    "sidebar": "#13161d",
    "surface": "#171b23",
    "surface_raised": "#1e232d",
    "surface_hover": "#252b37",
    "border": "#242a36",
    "border_strong": "#374051",
    "text": "#eef1f6",
    "text_secondary": "#9da6b6",
    "text_tertiary": "#848e9f",
    "code_bg": "#0a0c10",
    "green": "#3fb950",
    "yellow": "#d8a12a",
    # Doubles as the Stop button fill, so it must read both as text on
    # surface_hover and under accent_text.
    "red": "#ff6b63",
    "shadow": "#00000055",
}


def popover_shadow(palette: Palette) -> ft.BoxShadow:
    """Minimal Z-layer separation reserved strictly for floating overlays."""
    return ft.BoxShadow(
        blur_radius=14,
        spread_radius=-2,
        color=palette.shadow,
        offset=ft.Offset(0, 4),
    )


def segmented_button_style(palette: Palette) -> ft.ButtonStyle:
    """Flat, crisp segmented button style aligned with hairline cards."""
    return ft.ButtonStyle(
        shape=ft.RoundedRectangleBorder(radius=8),
        side=ft.BorderSide(1, palette.border),
        elevation=0,
        padding=ft.Padding.symmetric(horizontal=14, vertical=9),
        bgcolor={
            ft.ControlState.SELECTED: palette.accent_soft,
            ft.ControlState.HOVERED: palette.surface_hover,
            ft.ControlState.DEFAULT: palette.surface,
        },
        color={
            ft.ControlState.SELECTED: palette.accent,
            ft.ControlState.DEFAULT: palette.text_secondary,
        },
        icon_color={
            ft.ControlState.SELECTED: palette.accent,
            ft.ControlState.DEFAULT: palette.text_tertiary,
        },
        text_style={
            ft.ControlState.SELECTED: ft.TextStyle(
                size=12.5, weight=ft.FontWeight.W_600
            ),
            ft.ControlState.DEFAULT: ft.TextStyle(
                size=12.5, weight=ft.FontWeight.W_500
            ),
        },
        overlay_color=ft.Colors.with_opacity(0.05, palette.accent),
    )


def build_flet_theme(palette: Palette) -> ft.Theme:
    """Build a flat Material 3 theme aligned with ``palette``."""
    tooltip_bg = "#1e232d" if palette.is_dark else "#181c23"
    tooltip_border = "#323a48" if palette.is_dark else "#2b323e"
    return ft.Theme(
        color_scheme_seed=palette.accent,
        use_material3=True,
        scaffold_bgcolor=palette.bg,
        canvas_color=palette.bg,
        divider_color=palette.border,
        hover_color=palette.surface_hover,
        splash_color=ft.Colors.with_opacity(0.06, palette.accent),
        highlight_color=ft.Colors.with_opacity(0.04, palette.accent),
        popup_menu_theme=ft.PopupMenuTheme(
            color=palette.surface_raised if palette.is_dark else palette.surface,
            shadow_color=palette.shadow,
            elevation=2,
            shape=ft.RoundedRectangleBorder(
                radius=10, side=ft.BorderSide(1, palette.border_strong)
            ),
            menu_padding=ft.Padding.symmetric(vertical=4),
        ),
        dialog_theme=ft.DialogTheme(
            bgcolor=palette.surface,
            shadow_color=palette.shadow,
            elevation=4,
            shape=ft.RoundedRectangleBorder(
                radius=12, side=ft.BorderSide(1, palette.border_strong)
            ),
            barrier_color=ft.Colors.with_opacity(
                0.45 if palette.is_dark else 0.24, "#000000"
            ),
            actions_padding=ft.Padding.only(left=20, right=20, bottom=16, top=6),
        ),
        scrollbar_theme=ft.ScrollbarTheme(
            thickness=5,
            radius=999,
            cross_axis_margin=2,
            thumb_color={
                ft.ControlState.HOVERED: ft.Colors.with_opacity(
                    0.45, palette.text_tertiary
                ),
                ft.ControlState.DEFAULT: ft.Colors.with_opacity(
                    0.22, palette.text_tertiary
                ),
            },
            track_color=ft.Colors.TRANSPARENT,
            track_border_color=ft.Colors.TRANSPARENT,
        ),
        tooltip_theme=ft.TooltipTheme(
            text_style=ft.TextStyle(
                size=11.5, color="#eef1f6", weight=ft.FontWeight.W_400
            ),
            padding=ft.Padding.symmetric(horizontal=9, vertical=5),
            decoration=ft.BoxDecoration(
                bgcolor=tooltip_bg,
                border=ft.Border.all(1, tooltip_border),
                border_radius=ft.BorderRadius.all(6),
            ),
            wait_duration=350,
        ),
        segmented_button_theme=ft.SegmentedButtonTheme(
            style=segmented_button_style(palette),
        ),
        switch_theme=ft.SwitchTheme(
            track_outline_color={
                ft.ControlState.SELECTED: ft.Colors.TRANSPARENT,
                ft.ControlState.DEFAULT: palette.border_strong,
            },
            track_color={
                ft.ControlState.SELECTED: palette.accent,
                ft.ControlState.DEFAULT: palette.surface_hover,
            },
            thumb_color={
                ft.ControlState.SELECTED: palette.accent_text,
                ft.ControlState.DEFAULT: palette.text_secondary,
            },
        ),
    )


def resolve_brightness(appearance: str, platform_brightness: object = None) -> str:
    """Resolve the configured appearance to ``light`` or ``dark``."""
    if appearance in ("light", "dark"):
        return appearance
    if platform_brightness is None:
        return "dark"
    raw = getattr(platform_brightness, "value", platform_brightness)
    return "dark" if "dark" in str(raw).lower() else "light"


def build_palette(brightness: str, accent_key: str = DEFAULT_ACCENT) -> Palette:
    """Build a resolved palette for one brightness and accent."""
    brightness = "light" if brightness == "light" else "dark"
    base = _LIGHT_BASE if brightness == "light" else _DARK_BASE
    accent = ACCENTS.get(accent_key, ACCENTS[DEFAULT_ACCENT])
    accent_color = accent.light if brightness == "light" else accent.dark
    accent_soft = accent.light_soft if brightness == "light" else accent.dark_soft
    accent_text = "#ffffff" if brightness == "light" else "#0b0d10"
    return Palette(
        brightness=brightness,
        accent=accent_color,
        accent_text=accent_text,
        accent_soft=accent_soft,
        **base,
    )


def resolve_palette(
    appearance: str,
    accent_key: str,
    platform_brightness: object = None,
) -> Palette:
    """Resolve configured appearance/accent against the OS brightness."""
    return build_palette(
        resolve_brightness(appearance, platform_brightness),
        accent_key,
    )


def appearance_label(appearance: str) -> str:
    return {"system": "System", "light": "Light", "dark": "Dark"}.get(
        appearance, "System"
    )


def accent_label(accent_key: str) -> str:
    return ACCENTS.get(accent_key, ACCENTS[DEFAULT_ACCENT]).label


def normalize_appearance(appearance: str) -> str:
    return appearance if appearance in APPEARANCE_CHOICES else DEFAULT_APPEARANCE


def normalize_accent(accent_key: str) -> str:
    return accent_key if accent_key in ACCENTS else DEFAULT_ACCENT
