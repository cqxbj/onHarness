"""Simple Browser Use workspace: chat on the left, browser management right.

Uses the full main content area with normal typography. The conversation is
a light, browser-focused transcript; the slim right column manages the
managed Chromium runtime.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

import flet as ft

from ..formatting import (
    activity_headline,
    browser_display_name,
    compact_tokens,
    display_browser_host,
    format_bytes,
    format_context_window,
    format_elapsed,
    tool_summary,
    truncate,
)
from ..state.transcript import (
    AssistantItem,
    NoteItem,
    Segment,
    ToolCall,
    ToolGroup,
    Transcript,
    UserItem,
)
from ..state.ui_state import ActivitySnapshot, BrowserSnapshot
from ..ui.sidebar import use_hover
from ..ui.theme import (
    DEFAULT_CONTENT_WIDTH,
    HOVER_ANIM,
    RADIUS_CARD,
    RADIUS_CONTROL,
    Palette,
    mono_style,
)
from ..ui.widgets import provider_logo

__all__ = ["BrowserUseView"]

_DEFAULT_URL = "https://www.bing.com"
_EFFORT_LABELS = {
    "none": "None",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "Extra high",
    "max": "Max",
}
_COMPACT_EFFORT_LABELS = {
    "none": "None",
    "low": "Low",
    "medium": "Med",
    "high": "High",
    "xhigh": "XHigh",
    "max": "Max",
}


async def _invoke(fn: Callable[..., object] | None, *args: object) -> None:
    if fn is None:
        return
    result = fn(*args)
    if hasattr(result, "__await__"):
        await result  # type: ignore[misc]


def _friendly_notice(notice: str) -> str:
    if notice.startswith("[Download blocked] "):
        rest = notice[len("[Download blocked] ") :]
        return f"Download blocked: {rest}" if rest else "Download blocked"
    if notice.startswith("[Dialog dismissed] "):
        rest = notice[len("[Dialog dismissed] ") :]
        kind, separator, message = rest.partition(": ")
        if separator and kind:
            return f"{kind.capitalize()} dismissed: {message}"
        return f"Dialog dismissed: {rest}" if rest else "Dialog dismissed"
    if notice.startswith("[") and "] " in notice:
        tag, rest = notice[1:].split("] ", 1)
        if rest:
            return f"{tag.capitalize()}: {rest}"
    return notice


# ---------------------------------------------------------------------------
# Small controls
# ---------------------------------------------------------------------------


@ft.component
def _ActionButton(
    palette: Palette,
    *,
    label: str,
    icon: ft.IconData | None = None,
    variant: str = "quiet",  # primary | quiet | danger | tonal
    disabled: bool = False,
    data: str | None = None,
    compact: bool = False,
    on_click: Callable[..., object] | None = None,
):
    hovered, hover = use_hover()

    async def _handle(_e: object = None) -> None:
        await _invoke(on_click)

    if variant == "primary":
        bg = palette.accent
        fg = palette.accent_text
    elif variant == "danger":
        bg = (
            ft.Colors.with_opacity(0.12, palette.red)
            if hovered and not disabled
            else ft.Colors.with_opacity(0.07, palette.red)
        )
        fg = palette.red
    elif variant == "tonal":
        bg = palette.surface_hover if hovered and not disabled else palette.surface_raised
        fg = palette.text if hovered and not disabled else palette.text_secondary
    else:
        bg = palette.surface_hover if hovered and not disabled else "transparent"
        fg = palette.text if hovered and not disabled else palette.text_secondary

    children: list[ft.Control] = []
    if icon is not None:
        children.append(ft.Icon(icon, size=13.5 if compact else 14.5, color=fg))
    children.append(
        ft.Text(
            label,
            size=palette.fs(11.5 if compact else 12.5),
            weight=ft.FontWeight.W_500,
            color=fg,
            no_wrap=True,
        )
    )
    return ft.Semantics(
        button=True,
        label=label,
        content=ft.Container(
            data=data,
            height=28 if compact else 32,
            padding=ft.Padding.symmetric(horizontal=9 if compact else 13, vertical=0),
            border_radius=RADIUS_CONTROL,
            bgcolor=bg,
            animate=HOVER_ANIM,
            opacity=0.42 if disabled else 1.0,
            content=ft.Row(
                children,
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            ink=not disabled and variant != "primary",
            on_hover=hover,
            on_click=None if disabled else _handle,
        ),
    )


@ft.component
def _IconButton(
    palette: Palette,
    *,
    icon: ft.IconData,
    tooltip: str,
    data: str,
    disabled: bool = False,
    on_click: Callable[..., object] | None = None,
):
    hovered, hover = use_hover()

    async def _handle(_e: object = None) -> None:
        await _invoke(on_click)

    return ft.Container(
        data=data,
        width=28,
        height=28,
        border_radius=7,
        alignment=ft.Alignment.CENTER,
        bgcolor=palette.surface_hover if hovered and not disabled else "transparent",
        opacity=0.32 if disabled else 1.0,
        tooltip=tooltip,
        on_hover=hover,
        on_click=None if disabled else _handle,
        ink=not disabled,
        content=ft.Icon(
            icon,
            size=16,
            color=palette.text if hovered and not disabled else palette.text_secondary,
        ),
    )


def _status_dot(palette: Palette, label: str, color: str) -> ft.Row:
    return ft.Row(
        [
            ft.Container(width=6, height=6, border_radius=3, bgcolor=color),
            ft.Text(
                label,
                size=palette.fs(11.5),
                weight=ft.FontWeight.W_500,
                color=palette.text_secondary,
                no_wrap=True,
            ),
        ],
        spacing=4,
        tight=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def _section_label(palette: Palette, title: str) -> ft.Text:
    return ft.Text(
        title,
        size=palette.fs(11),
        weight=ft.FontWeight.W_600,
        color=palette.text_tertiary,
        style=ft.TextStyle(letter_spacing=0.4),
    )


def _banner(
    palette: Palette,
    *,
    message: str,
    color: str,
    icon: ft.IconData,
    on_dismiss: Callable[[], object] | None = None,
) -> ft.Container:
    async def _dismiss(_e: object = None) -> None:
        await _invoke(on_dismiss)

    return ft.Container(
        bgcolor=palette.surface_hover,
        border=ft.Border.only(left=ft.BorderSide(2.5, color)),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        content=ft.Row(
            [
                ft.Icon(icon, size=15, color=color),
                ft.Text(
                    message,
                    size=palette.fs(12),
                    color=palette.text,
                    max_lines=2,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
                *(
                    [
                        ft.IconButton(
                            ft.Icons.CLOSE_ROUNDED,
                            icon_size=12,
                            icon_color=palette.text_secondary,
                            tooltip="Dismiss",
                            width=22,
                            height=22,
                            padding=0,
                            on_click=_dismiss,
                        )
                    ]
                    if on_dismiss is not None
                    else []
                ),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )


# ---------------------------------------------------------------------------
# Compact composer
# ---------------------------------------------------------------------------


@ft.component
def _BrowserUseInput(
    seed_text: str,
    palette: Palette,
    max_lines: int,
    on_submit: Callable[[], None],
    register: Callable[[ft.TextField], None],
):
    submit_ref: ft.Ref[Callable[[], None] | None] = ft.use_ref(None)
    register_ref: ft.Ref[Callable[[ft.TextField], None] | None] = ft.use_ref(None)
    submit_ref.current = on_submit
    register_ref.current = register

    def _submit(_event: object = None) -> None:
        callback = submit_ref.current
        if callback is not None:
            callback()

    field = ft.TextField(
        data="browser-use-input",
        value=seed_text,
        hint_text="Ask Browser Use to do something on the web…",
        multiline=True,
        min_lines=1,
        max_lines=max_lines,
        shift_enter=True,
        filled=False,
        border=ft.NoInputBorder(),
        text_size=palette.fs(14),
        text_style=ft.TextStyle(size=palette.fs(14), color=palette.text, height=1.5),
        color=palette.text,
        hint_style=ft.TextStyle(size=palette.fs(14), color=palette.text_tertiary),
        content_padding=ft.Padding.symmetric(horizontal=2, vertical=2),
        autofocus=True,
        on_submit=_submit,
    )
    if register_ref.current is not None:
        register_ref.current(field)
    return field


_MemoBrowserUseInput = ft.memo(_BrowserUseInput)


@ft.component
def _BrowserUseComposer(
    palette: Palette,
    *,
    max_input_lines: int,
    seed_nonce: int,
    seed_text: str,
    busy: bool,
    configured: bool,
    connection_name: str,
    model_name: str,
    context_window: int,
    connections: tuple[Any, ...],
    effort: str,
    effort_choices: tuple[str, ...],
    on_open_model_picker: Callable[[], object] | None,
    on_effort: Callable[[str], None] | None,
    on_send: Callable[[], None] | None,
    on_stop: Callable[[], None] | None,
    register_input: Callable[[ft.TextField], None] | None,
):
    popup_bg = palette.surface_raised if palette.is_dark else palette.surface

    def chip(
        icon: ft.IconData | ft.Control,
        label: str,
        *,
        tooltip: str | None = None,
        data: str | None = None,
        on_click: Callable[[], object] | None = None,
    ) -> ft.Container:
        leading: ft.Control = (
            icon
            if isinstance(icon, ft.Control)
            else ft.Icon(icon, size=14, color=palette.text_tertiary)
        )
        return ft.Container(
            data=data,
            content=ft.Row(
                [
                    leading,
                    ft.Text(
                        label,
                        size=palette.fs(11.5),
                        weight=ft.FontWeight.W_500,
                        color=palette.text_secondary,
                        no_wrap=True,
                    ),
                    ft.Icon(
                        ft.Icons.KEYBOARD_ARROW_DOWN_ROUNDED,
                        size=14,
                        color=palette.text_tertiary,
                    ),
                ],
                spacing=3,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            border_radius=RADIUS_CONTROL,
            padding=ft.Padding.only(left=7, right=4, top=4, bottom=4),
            bgcolor="transparent",
            animate=HOVER_ANIM,
            tooltip=tooltip,
            on_click=(lambda _e: on_click()) if on_click is not None else None,
            ink=on_click is not None,
        )

    chips: list[ft.Control] = []
    current = next((item for item in connections if item.name == connection_name), None)
    if on_open_model_picker is not None:
        active_provider = str(current.provider or "custom") if current is not None else "custom"
        provider_label = str(current.provider_label or "Custom") if current is not None else ""
        ctx_label = format_context_window(context_window)
        model_label = truncate(model_name or "Select model", 26)
        tooltip_parts = [
            part
            for part in (model_name or "No model", connection_name, provider_label, ctx_label)
            if part
        ]
        chips.append(
            chip(
                provider_logo(active_provider, palette, size=14)
                if current is not None
                else ft.Icon(ft.Icons.KEY_ROUNDED, size=14, color=palette.accent),
                model_label,
                tooltip=" · ".join(tooltip_parts) if tooltip_parts else "Choose a model",
                data="browser-use-model-chip",
                on_click=on_open_model_picker,
            )
        )
    else:
        chips.append(
            chip(
                ft.Icon(ft.Icons.KEY_ROUNDED, size=14, color=palette.text_tertiary),
                "Select model",
                data="browser-use-model-chip",
            )
        )

    effort_full = _EFFORT_LABELS.get(effort, effort.title())
    effort_items: list[ft.Control] = []
    for value in reversed(effort_choices):
        selected = value == effort
        row_controls: list[ft.Control] = [
            ft.Text(
                _EFFORT_LABELS.get(value, value.title()),
                size=palette.fs(12),
                color=palette.accent if selected else palette.text_secondary,
                weight=ft.FontWeight.W_600 if selected else ft.FontWeight.W_400,
            )
        ]
        if selected:
            row_controls.append(ft.Icon(ft.Icons.CHECK_ROUNDED, size=14, color=palette.accent))
        effort_items.append(
            ft.PopupMenuItem(
                height=34,
                padding=0,
                content=ft.Container(
                    width=190,
                    height=34,
                    padding=ft.Padding.symmetric(horizontal=12),
                    bgcolor=popup_bg,
                    content=ft.Row(
                        row_controls,
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ),
                on_click=(
                    lambda _e, v=value: on_effort(v) if on_effort is not None else None
                ),
            )
        )
    chips.append(
        ft.PopupMenuButton(
            content=chip(
                ft.Icons.BOLT_ROUNDED,
                _COMPACT_EFFORT_LABELS.get(effort, effort.title()),
                tooltip=f"Reasoning effort: {effort_full}",
                data="browser-use-effort-chip",
            ),
            items=effort_items,
            disabled=on_effort is None or not configured,
            menu_padding=ft.Padding.all(0),
            size_constraints=ft.BoxConstraints(min_width=190, max_width=190),
        )
    )
    chips.append(ft.Container(expand=True))
    chips.append(
        ft.Container(
            data="browser-use-stop" if busy else "browser-use-send",
            content=ft.FilledButton(
                content=ft.Icon(
                    ft.Icons.STOP_ROUNDED if busy else ft.Icons.ARROW_UPWARD_ROUNDED,
                    size=16,
                    color=palette.accent_text,
                ),
                width=30,
                height=30,
                bgcolor=palette.red if busy else palette.accent,
                disabled=not (configured or busy),
                tooltip="Stop" if busy else "Send · Enter",
                style=ft.ButtonStyle(
                    shape=ft.RoundedRectangleBorder(radius=10),
                    padding=0,
                    elevation=0,
                ),
                on_click=lambda _e: (
                    on_stop()
                    if busy and on_stop is not None
                    else (on_send() if on_send is not None else None)
                ),
            ),
            opacity=0.5 if (not configured and not busy) else 1.0,
        )
    )

    if register_input is not None:
        input_control: ft.Control = cast(
            ft.Control,
            _MemoBrowserUseInput(
                seed_text,
                palette,
                max_input_lines,
                lambda: on_send() if on_send is not None else None,
                register_input,
                key=seed_nonce,  # pyright: ignore[reportCallIssue]
            ),
        )
    else:
        input_control = ft.TextField(
            data="browser-use-input",
            value=seed_text,
            hint_text="Ask Browser Use to do something on the web…",
            multiline=True,
            min_lines=1,
            max_lines=max_input_lines,
            shift_enter=True,
            filled=False,
            border=ft.NoInputBorder(),
            text_size=palette.fs(14),
            text_style=ft.TextStyle(size=palette.fs(14), color=palette.text, height=1.5),
            color=palette.text,
            hint_style=ft.TextStyle(size=palette.fs(14), color=palette.text_tertiary),
            content_padding=ft.Padding.symmetric(horizontal=2, vertical=2),
            on_submit=lambda _e: on_send() if on_send is not None else None,
        )
    return ft.Container(
        padding=ft.Padding.only(left=16, right=12, top=10, bottom=8),
        bgcolor=palette.surface,
        border=ft.Border.all(1, palette.accent if busy else palette.border_strong),
        border_radius=RADIUS_CARD,
        animate=HOVER_ANIM,
        content=ft.Column(
            [
                input_control,
                ft.Row(
                    chips,
                    spacing=5,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=7,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        ),
    )


# ---------------------------------------------------------------------------
# Compact transcript
# ---------------------------------------------------------------------------


def _tool_failed(output: str | None) -> bool:
    if not output:
        return False
    text = output.lstrip()
    return text.startswith(("Error:", "The user declined", "Tool call cancelled"))


def _segment_controls(segment: Segment, palette: Palette) -> list[ft.Control]:
    controls: list[ft.Control] = []
    thinking = segment.thinking.strip()
    if thinking:
        controls.append(
            ft.Container(
                bgcolor="transparent",
                border=ft.Border.only(left=ft.BorderSide(2, palette.border_strong)),
                padding=ft.Padding.only(left=10, top=2, bottom=2, right=4),
                content=ft.Text(
                    thinking,
                    size=palette.fs(12),
                    color=palette.text_tertiary,
                    max_lines=4,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    style=ft.TextStyle(height=1.45),
                ),
            )
        )
    answer = segment.answer.strip()
    if answer:
        if segment.done:
            controls.append(_mini_markdown(answer, palette))
        else:
            controls.append(
                ft.Text(
                    answer,
                    size=palette.fs(14.5),
                    color=palette.text,
                    selectable=True,
                    style=ft.TextStyle(height=1.6),
                )
            )
    return controls


def _tool_row(call: ToolCall, palette: Palette) -> ft.Control:
    running = call.output is None
    failed = _tool_failed(call.output)
    color = palette.red if failed else (palette.accent if running else palette.green)
    summary = tool_summary(call.name, call.args) or call.name
    status: ft.Control = (
        ft.ProgressRing(width=12, height=12, stroke_width=1.6, color=color)
        if running
        else ft.Icon(
            ft.Icons.ERROR_OUTLINE_ROUNDED if failed else ft.Icons.CHECK_CIRCLE_ROUNDED,
            size=15,
            color=color,
        )
    )
    rows: list[ft.Control] = [
        ft.Row(
            [
                ft.Container(
                    width=26,
                    height=26,
                    border_radius=7,
                    bgcolor=palette.accent_soft
                    if call.name == "browser"
                    else palette.surface_raised,
                    alignment=ft.Alignment.CENTER,
                    content=ft.Icon(
                        ft.Icons.WEB_ASSET_ROUNDED
                        if call.name == "browser"
                        else ft.Icons.BUILD_ROUNDED,
                        size=14,
                        color=palette.accent if call.name == "browser" else palette.text_secondary,
                    ),
                ),
                ft.Text(
                    browser_display_name(call.name, call.args),
                    size=palette.fs(11.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text_secondary,
                    no_wrap=True,
                ),
                ft.Text(
                    summary,
                    size=palette.fs(13),
                    weight=ft.FontWeight.W_500,
                    color=palette.text,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
                status,
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
    ]
    if failed and call.output:
        rows.append(_ErrorText(call.output.strip(), palette))
    return ft.Container(
        content=ft.Column(rows, spacing=4, tight=True),
        padding=ft.Padding.symmetric(horizontal=4, vertical=4),
    )


def _mini_markdown(text: str, palette: Palette) -> ft.Markdown:
    """Light Markdown rendering for finalized browser answers."""
    style = ft.MarkdownStyleSheet(
        p_text_style=ft.TextStyle(color=palette.text, size=palette.fs(14.5), height=1.55),
        h1_text_style=ft.TextStyle(
            color=palette.text,
            size=palette.fs(18),
            weight=ft.FontWeight.W_700,
            height=1.3,
        ),
        h1_padding=ft.Padding.only(top=8, bottom=3),
        h2_text_style=ft.TextStyle(
            color=palette.text,
            size=palette.fs(16),
            weight=ft.FontWeight.W_600,
            height=1.35,
        ),
        h2_padding=ft.Padding.only(top=7, bottom=3),
        h3_text_style=ft.TextStyle(
            color=palette.text,
            size=palette.fs(14.5),
            weight=ft.FontWeight.W_600,
            height=1.4,
        ),
        h3_padding=ft.Padding.only(top=6, bottom=2),
        strong_text_style=ft.TextStyle(color=palette.text, weight=ft.FontWeight.W_600),
        em_text_style=ft.TextStyle(italic=True),
        a_text_style=ft.TextStyle(
            color=palette.accent,
            decoration=ft.TextDecoration.UNDERLINE,
            decoration_color=ft.Colors.with_opacity(0.45, palette.accent),
        ),
        list_bullet_text_style=ft.TextStyle(color=palette.text_tertiary, size=palette.fs(14.5)),
        block_spacing=8,
        code_text_style=ft.TextStyle(
            color=palette.text,
            bgcolor=palette.code_bg,
            font_family="monospace",
            size=palette.fs(12.5),
        ),
        codeblock_decoration=ft.BoxDecoration(
            bgcolor=palette.code_bg,
            border_radius=ft.BorderRadius.all(8),
        ),
        codeblock_padding=10,
        blockquote_text_style=ft.TextStyle(
            color=palette.text_secondary,
            size=palette.fs(13.5),
            height=1.5,
        ),
        blockquote_padding=ft.Padding.only(left=10, right=10, top=6, bottom=6),
        blockquote_decoration=ft.BoxDecoration(
            bgcolor=palette.code_bg,
            border=ft.Border.only(left=ft.BorderSide(2, palette.accent)),
            border_radius=ft.BorderRadius.only(top_right=6, bottom_right=6),
        ),
        table_head_text_style=ft.TextStyle(
            color=palette.text,
            size=palette.fs(12.5),
            weight=ft.FontWeight.W_600,
        ),
        table_body_text_style=ft.TextStyle(
            color=palette.text,
            size=palette.fs(12.5),
        ),
        table_cells_decoration=ft.BoxDecoration(border=ft.Border.all(0.5, palette.border)),
        table_cells_padding=ft.Padding.symmetric(horizontal=8, vertical=5),
    )
    return ft.Markdown(
        text,
        selectable=True,
        extension_set=ft.MarkdownExtensionSet.GITHUB_FLAVORED,
        code_theme=(
            ft.MarkdownCodeTheme.ATOM_ONE_DARK
            if palette.is_dark
            else ft.MarkdownCodeTheme.ATOM_ONE_LIGHT
        ),
        auto_follow_links=True,
        soft_line_break=True,
        fit_content=True,
        shrink_wrap=True,
        md_style_sheet=style,
    )


@ft.component
def _ErrorText(text: str, palette: Palette):
    """Compact error preview with a click-to-expand full message."""
    expanded, set_expanded = ft.use_state(False)
    truncated = len(text) > 220
    shown = text if expanded or not truncated else text[:220].rstrip() + "…"
    rows: list[ft.Control] = [
        ft.Text(
            shown,
            size=palette.fs(11.5),
            color=palette.red,
            selectable=True,
            style=ft.TextStyle(height=1.45),
        )
    ]
    if truncated:
        rows.append(
            ft.Container(
                data="browser-error-toggle",
                padding=ft.Padding.only(top=2),
                on_click=lambda _e: set_expanded(lambda v: not v),
                ink=True,
                content=ft.Text(
                    "Show less" if expanded else "Show full error",
                    size=palette.fs(11),
                    weight=ft.FontWeight.W_500,
                    color=palette.accent,
                ),
            )
        )
    return ft.Column(rows, spacing=2, tight=True)


@ft.component
def _MiniTranscript(
    transcript: Transcript,
    palette: Palette,
    *,
    busy: bool,
    configured: bool,
    empty_text: str,
):
    controls: list[ft.Control] = []
    for item in transcript.items:
        if isinstance(item, UserItem):
            controls.append(
                ft.Row(
                    [
                        ft.Container(
                            content=ft.Text(
                                item.text,
                                size=palette.fs(14),
                                color=palette.text,
                                selectable=True,
                                style=ft.TextStyle(height=1.5),
                            ),
                            bgcolor=palette.accent_soft,
                            border_radius=12,
                            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
                            max_width=640,
                        )
                    ],
                    alignment=ft.MainAxisAlignment.END,
                )
            )
        elif isinstance(item, NoteItem):
            controls.append(
                ft.Text(
                    item.text,
                    size=palette.fs(11.5),
                    color=palette.text_tertiary,
                    style=ft.TextStyle(height=1.4),
                )
            )
        elif isinstance(item, AssistantItem):
            block: list[ft.Control] = []
            for part in item.body:
                if isinstance(part, Segment):
                    block.extend(_segment_controls(part, palette))
                elif isinstance(part, ToolGroup):
                    for call in part.calls:
                        block.append(_tool_row(call, palette))
            if item.live is not None:
                block.extend(_segment_controls(item.live, palette))
            if block:
                controls.append(ft.Column(block, spacing=8, tight=True))
    if not controls and busy:
        return ft.Container(data="browser-use-empty", expand=True)
    if not controls:
        empty_lines: list[ft.Control] = [
            ft.Text(
                empty_text if not configured else "Ask Browser Use to do something on the web.",
                size=palette.fs(13.5),
                color=palette.text_tertiary,
                text_align=ft.TextAlign.CENTER,
            )
        ]
        if configured:
            empty_lines.append(
                ft.Text(
                    "Browser actions run automatically — no confirmation prompts.",
                    size=palette.fs(11.5),
                    color=palette.text_tertiary,
                    text_align=ft.TextAlign.CENTER,
                )
            )
        return ft.Container(
            data="browser-use-empty",
            expand=True,
            alignment=ft.Alignment.CENTER,
            content=ft.Column(
                empty_lines,
                spacing=5,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
    return ft.ListView(
        controls=controls,
        expand=True,
        auto_scroll=True,
        # Jump straight to the latest content instead of visibly animating
        # from the top when the Browser Use page opens.
        auto_scroll_animation=0,
        spacing=14,
        padding=ft.Padding.symmetric(horizontal=12, vertical=12),
    )


# ---------------------------------------------------------------------------
# Slim management panel
# ---------------------------------------------------------------------------


@ft.component
def _BrowserPanel(
    palette: Palette,
    *,
    snapshot: BrowserSnapshot,
    on_install: Callable[[], object] | None,
    on_cancel_install: Callable[[], object] | None,
    on_launch: Callable[[], object] | None,
    on_navigate: Callable[[str], object] | None,
    on_back: Callable[[], object] | None,
    on_forward: Callable[[], object] | None,
    on_reload: Callable[[], object] | None,
    on_home: Callable[[], object] | None,
    on_new_tab: Callable[[], object] | None,
    on_activate_tab: Callable[[int], object] | None,
    on_close_tab: Callable[[int], object] | None,
    on_focus: Callable[[], object] | None,
    on_close_browser: Callable[[], object] | None,
    on_clear_data: Callable[[], object] | None,
    on_open_profile_folder: Callable[[], object] | None,
    on_open_browsers_folder: Callable[[], object] | None,
):
    installed = bool(snapshot.installed)
    installing = bool(snapshot.installing)
    running = bool(snapshot.running)
    playwright_ok = bool(snapshot.playwright_available)
    busy = bool(snapshot.launching or snapshot.clearing or installing)
    can_nav = installed and not busy and playwright_ok
    current_url = snapshot.current_url or _DEFAULT_URL

    async def submit_address(value: str) -> None:
        text = str(value or "").strip()
        if text:
            await _invoke(on_navigate, text)

    if not playwright_ok:
        state_text, state_color = "Setup needed", palette.red
    elif installing:
        state_text, state_color = "Downloading", palette.yellow
    elif running:
        state_text, state_color = "Running", palette.green
    elif installed:
        state_text, state_color = "Ready", palette.accent
    else:
        state_text, state_color = "Not installed", palette.text_tertiary

    sections: list[ft.Control] = [
        ft.Row(
            [
                ft.Text(
                    "Browser",
                    size=palette.fs(13.5),
                    weight=ft.FontWeight.W_600,
                    color=palette.text,
                ),
                _status_dot(palette, state_text, state_color),
            ],
            spacing=7,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
    ]

    runtime: list[ft.Control] = []
    if not playwright_ok:
        runtime.append(
            ft.Text(
                "Install Playwright to enable the browser.",
                size=palette.fs(12),
                color=palette.text_secondary,
            )
        )
    elif installing:
        progress = snapshot.download_progress
        ratio = (
            float(progress)
            if isinstance(progress, (int, float)) and 0 <= progress <= 1
            else None
        )
        runtime.extend(
            [
                ft.Text(
                    snapshot.download_detail or "Downloading Chromium…",
                    size=palette.fs(12),
                    color=palette.text_secondary,
                ),
                ft.ProgressBar(
                    value=ratio,
                    color=palette.accent,
                    bgcolor=palette.surface_hover,
                    bar_height=4,
                    border_radius=2,
                ),
                _ActionButton(
                    palette,
                    label="Cancel",
                    icon=ft.Icons.CLOSE_ROUNDED,
                    variant="quiet",
                    disabled=on_cancel_install is None,
                    data="browser-cancel-download",
                    on_click=on_cancel_install,
                ),
            ]
        )
    elif not installed:
        runtime.extend(
            [
                ft.Text(
                    "Chromium isn't downloaded yet.",
                    size=palette.fs(12),
                    color=palette.text_secondary,
                ),
                _ActionButton(
                    palette,
                    label="Download Chromium",
                    icon=ft.Icons.DOWNLOAD_ROUNDED,
                    variant="primary",
                    data="browser-download",
                    on_click=on_install,
                ),
            ]
        )
    elif running:
        runtime.extend(
            [
                ft.Text(
                    "Chromium is running.",
                    size=palette.fs(12),
                    color=palette.text_secondary,
                ),
                ft.Row(
                    [
                        _ActionButton(
                            palette,
                            label="Show",
                            icon=ft.Icons.PRESENT_TO_ALL_ROUNDED,
                            variant="tonal",
                            disabled=on_focus is None,
                            data="browser-focus",
                            on_click=on_focus,
                        ),
                        _ActionButton(
                            palette,
                            label="Close",
                            icon=ft.Icons.STOP_CIRCLE_ROUNDED,
                            variant="quiet",
                            disabled=on_close_browser is None,
                            data="browser-stop",
                            on_click=on_close_browser,
                        ),
                    ],
                    spacing=4,
                ),
            ]
        )
    else:
        runtime.append(
            _ActionButton(
                palette,
                label="Launch Chromium",
                icon=ft.Icons.LAUNCH_ROUNDED,
                variant="primary",
                disabled=on_launch is None,
                data="browser-launch",
                on_click=on_launch,
            )
        )
    sections.append(
        ft.Column(
            [_section_label(palette, "BROWSER"), ft.Column(runtime, spacing=6, tight=True)],
            spacing=5,
            tight=True,
        )
    )

    if installed and playwright_ok:
        address = ft.TextField(
            data="browser-address-input",
            value=current_url if running else "",
            hint_text="Search or enter URL…",
            multiline=False,
            dense=True,
            filled=False,
            disabled=not can_nav,
            border=ft.NoInputBorder(),
            text_size=palette.fs(12),
            text_style=mono_style(palette, size=11.5, color=palette.text),
            color=palette.text,
            hint_style=ft.TextStyle(size=palette.fs(12), color=palette.text_tertiary),
            content_padding=ft.Padding.symmetric(horizontal=4, vertical=5),
            on_submit=lambda e: submit_address(str(e.control.value or "")),
        )
        sections.append(
            ft.Column(
                [
                    _section_label(palette, "PAGE"),
                    ft.Row(
                        [
                            _IconButton(
                                palette,
                                icon=ft.Icons.ARROW_BACK_ROUNDED,
                                tooltip="Back",
                                data="browser-back",
                                disabled=not running or busy,
                                on_click=on_back,
                            ),
                            _IconButton(
                                palette,
                                icon=ft.Icons.ARROW_FORWARD_ROUNDED,
                                tooltip="Forward",
                                data="browser-forward",
                                disabled=not running or busy,
                                on_click=on_forward,
                            ),
                            _IconButton(
                                palette,
                                icon=ft.Icons.REFRESH_ROUNDED,
                                tooltip="Reload",
                                data="browser-reload",
                                disabled=not running or busy,
                                on_click=on_reload,
                            ),
                            _IconButton(
                                palette,
                                icon=ft.Icons.HOME_ROUNDED,
                                tooltip="Home",
                                data="browser-home",
                                disabled=not can_nav,
                                on_click=on_home,
                            ),
                            ft.Container(expand=True),
                            _IconButton(
                                palette,
                                icon=ft.Icons.ADD_ROUNDED,
                                tooltip="New tab",
                                data="browser-new-tab",
                                disabled=not can_nav,
                                on_click=on_new_tab,
                            ),
                        ],
                        spacing=1,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(
                        height=34,
                        bgcolor=palette.surface_raised if not palette.is_dark else palette.code_bg,
                        border_radius=7,
                        padding=ft.Padding.only(left=7, right=3),
                        content=ft.Row(
                            [
                                ft.Icon(
                                    ft.Icons.LOCK_OUTLINE_ROUNDED
                                    if current_url.lower().startswith("https://")
                                    else ft.Icons.PUBLIC_ROUNDED,
                                    size=12,
                                    color=palette.green
                                    if current_url.lower().startswith("https://")
                                    else palette.text_tertiary,
                                ),
                                ft.Container(expand=True, content=address),
                            ],
                            spacing=3,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ),
                ],
                spacing=6,
                tight=True,
            )
        )

        if snapshot.tabs:
            tab_rows: list[ft.Control] = []
            for tab in snapshot.tabs:
                tab_rows.append(
                    ft.Container(
                        data=f"browser-tab-{tab.index}",
                        bgcolor=palette.accent_soft if tab.active else "transparent",
                        border_radius=6,
                        padding=ft.Padding.only(left=7, right=1, top=4, bottom=4),
                        content=ft.Row(
                            [
                                ft.Text(
                                    tab.title or display_browser_host(tab.url) or "about:blank",
                                    size=palette.fs(12),
                                    weight=(
                                        ft.FontWeight.W_500
                                        if tab.active
                                        else ft.FontWeight.W_400
                                    ),
                                    color=palette.text,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                    expand=True,
                                ),
                                _IconButton(
                                    palette,
                                    icon=ft.Icons.CLOSE_ROUNDED,
                                    tooltip="Close tab",
                                    data=f"browser-tab-close-{tab.index}",
                                    disabled=busy,
                                    on_click=(
                                        lambda i=tab.index: _invoke(on_close_tab, i)
                                    )
                                    if on_close_tab is not None
                                    else None,
                                ),
                            ],
                            spacing=4,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        on_click=(
                            None
                            if busy
                            else (
                                lambda _e=None, i=tab.index: _invoke(on_activate_tab, i)
                            )
                        ),
                        ink=not busy,
                    )
                )
            sections.append(
                ft.Column(
                    [
                        _section_label(palette, f"TABS · {len(snapshot.tabs)}"),
                        ft.Column(tab_rows, spacing=1, tight=True),
                    ],
                    spacing=5,
                    tight=True,
                )
            )

    sections.append(
        ft.Column(
            [
                _section_label(palette, "DATA"),
                ft.Row(
                    [
                        ft.Text("Profile", size=palette.fs(12.5), color=palette.text),
                        ft.Text(
                            format_bytes(snapshot.profile_bytes)
                            if snapshot.profile_bytes > 0
                            else "Clean",
                            size=palette.fs(11.5),
                            color=palette.text_tertiary,
                        ),
                        ft.Container(expand=True),
                        _IconButton(
                            palette,
                            icon=ft.Icons.FOLDER_OPEN_ROUNDED,
                            tooltip="Open profile folder",
                            data="browser-open-profile",
                            disabled=on_open_profile_folder is None,
                            on_click=on_open_profile_folder,
                        ),
                    ],
                    spacing=5,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    [
                        ft.Text(
                            "Clear data",
                            size=palette.fs(12.5),
                            color=palette.text,
                        ),
                        ft.Container(expand=True),
                        _IconButton(
                            palette,
                            icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                            tooltip="Clear browser data",
                            data="browser-clear-btn",
                            disabled=busy or on_clear_data is None,
                            on_click=on_clear_data,
                        ),
                    ],
                    spacing=5,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    [
                        ft.Text("Chromium", size=palette.fs(12.5), color=palette.text),
                        ft.Text(
                            f"v{snapshot.chromium_version}"
                            if snapshot.chromium_version
                            else "",
                            size=palette.fs(11.5),
                            color=palette.text_tertiary,
                        ),
                        ft.Container(expand=True),
                        _IconButton(
                            palette,
                            icon=ft.Icons.FOLDER_OPEN_ROUNDED,
                            tooltip="Open Chromium folder",
                            data="browser-open-browsers",
                            disabled=on_open_browsers_folder is None,
                            on_click=on_open_browsers_folder,
                        ),
                    ],
                    spacing=5,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=4,
            tight=True,
        )
    )

    return ft.Container(
        data="browser-management",
        width=280,
        padding=ft.Padding.only(left=16),
        border=ft.Border.only(left=ft.BorderSide(1, palette.border)),
        content=ft.Column(
            sections,
            spacing=16,
            tight=True,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        ),
    )


# ---------------------------------------------------------------------------
# Unified compact Browser Use page
# ---------------------------------------------------------------------------


@ft.component
def BrowserUseView(
    palette: Palette,
    *,
    snapshot: BrowserSnapshot,
    transcript: Transcript,
    content_width: int = DEFAULT_CONTENT_WIDTH,
    max_input_lines: int = 6,
    available: bool = True,
    busy: bool = False,
    configured: bool = False,
    activity: ActivitySnapshot | None = None,
    usage: Any | None = None,
    seed_nonce: int = 0,
    seed_text: str = "",
    connection_name: str = "",
    model_name: str = "",
    context_window: int = 300_000,
    connections: tuple[Any, ...] = (),
    effort: str = "medium",
    effort_choices: tuple[str, ...] = (
        "none",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    ),
    on_open_model_picker: Callable[[], object] | None = None,
    on_effort: Callable[[str], None] | None = None,
    on_send: Callable[[], None] | None = None,
    on_stop: Callable[[], None] | None = None,
    on_new_session: Callable[[], None] | None = None,
    on_install: Callable[[], object] | None = None,
    on_cancel_install: Callable[[], object] | None = None,
    on_launch: Callable[[], object] | None = None,
    on_navigate: Callable[[str], object] | None = None,
    on_back: Callable[[], object] | None = None,
    on_forward: Callable[[], object] | None = None,
    on_reload: Callable[[], object] | None = None,
    on_home: Callable[[], object] | None = None,
    on_new_tab: Callable[[], object] | None = None,
    on_activate_tab: Callable[[int], object] | None = None,
    on_close_tab: Callable[[int], object] | None = None,
    on_focus_browser: Callable[[], object] | None = None,
    on_close_browser: Callable[[], object] | None = None,
    on_clear_data: Callable[[], object] | None = None,
    on_dismiss_message: Callable[[], object] | None = None,
    on_open_profile_folder: Callable[[], object] | None = None,
    on_open_browsers_folder: Callable[[], object] | None = None,
    register_input: Callable[[ft.TextField], None] | None = None,
):
    """Browser Use page: simple chat on the left, browser management on the right."""
    installing = bool(snapshot.installing)
    installed = bool(snapshot.installed)
    playwright_ok = bool(snapshot.playwright_available)

    if not available:
        status_text, status_color = "Unavailable", palette.red
    elif not playwright_ok:
        status_text, status_color = "Setup needed", palette.red
    elif installing:
        status_text, status_color = "Downloading", palette.yellow
    elif busy:
        status_text, status_color = "Working", palette.accent
    elif not installed:
        status_text, status_color = "Setup needed", palette.yellow
    else:
        status_text, status_color = "Ready", palette.green

    activity_text = ""
    if busy:
        if activity is not None and activity.active:
            label, detail = activity_headline(activity)
            parts = [label] + ([detail] if detail else [])
            if activity.elapsed_seconds is not None:
                parts.append(format_elapsed(activity.elapsed_seconds))
            activity_text = " · ".join(parts)
        else:
            activity_text = "Working…"

    header_children: list[ft.Control] = [
        _status_dot(palette, status_text, status_color)
    ]
    if activity_text:
        header_children.append(
            ft.Container(
                data="browser-use-activity",
                expand=True,
                content=ft.Text(
                    activity_text,
                    size=palette.fs(11.5),
                    color=palette.text_secondary,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
            )
        )
    else:
        header_children.append(ft.Container(expand=True))
    if usage is not None:
        ratio = max(0.0, min(1.0, float(usage.context_ratio)))
        pct = "<1%" if 0 < ratio < 0.01 else f"{ratio * 100:.0f}%"
        color = (
            palette.red
            if ratio >= 0.9
            else (palette.yellow if ratio >= 0.75 else palette.text_tertiary)
        )
        header_children.append(
            ft.Container(
                data="browser-use-context",
                tooltip=(
                    f"{compact_tokens(int(usage.context_tokens))} / "
                    f"{compact_tokens(int(usage.context_window))} tokens"
                ),
                content=ft.Text(
                    f"Context {pct}",
                    size=palette.fs(11),
                    color=color,
                    no_wrap=True,
                ),
            )
        )
    header_children.append(
        _ActionButton(
            palette,
            label="New session",
            icon=ft.Icons.ADD_COMMENT_ROUNDED,
            variant="quiet",
            compact=False,
            disabled=busy or on_new_session is None,
            data="browser-use-new-session",
            on_click=on_new_session,
        )
    )
    chat_header = ft.Container(
        data="browser-use-header",
        content=ft.Row(
            header_children,
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    banners: list[ft.Control] = []
    if snapshot.notice:
        kind = getattr(snapshot, "notice_kind", "success")
        color = (
            palette.yellow
            if kind == "warning"
            else (palette.accent if kind == "info" else palette.green)
        )
        icon = (
            ft.Icons.WARNING_AMBER_ROUNDED
            if kind == "warning"
            else (
                ft.Icons.INFO_OUTLINE_ROUNDED
                if kind == "info"
                else ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED
            )
        )
        banners.append(
            _banner(
                palette,
                message=_friendly_notice(snapshot.notice),
                color=color,
                icon=icon,
                on_dismiss=on_dismiss_message,
            )
        )
    if snapshot.error:
        banners.append(
            _banner(
                palette,
                message=snapshot.error,
                color=palette.red,
                icon=ft.Icons.ERROR_OUTLINE_ROUNDED,
                on_dismiss=on_dismiss_message,
            )
        )

    empty_text = (
        "Browser Use is unavailable."
        if not available
        else "Select a model below to start."
    )
    mini_transcript = _MiniTranscript(
        transcript,
        palette,
        busy=busy,
        configured=configured,
        empty_text=empty_text,
    )
    composer = _BrowserUseComposer(
        palette,
        max_input_lines=max_input_lines,
        seed_nonce=seed_nonce,
        seed_text=seed_text,
        busy=busy,
        configured=configured,
        connection_name=connection_name,
        model_name=model_name,
        context_window=context_window,
        connections=connections,
        effort=effort,
        effort_choices=effort_choices,
        on_open_model_picker=on_open_model_picker,
        on_effort=on_effort,
        on_send=on_send,
        on_stop=on_stop,
        register_input=register_input if available else None,
    )
    left = ft.Column(
        [
            chat_header,
            *banners,
            ft.Container(
                data="browser-use-transcript",
                expand=True,
                content=mini_transcript,
            ),
            composer,
            ft.Container(
                data="browser-use-ephemeral-note",
                alignment=ft.Alignment.CENTER,
                content=ft.Text(
                    "Temporary session — not saved after closing the app.",
                    size=palette.fs(11),
                    color=palette.text_tertiary,
                    text_align=ft.TextAlign.CENTER,
                ),
            ),
        ],
        spacing=8,
        expand=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
    panel = _BrowserPanel(
        palette,
        snapshot=snapshot,
        on_install=on_install,
        on_cancel_install=on_cancel_install,
        on_launch=on_launch,
        on_navigate=on_navigate,
        on_back=on_back,
        on_forward=on_forward,
        on_reload=on_reload,
        on_home=on_home,
        on_new_tab=on_new_tab,
        on_activate_tab=on_activate_tab,
        on_close_tab=on_close_tab,
        on_focus=on_focus_browser,
        on_close_browser=on_close_browser,
        on_clear_data=on_clear_data,
        on_open_profile_folder=on_open_profile_folder,
        on_open_browsers_folder=on_open_browsers_folder,
    )
    page = ft.Container(
        data="browser-use-page",
        width=content_width,
        expand=True,
        content=ft.Row(
            [left, panel],
            spacing=16,
            expand=True,
            vertical_alignment=ft.CrossAxisAlignment.STRETCH,
        ),
    )
    return ft.Container(
        expand=True,
        alignment=ft.Alignment.TOP_CENTER,
        padding=ft.Padding.only(left=20, right=20, top=10, bottom=12),
        content=page,
    )
