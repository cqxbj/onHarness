"""Memory settings panel: user/project memories, filters, and inline editing."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import flet as ft

from ..formatting import (
    format_local_datetime,
    format_memory_times,
    format_workspace,
)
from .theme import (
    MONO_FONT,
    RADIUS_CARD,
    RADIUS_CONTROL,
    Palette,
    mono_style,
)
from .widgets import (
    action_button,
    card_surface,
    compact_input,
    compact_toggle,
    empty_status,
    icon_action_button,
    icon_tile,
    labeled_field,
    pill_tabs,
    settings_header,
)

_KIND_OPTIONS: tuple[tuple[str, str], ...] = (
    ("preference", "Preference"),
    ("fact", "Fact"),
    ("decision", "Decision"),
)
_KIND_LABELS: dict[str, str] = dict(_KIND_OPTIONS)
_KIND_ICONS: dict[str, ft.IconData] = {
    "preference": ft.Icons.TUNE_ROUNDED,
    "fact": ft.Icons.BOOKMARK_OUTLINE,
    "decision": ft.Icons.DONE_ALL_ROUNDED,
}
_SCOPE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("user", "User"),
    ("project", "Project"),
)
_SCOPE_FILTER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("all", "All"),
    ("user", "User"),
    ("project", "Project"),
)
_KIND_FILTER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("all", "All"),
    *_KIND_OPTIONS,
)
_SORT_OPTIONS: tuple[tuple[str, str], ...] = (
    ("updated", "Updated"),
    ("created", "Created"),
)


def _scope_of(item: Any) -> str:
    scope = str(item.scope or "user")
    return scope if scope in ("user", "project") else "user"


def _project_of(item: Any) -> str:
    return str(item.project or "")


def _timestamp(item: Any, key: str) -> float:
    value = getattr(item, key, 0.0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def _tags_of(item: Any) -> tuple[str, ...]:
    return tuple(str(entry) for entry in item.tags if str(entry))


def _source_label(item: Any) -> str:
    if str(item.source or "manual") != "agent":
        return "Added manually"
    title = str(item.source_session_title or "").strip()
    if title:
        return f"From {title}"
    source_id = str(item.source_session_id or "").strip()
    if source_id:
        return f"From conversation {source_id[:8]}…"
    return "Added by the assistant"


def _project_display(path: str) -> str:
    if not path:
        return "Unknown project"
    shown = format_workspace(path)
    if len(shown) <= 36:
        return shown
    return "…" + shown[-35:]


def _field_bg(palette: Palette) -> str:
    """Match compact_input's field fill across light and dark surfaces."""
    return palette.code_bg if palette.is_dark else palette.surface


def _matches(item: Any, query: str) -> bool:
    haystack = " ".join(
        (
            str(item.content),
            str(item.kind),
            str(item.id),
            _scope_of(item),
            _project_of(item),
            " ".join(_tags_of(item)),
            _source_label(item),
        )
    ).casefold()
    return all(token in haystack for token in query.split())


def _icon_tile(
    icon: ft.IconData,
    color: str,
    palette: Palette,
    *,
    size: float = 28,
    fill: str | None = None,
    border: bool = True,
) -> ft.Container:
    return icon_tile(
        palette,
        icon,
        size=size,
        color=color,
        fill=fill,
        border=border,
    )


