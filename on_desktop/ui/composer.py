"""Floating composer widget: input, workspace switcher, and control deck chips.

The composer input stays uncontrolled (constant ``value`` prop) so IME
composition is never disturbed; clearing or filling it remounts the field under
a new key instead of mutating a live control. ``on_change`` only READS the text
to drive /command and @file autocomplete (a separate list); it never sets the
value prop, so the field is not remounted while typing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import cast

import flet as ft

from ..formatting import activity_headline, format_elapsed, truncate
from ..state.ui_state import ActivitySnapshot
from .sidebar import _hover_on, _use_hover
from .status_bar import status_details, usage_readout
from .theme import (
    DEFAULT_CONTENT_WIDTH,
    HOVER_ANIM,
    MONO_FONT,
    Palette,
    mono_style,
)
from .todo_panel import TodoTrigger
from .widgets import kbd_badge, provider_badge, provider_logo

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
        # Arrow Up/Down drive the autocomplete highlight instead of moving the
        # caret (page-level key events handle them).
        ignore_up_down_keys=True,
        filled=False,
        border=ft.NoInputBorder(),
        text_size=palette.fs(14),
        text_style=ft.TextStyle(size=palette.fs(14), color=palette.text, height=1.5),
        color=palette.text,
        hint_style=ft.TextStyle(size=palette.fs(14), color=palette.text_tertiary),
        content_padding=ft.Padding.symmetric(horizontal=2, vertical=2),
        autofocus=True,
        disabled=disabled,
        on_submit=lambda _e: (
            submit_ref.current() if submit_ref.current is not None else None
        ),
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


def _work_status_glyph(
    palette: Palette, activity: ActivitySnapshot
) -> tuple[ft.Control, str]:
    """Return (animated state glyph, detailed tooltip) for the work chip."""
    animated = True
    if activity.waiting:
        glyph = ft.Icons.SHIELD_OUTLINED
        animated = False
    elif activity.stream_tool == "write":
        glyph = ft.Icons.EDIT_NOTE_ROUNDED
    elif activity.stream_tool == "edit":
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
    label, detail = activity_headline(activity)
    tip = f"{label} · {detail}" if detail else label
    if activity.elapsed_seconds is not None:
        tip = f"{tip} · {format_elapsed(activity.elapsed_seconds)}"
    fg = palette.yellow if activity.waiting else palette.accent
    leading: ft.Control = (
        _shimmer_icon(glyph, fg)
        if animated
        else ft.Icon(glyph, size=14, color=fg)
    )
    return leading, tip


def _work_chip(
    palette: Palette,
    activity: ActivitySnapshot,
    usage: Mapping[str, object] | None = None,
) -> ft.Container:
    """Merged agent-state + context chip, separate from the folder pill.

    Visible surface is minimal: a state glyph (or idle standby ring) plus the
    context percentage. Action details, token budget, cache hit, and run
    counts live in the hover tooltip. Geometry is fixed across states so the
    row never jitters; working only adds a sliding hairline along the bottom.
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
        glyph, _glyph_tip = _work_status_glyph(palette, activity)
        waiting = activity.waiting
        bg = (
            ft.Colors.with_opacity(0.14, palette.yellow)
            if waiting
            else palette.accent_soft
        )
        border = ft.Border.all(
            1,
            ft.Colors.with_opacity(
                0.28, palette.yellow if waiting else palette.accent
            ),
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
        border_radius=7,
        padding=ft.Padding.all(0),
        tooltip=tip,
    )


