"""MCP settings panel: compact server management, live status, and tools."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping

import flet as ft

from .theme import MONO_FONT, Palette, mono_style
from .widgets import (
    action_button,
    compact_input,
    compact_toggle,
    empty_status,
    labeled_field,
    pill_tabs,
    tag,
)

_DEFAULT_TIMEOUT_S = 60.0
_DEFAULT_TRANSPORTS: tuple[str, ...] = ("stdio", "streamable_http", "sse")

_TRANSPORT_LABELS: dict[str, str] = {
    "stdio": "Stdio",
    "streamable_http": "HTTP",
    "sse": "SSE",
}


def _parse_pairs(text: str, sep: str, label: str) -> tuple[tuple[str, str], ...]:
    """Parse ``KEY=VALUE`` or ``Name: value`` lines into immutable pairs."""
    pairs: list[tuple[str, str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if sep not in line:
            raise ValueError(f"{label} line must use '{sep}': {line}")
        key, value = line.split(sep, 1)
        key = key.strip()
        if not key:
            raise ValueError(f"{label} key cannot be empty")
        pairs.append((key, value.strip() if sep == ":" else value))
    return tuple(pairs)


def _status_dot_and_label(
    status: Mapping[str, object], palette: Palette
) -> ft.Container:
    state = str(status.get("state", ""))
    if state == "connected":
        tools = status.get("tools", ())
        count = len(tools) if isinstance(tools, (tuple, list)) else 0
        color = palette.green
        label = f"Connected · {count} tool{'s' if count != 1 else ''}"
    elif state == "error":
        color = palette.red
        label = "Error"
    elif state == "connecting":
        color = palette.yellow
        label = "Connecting"
    else:
        color = palette.text_tertiary
        label = "Disabled"
    return ft.Container(
        content=ft.Row(
            [
                ft.Container(
                    width=6, height=6, bgcolor=color, border_radius=999
                ),
                ft.Text(
                    label, size=palette.fs(10.5), weight=ft.FontWeight.W_600, color=color
                ),
            ],
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=ft.Colors.with_opacity(0.11, color),
        border_radius=999,
        padding=ft.Padding.symmetric(horizontal=8, vertical=2.5),
    )


@ft.component
def McpPanel(
    palette: Palette,
    *,
    servers: tuple[Mapping[str, object], ...] = (),
    transport_choices: tuple[str, ...] = _DEFAULT_TRANSPORTS,
    config_path: str = "",
    service_idle: bool = True,
    on_open_config_folder: Callable[[], None] | None = None,
    on_save_server: Callable[[dict[str, object], str | None], Awaitable[tuple[str, bool]]]
    | None = None,
    on_set_server_enabled: Callable[[str, bool], Awaitable[tuple[str, bool]]] | None = None,
    on_delete_server: Callable[[str], Awaitable[tuple[str, bool]]] | None = None,
    on_reload: Callable[[], Awaitable[tuple[str, bool]]] | None = None,
):
    editing_target, set_editing_target = ft.use_state(None)  # None | "" (new) | server name
    form_nonce, set_form_nonce = ft.use_state(0)
    transport, set_transport = ft.use_state("stdio")
    enabled_val, set_enabled_val = ft.use_state(True)
    auto_approve_val, set_auto_approve_val = ft.use_state(False)
    working, set_working = ft.use_state(False)
    status, set_status = ft.use_state(empty_status)

    fields_init: dict[str, ft.TextField] = {}
    fields_ref = ft.use_ref(fields_init)
    field_map = fields_ref.current or {}
    fields_ref.current = field_map

    server_by_name = {str(item["name"]): item for item in servers}

    def open_new(_e: object = None) -> None:
        set_editing_target("")
        set_transport("stdio")
        set_enabled_val(True)
        set_auto_approve_val(False)
        set_form_nonce(lambda n: n + 1)
        set_status(empty_status())

    def open_edit(srv: Mapping[str, object]) -> None:
        set_editing_target(str(srv["name"]))
        set_transport(str(srv.get("transport", "stdio")))
        set_enabled_val(bool(srv.get("enabled", True)))
        set_auto_approve_val(bool(srv.get("auto_approve", False)))
        set_form_nonce(lambda n: n + 1)
        set_status(empty_status())

    def cancel_edit(_e: object = None) -> None:
        set_editing_target(None)
        set_status(empty_status())

    async def handle_reload(_e: object = None) -> None:
        if on_reload is None or working:
            return
        set_working(True)
        set_status(("Reloading MCP servers…", False))
        try:
            set_status(await on_reload())
        finally:
            set_working(False)

    async def handle_set_enabled(name: str, enabled: bool) -> None:
        if on_set_server_enabled is None or working:
            return
        set_working(True)
        try:
            set_status(await on_set_server_enabled(name, enabled))
        finally:
            set_working(False)

    async def handle_delete(name: str) -> None:
        if on_delete_server is None or working:
            return
        set_working(True)
        try:
            result = await on_delete_server(name)
            set_status(result)
            if not result[1] and editing_target == name:
                set_editing_target(None)
        finally:
            set_working(False)

    async def handle_save(_e: object = None) -> None:
        if on_save_server is None or working:
            return
        name = (field_map["name"].value or "").strip()
        if not name:
            set_status(("Server name is required", True))
            return
        existing_name = editing_target if editing_target else None
        if name in server_by_name and name != existing_name:
            set_status((f"Server '{name}' already exists", True))
            return

        raw_timeout = (field_map["timeout"].value or "").strip()
        try:
            timeout_s = float(raw_timeout) if raw_timeout else _DEFAULT_TIMEOUT_S
        except ValueError:
            set_status(("Timeout must be a number", True))
            return

        selected_transport = (
            transport if transport in transport_choices else "stdio"
        )
        try:
            if selected_transport == "stdio":
                command = (field_map["command"].value or "").strip()
                if not command:
                    raise ValueError(f"stdio MCP server '{name}' requires command")
                args = tuple(
                    line.strip()
                    for line in (field_map["args"].value or "").splitlines()
                    if line.strip()
                )
                cwd_text = (field_map["cwd"].value or "").strip()
                env = _parse_pairs(field_map["env"].value or "", "=", "Environment")
                updated: dict[str, object] = {
                    "name": name,
                    "transport": "stdio",
                    "command": command,
                    "args": args,
                    "cwd": cwd_text or None,
                    "env": env,
                    "enabled": enabled_val,
                    "auto_approve": auto_approve_val,
                    "timeout_s": timeout_s,
                }
            else:
                url = (field_map["url"].value or "").strip()
                if not url:
                    raise ValueError(
                        f"{selected_transport} MCP server '{name}' requires url"
                    )
                headers = _parse_pairs(field_map["headers"].value or "", ":", "Header")
                updated = {
                    "name": name,
                    "transport": selected_transport,
                    "url": url,
                    "headers": headers,
                    "enabled": enabled_val,
                    "auto_approve": auto_approve_val,
                    "timeout_s": timeout_s,
                }
        except ValueError as exc:
            set_status((str(exc), True))
            return

        set_working(True)
        set_status(("Saving and connecting…", False))
        try:
            result = await on_save_server(updated, existing_name)
            set_status(result)
            if not result[1]:
                set_editing_target(None)
        finally:
            set_working(False)

    # Top bar: title + compact actions + subtle config path line.
    top_actions: list[ft.Control] = [
        action_button(
            palette,
            "Add server",
            icon=ft.Icons.ADD_ROUNDED,
            primary=True,
            disabled=working or not service_idle,
            on_click=open_new,
        ),
        action_button(
            palette,
            "Reload",
            icon=ft.Icons.REFRESH_ROUNDED,
            disabled=working or not service_idle or on_reload is None,
            on_click=handle_reload,
        ),
    ]
    if on_open_config_folder is not None:
        top_actions.append(
            action_button(
                palette,
                "Folder",
                icon=ft.Icons.FOLDER_OPEN_ROUNDED,
                on_click=lambda _e: on_open_config_folder(),
            )
        )

    status_text, status_error = status
    header_rows: list[ft.Control] = [
        ft.Row(
            [
                ft.Column(
                    [
                        ft.Text(
                            "MCP Servers",
                            size=palette.fs(15),
                            weight=ft.FontWeight.W_600,
                            color=palette.text,
                            style=ft.TextStyle(letter_spacing=-0.25),
                        ),
                        ft.Text(
                            (
                                "External tools available in auto and confirm modes "
                                "(disabled in plan mode)."
                            ),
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
        ),
        ft.Container(
            content=ft.Row(
                [
                    ft.Icon(
                        ft.Icons.DESCRIPTION_OUTLINED,
                        size=13.5,
                        color=palette.text_tertiary,
                    ),
                    ft.Text(
                        config_path or "~/.on-harness/mcp.json",
                        size=palette.fs(11),
                        color=palette.text_tertiary,
                        font_family=MONO_FONT,
                        style=mono_style(
                            palette, size=11, color=palette.text_tertiary
                        ),
                        selectable=True,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        expand=True,
                    ),
                ],
                spacing=7,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=palette.code_bg if palette.is_dark else palette.surface,
            border_radius=7,
            padding=ft.Padding.symmetric(horizontal=11, vertical=7),
        ),
    ]
    if not service_idle:
        header_rows.append(
            ft.Text(
                "Stop active conversations before changing or reloading MCP servers.",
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
                spacing=11,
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

    # Compact 2-column inline Add / Edit form.
    if editing_target is not None:
        seed = server_by_name.get(editing_target) if editing_target else None
        seed_timeout = (
            float(seed.get("timeout_s", _DEFAULT_TIMEOUT_S))
            if seed
            else _DEFAULT_TIMEOUT_S
        )
        timeout_default = (
            str(int(seed_timeout)) if seed_timeout.is_integer() else str(seed_timeout)
        )
        seed_args = seed.get("args", ()) if seed else ()
        seed_env = seed.get("env", ()) if seed else ()
        seed_headers = seed.get("headers", ()) if seed else ()

        name_field = compact_input(
            palette, "name", str(seed["name"]) if seed else "", hint="filesystem"
        )
        timeout_field = compact_input(
            palette, "timeout", timeout_default, hint="60", mono=True
        )
        command_field = compact_input(
            palette,
            "command",
            str(seed.get("command", "")) if seed else "",
            hint="npx / uvx",
            mono=True,
        )
        cwd_field = compact_input(
            palette,
            "cwd",
            str(seed.get("cwd") or "") if seed else "",
            hint="/optional/working/dir",
            mono=True,
        )
        args_field = compact_input(
            palette,
            "args",
            "\n".join(str(a) for a in seed_args)
            if isinstance(seed_args, (tuple, list))
            else "",
            hint="-y\n@modelcontextprotocol/server-filesystem",
            multiline=True,
        )
        env_field = compact_input(
            palette,
            "env",
            "\n".join(f"{k}={v}" for k, v in seed_env)
            if isinstance(seed_env, (tuple, list))
            else "",
            hint="API_KEY=...",
            multiline=True,
        )
        url_field = compact_input(
            palette,
            "url",
            str(seed.get("url", "")) if seed else "",
            hint="https://example.com/mcp",
            mono=True,
        )
        headers_field = compact_input(
            palette,
            "headers",
            "\n".join(f"{k}: {v}" for k, v in seed_headers)
            if isinstance(seed_headers, (tuple, list))
            else "",
            hint="Authorization: Bearer ...",
            multiline=True,
        )
        field_map.update(
            name=name_field,
            timeout=timeout_field,
            command=command_field,
            cwd=cwd_field,
            args=args_field,
            env=env_field,
            url=url_field,
            headers=headers_field,
        )

        form_rows: list[ft.Control] = [
            ft.Row(
                [
                    ft.Text(
                        f"Edit · {editing_target}"
                        if editing_target
                        else "New MCP Server",
                        size=palette.fs(13.5),
                        weight=ft.FontWeight.W_600,
                        color=palette.text,
                        style=ft.TextStyle(letter_spacing=-0.15),
                    ),
                    pill_tabs(
                        palette,
                        transport,
                        [
                            (choice, _TRANSPORT_LABELS.get(choice, choice))
                            for choice in transport_choices
                        ],
                        set_transport,
                    ),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            ft.Divider(height=1, thickness=1, color=palette.border),
            ft.Row(
                [
                    labeled_field(palette, "Name", name_field, expand=3),
                    labeled_field(
                        palette, "Timeout", timeout_field, hint="sec", expand=1
                    ),
                ],
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
        ]

        if transport == "stdio":
            form_rows.extend(
                [
                    ft.Row(
                        [
                            labeled_field(
                                palette, "Command", command_field, expand=2
                            ),
                            labeled_field(
                                palette,
                                "Working dir",
                                cwd_field,
                                hint="optional",
                                expand=2,
                            ),
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                    ),
                    ft.Row(
                        [
                            labeled_field(
                                palette,
                                "Arguments",
                                args_field,
                                hint="one per line",
                                expand=1,
                            ),
                            labeled_field(
                                palette,
                                "Environment",
                                env_field,
                                hint="KEY=VALUE",
                                expand=1,
                            ),
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                    ),
                ]
            )
        else:
            form_rows.extend(
                [
                    labeled_field(
                        palette, "Server URL", url_field, expand=False
                    ),
                    labeled_field(
                        palette,
                        "Headers",
                        headers_field,
                        hint="Name: value, one per line",
                        expand=False,
                    ),
                ]
            )

        form_rows.extend(
            [
                ft.Divider(height=1, thickness=1, color=palette.border),
                ft.Row(
                    [
                        ft.Row(
                            [
                                compact_toggle(
                                    palette,
                                    "Enabled",
                                    enabled_val,
                                    set_enabled_val,
                                ),
                                compact_toggle(
                                    palette,
                                    "Auto-approve",
                                    auto_approve_val,
                                    set_auto_approve_val,
                                ),
                            ],
                            spacing=14,
                            tight=True,
                        ),
                        ft.Row(
                            [
                                action_button(
                                    palette,
                                    "Cancel",
                                    disabled=working,
                                    on_click=cancel_edit,
                                ),
                                action_button(
                                    palette,
                                    "Save",
                                    primary=True,
                                    disabled=working or not service_idle,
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
        )

        body.append(
            ft.Container(
                key=f"mcp-form-{form_nonce}",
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

    # Configured servers list.
    if not servers:
        body.append(
            ft.Container(
                content=ft.Text(
                    "No MCP servers configured yet. Click 'Add server' to connect one.",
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
        for st in servers:
            srv_name = str(st["name"])
            st_transport = str(st.get("transport", ""))
            st_state = str(st.get("state", ""))
            meta: list[ft.Control] = [
                ft.Text(
                    srv_name,
                    size=palette.fs(13.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text,
                    style=ft.TextStyle(letter_spacing=-0.15),
                ),
                tag(
                    _TRANSPORT_LABELS.get(st_transport, st_transport),
                    palette.accent,
                    palette.accent_soft,
                    palette=palette,
                ),
                _status_dot_and_label(st, palette),
            ]
            if st.get("auto_approve"):
                meta.append(
                    tag(
                        "auto-approve",
                        palette.yellow,
                        ft.Colors.with_opacity(0.12, palette.yellow),
                        palette=palette,
                    )
                )

            def _make_set_enabled(server_name: str):
                async def _on_change(e: ft.Event[ft.Switch]) -> None:
                    await handle_set_enabled(server_name, bool(e.control.value))

                return _on_change

            def _make_delete(server_name: str):
                async def _on_click(_e: object = None) -> None:
                    await handle_delete(server_name)

                return _on_click

            card_actions: list[ft.Control] = [
                ft.Switch(
                    value=bool(st.get("enabled", True)),
                    scale=0.72,
                    active_color=palette.accent,
                    disabled=working or not service_idle or on_set_server_enabled is None,
                    on_change=_make_set_enabled(srv_name),
                ),
                ft.IconButton(
                    icon=ft.Icons.EDIT_OUTLINED,
                    icon_size=15,
                    icon_color=palette.text_secondary,
                    tooltip="Edit",
                    disabled=working or not service_idle,
                    on_click=lambda _e, s=st: open_edit(s),
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE,
                    icon_size=15,
                    icon_color=palette.red,
                    tooltip="Remove",
                    disabled=working or not service_idle or on_delete_server is None,
                    on_click=_make_delete(srv_name),
                ),
            ]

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
                        ft.Row(card_actions, spacing=0, tight=True),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            ]
            raw_args = st.get("args", ())
            args_text = (
                " ".join(str(a) for a in raw_args)
                if isinstance(raw_args, (tuple, list))
                else ""
            )
            target_text = (
                f"{st.get('command', '')} {args_text}".strip()
                if st_transport == "stdio"
                else str(st.get("url", ""))
            )
            if target_text:
                card_lines.append(
                    ft.Container(
                        content=ft.Text(
                            target_text,
                            size=palette.fs(11),
                            color=palette.text_secondary,
                            font_family=MONO_FONT,
                            style=mono_style(
                                palette, size=11, color=palette.text_secondary
                            ),
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        bgcolor=(
                            palette.code_bg
                            if palette.is_dark
                            else palette.surface
                        ),
                        border_radius=6,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                    )
                )
            st_error = str(st.get("error", ""))
            if st_state == "error" and st_error:
                card_lines.append(
                    ft.Container(
                        content=ft.Text(
                            st_error,
                            size=palette.fs(11),
                            color=palette.red,
                            font_family=MONO_FONT,
                            style=mono_style(
                                palette, size=11, color=palette.red
                            ),
                            selectable=True,
                        ),
                        bgcolor=ft.Colors.with_opacity(0.09, palette.red),
                        border_radius=6,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                    )
                )
            st_tools = st.get("tools", ())
            if isinstance(st_tools, (tuple, list)) and st_tools:
                tool_names = ", ".join(str(t) for t in st_tools)
                card_lines.append(
                    ft.Text(
                        f"Tools: {tool_names}",
                        size=palette.fs(11),
                        color=palette.text_secondary,
                        font_family=MONO_FONT,
                        style=mono_style(
                            palette, size=11, color=palette.text_secondary
                        ),
                        max_lines=3,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    )
                )

            left_accent = (
                palette.red
                if st_state == "error"
                else palette.green
                if st_state == "connected"
                else None
            )
            body.append(
                ft.Container(
                    content=ft.Column(
                        card_lines,
                        spacing=8,
                        tight=True,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    ),
                    bgcolor=(
                        palette.surface
                        if palette.is_dark
                        else palette.surface_raised
                    ),
                    border=(
                        ft.Border.only(left=ft.BorderSide(3, left_accent))
                        if left_accent is not None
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
