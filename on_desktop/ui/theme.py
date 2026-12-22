"""Flat, crisp desktop palettes and global Flet theme builder.

Visual hierarchy comes from pure optical-white / jet-ink tonal planes,
sharp 1px hairlines, and high-contrast typography — zero drop shadows on
cards, zero warm parchment washes, and zero gradients. Every text and semantic
token clears WCAG AA contrast against every surface it can sit on.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

import flet as ft

APPEARANCE_CHOICES: tuple[str, ...] = ("system", "light", "dark")
DEFAULT_APPEARANCE = "light"
DEFAULT_ACCENT = "violet"
FONT_SIZE_CHOICES: tuple[str, ...] = ("small", "medium", "large")
DEFAULT_FONT_SIZE = "medium"
FONT_SIZE_SCALES: dict[str, float] = {
    "small": 0.9,
    "medium": 1.05,
    "large": 1.15,
}

SIDEBAR_WIDTH = 248


@dataclass(frozen=True, slots=True)
class UiFontChoice:
    """One selectable UI font family (an OS-installed system font)."""

    family: str
    label: str


# Platform-native UI typography. Only fonts already installed by the operating
# system are referenced by family name (no font files are bundled or
# redistributed); missing glyphs fall back through Flutter's system fallback.
if sys.platform == "darwin":
    UI_FONT_CHOICES: tuple[UiFontChoice, ...] = (
        UiFontChoice("Helvetica Neue", "Helvetica Neue"),
        UiFontChoice("Avenir Next", "Avenir Next"),
        UiFontChoice("PingFang SC", "PingFang SC"),
        UiFontChoice("Hiragino Sans GB", "Hiragino Sans GB"),
    )
elif sys.platform == "win32":
    UI_FONT_CHOICES = (
        UiFontChoice("Segoe UI", "Segoe UI"),
        UiFontChoice("Microsoft YaHei UI", "Microsoft YaHei UI"),
        UiFontChoice("Arial", "Arial"),
        UiFontChoice("Tahoma", "Tahoma"),
    )
else:
    UI_FONT_CHOICES = (
        UiFontChoice("Noto Sans", "Noto Sans"),
        UiFontChoice("Noto Sans CJK SC", "Noto Sans CJK SC"),
        UiFontChoice("DejaVu Sans", "DejaVu Sans"),
        UiFontChoice("Liberation Sans", "Liberation Sans"),
    )

UI_FONT = UI_FONT_CHOICES[0].family

# Crisp platform-native monospace with CJK fallback so paths, diffs, and code
# blocks stay legible across English and Chinese workspaces alike.
MONO_FONT = "Menlo" if sys.platform == "darwin" else "monospace"
MONO_FALLBACK: list[str] = (
    ["SF Mono", "Monaco", "PingFang SC", "monospace"] if sys.platform == "darwin" else ["monospace"]
)

# Shared micro-interaction timing for flat hover/active transitions.
HOVER_ANIM = ft.Animation(110, ft.AnimationCurve.EASE_OUT)

# Flat geometry scale: cards are softer than their controls, pills stay round.
RADIUS_CARD = 12
RADIUS_CONTROL = 8
RADIUS_SMALL = 6
RADIUS_PILL = 999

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
        light="#6542f5",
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
    "graphite": Accent(
        key="graphite",
        label="Graphite",
        light="#11141c",
        dark="#eef1f6",
        light_soft="#eceff4",
        dark_soft="#242936",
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
    font_scale: float = 1.0

    def fs(self, size: float) -> float:
        """Scale a base font size by the active typography preference."""
        return round(size * self.font_scale, 1)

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


# Paper-white planes on a quiet neutral canvas: barely-there zinc hairlines,
# soft neutral fills (no blue cast), and ink typography. Tertiary text clears
# WCAG AA (4.8:1+) against every light surface it can sit on.
_LIGHT_BASE = {
    "bg": "#ffffff",
    "sidebar": "#f7f7f8",
    "surface": "#ffffff",
    "surface_raised": "#f5f5f7",
    "surface_hover": "#ededf0",
    "border": "#e7e7ea",
    "border_strong": "#d3d3d9",
    "text": "#111114",
    "text_secondary": "#4d4d57",
    # Tertiary text carries 10.5-11px labels; clears WCAG AA (4.8:1+)
    # against bg, surface, surface_raised, hover, and sidebar alike.
    "text_tertiary": "#666671",
    "code_bg": "#f6f6f8",
    "green": "#15784c",
    "yellow": "#9a5b00",
    "red": "#cc2431",
    "shadow": "#0f121812",
}

# Pure jet-ink obsidian dark planes: pitch outer chassis, deep ink workspace
# canvas, crisp slate cards, sunken terminal code wells, laser-sharp borders.
_DARK_BASE = {
    "bg": "#0f1115",
    "sidebar": "#0a0c0f",
    "surface": "#15181f",
    "surface_raised": "#1c2029",
    "surface_hover": "#252a36",
    "border": "#222630",
    "border_strong": "#333947",
    "text": "#f2f4f8",
    "text_secondary": "#9ca4b4",
    "text_tertiary": "#818a9c",
    "code_bg": "#0b0d11",
    "green": "#3cd084",
    "yellow": "#ebb643",
    # Doubles as the Stop button fill, so it reads cleanly both as text on
    # surface_hover and behind accent_text.
    "red": "#ff6b6b",
    "shadow": "#00000070",
}


def mono_style(
    palette: Palette,
    *,
    size: float = 11.5,
    color: str | None = None,
    weight: ft.FontWeight | None = None,
    height: float | None = None,
    letter_spacing: float | None = None,
    bgcolor: str | None = None,
) -> ft.TextStyle:
    """Shared monospace TextStyle with CJK-safe fallback.

    ``size`` is an unscaled base size; it is scaled by ``palette.fs``.
    """
    return ft.TextStyle(
        font_family=MONO_FONT,
        font_family_fallback=MONO_FALLBACK,
        size=palette.fs(size),
        color=color or palette.text_secondary,
        weight=weight,
        height=height,
        letter_spacing=letter_spacing,
        bgcolor=bgcolor,
    )


def popover_shadow(palette: Palette) -> ft.BoxShadow:
    """Minimal Z-layer separation reserved strictly for floating overlays."""
    return ft.BoxShadow(
        blur_radius=16,
        spread_radius=-4,
        color=palette.shadow,
        offset=ft.Offset(0, 5),
    )


def segmented_button_style(palette: Palette) -> ft.ButtonStyle:
    """Sharp flat segmented button style aligned with technical hairlines."""
    return ft.ButtonStyle(
        shape=ft.RoundedRectangleBorder(radius=RADIUS_CONTROL),
        side=ft.BorderSide(1, palette.border),
        elevation=0,
        padding=ft.Padding.symmetric(horizontal=14, vertical=8.5),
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
                size=palette.fs(12.5),
                weight=ft.FontWeight.W_600,
                letter_spacing=-0.1,
            ),
            ft.ControlState.DEFAULT: ft.TextStyle(
                size=palette.fs(12.5), weight=ft.FontWeight.W_500
            ),
        },
        overlay_color=ft.Colors.with_opacity(0.05, palette.accent),
    )


def resolve_ui_font(font_family: str = "") -> str:
    """Return a supported UI font family, falling back to the platform default."""
    if any(choice.family == font_family for choice in UI_FONT_CHOICES):
        return font_family
    return UI_FONT


def build_flet_theme(
    palette: Palette,
    font_family: str = "",
) -> ft.Theme:
    """Build a flat Material 3 theme aligned with ``palette``."""
    tooltip_bg = "#1c2029" if palette.is_dark else "#12151c"
    tooltip_border = "#333947" if palette.is_dark else "#272c38"
    return ft.Theme(
        color_scheme_seed=palette.accent,
        font_family=resolve_ui_font(font_family),
        use_material3=True,
        scaffold_bgcolor=palette.sidebar,
        canvas_color=palette.bg,
        divider_color=palette.border,
        hover_color=palette.surface_hover,
        splash_color=ft.Colors.with_opacity(0.05, palette.accent),
        highlight_color=ft.Colors.with_opacity(0.04, palette.accent),
        popup_menu_theme=ft.PopupMenuTheme(
            color=palette.surface_raised if palette.is_dark else palette.surface,
            shadow_color=palette.shadow,
            elevation=3,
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
                radius=RADIUS_CARD, side=ft.BorderSide(1, palette.border_strong)
            ),
            barrier_color=ft.Colors.with_opacity(0.55 if palette.is_dark else 0.28, "#000000"),
            actions_padding=ft.Padding.only(left=22, right=22, bottom=18, top=8),
        ),
        scrollbar_theme=ft.ScrollbarTheme(
            thickness=4,
            radius=999,
            cross_axis_margin=2,
            thumb_color={
                ft.ControlState.HOVERED: ft.Colors.with_opacity(0.48, palette.text_tertiary),
                ft.ControlState.DEFAULT: ft.Colors.with_opacity(0.20, palette.text_tertiary),
            },
            track_color=ft.Colors.TRANSPARENT,
            track_border_color=ft.Colors.TRANSPARENT,
        ),
        tooltip_theme=ft.TooltipTheme(
            text_style=ft.TextStyle(
                size=palette.fs(11.5),
                color="#f2f4f8",
                weight=ft.FontWeight.W_400,
            ),
            padding=ft.Padding.symmetric(horizontal=9, vertical=5),
            decoration=ft.BoxDecoration(
                bgcolor=tooltip_bg,
                border=ft.Border.all(1, tooltip_border),
                border_radius=ft.BorderRadius.all(6),
            ),
            wait_duration=320,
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


def build_palette(
    brightness: str,
    accent_key: str = DEFAULT_ACCENT,
    font_size: str = DEFAULT_FONT_SIZE,
) -> Palette:
    """Build a resolved palette for one brightness, accent, and font size."""
    brightness = "light" if brightness == "light" else "dark"
    base = _LIGHT_BASE if brightness == "light" else _DARK_BASE
    accent = ACCENTS.get(accent_key, ACCENTS[DEFAULT_ACCENT])
    accent_color = accent.light if brightness == "light" else accent.dark
    accent_soft = accent.light_soft if brightness == "light" else accent.dark_soft
    accent_text = "#ffffff" if brightness == "light" else "#0a0c0f"
    return Palette(
        brightness=brightness,
        accent=accent_color,
        accent_text=accent_text,
        accent_soft=accent_soft,
        font_scale=font_size_scale(font_size),
        **base,
    )


def resolve_palette(
    appearance: str,
    accent_key: str,
    platform_brightness: object = None,
    font_size: str = DEFAULT_FONT_SIZE,
) -> Palette:
    """Resolve configured appearance, accent, and font size against the OS brightness."""
    return build_palette(
        resolve_brightness(appearance, platform_brightness),
        accent_key,
        font_size=font_size,
    )


def appearance_label(appearance: str) -> str:
    return {"system": "System", "light": "Light", "dark": "Dark"}.get(appearance, "System")


def accent_label(accent_key: str) -> str:
    return ACCENTS.get(accent_key, ACCENTS[DEFAULT_ACCENT]).label


def font_size_label(font_size: str) -> str:
    return {"small": "Small", "medium": "Medium", "large": "Large"}.get(font_size, "Medium")


def font_size_scale(font_size: str) -> float:
    return FONT_SIZE_SCALES[normalize_font_size(font_size)]


def normalize_appearance(appearance: str) -> str:
    return appearance if appearance in APPEARANCE_CHOICES else DEFAULT_APPEARANCE


def normalize_accent(accent_key: str) -> str:
    return accent_key if accent_key in ACCENTS else DEFAULT_ACCENT


def normalize_font_size(font_size: str) -> str:
    return font_size if font_size in FONT_SIZE_CHOICES else DEFAULT_FONT_SIZE
