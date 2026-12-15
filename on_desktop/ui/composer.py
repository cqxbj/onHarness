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

from ..formatting import truncate
from .sidebar import _use_hover
from .theme import (
    DEFAULT_CONTENT_WIDTH,
    HOVER_ANIM,
    MONO_FONT,
    Palette,
    mono_style,
)
from .widgets import kbd_badge, provider_badge, provider_logo

_SEND_HINT = "Enter to send · Shift+Enter for a new line"
_BUSY_HINT = "Working… · Stop cancels the task"
_UNCONFIGURED_HINT = "Connect a model to start"

# Agent menu icons and concise UI subtitles; core policy descriptions stay
# model-facing only (<agent status>). Unknown names fall back cleanly.
_AGENT_ICONS: dict[str, ft.IconData] = {
    "auto": ft.Icons.AUTO_AWESOME_ROUNDED,
    "build": ft.Icons.BUILD_ROUNDED,
    "plan": ft.Icons.LOCK_OUTLINE_ROUNDED,
}
_AGENT_DESCRIPTIONS: dict[str, str] = {
    "auto": "Auto-run, ask only if risky",
    "build": "Edit files, ask on commands",
    "plan": "Read-only, no edits",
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


@ft.component
def _WorkspaceStrip(
    palette: Palette,
    *,
    content_width: int,
    workspace_name: str,
    workspace_path: str,
    workspaces: tuple[tuple[str, str], ...],
    is_draft: bool,
    compact: bool,
    disabled: bool,
    on_select_workspace: Callable[[str], None] | None,
    on_open_workspace: Callable[[], None] | None,
    on_create_workspace: Callable[[], None] | None = None,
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

        picker_pill = ft.Container(
            data="workspace-picker",
            content=ft.Row(
                [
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
                ],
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
            bgcolor=palette.surface_raised,
            border_radius=6,
            padding=ft.Padding.symmetric(horizontal=8, vertical=3),
            content=ft.Row(
                [
                    ft.Icon(
                        ft.Icons.FOLDER_OUTLINED,
                        size=13,
                        color=palette.text_tertiary,
                    ),
                    ft.Text(
                        workspace_name,
                        size=palette.fs(11.5),
                        weight=ft.FontWeight.W_600,
                        color=palette.text_secondary,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                ],
                spacing=5,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    strip_controls: list[ft.Control] = [leading]
    if workspace_path and workspace_path != workspace_name and not compact:
        strip_controls.append(
            ft.Text(
                workspace_path,
                size=palette.fs(11),
                font_family=MONO_FONT,
                style=mono_style(
                    palette, size=11, color=palette.text_tertiary
                ),
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
                expand=True,
            )
        )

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
    status: ft.Control | None = None,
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
):
    def submit() -> None:
        if busy:
            on_stop()
        else:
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
    compact = content_width < 760
    hint = (
        _BUSY_HINT
        if busy
        else (_SEND_HINT if configured else _UNCONFIGURED_HINT)
    )
    chip_bg = palette.surface_raised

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
        desc = _AGENT_DESCRIPTIONS.get(name, "")
        item_icon = ft.Icon(
            _AGENT_ICONS.get(name, ft.Icons.SMART_TOY),
            size=16,
            color=palette.accent if active else palette.text_secondary,
        )
        title = ft.Text(
            name.title(),
            size=palette.fs(12.5),
            color=palette.accent if active else palette.text,
            weight=ft.FontWeight.W_600 if active else ft.FontWeight.W_500,
        )
        if not desc:
            return ft.PopupMenuItem(
                content=title,
                icon=item_icon,
                checked=active,
                on_click=lambda _e, n=name: on_agent(n),
            )
        return ft.PopupMenuItem(
            height=48,
            padding=ft.Padding.symmetric(horizontal=12, vertical=4),
            icon=item_icon,
            checked=active,
            content=ft.Container(
                width=216,
                content=ft.Column(
                    [
                        title,
                        ft.Text(
                            desc,
                            size=palette.fs(10.5),
                            color=palette.text_tertiary,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                    ],
                    spacing=1.5,
                    tight=True,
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
    effort_index = (
        effort_choices.index(effort) if effort in effort_choices else 0
    )
    effort_labels = {
        "none": "None",
        "low": "Low",
        "medium": "Medium",
        "high": "High",
        "xhigh": "XHigh",
        "max": "Max",
    }
    # Floating level rail: one full-height band per level (Max at the top),
    # with a footer naming the control and the current level. A groove +
    # stepped fill form one continuous track; the current level gets a
    # precision slider thumb.
    row_height = 34
    levels = list(reversed(effort_choices))
    effort_items: list[ft.Control] = []
    for position, value in enumerate(levels):
        index = effort_choices.index(value)
        selected = index == effort_index
        filled = index <= effort_index
        label = effort_labels.get(value, value.title())
        label_color = (
            palette.accent
            if selected
            else (
                palette.text_secondary
                if filled
                else palette.text_tertiary
            )
        )
        if position == 0:
            groove_radius = ft.BorderRadius.only(top_left=6, top_right=6)
        elif position == len(levels) - 1:
            groove_radius = ft.BorderRadius.only(bottom_left=6, bottom_right=6)
        else:
            groove_radius = ft.BorderRadius.all(0)
        groove = ft.Container(
            width=12,
            height=row_height,
            bgcolor=palette.surface_hover,
            border_radius=groove_radius,
        )
        rail_controls: list[ft.Control] = [groove]
        if filled:
            fill_top = index == effort_index
            fill_bottom = index == 0
            if fill_top and fill_bottom:
                fill_radius = ft.BorderRadius.all(3)
            elif fill_top:
                fill_radius = ft.BorderRadius.only(top_left=3, top_right=3)
            elif fill_bottom:
                fill_radius = ft.BorderRadius.only(
                    bottom_left=3, bottom_right=3
                )
            else:
                fill_radius = ft.BorderRadius.all(0)
            rail_controls.append(
                ft.Container(
                    width=6,
                    height=row_height,
                    border_radius=fill_radius,
                    bgcolor=ft.Colors.with_opacity(
                        0.55 + 0.45 * (index + 1) / len(effort_choices),
                        palette.accent,
                    ),
                )
            )
        if selected:
            rail_controls.append(
                ft.Container(
                    width=26,
                    height=26,
                    border_radius=13,
                    bgcolor=ft.Colors.with_opacity(0.20, palette.accent),
                )
            )
            rail_controls.append(
                ft.Container(
                    width=18,
                    height=18,
                    border_radius=9,
                    bgcolor=palette.surface_raised,
                    border=ft.Border.all(2, palette.accent),
                    alignment=ft.Alignment.CENTER,
                    content=ft.Container(
                        width=6,
                        height=6,
                        border_radius=3,
                        bgcolor=palette.accent,
                    ),
                )
            )
        rail = ft.Stack(
            rail_controls,
            width=26,
            height=row_height,
            alignment=ft.Alignment.CENTER,
        )
        effort_items.append(
            ft.PopupMenuItem(
                height=row_height,
                padding=ft.Padding.symmetric(horizontal=12, vertical=0),
                content=ft.Container(
                    content=ft.Row(
                        [
                            ft.Text(
                                label,
                                size=palette.fs(12),
                                color=label_color,
                                weight=(
                                    ft.FontWeight.W_600
                                    if selected
                                    else ft.FontWeight.NORMAL
                                ),
                            ),
                            rail,
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    ),
                    width=162,
                    height=row_height,
                    border_radius=8,
                    padding=ft.Padding.only(left=8, right=4),
                    bgcolor=palette.accent_soft if selected else None,
                ),
                on_click=lambda _e, v=value: on_effort(v),
            )
        )
    effort_items.append(
        ft.PopupMenuItem(
            height=34,
            padding=ft.Padding.symmetric(horizontal=12, vertical=0),
            disabled=True,
            content=ft.Container(
                content=ft.Row(
                    [
                        ft.Text(
                            "REASONING EFFORT",
                            size=palette.fs(9),
                            color=palette.text_tertiary,
                            weight=ft.FontWeight.W_600,
                            style=ft.TextStyle(letter_spacing=0.8),
                        ),
                        ft.Text(
                            effort.title(),
                            size=palette.fs(11),
                            color=palette.accent,
                            weight=ft.FontWeight.W_600,
                            font_family=MONO_FONT,
                        ),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                width=162,
                height=34,
                padding=ft.Padding.symmetric(horizontal=6),
                border=ft.Border.only(
                    top=ft.BorderSide(1, palette.border)
                ),
            ),
        )
    )
    effort_control = ft.PopupMenuButton(
        content=chip(
            ft.Icons.BOLT_ROUNDED,
            effort.title(),
            palette.text_tertiary if effort == "none" else palette.text_secondary,
            tooltip=f"Reasoning effort: {effort.title()}",
        ),
        items=effort_items,
        disabled=locked,
    )
    chips: list[ft.Control] = [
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
        ),
    ]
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
    if on_mention is not None:
        chips.append(
            ft.IconButton(
                ft.Icons.ALTERNATE_EMAIL,
                icon_size=15.5,
                icon_color=palette.text_secondary,
                hover_color=palette.surface_hover,
                tooltip="Mention a file",
                width=28,
                height=28,
                disabled=locked,
                style=ft.ButtonStyle(
                    bgcolor=chip_bg,
                    shape=ft.RoundedRectangleBorder(radius=7),
                    padding=0,
                ),
                on_click=lambda _e, insert=on_mention: insert(),
            )
        )
    chips.extend(
        [
            ft.Container(expand=True),
            # Status telemetry sits inside the input card, after the chips,
            # so it reads as composer chrome, not another transcript line.
            status
            if status is not None
            else ft.Text(hint, size=palette.fs(11), color=palette.text_tertiary),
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
                on_click=lambda _e: submit(),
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
                locked,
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
    outer_content: ft.Control = (
        ft.Column(
            [
                _WorkspaceStrip(
                    palette,
                    content_width=content_width,
                    workspace_name=workspace_name,
                    workspace_path=workspace_path,
                    workspaces=workspaces,
                    is_draft=is_draft,
                    compact=compact,
                    disabled=busy,
                    on_select_workspace=on_select_workspace,
                    on_open_workspace=on_open_workspace,
                    on_create_workspace=on_create_workspace,
                ),
                composer_box,
            ],
            spacing=7,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )
        if workspace_name
        else composer_box
    )
    # Centering aligns the composer with the transcript's reading column; the
    # margins keep it off the window edge when the window is narrow.
    return ft.Container(
        margin=ft.Margin.only(left=24, right=24, top=4, bottom=18),
        alignment=ft.Alignment.CENTER,
        content=outer_content,
    )