def _menu_button(
    palette: Palette,
    *,
    data: str,
    label: str,
    value: str,
    icon: ft.IconData,
    options: Sequence[tuple[str, str]],
    on_select: Callable[[str], None],
    option_icons: Mapping[str, ft.IconData] | None = None,
    active: bool = False,
) -> ft.PopupMenuButton:
    """Compact toolbar dropdown: muted label, current value, chevron."""
    labels = dict(options)
    icons = option_icons or {}
    items: list[ft.PopupMenuItem] = []
    for key, text in options:
        selected = key == value
        items.append(
            ft.PopupMenuItem(
                data=f"{data}:{key}",
                height=34,
                padding=ft.Padding.symmetric(horizontal=9, vertical=2),
                on_click=lambda _e, chosen=key: on_select(chosen),
                content=ft.Row(
                    [
                        ft.Icon(
                            (
                                ft.Icons.CHECK_ROUNDED
                                if selected
                                else icons.get(key, ft.Icons.CIRCLE_OUTLINED)
                            ),
                            size=13,
                            color=(palette.accent if selected else palette.text_tertiary),
                        ),
                        ft.Text(
                            text,
                            size=palette.fs(12),
                            weight=(ft.FontWeight.W_500 if selected else ft.FontWeight.W_400),
                            color=(palette.text if selected else palette.text_secondary),
                        ),
                    ],
                    spacing=7,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
        )
    trigger = ft.Container(
        content=ft.Row(
            [
                ft.Icon(
                    icon,
                    size=14,
                    color=palette.accent if active else palette.text_tertiary,
                ),
                ft.Column(
                    [
                        ft.Text(
                            label.upper(),
                            size=palette.fs(9),
                            weight=ft.FontWeight.W_600,
                            color=(palette.accent if active else palette.text_tertiary),
                            style=ft.TextStyle(letter_spacing=0.7),
                        ),
                        ft.Text(
                            labels.get(value, value),
                            size=palette.fs(11.5),
                            weight=ft.FontWeight.W_600,
                            color=palette.text,
                        ),
                    ],
                    spacing=0,
                    tight=True,
                ),
                ft.Icon(
                    ft.Icons.KEYBOARD_ARROW_DOWN_ROUNDED,
                    size=14,
                    color=palette.text_tertiary,
                ),
            ],
            spacing=7,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        padding=ft.Padding.only(left=9, right=7, top=4, bottom=4),
        bgcolor=_field_bg(palette),
        border_radius=RADIUS_CONTROL,
    )
    return ft.PopupMenuButton(
        data=data,
        content=trigger,
        items=items,
        padding=0,
        menu_padding=ft.Padding.all(4),
        tooltip="",
    )


def _meta_item(
    icon: ft.IconData,
    text: str,
    palette: Palette,
    *,
    color: str | None = None,
    tooltip: str = "",
) -> ft.Control:
    return ft.Container(
        content=ft.Row(
            [
                ft.Icon(
                    icon,
                    size=12.5,
                    color=color or palette.accent,
                ),
                ft.Text(
                    text,
                    size=palette.fs(10.8),
                    color=palette.text_secondary,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
            ],
            spacing=4,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        tooltip=tooltip or None,
    )


def _kind_meta(kind: str, palette: Palette) -> ft.Control:
    return ft.Text(
        _KIND_LABELS.get(kind, kind.title()),
        size=palette.fs(10.5),
        weight=ft.FontWeight.W_500,
        color=palette.text_secondary,
    )


def _foot_meta(
    icon: ft.IconData,
    text: str,
    palette: Palette,
) -> ft.Control:
    return ft.Row(
        [
            ft.Icon(icon, size=11.5, color=palette.text_tertiary),
            ft.Text(
                text,
                size=palette.fs(10.5),
                color=palette.text_tertiary,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            ),
        ],
        spacing=4,
        tight=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def _icon_action(
    palette: Palette,
    *,
    icon: ft.IconData,
    tooltip: str,
    on_click: Callable[[object], None],
    disabled: bool = False,
    color: str | None = None,
) -> ft.IconButton:
    return icon_action_button(
        palette,
        icon,
        tooltip=tooltip,
        on_click=on_click,
        disabled=disabled,
        color=color,
    )


@ft.component
def MemoryPanel(
    palette: Palette,
    *,
    memories: tuple[Any, ...] = (),
    projects: tuple[str, ...] = (),
    on_save: Callable[[dict[str, object], str | None], tuple[str, bool]] | None = None,
    on_delete: Callable[[str], tuple[str, bool]] | None = None,
    on_refresh: Callable[[], tuple[str, bool]] | None = None,
):
    # Editing target: None = list only, "" = new memory, id = edit.
    editing, set_editing = ft.use_state(None)
    content_seed, set_content_seed = ft.use_state("")
    tags_seed, set_tags_seed = ft.use_state("")
    kind_val, set_kind_val = ft.use_state("fact")
    pinned_val, set_pinned_val = ft.use_state(False)
    scope_val, set_scope_val = ft.use_state("user")
    project_val, set_project_val = ft.use_state("")
    form_nonce, set_form_nonce = ft.use_state(0)
    status, set_status = ft.use_state(empty_status)
    query, set_query = ft.use_state("")
    kind_filter, set_kind_filter = ft.use_state("all")
    scope_filter, set_scope_filter = ft.use_state("all")
    sort_by, set_sort_by = ft.use_state("updated")
    confirm_delete, set_confirm_delete = ft.use_state("")

    fields_init: dict[str, ft.TextField] = {}
    fields_ref = ft.use_ref(fields_init)
    field_map = fields_ref.current or {}
    fields_ref.current = field_map

    memory_by_id = {str(item.id): item for item in memories}

    def open_new(_e: object = None) -> None:
        set_editing("")
        set_content_seed("")
        set_tags_seed("")
        set_kind_val("fact")
        set_pinned_val(False)
        set_scope_val("user")
        set_project_val(projects[0] if projects else "")
        set_form_nonce(lambda n: n + 1)
        set_status(empty_status())
        set_confirm_delete("")

    def open_edit(item: Any) -> None:
        set_editing(str(item.id))
        set_content_seed(str(item.content))
        set_tags_seed(", ".join(_tags_of(item)))
        kind = str(item.kind)
        set_kind_val(kind if kind in _KIND_LABELS else "fact")
        set_pinned_val(bool(item.pinned))
        set_scope_val(_scope_of(item))
        set_project_val(_project_of(item))
        set_form_nonce(lambda n: n + 1)
        set_status(empty_status())
        set_confirm_delete("")

    def choose_scope(scope: str) -> None:
        set_scope_val(scope)
        if scope == "project" and not project_val and projects:
            set_project_val(projects[0])

    def cancel_edit(_e: object = None) -> None:
        set_editing(None)
        set_status(empty_status())

    def handle_refresh(_e: object = None) -> None:
        if on_refresh is None:
            return
        set_status(on_refresh())

    def handle_save(_e: object = None) -> None:
        if on_save is None:
            return
        content = (field_map["content"].value or "").strip()
        raw_tags = field_map["tags"].value or ""
        # Seed first: a status update re-renders and would otherwise reset the
        # uncontrolled inputs to their previous values.
        set_content_seed(content)
        set_tags_seed(raw_tags)
        tags = [part.strip() for part in re.split(r"[,，]", raw_tags) if part.strip()]
        memory: dict[str, object] = {
            "content": content,
            "kind": kind_val,
            "tags": tags,
            "pinned": pinned_val,
        }
        existing_id = editing if editing else None
        if existing_id is None:
            memory["scope"] = scope_val
            if scope_val == "project":
                memory["project"] = project_val
        message, is_error = on_save(memory, existing_id)
        set_status((message, is_error))
        if not is_error:
            set_editing(None)
            set_confirm_delete("")
            set_query("")
            set_kind_filter("all")
            set_scope_filter("all")
            set_scope_val("user")
            set_project_val("")

    def handle_pin(item: Any) -> None:
        if on_save is None:
            return
        memory_id = str(item.id)
        message, is_error = on_save(
            {"pinned": not bool(item.pinned)},
            memory_id,
        )
        set_status((message, is_error))

    def handle_delete(memory_id: str) -> None:
        if on_delete is None:
            return
        message, is_error = on_delete(memory_id)
        set_status((message, is_error))
        if not is_error:
            set_confirm_delete("")
            if editing == memory_id:
                set_editing(None)

    total = len(memories)
    pinned_count = sum(1 for item in memories if item.pinned)
    count_parts = [f"{total} {'entry' if total == 1 else 'entries'}"]
    if pinned_count:
        count_parts.append(f"{pinned_count} pinned")
    count_label = " · ".join(count_parts)
    status_text, status_error = status
    panel_bg = card_surface(palette)

    toolbar: ft.Control | None = None
    if memories:
        search_field = ft.TextField(
            value=query,
            hint_text="Search memories",
            prefix_icon=ft.Icons.SEARCH_ROUNDED,
            dense=True,
            text_size=palette.fs(12),
            text_style=ft.TextStyle(size=palette.fs(12), color=palette.text),
            hint_style=ft.TextStyle(size=palette.fs(11.5), color=palette.text_tertiary),
            filled=True,
            fill_color=_field_bg(palette),
            border_radius=RADIUS_CONTROL,
            border_color="transparent",
            border_width=1,
            focused_border_color=palette.accent,
            focused_border_width=1.4,
            content_padding=ft.Padding.symmetric(horizontal=11, vertical=9),
            on_change=lambda e: set_query(e.control.value or ""),
        )
        toolbar = ft.Row(
            [
                ft.Container(content=search_field, expand=True),
                ft.Container(
                    width=1,
                    height=24,
                    bgcolor=palette.border,
                ),
                _menu_button(
                    palette,
                    data="memory-scope-filter",
                    label="Scope",
                    value=scope_filter,
                    icon=ft.Icons.LAYERS_OUTLINED,
                    options=_SCOPE_FILTER_OPTIONS,
                    on_select=set_scope_filter,
                    option_icons={
                        "all": ft.Icons.ALL_INCLUSIVE_ROUNDED,
                        "user": ft.Icons.PERSON_OUTLINE,
                        "project": ft.Icons.FOLDER_OUTLINED,
                    },
                    active=scope_filter != "all",
                ),
                _menu_button(
                    palette,
                    data="memory-filter",
                    label="Type",
                    value=kind_filter,
                    icon=ft.Icons.CATEGORY_OUTLINED,
                    options=_KIND_FILTER_OPTIONS,
                    on_select=set_kind_filter,
                    option_icons={
                        "all": ft.Icons.CATEGORY_OUTLINED,
                        "preference": _KIND_ICONS["preference"],
                        "fact": _KIND_ICONS["fact"],
                        "decision": _KIND_ICONS["decision"],
                    },
                    active=kind_filter != "all",
                ),
                _menu_button(
                    palette,
                    data="memory-sort",
                    label="Sort",
                    value=sort_by,
                    icon=ft.Icons.SORT_ROUNDED,
                    options=_SORT_OPTIONS,
                    on_select=set_sort_by,
                    option_icons={
                        "updated": ft.Icons.UPDATE_ROUNDED,
                        "created": ft.Icons.HISTORY_ROUNDED,
                    },
                    active=sort_by != "updated",
                ),
            ],
            spacing=6,
            tight=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    header_actions: list[ft.Control] = [
        _icon_action(
            palette,
            icon=ft.Icons.REFRESH_ROUNDED,
            tooltip="Refresh",
            on_click=handle_refresh,
            disabled=on_refresh is None,
            color=palette.text_secondary,
        ),
        action_button(
            palette,
            "Add memory",
            icon=ft.Icons.ADD_ROUNDED,
            primary=True,
            disabled=on_save is None,
            on_click=open_new,
        ),
    ]
    header_children: list[ft.Control] = []
    if toolbar is not None:
        header_children.extend(
            [
                ft.Divider(height=1, thickness=1, color=palette.border),
                toolbar,
            ]
        )
    body: list[ft.Control] = [
        settings_header(
            palette,
            icon=ft.Icons.PSYCHOLOGY_ALT_OUTLINED,
            title="Memory",
            meta=count_label,
            description=("Notes remembered across sessions. Shared with the model; avoid secrets."),
            actions=header_actions,
            notice=(
                (status_text, palette.red if status_error else palette.green)
                if status_text
                else None
            ),
            children=header_children,
        )
    ]

    # Inline add / edit form.
    if editing is not None:
        seeded = memory_by_id.get(editing) if editing else None
        content_field = compact_input(
            palette,
            "memory-content",
            content_seed,
            hint="A short, self-contained note.",
            multiline=True,
            on_change=lambda e: set_content_seed(e.control.value or ""),
        )
        tags_field = compact_input(
            palette,
            "memory-tags",
            tags_seed,
            hint="testing, workflow (comma-separated)",
            on_change=lambda e: set_tags_seed(e.control.value or ""),
        )
        field_map.update(content=content_field, tags=tags_field)
        title = "Edit memory" if seeded is not None else "New memory"
        subtitle = (
            f"id {editing} · scope, project, and source stay unchanged"
            if seeded is not None
            else "User-wide, or tied to one project."
        )

        if seeded is None:
            scope_controls: list[ft.Control] = [
                ft.Text(
                    "Scope",
                    size=palette.fs(11.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text_secondary,
                ),
                pill_tabs(
                    palette,
                    scope_val,
                    list(_SCOPE_OPTIONS),
                    choose_scope,
                    data_prefix="memory-scope:",
                    icon_for=lambda key, active: ft.Icon(
                        (ft.Icons.FOLDER_OUTLINED if key == "project" else ft.Icons.PERSON_OUTLINE),
                        size=13,
                        color=palette.accent if active else palette.text_tertiary,
                    ),
                ),
            ]
            if scope_val == "project":
                scope_controls.append(
                    ft.Text(
                        "Project",
                        size=palette.fs(11.5),
                        weight=ft.FontWeight.W_600,
                        color=palette.text_secondary,
                    )
                )
                if projects:
                    scope_controls.append(
                        pill_tabs(
                            palette,
                            project_val,
                            [(path, format_workspace(path)) for path in projects],
                            set_project_val,
                            data_prefix="memory-project:",
                        )
                    )
                else:
                    scope_controls.append(
                        ft.Text(
                            "No known projects. Open a workspace first, then add a project memory.",
                            size=palette.fs(11.5),
                            color=palette.text_tertiary,
                        )
                    )
            scope_section: ft.Control = ft.Column(
                scope_controls,
                spacing=6,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.START,
            )
        else:
            scope_text = (
                "User memory · visible in every project"
                if scope_val == "user"
                else f"Project memory · {format_workspace(project_val)}"
            )
            scope_section = ft.Text(
                scope_text,
                size=palette.fs(11.5),
                color=palette.text_secondary,
            )

        form_controls: list[ft.Control] = [
            ft.Row(
                [
                    _icon_tile(
                        (ft.Icons.EDIT_OUTLINED if seeded is not None else ft.Icons.ADD_ROUNDED),
                        palette.accent,
                        palette,
                        size=30,
                        fill=palette.accent_soft,
                    ),
                    ft.Column(
                        [
                            ft.Text(
                                title,
                                size=palette.fs(13.5),
                                weight=ft.FontWeight.W_600,
                                color=palette.text,
                                style=ft.TextStyle(letter_spacing=-0.15),
                            ),
                            ft.Text(
                                subtitle,
                                size=palette.fs(11),
                                color=palette.text_tertiary,
                            ),
                        ],
                        spacing=2,
                        tight=True,
                        expand=True,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            labeled_field(palette, "Content", content_field, expand=False),
            labeled_field(palette, "Tags", tags_field, expand=False),
            scope_section,
            ft.Row(
                [
                    pill_tabs(
                        palette,
                        kind_val,
                        list(_KIND_OPTIONS),
                        set_kind_val,
                        data_prefix="memory-kind:",
                        icon_for=lambda key, active: ft.Icon(
                            _KIND_ICONS.get(key, ft.Icons.BOOKMARK_OUTLINE),
                            size=13,
                            color=(palette.accent if active else palette.text_tertiary),
                        ),
                    ),
                    compact_toggle(
                        palette,
                        "Pinned",
                        pinned_val,
                        set_pinned_val,
                    ),
                ],
                spacing=12,
                wrap=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            ft.Row(
                [
                    action_button(
                        palette,
                        "Cancel",
                        on_click=cancel_edit,
                    ),
                    action_button(
                        palette,
                        "Save",
                        primary=True,
                        disabled=on_save is None,
                        on_click=handle_save,
                    ),
                ],
                spacing=7,
                tight=True,
                alignment=ft.MainAxisAlignment.END,
            ),
        ]
        body.append(
            ft.Container(
                key=f"memory-form-{form_nonce}",
                content=ft.Column(
                    form_controls,
                    spacing=13,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
                bgcolor=panel_bg,
                border=ft.Border(
                    left=ft.BorderSide(1, palette.border),
                    right=ft.BorderSide(1, palette.border),
                    bottom=ft.BorderSide(1, palette.border),
                    top=ft.BorderSide(2.5, palette.accent),
                ),
                border_radius=RADIUS_CARD,
                padding=ft.Padding.all(18),
            )
        )

    # Filter and order for display.
    cleaned_query = query.strip().casefold()
    visible: list[Any] = []
    for item in memories:
        scope = _scope_of(item)
        if scope_filter != "all" and scope != scope_filter:
            continue
        if kind_filter != "all" and str(item.kind) != kind_filter:
            continue
        if cleaned_query and not _matches(item, cleaned_query):
            continue
        visible.append(item)
    sort_key = "created_at" if sort_by == "created" else "updated_at"
    visible.sort(
        key=lambda item: (_timestamp(item, sort_key), str(item.id)),
        reverse=True,
    )

    if not memories:
        body.append(
            ft.Container(
                content=ft.Row(
                    [
                        _icon_tile(
                            ft.Icons.PSYCHOLOGY_ALT_OUTLINED,
                            palette.accent,
                            palette,
                            size=34,
                            fill=palette.accent_soft,
                        ),
                        ft.Column(
                            [
                                ft.Text(
                                    "No memories yet",
                                    size=palette.fs(13),
                                    weight=ft.FontWeight.W_600,
                                    color=palette.text,
                                ),
                                ft.Text(
                                    "Add one here, or let the assistant save "
                                    "durable preferences and project facts as "
                                    "you work.",
                                    size=palette.fs(12),
                                    color=palette.text_secondary,
                                    style=ft.TextStyle(height=1.45),
                                ),
                            ],
                            spacing=5,
                            tight=True,
                            expand=True,
                        ),
                    ],
                    spacing=12,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=panel_bg,
                border=ft.Border.all(1, palette.border),
                border_radius=RADIUS_CARD,
                padding=ft.Padding.all(18),
            )
        )
    elif not visible:
        body.append(
            ft.Container(
                content=ft.Text(
                    "No memories match these filters.",
                    size=palette.fs(12),
                    color=palette.text_tertiary,
                ),
                bgcolor=panel_bg,
                border=ft.Border.all(1, palette.border),
                border_radius=RADIUS_CARD,
                padding=ft.Padding.all(16),
            )
        )
    else:
        list_rows: list[ft.Control] = []
        for index, item in enumerate(visible):
            if index:
                list_rows.append(
                    ft.Container(
                        height=1,
                        bgcolor=palette.border,
                        margin=ft.Margin.only(left=52, right=14),
                    )
                )
            memory_id = str(item.id)
            content = str(item.content)
            kind = str(item.kind or "fact")
            scope = _scope_of(item)
            project = _project_of(item)
            is_pinned = bool(item.pinned)
            tags = _tags_of(item)

            meta_controls: list[ft.Control] = []
            if scope == "project":
                full_project = format_workspace(project)
                meta_controls.append(
                    _meta_item(
                        ft.Icons.FOLDER_OUTLINED,
                        _project_display(project),
                        palette,
                        tooltip=(
                            f"Project memory · {full_project}" if project else "Project memory"
                        ),
                    )
                )
            else:
                meta_controls.append(
                    _meta_item(
                        ft.Icons.PERSON_OUTLINE,
                        "User",
                        palette,
                        tooltip="User memory · visible in every project",
                    )
                )
            meta_controls.append(_kind_meta(kind, palette))
            meta_controls.extend(
                ft.Text(
                    f"#{entry}",
                    size=palette.fs(10.8),
                    color=palette.text_tertiary,
                )
                for entry in tags
            )

            created_label, updated_tooltip = format_memory_times(
                item.created_at,
                item.updated_at,
            )
            updated_exact = format_local_datetime(item.updated_at)
            updated_display = f"Updated {updated_exact}" if updated_exact else ""
            footnote_tooltip = "\n".join(part for part in (updated_tooltip, created_label) if part)
            footnote_items: list[ft.Control] = []
            if updated_display:
                footnote_items.append(
                    _foot_meta(
                        ft.Icons.SCHEDULE_ROUNDED,
                        updated_display,
                        palette,
                    )
                )
            footnote_items.append(
                _foot_meta(
                    (
                        ft.Icons.CHAT_BUBBLE_OUTLINE_ROUNDED
                        if str(item.source or "manual") == "agent"
                        else ft.Icons.NOTE_ADD_OUTLINED
                    ),
                    _source_label(item),
                    palette,
                )
            )

            if confirm_delete == memory_id:
                action_controls: list[ft.Control] = [
                    ft.Text(
                        "Delete this memory?",
                        size=palette.fs(11),
                        color=palette.text_secondary,
                    ),
                    action_button(
                        palette,
                        "Cancel",
                        on_click=lambda _e: set_confirm_delete(""),
                    ),
                    action_button(
                        palette,
                        "Delete",
                        primary=True,
                        disabled=on_delete is None,
                        on_click=lambda _e, mid=memory_id: handle_delete(mid),
                    ),
                ]
            else:
                action_controls = [
                    _icon_action(
                        palette,
                        icon=(
                            ft.Icons.PUSH_PIN_ROUNDED if is_pinned else ft.Icons.PUSH_PIN_OUTLINED
                        ),
                        tooltip="Unpin" if is_pinned else "Pin",
                        on_click=lambda _e, m=item: handle_pin(m),
                        disabled=on_save is None,
                        color=palette.accent if is_pinned else None,
                    ),
                    _icon_action(
                        palette,
                        icon=ft.Icons.EDIT_OUTLINED,
                        tooltip="Edit",
                        on_click=lambda _e, m=item: open_edit(m),
                        disabled=on_save is None,
                    ),
                    _icon_action(
                        palette,
                        icon=ft.Icons.DELETE_OUTLINE,
                        tooltip="Delete",
                        on_click=lambda _e, mid=memory_id: set_confirm_delete(mid),
                        disabled=on_delete is None,
                    ),
                ]

            content_lines: list[ft.Control] = [
                ft.Text(
                    content,
                    size=palette.fs(13),
                    weight=(ft.FontWeight.W_600 if is_pinned else ft.FontWeight.W_500),
                    color=palette.text,
                    selectable=True,
                    max_lines=2,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    style=ft.TextStyle(height=1.38, letter_spacing=-0.1),
                ),
                ft.Row(
                    meta_controls,
                    spacing=10,
                    run_spacing=2,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Container(
                    content=ft.Row(
                        footnote_items,
                        spacing=12,
                        run_spacing=2,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    tooltip=footnote_tooltip or None,
                ),
            ]
            if editing == memory_id:
                content_lines.append(
                    ft.Text(
                        f"id {memory_id}",
                        size=palette.fs(10),
                        color=palette.text_tertiary,
                        font_family=MONO_FONT,
                        style=mono_style(
                            palette,
                            size=10,
                            color=palette.text_tertiary,
                        ),
                    )
                )
            list_rows.append(
                ft.Container(
                    data=f"memory-card-{memory_id}",
                    content=ft.Row(
                        [
                            _icon_tile(
                                _KIND_ICONS.get(kind, ft.Icons.BOOKMARK_OUTLINE),
                                palette.accent,
                                palette,
                                size=28,
                            ),
                            ft.Column(
                                content_lines,
                                spacing=4,
                                tight=True,
                                expand=True,
                            ),
                            ft.Row(
                                action_controls,
                                spacing=2,
                                tight=True,
                                wrap=True,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        ],
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                    ),
                    bgcolor=(ft.Colors.with_opacity(0.04, palette.accent) if is_pinned else None),
                    padding=ft.Padding.symmetric(horizontal=14, vertical=11),
                )
            )

        body.append(
            ft.Container(
                content=ft.Column(list_rows, spacing=0, tight=True),
                bgcolor=panel_bg,
                border=ft.Border.all(1, palette.border),
                border_radius=RADIUS_CARD,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            )
        )

    return ft.Column(
        body,
        spacing=14,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
