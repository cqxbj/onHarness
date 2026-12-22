"""Floating composer widget: input, workspace switcher, and control deck chips.

The composer input stays uncontrolled (constant ``value`` prop) so IME
composition is never disturbed; clearing or filling it remounts the field under
a new key instead of mutating a live control. ``on_change`` only READS the text
to drive /command and @file autocomplete (a separate list); it never sets the
value prop, so the field is not remounted while typing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, cast

import flet as ft

from ..formatting import format_context_window, truncate
from ..state.ui_state import ActivitySnapshot
from .sidebar import _hover_on, _use_hover
from .status_bar import status_details, usage_readout
from .theme import (
    DEFAULT_CONTENT_WIDTH,
    HOVER_ANIM,
    MONO_FONT,
    RADIUS_CARD,
    RADIUS_CONTROL,
    Palette,
    mono_style,
)
from .todo_panel import TodoTrigger
from .widgets import kbd_badge, provider_logo

# Agent menu icons; mode behavior stays model-facing in <agent status> rather
# than being explained in the UI. Unknown names fall back cleanly.
_AGENT_ICONS: dict[str, ft.IconData] = {
    "auto": ft.Icons.AUTO_AWESOME_ROUNDED,
    "confirm": ft.Icons.HOW_TO_REG_ROUNDED,
    "plan": ft.Icons.LOCK_OUTLINE_ROUNDED,
}


@ft.component
def ComposerInput(
    seed_text: str,
    palette: Palette,
    disabled: bool,
    max_lines: int,
    on_submit: Callable[[], None],
    on_change: Callable[[str], None],
    register: Callable[[ft.TextField], None],
    hint_text: str = "Ask about this workspace…",
    ignore_up_down_keys: bool = True,
):
    # Uncontrolled on purpose: keep live text untouched across re-renders so
    # switching mode/connection/web/effort or IME composition never resets it.
    text_ref = ft.use_ref(seed_text)
    submit_ref: ft.Ref[Callable[[], None] | None] = ft.use_ref(None)
    change_ref: ft.Ref[Callable[[str], None] | None] = ft.use_ref(None)
    register_ref: ft.Ref[Callable[[ft.TextField], None] | None] = ft.use_ref(None)
    submit_ref.current = on_submit
    change_ref.current = on_change
    register_ref.current = register

    def _handle_change(e: ft.ControlEvent) -> None:
        val = str(e.control.value or "")
        text_ref.current = val
        if change_ref.current is not None:
            change_ref.current(val)

    field = ft.TextField(
        value=text_ref.current or "",
        hint_text=hint_text,
        multiline=True,
        min_lines=1,
        max_lines=max_lines,
        shift_enter=True,
        # Arrow Up/Down drive the autocomplete highlight only while suggestions
        # are visible; otherwise the multiline field handles caret movement.
        ignore_up_down_keys=ignore_up_down_keys,
        filled=False,
        border=ft.NoInputBorder(),
        text_size=palette.fs(14),
        text_style=ft.TextStyle(size=palette.fs(14), color=palette.text, height=1.5),
        color=palette.text,
        hint_style=ft.TextStyle(size=palette.fs(14), color=palette.text_tertiary),
        content_padding=ft.Padding.symmetric(horizontal=2, vertical=2),
        autofocus=True,
        disabled=disabled,
        on_submit=lambda _e: submit_ref.current() if submit_ref.current is not None else None,
        on_change=_handle_change,
    )
    # Hand the live instance to the host for read-on-submit and focus().
    if register_ref.current is not None:
        register_ref.current(field)
    return field


_MemoComposerInput = ft.memo(ComposerInput)


def _shimmer_icon(glyph: ft.IconData, fg: str) -> ft.Control:
    """State glyph with a gentle infinite shimmer sweep (animated)."""
    return ft.Shimmer(
        content=ft.Icon(glyph, size=14, color=fg),
        base_color=ft.Colors.with_opacity(0.35, fg),
        highlight_color=fg,
        period=1200,
        width=14,
        height=14,
    )


def _work_status_glyph(palette: Palette, activity: ActivitySnapshot) -> ft.Control:
    """Return the state glyph for the work chip."""
    animated = True
    if activity.waiting:
        glyph = ft.Icons.SHIELD_OUTLINED
        animated = False
    elif activity.stream_tool == "write":
        glyph = ft.Icons.EDIT_NOTE_ROUNDED
    elif activity.stream_tool in ("edit", "multi_edit"):
        glyph = ft.Icons.EDIT_ROUNDED
    elif activity.stream_tool:
        glyph = ft.Icons.HOURGLASS_TOP_ROUNDED
    elif activity.running_tools:
        glyph = ft.Icons.SYNC_ROUNDED
    elif "agent" in activity.phase:
        glyph = ft.Icons.GROUPS_ROUNDED
    elif activity.phase == "Responding":
        glyph = ft.Icons.CHAT_BUBBLE_OUTLINE_ROUNDED
    elif activity.phase in ("", "Thinking"):
        glyph = ft.Icons.PSYCHOLOGY_OUTLINED
    elif "Compacting" in activity.phase:
        glyph = ft.Icons.COMPRESS_ROUNDED
    else:
        glyph = ft.Icons.BOLT_ROUNDED
    fg = palette.yellow if activity.waiting else palette.accent
    return _shimmer_icon(glyph, fg) if animated else ft.Icon(glyph, size=14, color=fg)


def _work_chip(
    palette: Palette,
    activity: ActivitySnapshot,
    usage: Any | None = None,
) -> ft.Container:
    """Merged agent-state + context chip, separate from the folder pill.

    Visible surface is minimal: a state glyph (or idle standby ring) plus the
    context percentage when available. Action details, token budget, cache hit,
    and run counts live in the hover tooltip. Working adds a sliding hairline
    along the bottom.
    """
    tip = status_details(usage, activity)
    readout = usage_readout(usage, palette)
    pct_color = readout[1] if readout is not None else palette.text_tertiary
    pct_texts: list[ft.Control] = []
    if readout is not None:
        pct_text, _pct_color = readout
        pct_texts.append(
            ft.Text(
                pct_text,
                size=palette.fs(11.5),
                weight=ft.FontWeight.W_600,
                color=pct_color,
                width=30,
                max_lines=1,
            )
        )
    waiting = False
    if not activity.active:
        # A usage-pie glyph ties the idle chip to context capacity/percentage.
        glyph: ft.Control = ft.Icon(
            ft.Icons.DATA_USAGE_ROUNDED,
            size=14,
            color=pct_color,
        )
        bg = palette.surface_raised
        border = ft.Border.all(1, palette.border)
    else:
        glyph = _work_status_glyph(palette, activity)
        waiting = activity.waiting
        bg = ft.Colors.with_opacity(0.14, palette.yellow) if waiting else palette.accent_soft
        border = ft.Border.all(
            1,
            ft.Colors.with_opacity(0.28, palette.yellow if waiting else palette.accent),
        )
    icon_box = ft.Container(
        content=glyph,
        width=16,
        height=16,
        alignment=ft.Alignment.CENTER,
    )
    inner = ft.Container(
        content=ft.Row(
            [icon_box, *pct_texts],
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        padding=ft.Padding.only(left=4.5, right=4.5, top=3, bottom=4),
    )
    stack_children: list[ft.Control] = [inner]
    if activity.active and not waiting:
        stack_children.append(
            ft.Container(
                left=4.5,
                right=4.5,
                bottom=1.5,
                height=2,
                content=ft.ProgressBar(
                    color=palette.accent,
                    bgcolor=ft.Colors.with_opacity(0.18, palette.accent),
                    bar_height=2,
                    border_radius=2,
                ),
            )
        )
    return ft.Container(
        data="work-chip",
        content=ft.Stack(stack_children),
        bgcolor=bg,
        border=border,
        border_radius=RADIUS_CONTROL,
        padding=ft.Padding.all(0),
        tooltip=tip,
    )


@ft.component
def _WorkspaceStrip(
    palette: Palette,
    *,
    content_width: int,
    workspace_name: str,
    workspace_path: str,
    workspaces: tuple[tuple[str, str], ...],
    is_draft: bool,
    disabled: bool,
    on_select_workspace: Callable[[str], None] | None,
    on_open_workspace: Callable[[], None] | None,
    on_create_workspace: Callable[[], None] | None = None,
    activity: ActivitySnapshot | None = None,
    usage: Any | None = None,
    trailing: list[ft.Control] | None = None,
):
    """Flat project strip sitting cleanly above the composer deck.

    On a blank draft the project pill opens a unified selector listing known
    projects, 'New project…', and 'Open folder…'; on committed sessions it
    stays a calm label.
    """
    hovered, hover = _use_hover()
    interactive = (
        is_draft
        and not disabled
        and (
            on_open_workspace is not None
            or on_select_workspace is not None
            or on_create_workspace is not None
        )
    )

    if interactive:
        seen: set[str] = set()
        choices: list[tuple[str, str]] = []
        for name, path in (
            (workspace_name, workspace_path),
            *workspaces,
        ):
            key = path or name
            if not key or key in seen:
                continue
            seen.add(key)
            choices.append((name, path))

        menu_items: list[ft.PopupMenuItem] = [
            ft.PopupMenuItem(
                height=26,
                padding=ft.Padding.symmetric(horizontal=12, vertical=0),
                disabled=True,
                content=ft.Text(
                    "Project",
                    size=palette.fs(10.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text_tertiary,
                    style=ft.TextStyle(letter_spacing=0.3),
                ),
            )
        ]
        if on_select_workspace is not None:
            for name, path in choices:
                selected = (path or name) == (workspace_path or workspace_name)
                row_items: list[ft.Control] = [
                    ft.Container(
                        width=26,
                        height=26,
                        border_radius=6,
                        bgcolor=(palette.accent_soft if selected else palette.bg),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Icon(
                            ft.Icons.FOLDER_ROUNDED if selected else ft.Icons.FOLDER_OUTLINED,
                            size=14,
                            color=(palette.accent if selected else palette.text_tertiary),
                        ),
                    ),
                    ft.Column(
                        [
                            ft.Text(
                                name,
                                size=palette.fs(12),
                                weight=(ft.FontWeight.W_600 if selected else ft.FontWeight.W_500),
                                color=(palette.accent if selected else palette.text),
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            ft.Text(
                                path or name,
                                size=palette.fs(10.5),
                                font_family=MONO_FONT,
                                style=mono_style(
                                    palette,
                                    size=10.5,
                                    color=palette.text_tertiary,
                                ),
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                        ],
                        spacing=1,
                        tight=True,
                        expand=True,
                    ),
                ]
                if selected:
                    row_items.append(
                        ft.Icon(
                            ft.Icons.CHECK_ROUNDED,
                            size=15,
                            color=palette.accent,
                        )
                    )
                def choose_row(
                    _e: object,
                    target: str = path,
                    already_selected: bool = selected,
                ) -> None:
                    if (
                        already_selected
                        or target == (workspace_path or workspace_name)
                        or on_select_workspace is None
                    ):
                        return
                    on_select_workspace(target)

                menu_items.append(
                    ft.PopupMenuItem(
                        height=44,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=3),
                        content=ft.Container(
                            width=256,
                            border_radius=RADIUS_CONTROL,
                            padding=ft.Padding.symmetric(horizontal=7, vertical=4),
                            bgcolor=(
                                ft.Colors.with_opacity(0.55, palette.accent_soft)
                                if selected
                                else None
                            ),
                            content=ft.Row(
                                row_items,
                                spacing=10,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        ),
                        on_click=choose_row,
                    )
                )
        if on_create_workspace is not None or on_open_workspace is not None:
            menu_items.append(ft.PopupMenuItem())
        if on_create_workspace is not None:
            menu_items.append(
                ft.PopupMenuItem(
                    height=40,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=2),
                    content=ft.Container(
                        width=256,
                        padding=ft.Padding.symmetric(horizontal=7, vertical=4),
                        content=ft.Row(
                            [
                                ft.Container(
                                    width=26,
                                    height=26,
                                    border_radius=6,
                                    bgcolor=palette.bg,
                                    alignment=ft.Alignment.CENTER,
                                    content=ft.Icon(
                                        ft.Icons.CREATE_NEW_FOLDER_OUTLINED,
                                        size=14,
                                        color=palette.accent,
                                    ),
                                ),
                                ft.Text(
                                    "New project…",
                                    size=palette.fs(12),
                                    weight=ft.FontWeight.W_500,
                                    color=palette.text,
                                    expand=True,
                                ),
                            ],
                            spacing=10,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ),
                    on_click=lambda _e: on_create_workspace(),
                )
            )
        if on_open_workspace is not None:
            menu_items.append(
                ft.PopupMenuItem(
                    height=40,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=2),
                    content=ft.Container(
                        width=256,
                        padding=ft.Padding.symmetric(horizontal=7, vertical=4),
                        content=ft.Row(
                            [
                                ft.Container(
                                    width=26,
                                    height=26,
                                    border_radius=6,
                                    bgcolor=palette.bg,
                                    alignment=ft.Alignment.CENTER,
                                    content=ft.Icon(
                                        ft.Icons.FOLDER_OPEN_OUTLINED,
                                        size=14,
                                        color=palette.accent,
                                    ),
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
                            spacing=10,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ),
                    on_click=lambda _e: on_open_workspace(),
                )
            )

        picker_controls: list[ft.Control] = [
            ft.Icon(
                ft.Icons.FOLDER_ROUNDED,
                size=13.5,
                color=palette.accent,
            ),
            ft.Text(
                workspace_name,
                size=palette.fs(12),
                weight=ft.FontWeight.W_600,
                color=palette.accent if hovered else palette.text,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            ),
            ft.Icon(
                ft.Icons.KEYBOARD_ARROW_DOWN_ROUNDED,
                size=15,
                color=palette.accent if hovered else palette.text_tertiary,
            ),
        ]
        picker_pill = ft.Container(
            data="workspace-picker",
            content=ft.Row(
                picker_controls,
                spacing=4.5,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=(palette.surface_hover if hovered else "transparent"),
            border_radius=RADIUS_CONTROL,
            padding=ft.Padding.only(left=6, right=4, top=4.5, bottom=4.5),
            animate=HOVER_ANIM,
            tooltip=f"Switch project · {workspace_path or workspace_name}",
            on_hover=hover,
        )
        leading: ft.Control = ft.PopupMenuButton(
            data="workspace-menu",
            content=picker_pill,
            items=menu_items,
            tooltip="",
        )
    else:
        leading = ft.Container(
            data="workspace-pill",
            bgcolor="transparent",
            border_radius=RADIUS_CONTROL,
            padding=ft.Padding.only(left=6, right=4, top=4.5, bottom=4.5),
            content=ft.Row(
                [
                    ft.Icon(
                        ft.Icons.FOLDER_OUTLINED,
                        size=13.5,
                        color=palette.accent,
                    ),
                    ft.Text(
                        workspace_name,
                        size=palette.fs(12),
                        weight=ft.FontWeight.W_600,
                        color=palette.text,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                ],
                spacing=4.5,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            tooltip=workspace_path or workspace_name,
        )

    strip_controls: list[ft.Control] = [leading]
    strip_controls.append(
        _work_chip(
            palette,
            activity if activity is not None else ActivitySnapshot(),
            usage,
        )
    )
    if trailing:
        strip_controls.append(ft.Container(expand=True))
        strip_controls.extend(trailing)

    return ft.Container(
        data="composer-workspace-bar",
        width=content_width,
        padding=ft.Padding.symmetric(horizontal=2),
        content=ft.Row(
            strip_controls,
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )


@ft.component
def ComposerView(
    palette: Palette,
    *,
    content_width: int = DEFAULT_CONTENT_WIDTH,
    max_input_lines: int = 8,
    activity: ActivitySnapshot | None = None,
    usage: Any | None = None,
    busy: bool,
    configured: bool,
    agent_names: tuple[str, ...],
    agent_name: str,
    effort: str,
    effort_choices: tuple[str, ...] = (
        "none",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    ),
    web_search_enabled: bool,
    browser_enabled: bool,
    browser_use_enabled: bool = False,
    browser_snapshot: Any | None = None,
    browser_available: bool = True,
    suggestions_open: bool = False,
    seed_nonce: int,
    seed_text: str,
    on_send: Callable[[], None],
    on_stop: Callable[[], None],
    on_agent: Callable[[str], None],
    on_effort: Callable[[str], None],
    on_web_search: Callable[[bool], None],
    on_browser: Callable[[bool], None],
    on_change: Callable[[str], None],
    register_input: Callable[[ft.TextField], None],
    connection_name: str = "",
    model_name: str = "",
    context_window: int = 300_000,
    connections: tuple[Any, ...] = (),
    on_open_model_picker: Callable[[], None] | None = None,
    workspace_name: str = "",
    workspace_path: str = "",
    workspaces: tuple[tuple[str, str], ...] = (),
    is_draft: bool = False,
    on_select_workspace: Callable[[str], None] | None = None,
    on_open_workspace: Callable[[], None] | None = None,
    on_create_workspace: Callable[[], None] | None = None,
    todos: tuple[Mapping[str, str], ...] = (),
    todo_expanded: bool = False,
    on_toggle_todo: Callable[[], None] | None = None,
):
    hovered_effort, set_hovered_effort = ft.use_state("")
    hovered_agent, set_hovered_agent = ft.use_state("")
    # Controlled by App so TranscriptView can render the expanded checklist as
    # an overlay above the composer; falls back to local state when standalone.
    local_todo_expanded, set_local_todo_expanded = ft.use_state(False)
    effective_todo_expanded = todo_expanded if on_toggle_todo is not None else local_todo_expanded

    def toggle_todos() -> None:
        if on_toggle_todo is not None:
            on_toggle_todo()
        else:
            set_local_todo_expanded(lambda cur: not cur)

    def submit() -> None:
        # Text submission always goes through on_send: the host starts a turn
        # when idle or queues the input while a turn is already running. The
        # separate Stop button calls on_stop and never consumes typed text.
        on_send()

    submit_ref: ft.Ref[Callable[[], None] | None] = ft.use_ref(None)
    change_ref: ft.Ref[Callable[[str], None] | None] = ft.use_ref(None)
    register_ref: ft.Ref[Callable[[ft.TextField], None] | None] = ft.use_ref(None)
    submit_ref.current = submit
    change_ref.current = on_change
    register_ref.current = register_input

    stable_submit = ft.use_callback(
        lambda: submit_ref.current() if submit_ref.current is not None else None,
        [],
    )
    stable_change = ft.use_callback(
        lambda text: change_ref.current(text) if change_ref.current is not None else None,
        [],
    )
    stable_register = ft.use_callback(
        lambda field: register_ref.current(field) if register_ref.current is not None else None,
        [],
    )

    # Runtime chips stay editable during a running turn (the core applies
    # each change at its safe boundary); only a missing model locks them.
    locked = not configured
    input_disabled = not configured
    compact = content_width < 760
    popup_bg = palette.surface_raised if palette.is_dark else palette.surface
    agent_menu_width = 224

    def chip(
        icon: ft.IconData | ft.Control,
        label: str,
        color: str,
        *,
        bgcolor: str | None = None,
        label_color: str | None = None,
        tooltip: str | None = None,
    ) -> ft.Container:
        icon_size = 13 if compact else 14
        leading: ft.Control = (
            icon
            if isinstance(icon, ft.Control)
            else ft.Icon(icon, size=icon_size, color=color)
        )
        return ft.Container(
            content=ft.Row(
                [
                    leading,
                    ft.Text(
                        label,
                        size=palette.fs(11 if compact else 11.5),
                        weight=ft.FontWeight.W_600
                        if label_color is not None
                        else ft.FontWeight.W_500,
                        color=label_color or palette.text_secondary,
                    ),
                    ft.Icon(
                        ft.Icons.KEYBOARD_ARROW_DOWN_ROUNDED,
                        size=13.5 if compact else 14.5,
                        color=label_color or palette.text_tertiary,
                    ),
                ],
                spacing=4 if compact else 4.5,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            border_radius=RADIUS_CONTROL,
            padding=ft.Padding.only(
                left=6 if compact else 8,
                right=4 if compact else 5,
                top=4.5,
                bottom=4.5,
            ),
            bgcolor=bgcolor or "transparent",
            animate=HOVER_ANIM,
            tooltip=tooltip,
        )

    def agent_item(name: str) -> ft.PopupMenuItem:
        active = name == agent_name
        row_hovered = hovered_agent == name

        def agent_hover(event: object, n: str = name) -> None:
            active_hover = _hover_on(event)
            if active_hover:
                if hovered_agent != n:
                    set_hovered_agent(n)
            elif hovered_agent == n:
                set_hovered_agent("")

        row_bg = (
            palette.accent_soft if active else (palette.surface_hover if row_hovered else popup_bg)
        )
        icon_color = (
            palette.accent if active else (palette.text if row_hovered else palette.text_secondary)
        )
        leading = ft.Row(
            [
                ft.Icon(
                    _AGENT_ICONS.get(name, ft.Icons.SMART_TOY),
                    size=17,
                    color=icon_color,
                ),
                ft.Text(
                    name.title(),
                    size=palette.fs(12.5),
                    color=palette.accent if active else palette.text,
                    weight=(
                        ft.FontWeight.W_600
                        if active
                        else (ft.FontWeight.W_500 if row_hovered else ft.FontWeight.W_400)
                    ),
                ),
            ],
            spacing=10,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        row_controls: list[ft.Control] = [leading]
        if active:
            row_controls.append(
                ft.Icon(
                    ft.Icons.CHECK_ROUNDED,
                    size=15,
                    color=palette.accent,
                )
            )
        return ft.PopupMenuItem(
            height=38,
            padding=0,
            content=ft.Container(
                width=agent_menu_width,
                height=38,
                padding=ft.Padding.symmetric(horizontal=14),
                bgcolor=row_bg,
                animate=HOVER_ANIM,
                on_hover=agent_hover,
                content=ft.Row(
                    row_controls,
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ),
            on_click=lambda _e, n=name: on_agent(n),
        )

    agent_items = [agent_item(name) for name in agent_names]
    # Web search/fetch is a per-session icon-only toggle; globe-search marks
    # online lookup, distinct from the Browser automation window toggle.
    def toggle_icon(
        *,
        icon: ft.IconData,
        label: str,
        on: bool,
        tooltip_on: str,
        tooltip_off: str,
        on_toggle: Callable[[bool], None],
        indicator_color: str | None = None,
        data: str,
    ) -> ft.Container:
        glyph: ft.Control = ft.Icon(
            icon,
            size=14 if compact else 15,
            color=palette.accent if on else palette.text_tertiary,
        )
        # Always reserve the same leading box so a status dot appearing or
        # disappearing never shifts neighboring chips.
        leading: ft.Control = ft.Stack(
            width=18,
            height=18,
            alignment=ft.Alignment.CENTER,
            controls=[
                ft.Container(alignment=ft.Alignment.CENTER, content=glyph),
                ft.Container(
                    width=6,
                    height=6,
                    border_radius=3,
                    bgcolor=indicator_color or "transparent",
                    right=0,
                    bottom=0,
                ),
            ],
        )
        tip = tooltip_on if on else tooltip_off
        if locked:
            tip = f"{tip} · Select a model first"
        chip_control = ft.Container(
            data=data,
            height=26,
            alignment=ft.Alignment.CENTER,
            border_radius=7,
            bgcolor=palette.accent_soft if on else "transparent",
            padding=ft.Padding.symmetric(horizontal=6 if compact else 7, vertical=0),
            opacity=0.55 if locked else 1.0,
            animate=HOVER_ANIM,
            tooltip=tip,
            on_click=(None if locked else (lambda _e: on_toggle(not on))),
            ink=not locked,
            content=ft.Row(
                [
                    leading,
                    ft.Text(
                        label,
                        size=palette.fs(11 if compact else 11.5),
                        weight=ft.FontWeight.W_600,
                        color=palette.accent if on else palette.text_secondary,
                        no_wrap=True,
                    ),
                ],
                spacing=3.5 if compact else 4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        return ft.Semantics(
            label=f"{label} {'on' if on else 'off'}",
            button=True,
            toggled=on,
            content=chip_control,
        )

    web_on = web_search_enabled
    web_chip = toggle_icon(
        icon=ft.Icons.TRAVEL_EXPLORE_ROUNDED,
        label="Search",
        on=web_on,
        tooltip_on="Web search & page fetch on",
        tooltip_off="Web search & page fetch off",
        on_toggle=on_web_search,
        data="composer-web-toggle",
    )
    browser_on = browser_enabled
    b_tooltip_on = "Browser Use on · this chat"
    b_tooltip_off = "Browser Use off · this chat"
    b_dot: str | None = None
    if browser_snapshot is not None:
        b_pw = bool(getattr(browser_snapshot, "playwright_available", True))
        b_installed = bool(getattr(browser_snapshot, "installed", False))
        b_installing = bool(getattr(browser_snapshot, "installing", False))
        b_running = bool(getattr(browser_snapshot, "running", False))
        b_tabs = tuple(getattr(browser_snapshot, "tabs", ()) or ())
        if not b_pw:
            b_tooltip_on = "Browser Use on · this chat · Playwright not installed"
            b_tooltip_off = "Browser Use off · this chat · Playwright not installed"
            if browser_on:
                b_dot = palette.yellow
        elif b_installing:
            b_tooltip_on = "Browser Use on · this chat · Downloading Chromium…"
            b_tooltip_off = "Browser Use off · this chat · Downloading Chromium…"
            if browser_on:
                b_dot = palette.yellow
        elif not b_installed:
            b_tooltip_on = (
                "Browser Use on · this chat · Chromium not downloaded "
                "(open Browser to download)"
            )
            b_tooltip_off = (
                "Browser Use off · this chat · Chromium not downloaded"
            )
            if browser_on:
                b_dot = palette.yellow
        elif b_running:
            count = len(b_tabs)
            suffix = f"{count} {'tab' if count == 1 else 'tabs'} open" if count else "running"
            b_tooltip_on = f"Browser Use on · this chat · {suffix}"
            b_tooltip_off = f"Browser Use off · this chat · {suffix}"
            b_dot = palette.green
        else:
            b_tooltip_on = "Browser Use on · this chat · Chromium ready"
            b_tooltip_off = "Browser Use off · this chat · Chromium ready"
    browser_chip = toggle_icon(
        icon=ft.Icons.WEB_ASSET_ROUNDED,
        label="Browser Use",
        on=browser_on,
        tooltip_on=b_tooltip_on,
        tooltip_off=b_tooltip_off,
        on_toggle=on_browser,
        indicator_color=b_dot,
        data="composer-browser-toggle",
    )
    effort_labels = {
        "none": "None",
        "low": "Low",
        "medium": "Medium",
        "high": "High",
        "xhigh": "Extra high",
        "max": "Max",
    }
    compact_effort_labels = {
        "none": "None",
        "low": "Low",
        "medium": "Med",
        "high": "High",
        "xhigh": "XHigh",
        "max": "Max",
    }
    effort_label_full = effort_labels.get(effort, effort.title())
    effort_label = (
        compact_effort_labels.get(effort, effort.title())
        if compact
        else effort_label_full
    )
    effort_index = effort_choices.index(effort) if effort in effort_choices else 0
    # Rows are plain labels; strength is shown directly by the hover highlight:
    # stronger levels produce a longer and more saturated accent fill.
    row_height = 36
    menu_width = 224
    levels = list(reversed(effort_choices))
    effort_items: list[ft.Control] = [
        ft.PopupMenuItem(
            height=34,
            padding=0,
            disabled=True,
            content=ft.Container(
                width=menu_width,
                height=34,
                padding=ft.Padding.only(left=14, right=14, top=6),
                bgcolor=popup_bg,
                content=ft.Text(
                    "Reasoning effort",
                    size=palette.fs(10.5),
                    color=palette.text_tertiary,
                    weight=ft.FontWeight.W_500,
                ),
            ),
        )
    ]
    for value in levels:
        index = effort_choices.index(value)
        selected = index == effort_index
        label = effort_labels.get(value, value.title())
        level_t = index / (len(effort_choices) - 1) if len(effort_choices) > 1 else 0.0
        fill_width = round(menu_width * (0.30 + 0.70 * level_t))
        row_hovered = hovered_effort == value
        if row_hovered:
            highlight_alpha = 0.10 + 0.04 * level_t
            highlight_width = fill_width
        elif selected:
            highlight_alpha = 0.04 + 0.03 * level_t
            highlight_width = fill_width
        else:
            highlight_alpha = 0.0
            highlight_width = 0

        def effort_hover(event: object, v: str = value) -> None:
            active = _hover_on(event)
            if active:
                if hovered_effort != v:
                    set_hovered_effort(v)
            elif hovered_effort == v:
                set_hovered_effort("")

        label_color = (
            palette.accent
            if selected and not row_hovered
            else (palette.text if row_hovered else palette.text_secondary)
        )
        row_controls: list[ft.Control] = [
            ft.Text(
                label,
                size=palette.fs(12),
                color=label_color,
                weight=(
                    ft.FontWeight.W_600
                    if selected
                    else (ft.FontWeight.W_500 if row_hovered else ft.FontWeight.W_400)
                ),
            )
        ]
        if selected:
            row_controls.append(
                ft.Icon(
                    ft.Icons.CHECK_ROUNDED,
                    size=14,
                    color=palette.accent,
                )
            )
        effort_items.append(
            ft.PopupMenuItem(
                height=row_height,
                padding=0,
                content=ft.Container(
                    width=menu_width,
                    height=row_height,
                    bgcolor=popup_bg,
                    on_hover=effort_hover,
                    content=ft.Stack(
                        [
                            ft.Container(
                                left=0,
                                top=4,
                                width=highlight_width,
                                height=row_height - 8,
                                border_radius=8,
                                bgcolor=ft.Colors.with_opacity(highlight_alpha, palette.accent),
                                animate=HOVER_ANIM,
                            ),
                            ft.Container(
                                width=menu_width,
                                height=row_height,
                                padding=ft.Padding.symmetric(horizontal=14),
                                alignment=ft.Alignment.CENTER_LEFT,
                                content=ft.Row(
                                    row_controls,
                                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                            ),
                        ],
                        width=menu_width,
                        height=row_height,
                    ),
                ),
                on_click=lambda _e, v=value: on_effort(v),
            )
        )
    effort_control = ft.PopupMenuButton(
        content=chip(
            ft.Icons.BOLT_ROUNDED,
            effort_label,
            palette.text_tertiary if effort == "none" else palette.text_secondary,
            tooltip=f"Reasoning effort: {effort_label_full}",
        ),
        items=effort_items,
        disabled=locked,
        menu_padding=ft.Padding.all(0),
        size_constraints=ft.BoxConstraints(min_width=menu_width, max_width=menu_width),
    )
    chips: list[ft.Control] = []
    chips.append(
        ft.PopupMenuButton(
            content=chip(
                _AGENT_ICONS.get(agent_name, ft.Icons.SMART_TOY),
                agent_name.title(),
                palette.accent,
                bgcolor=palette.accent_soft,
                label_color=palette.accent,
                tooltip=f"Mode: {agent_name.title()}",
            ),
            items=agent_items,
            disabled=locked,
            menu_padding=ft.Padding.all(0),
            size_constraints=ft.BoxConstraints(
                min_width=agent_menu_width, max_width=agent_menu_width
            ),
        )
    )
    # Model & endpoint picker chip. Clicking opens the full modal picker so
    # users can switch saved connection, browse live /models, or enter any id.
    if on_open_model_picker is not None and connections:
        current = next(
            (item for item in connections if item.name == connection_name),
            None,
        )
        active_provider = str(current.provider or "custom") if current is not None else "custom"
        provider_label = str(current.provider_label or "Custom") if current is not None else ""
        ctx_label = format_context_window(context_window)
        model_limit = 14 if compact else 26
        if palette.font_scale > 1.0:
            model_limit = max(8, int(model_limit / palette.font_scale))
        chip_label = truncate(model_name or "Select model", model_limit)
        tooltip_parts = [
            p for p in (model_name or "No model", connection_name, provider_label, ctx_label) if p
        ]
        # Keep the model picker clickable whenever at least one connection exists,
        # even if no model is selected yet (so deleting default_model never deadlocks).
        chips.append(
            ft.Container(
                content=chip(
                    provider_logo(active_provider, palette, size=14),
                    chip_label,
                    palette.accent,
                    tooltip=" · ".join(tooltip_parts) if tooltip_parts else "Choose a model",
                ),
                on_click=lambda _e: on_open_model_picker(),
            )
        )
    chips.append(effort_control)
    chips.append(web_chip)
    if browser_use_enabled and browser_available:
        chips.append(browser_chip)
    chips.extend(
        [
            ft.Container(expand=True),
            ft.FilledButton(
                content=ft.Icon(
                    ft.Icons.STOP_ROUNDED if busy else ft.Icons.ARROW_UPWARD_ROUNDED,
                    size=16,
                    color=palette.accent_text,
                ),
                width=30,
                height=30,
                bgcolor=palette.red if busy else palette.accent,
                # Stop stays clickable while busy, even with no model
                # configured.
                disabled=not (configured or busy),
                tooltip="Stop" if busy else "Send · Enter",
                style=ft.ButtonStyle(
                    shape=ft.RoundedRectangleBorder(radius=10),
                    padding=0,
                    elevation=0,
                ),
                on_click=lambda _e: on_stop() if busy else on_send(),
            ),
        ]
    )
    input_hint = f"Ask about {workspace_name}…" if workspace_name else "Ask about this workspace…"
    composer_controls: list[ft.Control] = [
        # The key kwarg (consumed by @ft.component, absent from the typed
        # signature) makes the call resolve to Unknown; cast it back.
        cast(
            ft.Control,
            _MemoComposerInput(
                seed_text,
                palette,
                input_disabled,
                max_input_lines,
                stable_submit,
                stable_change,
                stable_register,
                input_hint,
                suggestions_open,
                # A new nonce remounts the field: this is how the host clears
                # or fills the input without touching live text.
                key=seed_nonce,  # pyright: ignore[reportCallIssue]
            ),
        ),
        ft.Row(
            chips,
            spacing=4 if compact else 6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    ]
    input_column = ft.Column(
        composer_controls,
        spacing=7,
        tight=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
    composer_box = ft.Container(
        width=content_width,
        padding=ft.Padding.only(left=16, right=12, top=10, bottom=8),
        bgcolor=palette.surface,
        border=ft.Border.all(
            1,
            palette.accent if busy else palette.border_strong,
        ),
        border_radius=RADIUS_CARD,
        animate=HOVER_ANIM,
        # STRETCH: under loose width constraints the multiline TextField
        # shrink-wraps to its intrinsic width, so the editable area stays
        # narrow while the chips row below stretches the box wide.
        content=input_column,
    )
    # Merged state + context chip sits beside the project pill; without a
    # project (edge case) it still shows in the header row.
    activity_badge = (
        _work_chip(
            palette,
            activity if activity is not None else ActivitySnapshot(),
            usage,
        )
        if workspace_name == "" and (activity is not None or usage is not None)
        else None
    )
    top_right_controls: list[ft.Control] = []
    if todos:
        top_right_controls.append(
            TodoTrigger(
                palette,
                todos=todos,
                expanded=effective_todo_expanded,
                on_toggle=toggle_todos,
                compact=compact,
            )
        )
    outer_controls: list[ft.Control] = []
    if workspace_name:
        outer_controls.append(
            _WorkspaceStrip(
                palette,
                content_width=content_width,
                workspace_name=workspace_name,
                workspace_path=workspace_path,
                workspaces=workspaces,
                is_draft=is_draft,
                disabled=busy,
                on_select_workspace=on_select_workspace,
                on_open_workspace=on_open_workspace,
                on_create_workspace=on_create_workspace,
                activity=activity,
                usage=usage,
                trailing=top_right_controls,
            )
        )
    elif top_right_controls or activity_badge is not None:
        header_controls: list[ft.Control] = []
        if activity_badge is not None:
            header_controls.append(activity_badge)
        header_controls.extend(top_right_controls)
        outer_controls.append(
            ft.Container(
                width=content_width,
                padding=ft.Padding.symmetric(horizontal=2),
                content=ft.Row(
                    [ft.Container(expand=True), *header_controls],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
        )
    outer_controls.append(composer_box)
    outer_content: ft.Control = (
        ft.Column(
            outer_controls,
            spacing=7,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )
        if len(outer_controls) > 1
        else composer_box
    )
    # Centering aligns the composer with the transcript's reading column; the
    # margins keep it off the window edge when the window is narrow.
    return ft.Container(
        margin=ft.Margin.only(left=24, right=24, top=4, bottom=18),
        alignment=ft.Alignment.CENTER,
        content=outer_content,
    )


# Hide the whole composer from transcript-only App re-renders.
_MemoComposerView = ft.memo(ComposerView)
