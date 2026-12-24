"""Declarative full-page settings surface.

The page is split into General, Connections, Runtime, Skills, Memory,
MCP, and an advanced Permissions panel.
Form fields keep their text uncontrolled (value prop mirrors the persisted
config, ``on_change`` only syncs the live instance) so typing never triggers a
value patch; save handlers read the registered instances. Switches and segmented
buttons use local component state. Status lines are local state; persisted
changes flow back through props.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

import flet as ft

from ..config import DesktopConfig
from .connections import ConnectionsPanel
from .mcp import McpPanel
from .memory import MemoryPanel
from .permissions import PermissionsPanel
from .skills import SkillsPanel
from .theme import (
    ACCENT_NAMES,
    ACCENTS,
    DEFAULT_CONTENT_WIDTH,
    FONT_SIZE_CHOICES,
    HOVER_ANIM,
    MONO_FONT,
    RADIUS_CARD,
    RADIUS_CONTROL,
    UI_FONT_CHOICES,
    Palette,
    accent_label,
    font_size_label,
    mono_style,
    normalize_accent,
    normalize_font_size,
    resolve_ui_font,
    segmented_button_style,
)
from .widgets import empty_status as _no_status
from .widgets import setting_switch

_PRIMARY_TABS: tuple[tuple[str, str, ft.IconData], ...] = (
    ("general", "General", ft.Icons.TUNE),
    ("connection", "Connection", ft.Icons.KEY),
    ("runtime", "Runtime", ft.Icons.MEMORY),
    ("skills", "Skills", ft.Icons.EXTENSION),
    ("memory", "Memory", ft.Icons.PSYCHOLOGY_ALT_OUTLINED),
    ("mcp", "MCP", ft.Icons.HUB),
)


def _settings_tab(
    palette: Palette,
    *,
    tab_id: str,
    label: str,
    icon: ft.IconData,
    active: bool,
    on_select: Callable[[], None],
    badge: str | None = None,
) -> ft.Container:
    """Quiet underline tab inside the settings header rail."""
    controls: list[ft.Control] = [
        ft.Icon(
            icon,
            size=13.5,
            color=palette.accent if active else palette.text_tertiary,
        ),
        ft.Text(
            label,
            size=palette.fs(12),
            weight=ft.FontWeight.W_600 if active else ft.FontWeight.W_500,
            color=palette.text if active else palette.text_secondary,
        ),
    ]
    if badge is not None:
        controls.append(
            ft.Container(
                content=ft.Text(
                    badge,
                    size=palette.fs(9),
                    weight=ft.FontWeight.W_600,
                    color=palette.accent if active else palette.text_tertiary,
                    style=ft.TextStyle(letter_spacing=0.4),
                ),
                bgcolor=(palette.accent_soft if active else palette.surface_raised),
                border_radius=4,
                padding=ft.Padding.symmetric(horizontal=5, vertical=1.5),
            )
        )
    return ft.Container(
        data=f"settings-tab-{tab_id}",
        content=ft.Row(
            controls,
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        border=ft.Border.only(
            bottom=ft.BorderSide(
                2,
                palette.accent if active else ft.Colors.TRANSPARENT,
            )
        ),
        padding=ft.Padding.only(left=10, right=10, top=8, bottom=9),
        animate=HOVER_ANIM,
        ink=not active,
        on_click=None if active else (lambda _e: on_select()),
    )


def _field(
    palette: Palette,
    label: str,
    value: str,
    *,
    password: bool = False,
    mono: bool = False,
    hint: str | None = None,
) -> ft.TextField:
    return ft.TextField(
        label=label,
        label_style=ft.TextStyle(
            size=palette.fs(12.5),
            weight=ft.FontWeight.W_500,
            color=palette.text_secondary,
        ),
        value=value,
        hint_text=hint,
        hint_style=ft.TextStyle(size=palette.fs(12.5), color=palette.text_tertiary),
        password=password,
        can_reveal_password=password,
        text_size=palette.fs(13),
        text_style=(
            mono_style(palette, size=12.5, color=palette.text)
            if mono
            else ft.TextStyle(size=palette.fs(13), color=palette.text)
        ),
        color=palette.text,
        filled=True,
        fill_color=palette.code_bg if palette.is_dark else palette.surface,
        border_radius=RADIUS_CONTROL,
        border_color="transparent",
        border_width=1,
        focused_border_color=palette.accent,
        focused_border_width=1.4,
        content_padding=ft.Padding.symmetric(horizontal=12, vertical=11),
        # No state update on change: the handler exists so Flet keeps the
        # instance's .value synced for the save handlers to read.
        on_change=lambda _e: None,
    )


def _section(
    palette: Palette,
    title: str,
    description: str,
    controls: Sequence[ft.Control],
    *,
    icon: ft.IconData,
) -> ft.Container:
    return ft.Container(
        content=ft.Column(
            [
                ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Icon(icon, size=15, color=palette.accent),
                                ft.Text(
                                    title,
                                    size=palette.fs(15),
                                    weight=ft.FontWeight.W_600,
                                    color=palette.text,
                                    style=ft.TextStyle(letter_spacing=-0.25),
                                ),
                            ],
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
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
                ft.Divider(
                    height=1,
                    thickness=1,
                    color=palette.border,
                ),
                *controls,
            ],
            spacing=13,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        ),
        bgcolor=(palette.surface if palette.is_dark else palette.surface_raised),
        border=ft.Border.all(1, palette.border),
        border_radius=RADIUS_CARD,
        padding=ft.Padding.all(20),
    )


def _status_text(palette: Palette, status: tuple[str, bool]) -> ft.Text:
    text, error = status
    return ft.Text(
        text,
        size=palette.fs(11.5),
        weight=ft.FontWeight.W_500,
        color=palette.red if error else palette.green,
    )


@ft.component
def SettingsView(
    palette: Palette,
    *,
    content_width: int = DEFAULT_CONTENT_WIDTH,
    core: Any,
    desktop: DesktopConfig,
    compact_at_percent_max: int = 90,
    context_window_max: int = 1_000_000,
    mcp_transport_choices: tuple[str, ...] = ("stdio", "streamable_http", "sse"),
    on_appearance: Callable[[DesktopConfig], None],
    on_chat_options: Callable[[DesktopConfig], None],
    on_save_context: Callable[[dict[str, object]], None],
    skills: tuple[Any, ...],
    user_skills_path: str,
    config_dir: str,
    on_open_config_folder: Callable[[], None],
    on_open_skills_folder: Callable[[], None] | None = None,
    on_refresh_skills: Callable[[], tuple[str, bool]] | None = None,
    memories: tuple[Any, ...] = (),
    memory_projects: tuple[str, ...] = (),
    on_save_memory: Callable[[dict[str, object], str | None], tuple[str, bool]] | None = None,
    on_delete_memory: Callable[[str], tuple[str, bool]] | None = None,
    on_refresh_memories: Callable[[], tuple[str, bool]] | None = None,
    capabilities: Any | None = None,
    connections: tuple[Any, ...] = (),
    initial_panel: str = "",
    provider_presets: tuple[Any, ...] = (),
    on_save_connection: Callable[[dict[str, object], str | None, bool], tuple[str, bool]]
    | None = None,
    on_delete_connection: Callable[[str], tuple[str, bool]] | None = None,
    on_set_default_connection: Callable[[str], tuple[str, bool]] | None = None,
    on_pick_default_model: Callable[[str], None] | None = None,
    mcp_servers: tuple[Any, ...] = (),
    mcp_config_path: str = "",
    on_save_mcp_server: Callable[[dict[str, object], str | None], Awaitable[tuple[str, bool]]]
    | None = None,
    on_set_mcp_server_enabled: Callable[[str, bool], Awaitable[tuple[str, bool]]] | None = None,
    on_delete_mcp_server: Callable[[str], Awaitable[tuple[str, bool]]] | None = None,
    on_reload_mcp: Callable[[], Awaitable[tuple[str, bool]]] | None = None,
    permissions: Any | None = None,
    on_save_permissions: Callable[[Mapping[str, Sequence[str]]], tuple[str, bool]] | None = None,
    on_reload_permissions: Callable[[], tuple[str, bool]] | None = None,
    on_preview_shell_permission: Callable[[str, Mapping[str, Sequence[str]]], Any] | None = None,
    on_validate_shell_permission_rule: Callable[[str, str], Any] | None = None,
):
    # Local form state: toggles, active settings panel, and per-section status lines.
    # First run: land on the form that unblocks chatting.
    panel, set_panel = ft.use_state(
        initial_panel or ("general" if connections else "connection")
    )

    def _sync_initial_panel() -> None:
        if initial_panel:
            set_panel(initial_panel)

    ft.use_effect(_sync_initial_panel, [initial_panel])
    show_work, set_show_work = ft.use_state(desktop.show_work)
    markdown, set_markdown = ft.use_state(desktop.markdown)
    chat_status, set_chat_status = ft.use_state(_no_status)
    context_status, set_context_status = ft.use_state(_no_status)
    config_status, set_config_status = ft.use_state(_no_status)
    skills_status, set_skills_status = ft.use_state(_no_status)

    compact_max = max(1, int(compact_at_percent_max))
    initial_compact = min(
        max(int(core.compact_at_percent), 1),
        compact_max,
    )
    compact_percent, set_compact_percent = ft.use_state(initial_compact)

    # Live instances of the uncontrolled text fields, for save handlers.
    # MutableRef.current is typed Optional; normalize it once per render.
    field_map_init: dict[str, ft.TextField] = {}
    fields = ft.use_ref(field_map_init)
    field_map = fields.current or {}
    fields.current = field_map

    preview_field = _field(
        palette,
        "Tool result preview (characters)",
        str(desktop.tool_result_preview_chars),
        mono=True,
    )
    field_map.update(preview=preview_field)

    def save_chat() -> None:
        try:
            preview = int((field_map["preview"].value or "").strip())
        except ValueError:
            set_chat_status(("Preview must be an integer", True))
            return
        if preview < 1:
            set_chat_status(("Preview must be at least 1", True))
            return
        on_chat_options(
            replace(
                desktop,
                show_work=show_work,
                markdown=markdown,
                tool_result_preview_chars=preview,
            )
        )
        set_chat_status(("Saved", False))

    def save_context() -> None:
        if not 1 <= compact_percent <= compact_max:
            set_context_status(
                (
                    f"Compact percent must be between 1 and {compact_max}",
                    True,
                )
            )
            return
        try:
            on_save_context({"compact_at_percent": compact_percent})
        except Exception as exc:  # noqa: BLE001 - surface persistence errors
            set_context_status((f"Save failed: {exc}", True))
            return
        set_context_status(("Saved", False))

    def compact_slider_changed(event: object) -> None:
        control = getattr(event, "control", None)
        raw = getattr(control, "value", initial_compact)
        try:
            value = int(round(float(raw)))
        except (TypeError, ValueError):
            return
        set_compact_percent(max(1, min(compact_max, value)))

    def open_folder_with_status(
        opener: Callable[[], None],
        set_line: Callable[[tuple[str, bool]], None],
    ) -> None:
        try:
            opener()
        except Exception as exc:  # noqa: BLE001 - surface platform errors
            set_line((f"Could not open folder: {exc}", True))
            return
        set_line(("Opened in file manager", False))

    def open_config_folder() -> None:
        open_folder_with_status(on_open_config_folder, set_config_status)

    open_skills_folder = (
        (lambda: open_folder_with_status(on_open_skills_folder, set_skills_status))
        if on_open_skills_folder is not None
        else None
    )

    def refresh_skills() -> None:
        if on_refresh_skills is not None:
            set_skills_status(on_refresh_skills())

    def accent_clicked(key: str) -> None:
        accent = normalize_accent(key)
        if accent != desktop.accent:
            on_appearance(replace(desktop, accent=accent))

    def font_size_changed(event: ft.Event[ft.SegmentedButton]) -> None:
        selected = list(event.control.selected or [])
        if not selected:
            return
        font_size = normalize_font_size(selected[0])
        if font_size != desktop.font_size:
            on_appearance(replace(desktop, font_size=font_size))

    def font_family_changed(event: ft.Event[ft.SegmentedButton]) -> None:
        selected = list(event.control.selected or [])
        if not selected:
            return
        font_family = resolve_ui_font(selected[0])
        if font_family != resolve_ui_font(desktop.font_family):
            on_appearance(replace(desktop, font_family=font_family))

    accent_row: list[ft.Control] = []
    selected_accent = normalize_accent(desktop.accent)
    for key in ACCENT_NAMES:
        accent = ACCENTS[key]
        active = key == selected_accent
        swatch_color = accent.light if not palette.is_dark else accent.dark
        swatch_soft = accent.light_soft if not palette.is_dark else accent.dark_soft
        accent_row.append(
            ft.Container(
                width=68,
                bgcolor=(
                    swatch_soft
                    if active
                    else (palette.surface_raised if palette.is_dark else palette.surface)
                ),
                border=ft.Border.all(
                    1,
                    (
                        ft.Colors.with_opacity(0.4, palette.accent)
                        if active
                        else palette.border
                    ),
                ),
                border_radius=9,
                padding=ft.Padding.symmetric(horizontal=6, vertical=9),
                animate=HOVER_ANIM,
                ink=True,
                on_click=lambda _e, k=key: accent_clicked(k),
                content=ft.Column(
                    [
                        ft.Container(
                            width=24,
                            height=24,
                            bgcolor=swatch_color,
                            border_radius=999,
                            alignment=ft.Alignment.CENTER,
                            content=ft.Icon(
                                ft.Icons.CHECK_ROUNDED,
                                size=14,
                                color=palette.accent_text,
                                visible=active,
                            ),
                        ),
                        ft.Text(
                            accent_label(key),
                            size=palette.fs(11),
                            weight=(ft.FontWeight.W_600 if active else ft.FontWeight.W_500),
                            color=(swatch_color if active else palette.text_secondary),
                        ),
                    ],
                    spacing=6,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    tight=True,
                ),
            )
        )

    def save_button(label: str, on_click) -> ft.FilledButton:
        return ft.FilledButton(
            label,
            bgcolor=palette.accent,
            color=palette.accent_text,
            style=ft.ButtonStyle(
                elevation=0,
                overlay_color=ft.Colors.TRANSPARENT,
                shape=ft.RoundedRectangleBorder(radius=RADIUS_CONTROL),
                padding=ft.Padding.symmetric(horizontal=18, vertical=11),
                text_style=ft.TextStyle(size=palette.fs(12.5), weight=ft.FontWeight.W_600),
            ),
            on_click=lambda _e: on_click(),
        )

    seg_style = segmented_button_style(palette)

    reserve_percent = max(0, 100 - compact_percent)
    compact_presets = tuple(
        value for value in (50, 70, 80, compact_max) if 1 <= value <= compact_max
    )

    def _preset_chip(value: int) -> ft.Container:
        active = compact_percent == value
        return ft.Container(
            content=ft.Text(
                f"{value}%",
                size=palette.fs(12),
                font_family=MONO_FONT,
                style=mono_style(
                    palette,
                    size=12,
                    weight=(ft.FontWeight.W_600 if active else ft.FontWeight.W_500),
                    color=(palette.accent if active else palette.text_secondary),
                ),
            ),
            bgcolor=(
                palette.accent_soft
                if active
                else (palette.surface if palette.is_dark else palette.surface_raised)
            ),
            border=ft.Border.all(1, palette.accent if active else palette.border),
            border_radius=999,
            padding=ft.Padding.symmetric(horizontal=14, vertical=6),
            ink=True,
            on_click=lambda _e, v=value: set_compact_percent(v),
        )

    orb_outer = 112
    orb_inner = 96
    fill_height = max(0, round(orb_inner * compact_percent / 100))
    orb = ft.Stack(
        width=orb_outer,
        height=orb_outer,
        alignment=ft.Alignment.CENTER,
        controls=[
            ft.ProgressRing(
                value=compact_percent / 100,
                width=orb_outer,
                height=orb_outer,
                stroke_width=5,
                color=palette.accent,
                bgcolor=palette.surface_hover,
            ),
            ft.Container(
                width=orb_inner,
                height=orb_inner,
                border_radius=orb_inner // 2,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                bgcolor=(palette.code_bg if palette.is_dark else palette.surface),
                border=ft.Border.all(1, palette.border),
                content=ft.Stack(
                    width=orb_inner,
                    height=orb_inner,
                    controls=[
                        ft.Container(
                            width=orb_inner,
                            height=orb_inner,
                            alignment=ft.Alignment.BOTTOM_CENTER,
                            content=ft.Container(
                                width=orb_inner,
                                height=fill_height,
                                bgcolor=ft.Colors.with_opacity(0.20, palette.accent),
                                border=ft.Border.only(
                                    top=ft.BorderSide(
                                        1.5,
                                        ft.Colors.with_opacity(0.55, palette.accent),
                                    )
                                ),
                            ),
                        ),
                        ft.Container(
                            width=orb_inner,
                            height=orb_inner,
                            alignment=ft.Alignment.CENTER,
                            content=ft.Text(
                                f"{compact_percent}%",
                                size=palette.fs(23),
                                weight=ft.FontWeight.W_700,
                                color=palette.text,
                                style=ft.TextStyle(letter_spacing=-0.6),
                            ),
                        ),
                    ],
                ),
            ),
        ],
    )

    context_controls: list[ft.Control] = [
        ft.Row(
            [
                orb,
                ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Text(
                                    "Compact at",
                                    size=palette.fs(13),
                                    weight=ft.FontWeight.W_600,
                                    color=palette.text,
                                ),
                                ft.Container(
                                    bgcolor=ft.Colors.with_opacity(0.10, palette.accent),
                                    border_radius=999,
                                    padding=ft.Padding.symmetric(horizontal=9, vertical=3),
                                    content=ft.Text(
                                        f"{reserve_percent}% left",
                                        size=palette.fs(10.5),
                                        font_family=MONO_FONT,
                                        style=mono_style(
                                            palette,
                                            size=10.5,
                                            weight=ft.FontWeight.W_600,
                                            color=palette.accent,
                                        ),
                                    ),
                                ),
                            ],
                            spacing=8,
                            tight=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Row(
                            [_preset_chip(value) for value in compact_presets],
                            spacing=7,
                            wrap=True,
                        ),
                    ],
                    spacing=12,
                    tight=True,
                    expand=True,
                ),
            ],
            spacing=22,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ft.Column(
            [
                ft.Row(
                    [
                        ft.Text(
                            "Threshold",
                            size=palette.fs(11.5),
                            weight=ft.FontWeight.W_500,
                            color=palette.text_secondary,
                        ),
                        ft.Text(
                            f"1% – {compact_max}%",
                            size=palette.fs(10.5),
                            font_family=MONO_FONT,
                            style=mono_style(palette, size=10.5, color=palette.text_tertiary),
                        ),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                ft.Slider(
                    data="compact-slider",
                    value=compact_percent,
                    min=1,
                    max=compact_max,
                    active_color=palette.accent,
                    inactive_color=palette.surface_hover,
                    thumb_color=palette.accent,
                    on_change=compact_slider_changed,
                ),
            ],
            spacing=2,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        ),
    ]
    cards: list[ft.Control] = [
        _section(
            palette,
            icon=ft.Icons.PALETTE_OUTLINED,
            title="Appearance",
            description="Accent color, font size, and UI font.",
            controls=[
                ft.Row(
                    accent_row,
                    spacing=8,
                    wrap=True,
                    alignment=ft.MainAxisAlignment.START,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
                ft.Column(
                    [
                        ft.Text(
                            "Font size",
                            size=palette.fs(12.5),
                            weight=ft.FontWeight.W_500,
                            color=palette.text_secondary,
                        ),
                        ft.SegmentedButton(
                            data="font-size-selector",
                            segments=[
                                ft.Segment(
                                    value=choice,
                                    label=ft.Text(font_size_label(choice)),
                                )
                                for choice in FONT_SIZE_CHOICES
                            ],
                            selected=[normalize_font_size(desktop.font_size)],
                            show_selected_icon=False,
                            style=seg_style,
                            on_change=font_size_changed,
                        ),
                    ],
                    spacing=8,
                    tight=True,
                ),
                ft.Column(
                    [
                        ft.Text(
                            "UI font",
                            size=palette.fs(12.5),
                            weight=ft.FontWeight.W_500,
                            color=palette.text_secondary,
                        ),
                        ft.SegmentedButton(
                            data="font-family-selector",
                            segments=[
                                ft.Segment(
                                    value=choice.family,
                                    label=ft.Text(choice.label),
                                )
                                for choice in UI_FONT_CHOICES
                            ],
                            selected=[resolve_ui_font(desktop.font_family)],
                            show_selected_icon=False,
                            style=seg_style,
                            on_change=font_family_changed,
                        ),
                    ],
                    spacing=8,
                    tight=True,
                ),
            ],
        ),
        _section(
            palette,
            icon=ft.Icons.CHAT_BUBBLE_OUTLINE_ROUNDED,
            title="Conversation",
            description="How answers and tool output appear.",
            controls=[
                setting_switch(
                    palette,
                    label="Expand internal work by default",
                    value=show_work,
                    on_change=lambda e: set_show_work(bool(e.control.value)),
                ),
                setting_switch(
                    palette,
                    label="Render Markdown answers",
                    value=markdown,
                    on_change=lambda e: set_markdown(bool(e.control.value)),
                ),
                preview_field,
                ft.Row(
                    [
                        save_button("Save chat preferences", save_chat),
                        _status_text(palette, chat_status),
                    ],
                    spacing=12,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
        ),
        ft.Container(
            data="settings-data-folder",
            bgcolor=(palette.surface if palette.is_dark else palette.surface_raised),
            border=ft.Border.all(1, palette.border),
            border_radius=RADIUS_CARD,
            padding=ft.Padding.symmetric(horizontal=14, vertical=9),
            tooltip="Configuration, preferences, sessions, and local app data.",
            content=ft.Row(
                [
                    ft.Container(
                        width=28,
                        height=28,
                        border_radius=8,
                        bgcolor=palette.accent_soft,
                        alignment=ft.Alignment.CENTER,
                        content=ft.Icon(
                            ft.Icons.FOLDER_OPEN_ROUNDED,
                            size=15,
                            color=palette.accent,
                        ),
                    ),
                    ft.Text(
                        "Data folder",
                        size=palette.fs(13.5),
                        weight=ft.FontWeight.W_600,
                        color=palette.text,
                        no_wrap=True,
                    ),
                    ft.Text(
                        config_dir or "~/.on-harness",
                        size=palette.fs(11.5),
                        color=palette.text_tertiary,
                        font_family=MONO_FONT,
                        style=mono_style(
                            palette,
                            size=11.5,
                            color=palette.text_tertiary,
                        ),
                        selectable=True,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        expand=True,
                        tooltip=config_dir or "~/.on-harness",
                    ),
                    *(
                        [
                            ft.Text(
                                config_status[0],
                                size=palette.fs(11),
                                weight=ft.FontWeight.W_500,
                                color=palette.red if config_status[1] else palette.green,
                                no_wrap=True,
                            )
                        ]
                        if config_status[0]
                        else []
                    ),
                    ft.Container(
                        data="settings-open-data-folder",
                        height=28,
                        padding=ft.Padding.symmetric(horizontal=10),
                        border_radius=RADIUS_CONTROL,
                        bgcolor=(
                            palette.surface if not palette.is_dark else palette.code_bg
                        ),
                        border=ft.Border.all(1, palette.border),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Row(
                            [
                                ft.Icon(
                                    ft.Icons.OPEN_IN_NEW_ROUNDED,
                                    size=13,
                                    color=palette.accent,
                                ),
                                ft.Text(
                                    "Open",
                                    size=palette.fs(11.5),
                                    weight=ft.FontWeight.W_600,
                                    color=palette.accent,
                                ),
                            ],
                            spacing=4,
                            tight=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ink=True,
                        on_click=lambda _e: open_config_folder(),
                    ),
                ],
                spacing=9,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        ),
        _section(
            palette,
            icon=ft.Icons.DATA_USAGE_ROUNDED,
            title="Compaction",
            description="Auto-compact threshold for the active context window.",
            controls=[
                *context_controls,
                ft.Divider(height=1, thickness=1, color=palette.border),
                ft.Row(
                    [
                        save_button("Save", save_context),
                        _status_text(palette, context_status),
                    ],
                    spacing=12,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
        ),
    ]

    (
        appearance_card,
        conversation_card,
        config_card,
        context_card,
    ) = cards
    panel_tabs = ft.Container(
        content=ft.Row(
            [
                ft.Row(
                    [
                        _settings_tab(
                            palette,
                            tab_id=tab_id,
                            label=tab_label,
                            icon=tab_icon,
                            active=panel == tab_id,
                            on_select=lambda k=tab_id: set_panel(k),
                        )
                        for tab_id, tab_label, tab_icon in _PRIMARY_TABS
                    ],
                    spacing=2,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Container(expand=True),
                ft.Container(width=1, height=16, bgcolor=palette.border_strong),
                _settings_tab(
                    palette,
                    tab_id="permissions",
                    label="Permissions",
                    icon=ft.Icons.SHIELD_OUTLINED,
                    active=panel == "permissions",
                    on_select=lambda: set_panel("permissions"),
                    badge="Advanced",
                ),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        border=ft.Border.only(bottom=ft.BorderSide(1, palette.border)),
        padding=ft.Padding.only(left=2, right=2),
    )
    service_idle = bool(capabilities.mcp_servers) if capabilities is not None else True
    panel_cards: dict[str, list[ft.Control]] = {
        "general": [config_card, appearance_card, conversation_card],
        "connection": [
            ConnectionsPanel(
                palette,
                connections=connections,
                presets=provider_presets,
                context_window_max=max(1, int(context_window_max)),
                on_save=on_save_connection,
                on_delete=on_delete_connection,
                on_set_default=on_set_default_connection,
                on_pick_default_model=on_pick_default_model,
            )
        ],
        "runtime": [context_card],
        "permissions": [
            PermissionsPanel(
                palette,
                permissions=permissions,
                on_open_config_folder=on_open_config_folder,
                on_save=on_save_permissions,
                on_reload=on_reload_permissions,
                on_preview=on_preview_shell_permission,
                on_validate_rule=on_validate_shell_permission_rule,
            )
        ],
        "skills": [
            SkillsPanel(
                palette,
                skills=skills,
                user_skills_path=user_skills_path,
                on_refresh=refresh_skills if on_refresh_skills is not None else None,
                on_open_folder=open_skills_folder,
                status=skills_status,
            )
        ],
        "memory": [
            MemoryPanel(
                palette,
                memories=memories,
                projects=memory_projects,
                on_save=on_save_memory,
                on_delete=on_delete_memory,
                on_refresh=on_refresh_memories,
            )
        ],
        "mcp": [
            McpPanel(
                palette,
                servers=mcp_servers,
                transport_choices=mcp_transport_choices,
                config_path=mcp_config_path,
                service_idle=service_idle,
                on_open_config_folder=on_open_config_folder,
                on_save_server=on_save_mcp_server,
                on_set_server_enabled=on_set_mcp_server_enabled,
                on_delete_server=on_delete_mcp_server,
                on_reload=on_reload_mcp,
            )
        ],
    }
    row_controls: list[ft.Control] = [
        ft.Column(
            [panel_tabs, *panel_cards.get(panel, cards)],
            width=content_width,
            spacing=18,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
    ]
    list_controls: list[ft.Control] = [
        ft.Row(
            row_controls,
            alignment=ft.MainAxisAlignment.CENTER,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
    ]
    return ft.ListView(
        list_controls,
        expand=True,
        padding=ft.Padding.symmetric(horizontal=24, vertical=26),
    )
