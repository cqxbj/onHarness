"""Modal dialog builders for tool approval and project management.

These dialogs are mounted imperatively via ``page.show_dialog`` by
``DesktopHost`` so they sit above the component tree; keeping their Flet
widget construction here keeps ``host.py`` focused on lifecycle and state.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import flet as ft

from .approval import approval_content, approval_title
from .theme import Palette, mono_style


def _outlined_button(
    palette: Palette,
    label: str,
    on_click: Callable[[object], None],
    *,
    subtle: bool = False,
    disabled: bool = False,
    padding: ft.Padding | None = None,
    radius: int = 9,
    text_size: float = 12.5,
) -> ft.OutlinedButton:
    return ft.OutlinedButton(
        label,
        disabled=disabled,
        style=ft.ButtonStyle(
            color=palette.text_secondary if subtle else palette.text,
            bgcolor=palette.code_bg if subtle else palette.surface,
            side=ft.BorderSide(1, palette.border_strong),
            shape=ft.RoundedRectangleBorder(radius=radius),
            padding=padding or ft.Padding.symmetric(horizontal=18, vertical=11),
            text_style=ft.TextStyle(size=palette.fs(text_size), weight=ft.FontWeight.W_500),
        ),
        on_click=on_click,
    )


def _filled_button(
    palette: Palette,
    label: str,
    on_click: Callable[[object], None],
    *,
    danger: bool = False,
) -> ft.FilledButton:
    return ft.FilledButton(
        label,
        bgcolor=palette.red if danger else palette.accent,
        color=palette.accent_text,
        style=ft.ButtonStyle(
            elevation=0,
            shape=ft.RoundedRectangleBorder(radius=9),
            padding=ft.Padding.symmetric(horizontal=20, vertical=11),
            text_style=ft.TextStyle(size=palette.fs(12.5), weight=ft.FontWeight.W_600),
        ),
        on_click=on_click,
    )


def _modal_dialog(
    palette: Palette,
    *,
    title: str | ft.Control,
    content: ft.Control,
    actions: list[ft.Control],
    on_dismiss: Callable[[object], None],
    title_bottom: float = 6,
) -> ft.AlertDialog:
    title_control = (
        ft.Text(
            title,
            color=palette.text,
            size=palette.fs(17),
            weight=ft.FontWeight.W_700,
            style=ft.TextStyle(letter_spacing=-0.3),
        )
        if isinstance(title, str)
        else title
    )
    return ft.AlertDialog(
        modal=True,
        bgcolor=palette.surface,
        elevation=4,
        shape=ft.RoundedRectangleBorder(radius=14, side=ft.BorderSide(1, palette.border_strong)),
        title_padding=ft.Padding.only(left=22, right=22, top=20, bottom=title_bottom),
        content_padding=ft.Padding.symmetric(horizontal=22, vertical=8),
        actions_padding=ft.Padding.only(left=22, right=22, top=14, bottom=18),
        title=title_control,
        content=content,
        actions=actions,
        actions_alignment=ft.MainAxisAlignment.END,
        on_dismiss=on_dismiss,
    )


# Public modal primitives shared by feature subpackages (e.g. on_desktop.browser).
outlined_button = _outlined_button
filled_button = _filled_button
modal_dialog = _modal_dialog


def build_tool_detail_dialog(
    palette: Palette,
    *,
    title: ft.Control,
    content: ft.Control,
    on_close: Callable[[], None],
) -> ft.AlertDialog:
    """Build the modal that shows a tool card's complete content."""
    body = ft.Container(
        width=720,
        content=ft.Column(
            [content],
            spacing=0,
            tight=True,
            scroll=ft.ScrollMode.AUTO,
        ),
    )
    return _modal_dialog(
        palette,
        title=title,
        title_bottom=10,
        content=body,
        actions=[_outlined_button(palette, "Close", lambda _e: on_close(), subtle=True)],
        on_dismiss=lambda _e: None,
    )


def build_approval_dialog(
    palette: Palette,
    *,
    name: str,
    args: dict[str, object],
    workspace: Path,
    on_decision: Callable[[str], None],
    allow_session: bool = True,
) -> ft.AlertDialog:
    """Build the tool confirmation modal (Deny / Allow for session / Allow once)."""
    actions: list[ft.Control] = [
        _outlined_button(palette, "Deny", lambda _e: on_decision("deny"), subtle=True)
    ]
    # Core marks non-memorizable confirmations (memory_write/host actions) so
    # hide the session-wide option to match policy.
    if allow_session and name != "memory_write":
        actions.append(
            _outlined_button(
                palette,
                "Allow for session",
                lambda _e: on_decision("allow_session"),
            )
        )
    actions.append(
        _filled_button(
            palette,
            "Allow once",
            lambda _e: on_decision("allow_once"),
        )
    )
    return _modal_dialog(
        palette,
        title=approval_title(name),
        title_bottom=8,
        content=approval_content(palette, name, args, workspace),
        actions=actions,
        on_dismiss=lambda _e: on_decision("deny"),
    )


