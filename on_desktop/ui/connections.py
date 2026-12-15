"""Connections settings panel: named OpenAI-compatible endpoint profiles.

Each saved connection bundles a provider preset (OpenCode / DeepSeek / OpenAI /
Custom), base URL, model, and API key. Conversations can pick their own
connection from the composer, so several endpoints can stay configured at once.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

import flet as ft

from .theme import MONO_FONT, Palette, mono_style
from .widgets import (
    action_button,
    compact_input,
    compact_toggle,
    empty_status,
    labeled_field,
    pill_tabs,
    provider_badge,
    provider_logo,
    tag,
)


@ft.component
def ConnectionsPanel(
    palette: Palette,
    *,
    connections: tuple[Mapping[str, object], ...] = (),
    presets: tuple[Mapping[str, str], ...] = (),
    any_busy: bool = False,
    on_save: Callable[
        [dict[str, object], str | None, bool], tuple[str, bool]
    ]
    | None = None,
    on_delete: Callable[[str], tuple[str, bool]] | None = None,
    on_set_default: Callable[[str], tuple[str, bool]] | None = None,
):
    preset_list: tuple[Mapping[str, str], ...] = presets
    preset_by_provider = {str(item["provider"]): item for item in preset_list}
    first_provider = str(preset_list[0]["provider"]) if preset_list else "custom"

    # Editing target: None = list only, "" = new connection, name = edit.
    editing, set_editing = ft.use_state("" if not connections else None)
    default_item = next(
        (item for item in connections if item.get("is_default")),
        connections[0] if connections else None,
    )
    default_provider = (
        str(default_item.get("provider", "custom"))
        if default_item
        else first_provider
    )
    if default_provider not in preset_by_provider:
        default_provider = first_provider
    provider, set_provider = ft.use_state(default_provider)
    as_default, set_as_default = ft.use_state(False)
    form_nonce, set_form_nonce = ft.use_state(0)
    status, set_status = ft.use_state(empty_status)
    # Seeds for the uncontrolled form fields. They are also refreshed with the
    # typed values before a validation error re-renders the form, so a failed
    # save never clears what the user just entered.
    name_seed, set_name_seed = ft.use_state("")
    model_seed, set_model_seed = ft.use_state("")
    base_seed, set_base_seed = ft.use_state(
        str(preset_by_provider.get(default_provider, {}).get("base_url", ""))
    )
    key_seed, set_key_seed = ft.use_state("")

    fields_init: dict[str, ft.TextField] = {}
    fields_ref = ft.use_ref(fields_init)
    field_map = fields_ref.current or {}
    fields_ref.current = field_map

    connection_by_name = {str(item["name"]): item for item in connections}

    # Hooks are all registered above; a missing registry is a contract error.
    if not preset_list:
        return ft.Container(
            content=ft.Text(
                "Provider presets are unavailable; check the app configuration.",
                size=palette.fs(11.5),
                color=palette.red,
            ),
            bgcolor=(
                palette.surface if palette.is_dark else palette.surface_raised
            ),
            border_radius=10,
            padding=ft.Padding.all(18),
        )

    def preset_base(provider_id: str) -> str:
        return str(preset_by_provider.get(provider_id, {}).get("base_url", ""))

    def preset_hint(provider_id: str) -> str:
        return str(preset_by_provider.get(provider_id, {}).get("model_hint", "model-name"))

    def preset_label(provider_id: str) -> str:
        return str(
            preset_by_provider.get(provider_id, {}).get(
                "provider_label", provider_id.title() or "Custom"
            )
        )

    def open_new(_e: object = None) -> None:
        pid = default_provider
        set_editing("")
        set_provider(pid)
        set_as_default(not connections)
        set_name_seed("")
        set_model_seed("")
        set_base_seed(preset_base(pid))
        set_key_seed("")
        set_form_nonce(lambda n: n + 1)
        set_status(empty_status())

    def open_edit(item: Mapping[str, object]) -> None:
        name = str(item["name"])
        pid = str(item.get("provider", "custom"))
        if pid not in preset_by_provider:
            pid = "custom" if "custom" in preset_by_provider else default_provider
        set_editing(name)
        set_provider(pid)
        set_as_default(bool(item.get("is_default", False)))
        set_name_seed(name)
        set_model_seed(str(item.get("model", "")))
        set_base_seed(
            preset_base(pid) if pid != "custom" else str(item.get("base_url", ""))
        )
        set_key_seed("")
        set_form_nonce(lambda n: n + 1)
        set_status(empty_status())

    def cancel_edit(_e: object = None) -> None:
        set_editing(None)
        set_key_seed("")
        set_status(empty_status())

    def choose_provider(pid: str) -> None:
        if pid == provider:
            return
        set_provider(pid)
        # Built-in presets lock to their official endpoint; Custom stays editable.
        set_base_seed(preset_base(pid))

    def handle_save(_e: object = None) -> None:
        if on_save is None or any_busy:
            return
        name = (field_map["name"].value or "").strip()
        model = (field_map["model"].value or "").strip()
        base_url = (
            preset_base(provider)
            if provider != "custom"
            else (field_map["base_url"].value or "").strip()
        )
        api_key = (field_map["api_key"].value or "").strip()
        # Seed first: any status update re-renders and would otherwise reset
        # the uncontrolled fields to their previous seeds.
        set_name_seed(name)
        set_model_seed(model)
        set_base_seed(base_url)
        set_key_seed(api_key)

        existing_name = editing if editing else None
        # Core owns validation; its error text returns through the status line.
        connection: dict[str, object] = {
            "name": name,
            "provider": provider,
            "base_url": base_url,
            "model": model,
            "api_key": api_key,
        }
        message, is_error = on_save(connection, existing_name, as_default)
        set_status((message, is_error))
        if not is_error:
            set_editing(None)
            set_key_seed("")

    def handle_delete(name: str) -> None:
        if on_delete is None or any_busy:
            return
        message, is_error = on_delete(name)
        set_status((message, is_error))
        if not is_error and editing == name:
            set_editing(None)

    def handle_default(name: str) -> None:
        if on_set_default is None or any_busy:
            return
        set_status(on_set_default(name))

    # Top card: title, description, and the only global action.
    top_actions: list[ft.Control] = [
        action_button(
            palette,
            "Add connection",
            icon=ft.Icons.ADD_ROUNDED,
            primary=True,
            disabled=any_busy or on_save is None,
            on_click=open_new,
        )
    ]
    status_text, status_error = status
    header_rows: list[ft.Control] = [
        ft.Row(
            [
                ft.Column(
                    [
                        ft.Text(
                            "Connections",
                            size=palette.fs(15),
                            weight=ft.FontWeight.W_600,
                            color=palette.text,
                            style=ft.TextStyle(letter_spacing=-0.25),
                        ),
                        ft.Text(
                            "Saved OpenAI-compatible endpoints. Each "
                            "conversation can use a different one.",
                            size=palette.fs(12),
                            color=palette.text_secondary,
                        ),
                    ],
                    spacing=3,
                    tight=True,
                    expand=True,
                ),
                ft.Row(top_actions, spacing=6, tight=True),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
    ]
    if any_busy:
        header_rows.append(
            ft.Text(
                "Stop active conversations before changing connections.",
                size=palette.fs(11.5),
                weight=ft.FontWeight.W_500,
                color=palette.yellow,
            )
        )
    elif status_text:
        header_rows.append(
            ft.Text(
                status_text,
                size=palette.fs(11.5),
                weight=ft.FontWeight.W_500,
                color=palette.red if status_error else palette.green,
            )
        )

    body: list[ft.Control] = [
        ft.Container(
            content=ft.Column(
                header_rows,
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            bgcolor=(
                palette.surface if palette.is_dark else palette.surface_raised
            ),
            border_radius=10,
            padding=ft.Padding.all(18),
        )
    ]

    # Inline add / edit form.
    if editing is not None:
        seeded = connection_by_name.get(editing) if editing else None
        existing_has_key = bool(seeded.get("has_api_key", False)) if seeded else False
        is_current_default = bool(seeded.get("is_default", False)) if seeded else False

        name_field = compact_input(
            palette,
            "name",
            name_seed,
            hint="Work · OpenCode",
        )
        model_field = compact_input(
            palette,
            "model",
            model_seed,
            hint=preset_hint(provider),
            mono=True,
        )
        base_locked = provider != "custom"
        base_field = compact_input(
            palette,
            "base_url",
            preset_base(provider) if base_locked else base_seed,
            hint=(
                "OpenAI default (https://api.openai.com/v1)"
                if provider == "openai"
                else "https://api.example.com/v1"
            ),
            mono=True,
            read_only=base_locked,
            key=f"base-url-{provider}",
        )
        key_field = compact_input(
            palette,
            "api_key",
            key_seed,
            hint=(
                "Leave blank to keep the stored key"
                if existing_has_key
                else "sk-…"
            ),
            password=True,
            mono=True,
        )
        field_map.update(
            name=name_field,
            model=model_field,
            base_url=base_field,
            api_key=key_field,
        )

        form_rows: list[ft.Control] = [
            ft.Row(
                [
                    ft.Row(
                        [
                            provider_badge(provider, palette, size=32),
                            ft.Column(
                                [
                                    ft.Text(
                                        (
                                            f"Edit · {editing}"
                                            if editing
                                            else "New connection"
                                        ),
                                        size=palette.fs(13.5),
                                        weight=ft.FontWeight.W_600,
                                        color=palette.text,
                                        style=ft.TextStyle(letter_spacing=-0.15),
                                    ),
                                    ft.Text(
                                        f"Provider: {preset_label(provider)}",
                                        size=palette.fs(11),
                                        color=palette.text_tertiary,
                                    ),
                                ],
                                spacing=2,
                                tight=True,
                            ),
                        ],
                        spacing=10,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    pill_tabs(
                        palette,
                        provider,
                        [
                            (
                                str(preset["provider"]),
                                str(
                                    preset.get(
                                        "provider_label",
                                        str(preset["provider"]).title(),
                                    )
                                ),
                            )
                            for preset in preset_list
                        ],
                        choose_provider,
                        disabled=any_busy,
                        data_prefix="provider:",
                        icon_for=lambda key, _active: provider_logo(
                            key, palette, size=13.5
                        ),
                    ),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                wrap=True,
            ),
            ft.Divider(height=1, thickness=1, color=palette.border),
            ft.Row(
                [
                    labeled_field(palette, "Name", name_field, expand=2),
                    labeled_field(palette, "Model", model_field, expand=2),
                ],
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            labeled_field(
                palette,
                "Base URL",
                base_field,
                hint="Preset · read-only" if base_locked else "",
                expand=False,
            ),
            labeled_field(palette, "API key", key_field, expand=False),
            ft.Divider(height=1, thickness=1, color=palette.border),
            ft.Row(
                [
                    compact_toggle(
                        palette,
                        "Set as default",
                        as_default,
                        set_as_default,
                        disabled=any_busy or is_current_default,
                    ),
                    ft.Row(
                        [
                            action_button(
                                palette,
                                "Cancel",
                                disabled=any_busy,
                                on_click=cancel_edit,
                            ),
                            action_button(
                                palette,
                                "Save",
                                primary=True,
                                disabled=any_busy or on_save is None,
                                on_click=handle_save,
                            ),
                        ],
                        spacing=7,
                        tight=True,
                    ),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        ]
        body.append(
            ft.Container(
                key=f"connection-form-{form_nonce}",
                content=ft.Column(
                    form_rows,
                    spacing=13,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
                bgcolor=(
                    palette.surface
                    if palette.is_dark
                    else palette.surface_raised
                ),
                border=ft.Border.only(
                    top=ft.BorderSide(2.5, palette.accent)
                ),
                border_radius=10,
                padding=ft.Padding.all(18),
            )
        )

    if not connections:
        body.append(
            ft.Container(
                content=ft.Text(
                    "No connections configured yet. Add one to start chatting.",
                    size=palette.fs(12),
                    color=palette.text_tertiary,
                ),
                bgcolor=(
                    palette.surface
                    if palette.is_dark
                    else palette.surface_raised
                ),
                border_radius=10,
                padding=ft.Padding.symmetric(horizontal=18, vertical=16),
            )
        )
    else:
        for item in connections:
            item_name = str(item["name"])
            item_provider = str(item.get("provider", "custom"))
            is_default = bool(item.get("is_default"))
            meta: list[ft.Control] = [
                provider_badge(item_provider, palette, size=28),
                ft.Text(
                    item_name,
                    size=palette.fs(13.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text,
                    style=ft.TextStyle(letter_spacing=-0.15),
                ),
                tag(
                    str(
                        item.get("provider_label")
                        or preset_label(item_provider)
                    ),
                    palette.accent,
                    palette.accent_soft,
                    palette=palette,
                ),
            ]
            if is_default:
                meta.append(
                    tag(
                        "default",
                        palette.green,
                        ft.Colors.with_opacity(0.11, palette.green),
                        palette=palette,
                    )
                )
            if not item.get("has_api_key"):
                meta.append(
                    tag(
                        "no key",
                        palette.yellow,
                        ft.Colors.with_opacity(0.12, palette.yellow),
                        palette=palette,
                    )
                )

            actions: list[ft.Control] = []
            if not is_default:
                actions.append(
                    action_button(
                        palette,
                        "Default",
                        icon=ft.Icons.STAR_OUTLINE_ROUNDED,
                        disabled=any_busy or on_set_default is None,
                        on_click=lambda _e, n=item_name: handle_default(n),
                    )
                )
            actions.extend(
                [
                    ft.IconButton(
                        icon=ft.Icons.EDIT_OUTLINED,
                        icon_size=15,
                        icon_color=palette.text_secondary,
                        tooltip="Edit",
                        disabled=any_busy,
                        on_click=lambda _e, s=item: open_edit(s),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        icon_size=15,
                        icon_color=palette.red,
                        tooltip="Delete",
                        disabled=any_busy or on_delete is None,
                        on_click=lambda _e, n=item_name: handle_delete(n),
                    ),
                ]
            )

            card_lines: list[ft.Control] = [
                ft.Row(
                    [
                        ft.Row(
                            meta,
                            spacing=8,
                            wrap=True,
                            expand=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Row(actions, spacing=4, tight=True),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Text(
                                str(item.get("model", "")) or "No model set",
                                size=palette.fs(11.5),
                                color=palette.text_secondary,
                                font_family=MONO_FONT,
                                style=mono_style(
                                    palette,
                                    size=11.5,
                                    weight=ft.FontWeight.W_500,
                                    color=palette.text_secondary,
                                ),
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            ft.Text(
                                str(item.get("base_url", ""))
                                or "OpenAI default endpoint",
                                size=palette.fs(11),
                                color=palette.text_tertiary,
                                font_family=MONO_FONT,
                                style=mono_style(
                                    palette,
                                    size=11,
                                    color=palette.text_tertiary,
                                ),
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                        ],
                        spacing=2,
                        tight=True,
                    ),
                    bgcolor=(
                        palette.code_bg if palette.is_dark else palette.surface
                    ),
                    border_radius=7,
                    padding=ft.Padding.symmetric(horizontal=11, vertical=8),
                ),
            ]
            body.append(
                ft.Container(
                    content=ft.Column(
                        card_lines,
                        spacing=9,
                        tight=True,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    ),
                    bgcolor=(
                        palette.surface
                        if palette.is_dark
                        else palette.surface_raised
                    ),
                    border=(
                        ft.Border.only(left=ft.BorderSide(3, palette.green))
                        if is_default
                        else None
                    ),
                    border_radius=10,
                    padding=ft.Padding.symmetric(horizontal=16, vertical=13),
                )
            )

    return ft.Column(
        body,
        spacing=12,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