@ft.component
def _InsertTools(
    palette: Palette,
    *,
    locked: bool,
    on_command: Callable[[], None] | None,
    on_mention: Callable[[], None] | None,
):
    """Compact / and @ quick-insert pair at the start of the control row."""
    slash_hovered, slash_hover = _use_hover()
    mention_hovered, mention_hover = _use_hover()

    def segment(
        symbol: str,
        tooltip: str,
        action: Callable[[], None] | None,
        hovered: bool,
        on_hover: Callable[[object], None],
        key: str,
    ) -> ft.Container:
        enabled = not locked and action is not None
        active = enabled and hovered

        def handle(
            _e: ft.ControlEvent,
            run: Callable[[], None] | None = action,
        ) -> None:
            if run is not None:
                run()

        return ft.Container(
            data=key,
            width=22,
            height=22,
            alignment=ft.Alignment.CENTER,
            border_radius=6,
            bgcolor=palette.accent_soft if active else None,
            animate=HOVER_ANIM,
            ink=enabled,
            tooltip=tooltip if enabled else None,
            on_hover=on_hover,
            on_click=handle if enabled else None,
            content=ft.Text(
                symbol,
                size=palette.fs(12.5),
                font_family=MONO_FONT,
                weight=ft.FontWeight.W_600,
                color=(
                    palette.accent
                    if active
                    else (
                        palette.text_tertiary
                        if not enabled
                        else palette.text_secondary
                    )
                ),
            ),
        )

    return ft.Container(
        data="composer-insert-tools",
        padding=ft.Padding.all(1.5),
        border_radius=7,
        bgcolor=palette.surface_raised,
        opacity=0.55 if locked else 1.0,
        content=ft.Row(
            [
                segment(
                    "/",
                    "Slash commands (/)",
                    on_command,
                    slash_hovered,
                    slash_hover,
                    "composer-slash-button",
                ),
                ft.Container(width=1, height=11, bgcolor=palette.border),
                segment(
                    "@",
                    "Mention a file (@)",
                    on_mention,
                    mention_hovered,
                    mention_hover,
                    "composer-mention-button",
                ),
            ],
            spacing=0,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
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
    usage: Mapping[str, object] | None = None,
    trailing: list[ft.Control] | None = None,
):
    """Flat project strip sitting cleanly above the composer deck.

    On a blank draft the project pill opens a unified selector listing known
    projects, 'New project…', and 'Open folder…'; on committed sessions it
    stays a calm label.
    """
    hovered, hover = _use_hover()
    interactive = is_draft and not disabled and (
        on_open_workspace is not None
        or on_select_workspace is not None
        or on_create_workspace is not None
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
                    "PROJECT",
                    size=palette.fs(9.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text_tertiary,
                    style=ft.TextStyle(letter_spacing=1.0),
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
                        bgcolor=(
                            palette.accent_soft if selected else palette.bg
                        ),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Icon(
                            ft.Icons.FOLDER_ROUNDED
                            if selected
                            else ft.Icons.FOLDER_OUTLINED,
                            size=14,
                            color=(
                                palette.accent
                                if selected
                                else palette.text_tertiary
                            ),
                        ),
                    ),
                    ft.Column(
                        [
                            ft.Text(
                                name,
                                size=palette.fs(12),
                                weight=(
                                    ft.FontWeight.W_600
                                    if selected
                                    else ft.FontWeight.W_500
                                ),
                                color=(
                                    palette.accent
                                    if selected
                                    else palette.text
                                ),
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
                menu_items.append(
                    ft.PopupMenuItem(
                        height=44,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=3),
                        content=ft.Container(
                            width=256,
                            border_radius=7,
                            padding=ft.Padding.symmetric(
                                horizontal=7, vertical=4
                            ),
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
                        on_click=lambda _e, target=path: on_select_workspace(
                            target
                        ),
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
                spacing=5,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=(
                palette.accent_soft if hovered else palette.surface_raised
            ),
            border_radius=7,
            padding=ft.Padding.only(left=9, right=6, top=4.5, bottom=4.5),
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
            bgcolor=palette.surface_raised,
            border_radius=7,
            padding=ft.Padding.symmetric(horizontal=9, vertical=4.5),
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
                spacing=5,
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
    on_mention: Callable[[], None] | None = None,
    on_command: Callable[[], None] | None = None,
    activity: ActivitySnapshot | None = None,
    usage: Mapping[str, object] | None = None,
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
    seed_nonce: int,
    seed_text: str,
    on_send: Callable[[], None],
    on_stop: Callable[[], None],
    on_agent: Callable[[str], None],
    on_effort: Callable[[str], None],
    on_web_search: Callable[[bool], None],
    on_change: Callable[[str], None],
    register_input: Callable[[ft.TextField], None],
    connection_name: str = "",
    connections: tuple[Mapping[str, object], ...] = (),
    on_connection: Callable[[str], None] | None = None,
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
    effective_todo_expanded = (
        todo_expanded if on_toggle_todo is not None else local_todo_expanded
    )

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
        lambda text: (
            change_ref.current(text) if change_ref.current is not None else None
        ),
        [],
    )
    stable_register = ft.use_callback(
        lambda field: (
            register_ref.current(field)
            if register_ref.current is not None
            else None
        ),
        [],
    )

    locked = busy or not configured
    input_disabled = not configured
    compact = content_width < 760
    chip_bg = palette.surface_raised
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
        on_click: Callable[[ft.ControlEvent], None] | None = None,
    ) -> ft.Container:
        leading: ft.Control = (
            icon
            if isinstance(icon, ft.Control)
            else ft.Icon(icon, size=14, color=color)
        )
        return ft.Container(
            content=ft.Row(
                [
                    leading,
                    ft.Text(
                        label,
                        size=palette.fs(11.5),
                        weight=ft.FontWeight.W_600
                        if label_color is not None
                        else ft.FontWeight.W_500,
                        color=label_color or palette.text_secondary,
                    ),
                    ft.Icon(
                        ft.Icons.KEYBOARD_ARROW_DOWN_ROUNDED,
                        size=14.5,
                        color=label_color or palette.text_tertiary,
                    ),
                ],
                spacing=4.5,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            border_radius=7,
            padding=ft.Padding.only(left=9, right=6, top=4.5, bottom=4.5),
            bgcolor=bgcolor or chip_bg,
            animate=HOVER_ANIM,
            tooltip=tooltip,
            on_click=on_click,
            ink=on_click is not None,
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
            palette.accent_soft
            if active
            else (palette.surface_hover if row_hovered else popup_bg)
        )
        icon_color = (
            palette.accent
            if active
            else (palette.text if row_hovered else palette.text_secondary)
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
                        else (
                            ft.FontWeight.W_500
                            if row_hovered
                            else ft.FontWeight.W_400
                        )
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
    # Web search is a per-session on/off toggle, not a menu: crisp flat tint
    # + hairline border signals the active opt-in state.
    web_on = web_search_enabled
    web_chip = ft.Container(
        content=ft.Row(
            [
                ft.Icon(
                    ft.Icons.PUBLIC_ROUNDED,
                    size=14,
                    color=palette.accent if web_on else palette.text_tertiary,
                ),
                ft.Text(
                    "Web",
                    size=palette.fs(11.5),
                    weight=ft.FontWeight.W_600 if web_on else ft.FontWeight.W_500,
                    color=palette.accent if web_on else palette.text_secondary,
                ),
            ],
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        border_radius=7,
        padding=ft.Padding.symmetric(horizontal=9, vertical=4.5),
        bgcolor=palette.accent_soft if web_on else chip_bg,
        animate=HOVER_ANIM,
        tooltip="Web search on" if web_on else "Web search off",
        on_click=(None if locked else (lambda _e: on_web_search(not web_on))),
        ink=not locked,
    )
    effort_labels = {
        "none": "None",
        "low": "Low",
        "medium": "Medium",
        "high": "High",
        "xhigh": "Extra high",
        "max": "Max",
    }
    effort_label = effort_labels.get(effort, effort.title())
    effort_index = (
        effort_choices.index(effort) if effort in effort_choices else 0
    )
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
            highlight_alpha = 0.10 + 0.58 * level_t
            highlight_width = fill_width
        elif selected:
            highlight_alpha = 0.05 + 0.20 * level_t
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
            if selected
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
                    else (
                        ft.FontWeight.W_500
                        if row_hovered
                        else ft.FontWeight.W_400
                    )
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
                                bgcolor=ft.Colors.with_opacity(
                                    highlight_alpha, palette.accent
                                ),
                                animate=HOVER_ANIM,
                            ),
                            ft.Container(
                                width=menu_width,
                                height=row_height,
                                padding=ft.Padding.symmetric(
                                    horizontal=14
                                ),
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
            tooltip=f"Reasoning effort: {effort_label}",
        ),
        items=effort_items,
        disabled=locked,
        menu_padding=ft.Padding.all(0),
        size_constraints=ft.BoxConstraints(
            min_width=menu_width, max_width=menu_width
        ),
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
    # Per-conversation endpoint switch. Always shown once configured: it is
    # the composer's model indicator now that the status pill carries usage.
    if on_connection is not None and connections:
        current = next(
            (
                item
                for item in connections
                if str(item.get("name", "")) == connection_name
            ),
            None,
        )
        active_model = ""
        active_provider = "custom"
        current_detail = ""
        if current is not None:
            provider_label = str(current.get("provider_label", "Custom"))
            active_provider = str(current.get("provider", "custom"))
            active_model = str(current.get("model", ""))
            current_detail = (
                f"Model: {active_model or 'none'} · "
                f"Connection: {connection_name} · {provider_label}"
            )
        # Picking a connection picks its model, so the chip names the model.
        connection_label = truncate(active_model or connection_name, 24)

        def connection_item(item: Mapping[str, object]) -> ft.PopupMenuItem:
            # Model first (the actual choice), then the saved name + provider
            # so two same-model endpoints stay distinguishable.
            item_name = str(item.get("name", ""))
            item_provider = str(item.get("provider", "custom"))
            provider_label = str(item.get("provider_label", "Custom"))
            model = str(item.get("model", "")) or "No model"
            active = item_name == connection_name
            return ft.PopupMenuItem(
                height=46,
                padding=ft.Padding.symmetric(horizontal=12, vertical=4),
                checked=active,
                content=ft.Row(
                    [
                        provider_badge(item_provider, palette, size=26),
                        ft.Column(
                            [
                                ft.Text(
                                    model,
                                    size=palette.fs(12),
                                    weight=(
                                        ft.FontWeight.W_600
                                        if active
                                        else ft.FontWeight.W_500
                                    ),
                                    color=(
                                        palette.accent
                                        if active
                                        else palette.text
                                    ),
                                    font_family=MONO_FONT,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                                ft.Text(
                                    f"{item_name} · {provider_label}",
                                    size=palette.fs(10.5),
                                    color=palette.text_tertiary,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                            ],
                            spacing=1.5,
                            tight=True,
                            expand=True,
                        ),
                    ],
                    spacing=9,
                    width=256,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                on_click=lambda _e, n=item_name: on_connection(n),
            )

        chips.append(
            ft.PopupMenuButton(
                content=chip(
                    provider_logo(active_provider, palette, size=14),
                    connection_label or "Model",
                    palette.accent,
                    tooltip=(
                        current_detail
                        if current_detail
                        else "Choose a model"
                    ),
                ),
                items=[connection_item(item) for item in connections],
                disabled=locked,
            )
        )
    chips.extend([effort_control, web_chip])
    if on_command is not None or on_mention is not None:
        chips.append(
            _InsertTools(
                palette,
                locked=locked,
                on_command=on_command,
                on_mention=on_mention,
            )
        )
    chips.extend(
        [
            ft.Container(expand=True),
            ft.FilledButton(
                content=ft.Icon(
                    ft.Icons.STOP_ROUNDED
                    if busy
                    else ft.Icons.ARROW_UPWARD_ROUNDED,
                    size=17,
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
                    shape=ft.RoundedRectangleBorder(radius=7),
                    padding=0,
                    elevation=0,
                ),
                on_click=lambda _e: on_stop() if busy else on_send(),
            ),
        ]
    )
    input_hint = (
        f"Ask about {workspace_name}…"
        if workspace_name
        else "Ask about this workspace…"
    )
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
                # A new nonce remounts the field: this is how the host clears
                # or fills the input without touching live text.
                key=seed_nonce,  # pyright: ignore[reportCallIssue]
            ),
        ),
        ft.Row(
            chips,
            spacing=5 if compact else 6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    ]
    input_column = ft.Column(
        composer_controls,
        spacing=10,
        tight=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
    composer_box = ft.Container(
        width=content_width,
        padding=ft.Padding.only(left=14, right=11, top=12, bottom=9),
        bgcolor=palette.surface,
        border=ft.Border.all(
            1.4 if busy else 1,
            palette.accent if busy else palette.border,
        ),
        border_radius=11,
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