def build_ask_user_dialog(
    palette: Palette,
    *,
    question: str,
    options: Sequence[Mapping[str, str]],
    allow_free_text: bool,
    default_if_no_answer: str,
    on_answer: Callable[[dict[str, object]], None],
) -> ft.AlertDialog:
    """Build the ask_user modal: option cards, optional free text, and default."""

    def answer_option(label: str) -> None:
        on_answer({"answer": label, "selected_option": label, "timed_out": False})

    def answer_default() -> None:
        on_answer(
            {
                "answer": default_if_no_answer,
                "selected_option": None,
                "timed_out": True,
            }
        )

    children: list[ft.Control] = [
        ft.Text(
            question,
            size=palette.fs(13.5),
            color=palette.text,
            selectable=True,
            style=ft.TextStyle(height=1.45),
        )
    ]
    if default_if_no_answer:
        children.append(
            ft.Text(
                f"If unanswered, continues with: {default_if_no_answer}",
                size=palette.fs(11.5),
                color=palette.text_tertiary,
                style=ft.TextStyle(height=1.4),
            )
        )
    if options:
        option_controls: list[ft.Control] = []
        for option in options:
            label = option.get("label") or ""
            detail = option.get("detail") or ""
            option_body: list[ft.Control] = [
                ft.Text(
                    label,
                    size=palette.fs(13),
                    weight=ft.FontWeight.W_600,
                    color=palette.text,
                )
            ]
            if detail:
                option_body.append(
                    ft.Text(
                        detail,
                        size=palette.fs(11.5),
                        color=palette.text_secondary,
                        style=ft.TextStyle(height=1.4),
                    )
                )
            option_controls.append(
                ft.Container(
                    content=ft.Column(option_body, spacing=3, tight=True),
                    bgcolor=palette.code_bg,
                    border=ft.Border.all(1, palette.border_strong),
                    border_radius=9,
                    padding=ft.Padding.symmetric(horizontal=14, vertical=11),
                    ink=True,
                    on_click=lambda _e, value=label: answer_option(value),
                )
            )
        children.append(ft.Column(option_controls, spacing=8, tight=True))

    field: ft.TextField | None = None
    if allow_free_text or not options:
        field = ft.TextField(
            hint_text="Type your answer…",
            autofocus=not options,
            dense=True,
            bgcolor=palette.code_bg,
            border_color=palette.border,
            focused_border_color=palette.accent,
            border_radius=8,
            text_size=palette.fs(13),
            color=palette.text,
            cursor_color=palette.accent,
            content_padding=ft.Padding.symmetric(horizontal=12, vertical=10),
        )
        children.append(field)

    def submit(_event: object = None) -> None:
        text = str(field.value or "").strip() if field is not None else ""
        if not text:
            return
        on_answer({"answer": text, "selected_option": None, "timed_out": False})

    if field is not None:
        field.on_submit = submit

    actions: list[ft.Control] = [
        _outlined_button(palette, "Use default", lambda _e: answer_default(), subtle=True)
    ]
    if field is not None:
        actions.append(_filled_button(palette, "Send", submit))

    body = ft.Container(
        width=520,
        content=ft.Column(children, spacing=12, tight=True, scroll=ft.ScrollMode.AUTO),
    )
    return _modal_dialog(
        palette,
        title="Question",
        content=body,
        actions=actions,
        on_dismiss=lambda _e: answer_default(),
    )


