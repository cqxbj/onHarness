"""Connections settings panel: saved OpenAI-compatible endpoints and API keys.

Each connection owns its endpoint credentials (provider preset, name, base URL,
and API key) and its own default model. Context windows come from each model's
``/models`` metadata (falling back to the runtime default when unreported).
Adding or editing a connection opens an imperative modal ``AlertDialog`` mounted
via ``page.show_dialog`` outside the ``@ft.component`` render tree.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import flet as ft

from ..formatting import format_context_window
from .theme import (
    MONO_FONT,
    RADIUS_CARD,
    RADIUS_CONTROL,
    Palette,
    mono_style,
)
from .widgets import (
    action_button,
    compact_input,
    empty_status,
    icon_action_button,
    icon_tile,
    labeled_field,
    pill_tabs,
    provider_badge,
    provider_logo,
    settings_header,
    tag,
)


def build_connection_dialog(
    palette: Palette,
    *,
    presets: tuple[Any, ...],
    existing: Any | None = None,
    default_provider: str = "custom",
    initial_set_default: bool = False,
    context_window_max: int = 1_000_000,  # noqa: ARG001 - kept for caller compatibility
    on_save: Callable[[dict[str, object], str | None, bool], tuple[str, bool]],
    on_close: Callable[[], None],
) -> ft.AlertDialog:
    """Build a clean, minimalist modal ``AlertDialog`` to add or edit a connection."""
    preset_by_provider = {str(item.provider): item for item in presets}
    first_provider = str(presets[0].provider) if presets else "custom"

    def _preset_base(provider_id: str) -> str:
        preset = preset_by_provider.get(provider_id)
        return str(preset.base_url) if preset is not None else ""

    def _preset_label(provider_id: str) -> str:
        preset = preset_by_provider.get(provider_id)
        if preset is not None:
            return str(preset.provider_label or provider_id.title() or "Custom")
        return provider_id.title() or "Custom"

    def _base_hint(provider_id: str) -> str:
        if provider_id == "openai":
            return "OpenAI default (https://api.openai.com/v1)"
        return "https://api.example.com/v1"

    is_edit = existing is not None
    existing_name = str(existing.name) if is_edit else None
    existing_has_key = bool(existing.has_api_key) if is_edit else False
    is_current_default = bool(existing.is_default) if is_edit else False

    start_provider = (
        str(existing.provider or "custom")
        if is_edit
        else (default_provider if default_provider in preset_by_provider else first_provider)
    )
    if start_provider not in preset_by_provider:
        start_provider = "custom" if "custom" in preset_by_provider else first_provider

    start_base = (
        _preset_base(start_provider)
        if start_provider != "custom"
        else (str(existing.base_url) if is_edit else "")
    )

    state: dict[str, Any] = {
        "provider": start_provider,
        "set_default": bool(existing.is_default) if is_edit else bool(initial_set_default),
        "error": "",
        "closed": False,
    }

    badge_host = ft.Container()
    tabs_host = ft.Container()
    base_hint_label = ft.Text(
        "",
        size=palette.fs(10.5),
        color=palette.text_tertiary,
        font_family=MONO_FONT,
    )
    error_text = ft.Text("", size=palette.fs(11), color=palette.red, visible=False)

    name_field = compact_input(
        palette,
        "name",
        str(existing.name) if is_edit else "",
        hint="Work · OpenCode",
    )
    base_field = compact_input(
        palette,
        "base_url",
        start_base,
        hint=_base_hint(start_provider),
        mono=True,
        read_only=(start_provider != "custom"),
    )
    key_field = compact_input(
        palette,
        "api_key",
        "",
        hint=("Leave blank to keep the stored key" if existing_has_key else "sk-…"),
        password=True,
        mono=True,
    )

    default_check_box = ft.Container(
        width=13,
        height=13,
        border_radius=3.5,
        alignment=ft.Alignment.CENTER,
    )
    default_label = ft.Text(
        "Set as default",
        size=palette.fs(11.5),
        weight=ft.FontWeight.W_500,
    )
    default_toggle = ft.Container(
        data="conn-set-default",
        height=28,
        padding=ft.Padding.symmetric(horizontal=2),
        alignment=ft.Alignment.CENTER,
        opacity=(0.5 if is_current_default else 1.0),
        content=ft.Row(
            [default_check_box, default_label],
            spacing=6,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    dialog_ref: dict[str, ft.AlertDialog] = {}

    def _safe_update() -> None:
        if state["closed"]:
            return
        dlg = dialog_ref.get("dialog")
        if dlg is None:
            return
        try:
            dlg.update()
        except Exception:  # noqa: BLE001 - dialog may already be detached
            pass

    def _close() -> None:
        if state["closed"]:
            return
        state["closed"] = True
        on_close()

    def _sync_default_toggle() -> None:
        checked = bool(state["set_default"])
        default_check_box.bgcolor = palette.accent if checked else ft.Colors.TRANSPARENT
        default_check_box.border = (
            None if checked else ft.Border.all(1.2, palette.border_strong)
        )
        default_check_box.content = (
            ft.Icon(ft.Icons.CHECK_ROUNDED, size=9.5, color=palette.accent_text)
            if checked
            else None
        )
        default_label.color = palette.text if checked else palette.text_secondary
        default_label.weight = ft.FontWeight.W_600 if checked else ft.FontWeight.W_500

    def _on_default_toggle(_e: object) -> None:
        if is_current_default:
            return
        state["set_default"] = not bool(state["set_default"])
        _sync_default_toggle()
        _safe_update()

    default_toggle.on_click = None if is_current_default else _on_default_toggle

    def _sync_provider() -> None:
        pid = str(state["provider"])
        base_locked = pid != "custom"
        badge_host.content = provider_badge(pid, palette, size=28)
        base_hint_label.value = "Preset · read-only" if base_locked else ""
        base_hint_label.visible = base_locked
        base_field.read_only = base_locked
        base_field.hint_text = _base_hint(pid)
        base_field.fill_color = (
            palette.code_bg if (base_locked or palette.is_dark) else palette.surface
        )
        base_field.border_color = palette.border if base_locked else "transparent"
        tabs_host.content = pill_tabs(
            palette,
            pid,
            [
                (
                    str(preset.provider),
                    str(preset.provider_label or str(preset.provider).title()),
                )
                for preset in presets
            ],
            _choose_provider,
            data_prefix="provider:",
            icon_for=lambda key, _active: provider_logo(key, palette, size=13),
        )

    def _choose_provider(pid: str) -> None:
        if pid == state["provider"]:
            return
        state["provider"] = pid
        state["error"] = ""
        error_text.visible = False
        base_field.value = _preset_base(pid)
        _sync_provider()
        _safe_update()

    def _set_error(message: str) -> None:
        state["error"] = message
        error_text.value = message
        error_text.visible = bool(message)
        _safe_update()

    def _handle_save(_e: object = None) -> None:
        if state["closed"]:
            return
        pid = str(state["provider"])
        name = (name_field.value or "").strip()
        base_url = (
            _preset_base(pid) if pid != "custom" else (base_field.value or "").strip()
        )
        api_key = (key_field.value or "").strip()

        connection: dict[str, object] = {
            "name": name,
            "provider": pid,
            "base_url": base_url,
            "api_key": api_key,
        }
        message, is_error = on_save(connection, existing_name, bool(state["set_default"]))
        if is_error:
            _set_error(message)
            return
        _close()

    _sync_default_toggle()
    _sync_provider()

    close_btn = icon_action_button(
        palette,
        ft.Icons.CLOSE_ROUNDED,
        tooltip="Close",
        on_click=lambda _e: _close(),
    )
    close_btn.padding = ft.Padding.all(4)

    header = ft.Row(
        [
            ft.Row(
                [
                    badge_host,
                    ft.Text(
                        f"Edit · {existing_name}" if existing_name else "Add connection",
                        size=palette.fs(14.5),
                        weight=ft.FontWeight.W_600,
                        color=palette.text,
                        style=ft.TextStyle(letter_spacing=-0.2),
                    ),
                ],
                spacing=9,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            close_btn,
        ],
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    base_section = ft.Column(
        [
            ft.Row(
                [
                    ft.Text(
                        "Base URL",
                        size=palette.fs(11.5),
                        weight=ft.FontWeight.W_600,
                        color=palette.text_secondary,
                    ),
                    base_hint_label,
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            base_field,
        ],
        spacing=5,
        tight=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )

    cancel_btn = ft.Container(
        data="Cancel",
        height=28,
        padding=ft.Padding.symmetric(horizontal=10),
        alignment=ft.Alignment.CENTER,
        on_click=lambda _e: _close(),
        content=ft.Text(
            "Cancel",
            size=palette.fs(11.5),
            weight=ft.FontWeight.W_500,
            color=palette.text_secondary,
        ),
    )
    submit_label = "Save" if is_edit else "Add"
    save_btn = ft.Container(
        data=submit_label,
        height=28,
        bgcolor=palette.accent,
        border_radius=7,
        padding=ft.Padding.symmetric(horizontal=14),
        alignment=ft.Alignment.CENTER,
        on_click=_handle_save,
        content=ft.Text(
            submit_label,
            size=palette.fs(11.5),
            weight=ft.FontWeight.W_600,
            color=palette.accent_text,
        ),
    )

    footer = ft.Row(
        [
            default_toggle,
            ft.Row([cancel_btn, save_btn], spacing=8, tight=True),
        ],
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    dialog = ft.AlertDialog(
        modal=False,
        bgcolor=(palette.surface if palette.is_dark else palette.surface_raised),
        shape=ft.RoundedRectangleBorder(radius=14),
        actions_padding=0,
        content_padding=ft.Padding.all(18),
        content=ft.Container(
            width=480,
            content=ft.Column(
                [
                    header,
                    tabs_host,
                    labeled_field(palette, "Name", name_field, expand=False),
                    base_section,
                    labeled_field(palette, "API key", key_field, expand=False),
                    error_text,
                    ft.Divider(height=1, thickness=1, color=palette.border),
                    footer,
                ],
                spacing=11,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        ),
        on_dismiss=lambda _e: _close(),
    )
    dialog_ref["dialog"] = dialog
    return dialog


@ft.component
def ConnectionsPanel(
    palette: Palette,
    *,
    connections: tuple[Any, ...] = (),
    presets: tuple[Any, ...] = (),
    context_window_max: int = 1_000_000,
    on_save: Callable[[dict[str, object], str | None, bool], tuple[str, bool]] | None = None,
    on_delete: Callable[[str], tuple[str, bool]] | None = None,
    on_set_default: Callable[[str], tuple[str, bool]] | None = None,
    on_pick_default_model: Callable[[str], None] | None = None,
):
    preset_list: tuple[Any, ...] = presets
    preset_by_provider = {str(item.provider): item for item in preset_list}
    first_provider = str(preset_list[0].provider) if preset_list else "custom"
    default_item = next(
        (item for item in connections if item.is_default),
        connections[0] if connections else None,
    )
    default_provider = (default_item.provider or "custom") if default_item else first_provider
    if default_provider not in preset_by_provider:
        default_provider = first_provider

    status, set_status = ft.use_state(empty_status)

    if not preset_list:
        return ft.Container(
            content=ft.Text(
                "Provider presets are unavailable; check the app configuration.",
                size=palette.fs(11.5),
                color=palette.red,
            ),
            bgcolor=(palette.surface if palette.is_dark else palette.surface_raised),
            border=ft.Border.all(1, palette.border),
            border_radius=RADIUS_CARD,
            padding=ft.Padding.all(18),
        )

    def preset_label(provider_id: str) -> str:
        preset = preset_by_provider.get(provider_id)
        if preset is not None:
            return str(preset.provider_label or provider_id.title() or "Custom")
        return provider_id.title() or "Custom"

    def _open_dialog(existing: Any | None) -> None:
        if on_save is None:
            return
        try:
            page = ft.context.page
        except RuntimeError:
            return
        closed = False

        def _close() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            page.pop_dialog()

        def _save(
            connection: dict[str, object],
            existing_name: str | None,
            set_default: bool,
        ) -> tuple[str, bool]:
            message, is_error = on_save(connection, existing_name, set_default)
            set_status((message, is_error))
            if not is_error and existing is None and on_pick_default_model is not None:
                saved_name = str(connection.get("name", "") or "").strip()
                if saved_name:
                    _close()
                    on_pick_default_model(saved_name)
            return message, is_error

        dialog = build_connection_dialog(
            palette,
            presets=preset_list,
            existing=existing,
            default_provider=default_provider,
            initial_set_default=(not connections if existing is None else False),
            context_window_max=context_window_max,
            on_save=_save,
            on_close=_close,
        )
        page.show_dialog(dialog)

    def handle_delete(name: str) -> None:
        if on_delete is None:
            return
        set_status(on_delete(name))

    def handle_default(name: str) -> None:
        if on_set_default is None:
            return
        set_status(on_set_default(name))

    status_text, status_error = status
    body: list[ft.Control] = [
        settings_header(
            palette,
            icon=ft.Icons.KEY_ROUNDED,
            title="Connections",
            meta=(f"{len(connections)} saved" if connections else ""),
            description="Saved endpoints and API keys. Pick models from the composer.",
            actions=[
                action_button(
                    palette,
                    "Add connection",
                    icon=ft.Icons.ADD_ROUNDED,
                    primary=True,
                    disabled=on_save is None,
                    on_click=lambda _e: _open_dialog(None),
                )
            ],
            notice=((status_text, palette.red) if status_text and status_error else None),
        )
    ]

    if not connections:
        body.append(
            ft.Container(
                content=ft.Row(
                    [
                        icon_tile(palette, ft.Icons.KEY_ROUNDED, size=28),
                        ft.Text(
                            "No connections configured yet. Add an endpoint, then pick any model.",
                            size=palette.fs(12),
                            color=palette.text_secondary,
                            expand=True,
                        ),
                    ],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=(palette.surface if palette.is_dark else palette.surface_raised),
                border=ft.Border.all(1, palette.border),
                border_radius=RADIUS_CARD,
                padding=ft.Padding.symmetric(horizontal=16, vertical=14),
            )
        )
    else:
        for item in connections:
            item_name = str(item.name)
            item_provider = str(item.provider or "custom")
            is_default = bool(item.is_default)

            provider_text = str(item.provider_label or preset_label(item_provider))
            title_tags: list[ft.Control] = [
                ft.Text(
                    item_name,
                    size=palette.fs(13.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text,
                    style=ft.TextStyle(letter_spacing=-0.15),
                ),
            ]
            if provider_text.casefold() != item_name.casefold():
                title_tags.append(
                    tag(
                        provider_text,
                        palette.text_secondary,
                        palette.surface_hover,
                        palette=palette,
                    )
                )

            header_left = ft.Row(
                [
                    provider_badge(item_provider, palette, size=32),
                    ft.Column(
                        [
                            ft.Row(
                                title_tags,
                                spacing=7,
                                wrap=True,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Text(
                                str(item.base_url) or "OpenAI default endpoint",
                                size=palette.fs(10.5),
                                color=palette.text_tertiary,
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
                        spacing=2,
                        tight=True,
                        expand=True,
                    ),
                ],
                spacing=10,
                expand=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )

            # Radio-style slot in the top-right: unmistakably scopes to the whole connection.
            if is_default:
                default_control: ft.Control = ft.Container(
                    data="conn-default-badge",
                    height=26,
                    bgcolor=palette.accent_soft,
                    border_radius=13,
                    padding=ft.Padding.symmetric(horizontal=10),
                    alignment=ft.Alignment.CENTER,
                    content=ft.Row(
                        [
                            ft.Icon(
                                ft.Icons.RADIO_BUTTON_CHECKED_ROUNDED,
                                size=13,
                                color=palette.accent,
                            ),
                            ft.Text(
                                "Default provider",
                                size=palette.fs(11),
                                weight=ft.FontWeight.W_600,
                                color=palette.accent,
                            ),
                        ],
                        spacing=5,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            else:
                default_control = ft.Container(
                    data="conn-set-default-btn",
                    height=26,
                    border_radius=13,
                    padding=ft.Padding.symmetric(horizontal=9),
                    alignment=ft.Alignment.CENTER,
                    ink=(on_set_default is not None),
                    opacity=(0.45 if on_set_default is None else 1.0),
                    on_click=(
                        None
                        if on_set_default is None
                        else (lambda _e, n=item_name: handle_default(n))
                    ),
                    content=ft.Row(
                        [
                            ft.Icon(
                                ft.Icons.RADIO_BUTTON_UNCHECKED_ROUNDED,
                                size=13,
                                color=palette.text_tertiary,
                            ),
                            ft.Text(
                                "Default provider",
                                size=palette.fs(11),
                                weight=ft.FontWeight.W_500,
                                color=palette.text_secondary,
                            ),
                        ],
                        spacing=5,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )

            actions: list[ft.Control] = [
                default_control,
                icon_action_button(
                    palette,
                    ft.Icons.EDIT_OUTLINED,
                    tooltip="Edit connection",
                    on_click=lambda _e, s=item: _open_dialog(s),
                ),
                icon_action_button(
                    palette,
                    ft.Icons.DELETE_OUTLINE,
                    tooltip="Delete connection",
                    disabled=on_delete is None,
                    on_click=lambda _e, n=item_name: handle_delete(n),
                ),
            ]

            # Fixed-width select control aligned flush right across every card.
            item_default_model = str(getattr(item, "default_model", "") or "")
            item_ctx = format_context_window(getattr(item, "default_context_window", None))
            select_left: list[ft.Control] = [
                ft.Icon(
                    ft.Icons.PSYCHOLOGY_OUTLINED,
                    size=14.5,
                    color=palette.text_tertiary,
                ),
                ft.Text(
                    item_default_model or "Select model",
                    size=palette.fs(11.5),
                    color=(palette.text if item_default_model else palette.text_tertiary),
                    font_family=(MONO_FONT if item_default_model else None),
                    weight=(ft.FontWeight.W_500 if item_default_model else ft.FontWeight.W_400),
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
            ]
            select_right: list[ft.Control] = []
            if item_default_model and item_ctx:
                select_right.append(
                    ft.Text(
                        item_ctx,
                        size=palette.fs(10.5),
                        font_family=MONO_FONT,
                        style=mono_style(
                            palette,
                            size=10.5,
                            color=palette.text_tertiary,
                        ),
                    )
                )
            select_right.append(
                ft.Icon(
                    ft.Icons.UNFOLD_MORE_ROUNDED,
                    size=15,
                    color=palette.text_tertiary,
                )
            )

            model_select = ft.Container(
                data=f"conn-pick-model:{item_name}",
                width=280,
                height=32,
                bgcolor=(palette.code_bg if palette.is_dark else palette.surface),
                border_radius=RADIUS_CONTROL,
                border=ft.Border.all(
                    1,
                    ft.Colors.with_opacity(0.65, palette.border),
                ),
                padding=ft.Padding.only(left=10, right=7),
                ink=(on_pick_default_model is not None),
                on_click=(
                    None
                    if on_pick_default_model is None
                    else (lambda _e, n=item_name: on_pick_default_model(n))
                ),
                content=ft.Row(
                    [
                        ft.Row(
                            select_left,
                            spacing=7,
                            expand=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Row(
                            select_right,
                            spacing=6,
                            tight=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=8,
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )

            model_group = ft.Row(
                [
                    ft.Text(
                        "Default model",
                        size=palette.fs(11.5),
                        weight=ft.FontWeight.W_500,
                        color=palette.text_secondary,
                    ),
                    model_select,
                ],
                spacing=10,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )

            if item.has_api_key:
                model_row = ft.Row(
                    [model_group],
                    alignment=ft.MainAxisAlignment.END,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            else:
                model_row = ft.Row(
                    [
                        ft.Row(
                            [
                                ft.Container(
                                    width=6,
                                    height=6,
                                    border_radius=3,
                                    bgcolor=palette.yellow,
                                ),
                                ft.Text(
                                    "No API key",
                                    size=palette.fs(11),
                                    weight=ft.FontWeight.W_500,
                                    color=palette.yellow,
                                ),
                            ],
                            spacing=6,
                            tight=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        model_group,
                    ],
                    spacing=12,
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )

            body.append(
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    header_left,
                                    ft.Row(
                                        actions,
                                        spacing=2,
                                        tight=True,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                ],
                                spacing=10,
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Divider(height=1, thickness=1, color=palette.border),
                            model_row,
                        ],
                        spacing=11,
                        tight=True,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    ),
                    bgcolor=(palette.surface if palette.is_dark else palette.surface_raised),
                    border=ft.Border(
                        left=ft.BorderSide(
                            3 if is_default else 1,
                            palette.accent if is_default else palette.border,
                        ),
                        top=ft.BorderSide(1, palette.border),
                        right=ft.BorderSide(1, palette.border),
                        bottom=ft.BorderSide(1, palette.border),
                    ),
                    border_radius=RADIUS_CARD,
                    padding=ft.Padding.symmetric(horizontal=16, vertical=13),
                )
            )

    return ft.Column(
        body,
        spacing=14,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