def build_remove_project_dialog(
    palette: Palette,
    *,
    name: str,
    display_path: str,
    session_count: int,
    on_cancel: Callable[[], None],
    on_confirm: Callable[[], None],
) -> ft.AlertDialog:
    """Confirm removing a project and its saved conversation records only."""
    plural = "s" if session_count != 1 else ""
    body = ft.Container(
        width=420,
        content=ft.Column(
            [
                ft.Text(
                    f"This removes {name} from the sidebar and deletes "
                    f"its {session_count} saved conversation{plural}.",
                    size=palette.fs(13),
                    color=palette.text_secondary,
                    style=ft.TextStyle(height=1.5),
                ),
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Icon(
                                ft.Icons.FOLDER_OUTLINED,
                                size=14,
                                color=palette.text_tertiary,
                            ),
                            ft.Text(
                                f"Files on disk will not be deleted: {display_path}",
                                size=palette.fs(11.5),
                                color=palette.text_secondary,
                                expand=True,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    bgcolor=palette.code_bg,
                    border=ft.Border.all(1, palette.border),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=11, vertical=9),
                ),
            ],
            spacing=12,
            tight=True,
        ),
    )
    return _modal_dialog(
        palette,
        title=f"Remove {name}?",
        content=body,
        actions=[
            _outlined_button(palette, "Cancel", lambda _e: on_cancel(), subtle=True),
            _filled_button(
                palette,
                "Remove project",
                lambda _e: on_confirm(),
                danger=True,
            ),
        ],
        on_dismiss=lambda _e: on_cancel(),
    )


def build_new_project_dialog(
    palette: Palette,
    *,
    initial_location: str,
    initial_tooltip: str,
    can_browse: bool,
    on_browse: Callable[[], None],
    on_submit: Callable[[str], None],
    on_cancel: Callable[[], None],
    on_update: Callable[[], None],
) -> tuple[ft.AlertDialog, Callable[[str, str], None], Callable[[str], None]]:
    """Build the New project modal; returns (dialog, set_location, set_error)."""
    error_text = ft.Text(
        "",
        size=palette.fs(12),
        color=palette.red,
        visible=False,
    )
    location_text = ft.Text(
        initial_location,
        size=palette.fs(12),
        style=mono_style(palette, size=12, color=palette.text_secondary),
        max_lines=1,
        overflow=ft.TextOverflow.ELLIPSIS,
        expand=True,
    )
    location_box = ft.Container(
        content=ft.Row(
            [
                ft.Icon(
                    ft.Icons.FOLDER_OUTLINED,
                    size=15,
                    color=palette.text_tertiary,
                ),
                location_text,
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=palette.code_bg,
        border=ft.Border.all(1, palette.border),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=11, vertical=9),
        tooltip=initial_tooltip,
        expand=True,
    )

    def set_error(message: str) -> None:
        error_text.value = message
        error_text.visible = bool(message)
        on_update()

    def set_location(display: str, tooltip: str) -> None:
        location_text.value = display
        location_box.tooltip = tooltip
        error_text.value = ""
        error_text.visible = False
        on_update()

    def on_name_change(_event: object) -> None:
        if error_text.visible:
            set_error("")

    def handle_submit(_event: object = None) -> None:
        on_submit(str(name_field.value or ""))

    name_field = ft.TextField(
        hint_text="my-project",
        autofocus=True,
        dense=True,
        bgcolor=palette.code_bg,
        border_color=palette.border,
        focused_border_color=palette.accent,
        border_radius=8,
        text_size=palette.fs(13),
        color=palette.text,
        cursor_color=palette.accent,
        content_padding=ft.Padding.symmetric(horizontal=12, vertical=10),
        on_change=on_name_change,
        on_submit=handle_submit,
    )

    def field_label(text: str) -> ft.Text:
        return ft.Text(
            text,
            size=palette.fs(10.5),
            weight=ft.FontWeight.W_600,
            color=palette.text_tertiary,
            style=ft.TextStyle(letter_spacing=0.8),
        )

    browse_btn = _outlined_button(
        palette,
        "Browse…",
        lambda _e: on_browse(),
        disabled=not can_browse,
        padding=ft.Padding.symmetric(horizontal=14, vertical=10),
        radius=8,
        text_size=12,
    )

    body = ft.Container(
        width=430,
        content=ft.Column(
            [
                ft.Text(
                    "Create a new project folder and open it as your workspace.",
                    size=palette.fs(12.5),
                    color=palette.text_secondary,
                    style=ft.TextStyle(height=1.45),
                ),
                ft.Column(
                    [field_label("PROJECT NAME"), name_field],
                    spacing=6,
                    tight=True,
                ),
                ft.Column(
                    [
                        field_label("LOCATION"),
                        ft.Row(
                            [location_box, browse_btn],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=6,
                    tight=True,
                ),
                error_text,
            ],
            spacing=14,
            tight=True,
        ),
    )

    dialog = _modal_dialog(
        palette,
        title="New project",
        content=body,
        actions=[
            _outlined_button(palette, "Cancel", lambda _e: on_cancel(), subtle=True),
            _filled_button(palette, "Create project", handle_submit),
        ],
        on_dismiss=lambda _e: on_cancel(),
    )
    return dialog, set_location, set_error
