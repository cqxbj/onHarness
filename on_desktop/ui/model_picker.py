"""Minimalist imperative modal model picker launched from the composer chip.

Mounted via ``page.show_dialog`` outside the ``@ft.component`` render tree, so
it uses plain Flet controls and updates in place (matching ``dialogs.py`` and
``approval.py``).

Flow: switch connection -> click a model (or type ID) -> optionally tweak
context -> click Use model (updates only this session; defaults are managed in
Settings -> Connections).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

import flet as ft

from ..formatting import format_context_window
from .theme import (
    MONO_FONT,
    RADIUS_CONTROL,
    Palette,
    mono_style,
)
from .widgets import (
    compact_input,
    icon_action_button,
    pill_tabs,
    provider_logo,
    tag,
)


def _tighten_input(palette: Palette, field: ft.TextField, *, height: int = 32) -> ft.TextField:
    """Shrink vertical chrome on a single-line TextField while keeping it centered."""
    field.height = height
    field.text_size = palette.fs(11.5)
    field.text_vertical_align = ft.VerticalAlignment.CENTER
    field.content_padding = ft.Padding.symmetric(horizontal=10, vertical=0)
    return field


def _format_reset_time(raw: str) -> str:
    """Format an ISO-8601 UTC timestamp into concise local ``MM-DD HH:MM``."""
    text = (raw or "").strip()
    if not text:
        return ""
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%m-%d %H:%M")
    except ValueError:
        return ""


def _short_usage_error(exc: Exception) -> str:
    """Turn a usage fetch failure into a quiet, concise UI label."""
    resp = getattr(exc, "response", None)
    status = getattr(resp, "status_code", None)
    if isinstance(status, int):
        return f"HTTP {status}"
    name = type(exc).__name__.lower()
    if "timeout" in name:
        return "Timed out"
    if isinstance(exc, ValueError):
        msg = str(exc).strip()
        if msg:
            return msg
    return "Unavailable"


def _is_opencode_conn(conn: Any) -> bool:
    if conn is None:
        return False
    return str(getattr(conn, "provider", "") or "").strip().lower() == "opencode"


_QUOTA_DISPLAY_LABELS = {
    "5h": "5h",
    "wk": "Week",
    "mo": "Month",
}


def _quota_strip(
    palette: Palette,
    *,
    loading: bool,
    usage: Any,
    error: str,
    error_detail: str = "",
) -> ft.Container:
    """Refined 3-column OpenCode Go quota meter (5h / Week / Month)."""
    windows = tuple(getattr(usage, "windows", ()) or ()) if usage is not None else ()
    bg = palette.code_bg if palette.is_dark else ft.Colors.with_opacity(0.45, palette.surface_hover)
    track_color = ft.Colors.with_opacity(0.14 if palette.is_dark else 0.08, palette.text)
    divider_color = ft.Colors.with_opacity(0.7, palette.border)

    def _meter_cell(
        *,
        label: str,
        pct_text: str,
        ratio: float,
        fill_color: str,
        pct_color: str,
        tooltip: str = "",
    ) -> ft.Container:
        fill_pct = max(0.0, min(1.0, ratio))
        # Split the track with expand ratios so the bar adapts cleanly to full width.
        track_segments: list[ft.Control] = []
        if fill_pct > 0:
            fill_flex = max(2, round(fill_pct * 100))
            rest_flex = max(0, 100 - fill_flex)
            track_segments.append(
                ft.Container(
                    expand=fill_flex,
                    height=3.5,
                    bgcolor=fill_color,
                    border_radius=2,
                )
            )
            if rest_flex > 0:
                track_segments.append(ft.Container(expand=rest_flex, height=3.5))
        else:
            track_segments.append(ft.Container(expand=1, height=3.5))

        return ft.Container(
            expand=True,
            tooltip=tooltip or None,
            data=f"quota-window:{label}",
            padding=ft.Padding.symmetric(horizontal=4),
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text(
                                label,
                                size=palette.fs(10),
                                weight=ft.FontWeight.W_500,
                                color=palette.text_tertiary,
                            ),
                            ft.Text(
                                pct_text,
                                size=palette.fs(10),
                                weight=ft.FontWeight.W_600,
                                font_family=MONO_FONT,
                                style=mono_style(palette, size=10, color=pct_color),
                            ),
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(
                        height=3.5,
                        bgcolor=track_color,
                        border_radius=2,
                        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                        content=ft.Row(track_segments, spacing=0),
                    ),
                ],
                spacing=4,
                tight=True,
            ),
        )

    def _join_cells(cells: list[ft.Container]) -> ft.Row:
        row_controls: list[ft.Control] = []
        for idx, cell in enumerate(cells):
            if idx > 0:
                row_controls.append(
                    ft.Container(width=1, height=20, bgcolor=divider_color)
                )
            row_controls.append(cell)
        return ft.Row(
            row_controls,
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    if loading and not windows:
        skeleton_cells = [
            _meter_cell(
                label=lbl,
                pct_text="–",
                ratio=0.0,
                fill_color=track_color,
                pct_color=palette.text_tertiary,
            )
            for lbl in ("5h", "Week", "Month")
        ]
        content: ft.Control = _join_cells(skeleton_cells)
    elif windows:
        cells: list[ft.Container] = []
        for win in windows:
            raw_label = str(getattr(win, "label", "") or "")
            label = _QUOTA_DISPLAY_LABELS.get(raw_label, raw_label)
            pct = float(getattr(win, "percent", 0.0) or 0.0)
            status = str(getattr(win, "status", "ok") or "ok")
            reset_label = _format_reset_time(str(getattr(win, "resets_at", "") or ""))
            if pct >= 95 or status != "ok":
                fill_color = palette.red
                pct_color = palette.red
            elif pct >= 80:
                fill_color = palette.yellow
                pct_color = palette.yellow
            else:
                fill_color = palette.accent
                pct_color = palette.text_secondary

            pct_text = f"{round(pct)}%"
            tip = f"{label} · {pct_text} used"
            if reset_label:
                tip += f" · resets {reset_label}"
            if status != "ok":
                tip += f" ({status})"

            cells.append(
                _meter_cell(
                    label=label,
                    pct_text=pct_text,
                    ratio=pct / 100.0,
                    fill_color=fill_color,
                    pct_color=pct_color,
                    tooltip=tip,
                )
            )
        content = _join_cells(cells)
    else:
        reason = error or "Unavailable"
        right_label = "" if reason == "Unavailable" else reason
        row_items: list[ft.Control] = [
            ft.Row(
                [
                    ft.Icon(
                        ft.Icons.INFO_OUTLINE_ROUNDED,
                        size=12.5,
                        color=palette.text_tertiary,
                    ),
                    ft.Text(
                        "Usage unavailable",
                        size=palette.fs(10.5),
                        color=palette.text_tertiary,
                    ),
                ],
                spacing=5,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        ]
        if right_label:
            row_items.append(
                ft.Text(
                    right_label,
                    size=palette.fs(10),
                    font_family=MONO_FONT,
                    style=mono_style(palette, size=10, color=palette.text_tertiary),
                )
            )
        content = ft.Container(
            tooltip=(error_detail or "Could not fetch OpenCode Go usage."),
            padding=ft.Padding.symmetric(horizontal=4),
            content=ft.Row(
                row_items,
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    return ft.Container(
        height=36,
        bgcolor=bg,
        border_radius=RADIUS_CONTROL,
        padding=ft.Padding.symmetric(horizontal=8, vertical=5),
        alignment=ft.Alignment.CENTER,
        content=content,
    )


def build_model_picker_dialog(
    palette: Palette,
    *,
    page: ft.Page,
    connections: tuple[Any, ...],
    initial_connection: str,
    active_connection: str,
    active_model: str,
    active_context_window: int,
    context_window_max: int = 1_000_000,
    on_list_models: Callable[[str, bool], Awaitable[tuple[Any, ...]]],
    on_get_usage: Callable[[str, bool], Awaitable[Any]] | None = None,
    on_open_connections: Callable[[], None] | None = None,
    on_apply: Callable[[str, str, int | None], None],
    on_close: Callable[[], None],
    title: str = "Choose model",
    confirm_label: str = "Use model",
    show_tabs: bool = True,
) -> ft.AlertDialog:
    """Build a clean, minimalist modal ``AlertDialog`` for picking connection + model."""
    conn_by_name = {str(c.name): c for c in connections}
    default_conn = (
        initial_connection
        if initial_connection in conn_by_name
        else (str(connections[0].name) if connections else "")
    )
    max_win = max(1, int(context_window_max))

    initial_conn_obj = conn_by_name.get(default_conn)
    initial_model = (
        active_model
        if default_conn == active_connection
        else str(getattr(initial_conn_obj, "default_model", "") or "")
    )
    initial_ctx = (
        active_context_window
        if default_conn == active_connection
        else int(getattr(initial_conn_obj, "default_context_window", active_context_window))
    )

    state: dict[str, Any] = {
        "conn": default_conn,
        "selected_model": initial_model,
        "picked_from_list": True,
        "models": (),
        "loading": False,
        "error": "",
        "usage": None,
        "usage_loading": False,
        "usage_error": "",
        "usage_error_detail": "",
        "query": "",
        "form_error": "",
        "ctx_value": str(min(max(1, initial_ctx), max_win)),
        "ctx_editing": False,
        "req_id": 0,
        "usage_req_id": 0,
        "closed": False,
    }

    subtitle_text = ft.Text("", size=palette.fs(11), color=palette.text_tertiary)
    settings_btn = icon_action_button(
        palette,
        ft.Icons.SETTINGS_OUTLINED,
        tooltip="Manage connections",
        data="picker-manage-connections",
    )
    settings_btn.padding = ft.Padding.all(4)
    refresh_btn = icon_action_button(
        palette,
        ft.Icons.REFRESH_ROUNDED,
        tooltip="Refresh models",
    )
    refresh_btn.padding = ft.Padding.all(4)
    close_btn = icon_action_button(
        palette,
        ft.Icons.CLOSE_ROUNDED,
        tooltip="Close",
        on_click=lambda _e: _close(),
    )
    close_btn.padding = ft.Padding.all(4)
    tabs_host = ft.Container()
    stale_host = ft.Container(visible=False)
    list_host = ft.Container()
    form_error_text = ft.Text("", size=palette.fs(10.5), color=palette.red, visible=False)

    ctx_host = ft.Container(height=28, alignment=ft.Alignment.CENTER)
    ctx_field = ft.TextField(
        data="selected_ctx",
        value=str(state["ctx_value"]),
        hint_text=str(initial_ctx),
        hint_style=ft.TextStyle(size=palette.fs(11), color=palette.text_tertiary),
        width=74,
        height=24,
        dense=True,
        max_lines=1,
        autofocus=True,
        text_size=palette.fs(11),
        text_align=ft.TextAlign.CENTER,
        text_vertical_align=ft.VerticalAlignment.CENTER,
        text_style=mono_style(palette, size=11, color=palette.text),
        filled=True,
        fill_color=(palette.code_bg if palette.is_dark else palette.surface_hover),
        border_radius=6,
        border_color=palette.accent,
        border_width=1,
        focused_border_color=palette.accent,
        focused_border_width=1.2,
        content_padding=ft.Padding.symmetric(horizontal=6, vertical=0),
    )

    def _commit_ctx_edit(_e: object = None) -> None:
        state["ctx_value"] = (ctx_field.value or "").strip()
        state["ctx_editing"] = False
        _sync_ctx_host()
        _safe_update()

    def _start_ctx_edit(_e: object = None) -> None:
        ctx_field.value = str(state["ctx_value"])
        state["ctx_editing"] = True
        _sync_ctx_host()
        _safe_update()

    ctx_field.on_change = lambda e: state.__setitem__(
        "ctx_value",
        str(getattr(getattr(e, "control", None), "value", "") or "").strip(),
    )
    ctx_field.on_submit = _commit_ctx_edit
    ctx_field.on_blur = _commit_ctx_edit

    _CTX_PRESETS = (128_000, 200_000, 300_000, 500_000, 1_000_000)

    def _reported_ctx(model_id: str | None = None) -> int | None:
        """Return the model's exact reported context limit, if any (allows >1M)."""
        target = str(state["selected_model"] if model_id is None else model_id).strip()
        if target:
            for item in state["models"]:
                if str(item.id) == target:
                    raw = getattr(item, "context", None)
                    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
                        return int(raw)
                    break
        return None

    def _effective_max_ctx(model_id: str | None = None) -> int:
        """Cap context window by the selected model's reported limit, else ``max_win``."""
        reported = _reported_ctx(model_id)
        return reported if reported is not None else max_win

    def _pick_ctx_preset(value: int) -> None:
        eff_max = _effective_max_ctx()
        next_val = str(max(1, min(value, eff_max)))
        state["ctx_value"] = next_val
        state["ctx_editing"] = False
        state["form_error"] = ""
        ctx_field.value = next_val
        _render_form_error()
        _sync_ctx_host()
        _safe_update()

    def _format_ctx_value() -> str:
        raw = str(state["ctx_value"] or "").strip()
        if not raw:
            return "—"
        try:
            num = int(raw)
        except ValueError:
            return raw
        return format_context_window(num) or str(num)

    def _sync_ctx_host() -> None:
        if state["ctx_editing"]:
            ctx_host.content = ctx_field
            return

        reported = _reported_ctx()
        chip_bg = (
            palette.code_bg
            if palette.is_dark
            else ft.Colors.with_opacity(0.65, palette.surface_hover)
        )
        if reported is None:
            ctx_host.content = ft.Container(
                data="picker-context-custom",
                height=24,
                bgcolor=chip_bg,
                border_radius=6,
                padding=ft.Padding.only(left=7, right=6),
                alignment=ft.Alignment.CENTER,
                tooltip=(
                    f"Click to set custom context window (max {format_context_window(max_win)})"
                ),
                on_click=_start_ctx_edit,
                content=ft.Row(
                    [
                        ft.Icon(
                            ft.Icons.LAYERS_OUTLINED,
                            size=12,
                            color=palette.text_tertiary,
                        ),
                        ft.Text(
                            _format_ctx_value(),
                            size=palette.fs(11),
                            weight=ft.FontWeight.W_600,
                            font_family=MONO_FONT,
                            style=mono_style(palette, size=11, color=palette.text_secondary),
                        ),
                        ft.Text(
                            "context",
                            size=palette.fs(10.5),
                            color=palette.text_tertiary,
                        ),
                        ft.Icon(
                            ft.Icons.EDIT_OUTLINED,
                            size=11.5,
                            color=palette.text_tertiary,
                        ),
                    ],
                    spacing=4,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
            return

        eff_max = reported
        current_val: int | None = None
        try:
            raw = str(state["ctx_value"] or "").strip()
            if raw:
                current_val = int(raw)
        except ValueError:
            current_val = None

        eff_label = format_context_window(eff_max)
        preset_values = sorted(
            {
                p
                for p in _CTX_PRESETS
                if p < eff_max and format_context_window(p) != eff_label
            }
            | {eff_max}
        )
        menu_items: list[ft.PopupMenuItem] = []
        for preset in preset_values:
            active = current_val == preset
            right_parts: list[ft.Control] = [
                ft.Text(
                    f"{preset:,}",
                    size=palette.fs(10),
                    font_family=MONO_FONT,
                    style=mono_style(palette, size=10, color=palette.text_tertiary),
                )
            ]
            if active:
                right_parts.append(
                    ft.Icon(ft.Icons.CHECK_ROUNDED, size=13, color=palette.accent)
                )
            menu_items.append(
                ft.PopupMenuItem(
                    height=30,
                    on_click=lambda _e, v=preset: _pick_ctx_preset(v),
                    content=ft.Row(
                        [
                            ft.Text(
                                format_context_window(preset),
                                size=palette.fs(11.5),
                                weight=(
                                    ft.FontWeight.W_600 if active else ft.FontWeight.W_500
                                ),
                                color=(palette.accent if active else palette.text),
                            ),
                            ft.Row(
                                right_parts,
                                spacing=6,
                                tight=True,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )
        menu_items.append(
            ft.PopupMenuItem(
                height=30,
                on_click=_start_ctx_edit,
                content=ft.Row(
                    [
                        ft.Icon(
                            ft.Icons.EDIT_OUTLINED,
                            size=12.5,
                            color=palette.text_secondary,
                        ),
                        ft.Text(
                            "Custom…",
                            size=palette.fs(11.5),
                            weight=ft.FontWeight.W_500,
                            color=palette.text_secondary,
                        ),
                    ],
                    spacing=6,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
        )

        chip = ft.Container(
            data="picker-context-toggle",
            height=24,
            bgcolor=chip_bg,
            border_radius=6,
            padding=ft.Padding.only(left=7, right=4),
            alignment=ft.Alignment.CENTER,
            content=ft.Row(
                [
                    ft.Icon(
                        ft.Icons.LAYERS_OUTLINED,
                        size=12,
                        color=palette.text_tertiary,
                    ),
                    ft.Text(
                        _format_ctx_value(),
                        size=palette.fs(11),
                        weight=ft.FontWeight.W_600,
                        font_family=MONO_FONT,
                        style=mono_style(palette, size=11, color=palette.text_secondary),
                    ),
                    ft.Text(
                        "context",
                        size=palette.fs(10.5),
                        color=palette.text_tertiary,
                    ),
                    ft.Icon(
                        ft.Icons.KEYBOARD_ARROW_DOWN_ROUNDED,
                        size=13.5,
                        color=palette.text_tertiary,
                    ),
                ],
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        ctx_host.content = ft.PopupMenuButton(
            content=chip,
            items=menu_items,
            bgcolor=(palette.surface_raised if palette.is_dark else palette.surface),
            elevation=4,
            padding=0,
            menu_position=ft.PopupMenuPosition.OVER,
            shape=ft.RoundedRectangleBorder(radius=10),
            tooltip=f"Context window (max {format_context_window(eff_max)})",
        )
    search_field = _tighten_input(
        palette,
        compact_input(
            palette,
            "picker_search",
            "",
            hint="Search or enter model ID…",
        ),
    )
    search_field.prefix_icon = ft.Icon(
        ft.Icons.SEARCH_ROUNDED,
        size=14,
        color=palette.text_tertiary,
    )
    search_field.prefix_icon_size_constraints = ft.BoxConstraints(min_width=30, min_height=28)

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
            try:
                page.update()
            except Exception:  # noqa: BLE001
                pass

    def _close() -> None:
        if state["closed"]:
            return
        state["closed"] = True
        state["req_id"] += 1
        on_close()

    def _default_ctx_for(opt_id: str, reported_ctx: int | None) -> int:
        """Restore the active session's window when re-selecting the active model."""
        if state["conn"] == active_connection and opt_id == active_model:
            if reported_ctx is None or 1 <= active_context_window <= reported_ctx:
                return active_context_window
            return reported_ctx
        if reported_ctx is not None:
            return reported_ctx
        return 300_000

    def _select_item(opt: Any) -> None:
        """Stage a model choice so the user can review context before confirming."""
        opt_id = str(opt.id)
        state["selected_model"] = opt_id
        state["picked_from_list"] = True
        state["form_error"] = ""
        raw_ctx = getattr(opt, "context", None)
        reported_ctx = (
            int(raw_ctx)
            if isinstance(raw_ctx, int) and not isinstance(raw_ctx, bool) and raw_ctx > 0
            else None
        )
        next_ctx = str(_default_ctx_for(opt_id, reported_ctx))
        state["ctx_value"] = next_ctx
        state["ctx_editing"] = False
        ctx_field.value = next_ctx
        _render_dynamic()
        _safe_update()

    def _select_custom(model_id: str) -> None:
        """Stage a manually typed custom model ID directly from the search box."""
        state["selected_model"] = model_id
        state["picked_from_list"] = True
        state["form_error"] = ""
        next_ctx = str(_default_ctx_for(model_id, _reported_ctx(model_id)))
        state["ctx_value"] = next_ctx
        state["ctx_editing"] = False
        ctx_field.value = next_ctx
        _render_dynamic()
        _safe_update()

    def _custom_row(
        model_id: str,
        *,
        selected: bool,
        badge: str = "custom",
        subtitle: str = "",
        icon: ft.IconData = ft.Icons.ADD_ROUNDED,
    ) -> ft.Container:
        lines: list[ft.Control] = [
            ft.Text(
                f'Use "{model_id}"' if badge == "custom" else model_id,
                size=palette.fs(12),
                weight=(ft.FontWeight.W_600 if selected else ft.FontWeight.W_500),
                color=(palette.accent if selected else palette.text),
                font_family=(None if badge == "custom" else MONO_FONT),
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            )
        ]
        if subtitle:
            lines.append(
                ft.Text(
                    subtitle,
                    size=palette.fs(10),
                    color=palette.text_tertiary,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                )
            )
        right: list[ft.Control] = [
            tag(badge, palette.text_secondary, palette.surface_hover, palette=palette)
        ]
        if selected:
            right.append(ft.Icon(ft.Icons.CHECK_ROUNDED, size=15, color=palette.accent))
        return ft.Container(
            content=ft.Row(
                [
                    ft.Icon(
                        icon,
                        size=15,
                        color=(palette.accent if selected else palette.text_tertiary),
                    ),
                    ft.Column(lines, spacing=0, tight=True, expand=True),
                    ft.Row(
                        right,
                        spacing=6,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=(palette.accent_soft if selected else ft.Colors.TRANSPARENT),
            border_radius=RADIUS_CONTROL,
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            ink=True,
            on_click=lambda _e, mid=model_id: _select_custom(mid),
        )

    def _apply(_e: object = None) -> None:
        raw_q = (search_field.value or "").strip()
        model_id = str(state["selected_model"] or "").strip()
        if raw_q and not state["picked_from_list"]:
            has_match = any(
                raw_q.casefold() in str(m.id).casefold()
                or raw_q.casefold() in str(m.name).casefold()
                for m in state["models"]
            )
            if not has_match:
                model_id = raw_q
        raw_ctx = str(
            (ctx_field.value if state["ctx_editing"] else state["ctx_value"]) or ""
        ).strip()
        if not model_id:
            state["form_error"] = "Select a model or type a model ID above"
            _render_form_error()
            _safe_update()
            return
        eff_max = _effective_max_ctx(model_id)
        window: int | None = None
        if raw_ctx:
            try:
                window = int(raw_ctx)
            except ValueError:
                state["form_error"] = "Context window must be an integer"
                _render_form_error()
                _safe_update()
                return
            if not (1 <= window <= eff_max):
                state["form_error"] = f"Context window cannot exceed {eff_max:,}"
                _render_form_error()
                _safe_update()
                return
        state["form_error"] = ""
        state["closed"] = True
        state["req_id"] += 1
        on_apply(state["conn"], model_id, window)

    def _render_form_error() -> None:
        err = state["form_error"]
        form_error_text.value = err
        form_error_text.visible = bool(err)

    def _render_dynamic() -> None:
        selected_conn = state["conn"]
        selected_model = state["selected_model"]
        models = state["models"]
        loading = state["loading"]
        error = state["error"]
        q = state["query"].strip().casefold()
        filtered = tuple(
            item
            for item in models
            if not q or q in str(item.id).casefold() or q in str(item.name).casefold()
        )
        current_conn = conn_by_name.get(selected_conn)
        saved_default = str(getattr(current_conn, "default_model", "") or "").strip()
        _sync_ctx_host()

        # Warn only on a successful, non-empty catalog fetch so offline/auth
        # errors never falsely claim a saved model was deprecated.
        model_ids = {str(item.id) for item in models}
        if (
            not loading
            and not error
            and models
            and saved_default
            and saved_default not in model_ids
        ):
            stale_host.content = ft.Container(
                bgcolor=ft.Colors.with_opacity(0.08, palette.yellow),
                border_radius=RADIUS_CONTROL,
                padding=ft.Padding.symmetric(horizontal=10, vertical=5),
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=13, color=palette.yellow),
                        ft.Text(
                            f'"{saved_default}" is no longer listed. Pick a replacement.',
                            size=palette.fs(10.5),
                            color=palette.yellow,
                            expand=True,
                        ),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
            stale_host.visible = True
        else:
            stale_host.visible = False

        provider_label = str(current_conn.provider_label or "Custom") if current_conn else "Custom"
        count_part = (
            f"{len(filtered)}" if len(filtered) == len(models) else f"{len(filtered)}/{len(models)}"
        )
        meta_parts: list[str] = []
        if provider_label.casefold() != selected_conn.casefold():
            meta_parts.append(provider_label)
        if models and not loading:
            meta_parts.append(f"{count_part} models")
        subtitle_text.value = " · ".join(meta_parts)
        subtitle_text.visible = bool(subtitle_text.value)
        refresh_btn.disabled = bool(loading)

        show_usage = on_get_usage is not None and _is_opencode_conn(current_conn)
        list_height = 356 if show_usage else 397
        raw_query = state["query"].strip()
        has_exact_id = bool(raw_query) and any(
            str(item.id).casefold() == raw_query.casefold() for item in models
        )

        tabs_host.visible = show_tabs
        if show_tabs:
            tabs_host.content = pill_tabs(
                palette,
                selected_conn,
                [(str(c.name), str(c.name)) for c in connections],
                _choose_connection,
                data_prefix="picker-conn:",
                icon_for=lambda key, _active: provider_logo(
                    str(conn_by_name[key].provider or "custom")
                    if key in conn_by_name
                    else "custom",
                    palette,
                    size=13,
                ),
            )

        list_body: ft.Control
        if loading and not models:
            list_body = ft.Container(
                height=list_height,
                alignment=ft.Alignment.CENTER,
                content=ft.Row(
                    [
                        ft.ProgressRing(
                            width=15, height=15, stroke_width=2, color=palette.accent
                        ),
                        ft.Text(
                            "Loading models…",
                            size=palette.fs(11.5),
                            color=palette.text_tertiary,
                        ),
                    ],
                    spacing=9,
                    tight=True,
                    alignment=ft.MainAxisAlignment.CENTER,
                ),
            )
        elif error:
            err_items: list[ft.Control] = [
                ft.Container(
                    bgcolor=ft.Colors.with_opacity(0.08, palette.yellow),
                    border_radius=RADIUS_CONTROL,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                    content=ft.Text(
                        f"Could not load models ({error}). Type a model ID above.",
                        size=palette.fs(11),
                        color=palette.yellow,
                    ),
                )
            ]
            if raw_query:
                err_items.append(
                    _custom_row(
                        raw_query,
                        selected=(not state["picked_from_list"] or selected_model == raw_query),
                        subtitle=f"Press Enter or click {confirm_label}",
                    )
                )
            if selected_model and selected_model != raw_query:
                err_items.append(
                    _custom_row(
                        selected_model,
                        selected=(bool(state["picked_from_list"]) or not raw_query),
                        badge="current",
                        icon=ft.Icons.HISTORY_ROUNDED,
                    )
                )
            list_body = ft.Container(
                height=list_height,
                content=ft.Column(err_items, spacing=6, scroll=ft.ScrollMode.AUTO),
            )
        elif not filtered:
            if raw_query:
                list_body = ft.Container(
                    height=list_height,
                    alignment=ft.Alignment.TOP_CENTER,
                    content=ft.Column(
                        [
                            _custom_row(
                                raw_query,
                                selected=(
                                    not state["picked_from_list"] or selected_model == raw_query
                                ),
                                subtitle=f"Not in list — press Enter or click {confirm_label}",
                            )
                        ],
                        spacing=4,
                    ),
                )
            else:
                list_body = ft.Container(
                    height=list_height,
                    alignment=ft.Alignment.CENTER,
                    content=ft.Text(
                        "No models returned. Type a model ID above.",
                        size=palette.fs(11.5),
                        color=palette.text_tertiary,
                    ),
                )
        else:
            rows: list[ft.Control] = []
            if not raw_query and selected_model and selected_model not in model_ids:
                rows.append(
                    _custom_row(
                        selected_model,
                        selected=True,
                        badge="current",
                        icon=ft.Icons.TUNE_ROUNDED,
                    )
                )
            for opt in filtered:
                opt_id = str(opt.id)
                opt_name = str(opt.name or opt_id)
                is_selected = opt_id == selected_model
                is_default = bool(saved_default) and opt_id == saved_default
                ctx_label = format_context_window(getattr(opt, "context", None))

                right_items: list[ft.Control] = []
                if is_default:
                    right_items.append(
                        tag(
                            "default",
                            palette.text_secondary,
                            palette.surface_hover,
                            palette=palette,
                        )
                    )
                if ctx_label:
                    right_items.append(
                        ft.Text(
                            ctx_label,
                            size=palette.fs(10),
                            font_family=MONO_FONT,
                            style=mono_style(palette, size=10, color=palette.text_tertiary),
                        )
                    )
                if is_selected:
                    right_items.append(
                        ft.Icon(ft.Icons.CHECK_ROUNDED, size=15, color=palette.accent)
                    )

                label_lines: list[ft.Control] = [
                    ft.Text(
                        opt_name,
                        size=palette.fs(12),
                        weight=(ft.FontWeight.W_600 if is_selected else ft.FontWeight.W_500),
                        color=(palette.accent if is_selected else palette.text),
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    )
                ]
                if opt_name != opt_id:
                    label_lines.append(
                        ft.Text(
                            opt_id,
                            size=palette.fs(10),
                            font_family=MONO_FONT,
                            style=mono_style(palette, size=10, color=palette.text_tertiary),
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        )
                    )

                rows.append(
                    ft.Container(
                        content=ft.Row(
                            [
                                ft.Column(label_lines, spacing=0, tight=True, expand=True),
                                ft.Row(
                                    right_items,
                                    spacing=6,
                                    tight=True,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                            ],
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        bgcolor=(palette.accent_soft if is_selected else ft.Colors.TRANSPARENT),
                        border_radius=RADIUS_CONTROL,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=5),
                        ink=True,
                        on_click=lambda _e, item=opt: _select_item(item),
                    )
                )
            if raw_query and not has_exact_id:
                rows.append(
                    _custom_row(
                        raw_query,
                        selected=(selected_model == raw_query),
                    )
                )
            list_body = ft.Container(
                height=list_height,
                content=ft.Column(rows, spacing=1, scroll=ft.ScrollMode.AUTO),
            )

        if show_usage:
            list_host.content = ft.Column(
                [
                    list_body,
                    _quota_strip(
                        palette,
                        loading=bool(state["usage_loading"]),
                        usage=state["usage"],
                        error=str(state["usage_error"]),
                        error_detail=str(state["usage_error_detail"]),
                    ),
                ],
                spacing=5,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            )
        else:
            list_host.content = list_body
        _render_form_error()

    async def _fetch_usage(conn_name: str, force: bool) -> None:
        if on_get_usage is None or not conn_name or state["closed"]:
            return
        target_conn = conn_by_name.get(conn_name)
        if not _is_opencode_conn(target_conn):
            return
        state["usage_req_id"] += 1
        req_id = state["usage_req_id"]
        state["usage_loading"] = True
        state["usage_error"] = ""
        state["usage_error_detail"] = ""
        _render_dynamic()
        _safe_update()
        try:
            usage = await on_get_usage(conn_name, force)
        except Exception as exc:  # noqa: BLE001 - degrade silently to muted hint
            if not state["closed"] and state["usage_req_id"] == req_id:
                state["usage"] = None
                state["usage_error"] = _short_usage_error(exc)
                state["usage_error_detail"] = str(exc) or type(exc).__name__
                state["usage_loading"] = False
                _render_dynamic()
                _safe_update()
        else:
            if not state["closed"] and state["usage_req_id"] == req_id:
                state["usage"] = usage
                state["usage_error"] = "" if usage is not None else "Unavailable"
                state["usage_error_detail"] = (
                    "" if usage is not None else "No quota data returned by endpoint."
                )
                state["usage_loading"] = False
                _render_dynamic()
                _safe_update()

    async def _fetch(conn_name: str, force: bool) -> None:
        if not conn_name or state["closed"]:
            return
        state["req_id"] += 1
        req_id = state["req_id"]
        state["loading"] = True
        state["error"] = ""
        _render_dynamic()
        _safe_update()
        try:
            result = await on_list_models(conn_name, force)
        except Exception as exc:  # noqa: BLE001 - degrade to manual model input
            if not state["closed"] and state["req_id"] == req_id:
                state["models"] = ()
                state["error"] = str(exc) or type(exc).__name__
                state["loading"] = False
                _render_dynamic()
                _safe_update()
        else:
            if not state["closed"] and state["req_id"] == req_id:
                loaded_models = tuple(result)
                state["models"] = loaded_models
                state["loading"] = False
                reported = _reported_ctx()
                if reported is not None:
                    try:
                        cur_ctx = int(str(state["ctx_value"] or "").strip())
                    except ValueError:
                        cur_ctx = 0
                    # Keep the active session's chosen window if it fits;
                    # only fill or clamp when missing, switching tabs, or over limit.
                    is_active_choice = (
                        state["conn"] == active_connection
                        and state["selected_model"] == active_model
                    )
                    if not is_active_choice or cur_ctx <= 0 or cur_ctx > reported:
                        exact = str(reported)
                        state["ctx_value"] = exact
                        state["ctx_editing"] = False
                        ctx_field.value = exact
                _render_dynamic()
                _safe_update()

    def _choose_connection(name: str) -> None:
        if name == state["conn"]:
            return
        target_conn = conn_by_name.get(name)
        target_model = (
            active_model
            if name == active_connection
            else str(getattr(target_conn, "default_model", "") or "")
        )
        target_ctx = (
            active_context_window
            if name == active_connection
            else int(getattr(target_conn, "default_context_window", active_context_window))
        )
        state["conn"] = name
        state["selected_model"] = target_model
        state["picked_from_list"] = True
        state["models"] = ()
        state["error"] = ""
        state["usage"] = None
        state["usage_loading"] = False
        state["usage_error"] = ""
        state["usage_error_detail"] = ""
        state["usage_req_id"] += 1
        state["query"] = ""
        state["form_error"] = ""
        next_ctx = str(min(max(1, target_ctx), max_win))
        state["ctx_value"] = next_ctx
        state["ctx_editing"] = False
        ctx_field.value = next_ctx
        search_field.value = ""
        _render_dynamic()
        _safe_update()
        page.run_task(_fetch, name, False)
        if on_get_usage is not None and _is_opencode_conn(target_conn):
            page.run_task(_fetch_usage, name, False)

    def _on_search(e: object) -> None:
        state["query"] = str(getattr(getattr(e, "control", None), "value", "") or "")
        state["picked_from_list"] = False
        state["form_error"] = ""
        _render_dynamic()
        _safe_update()

    def _refresh_active(_e: object) -> None:
        conn_name = state["conn"]
        page.run_task(_fetch, conn_name, True)
        if on_get_usage is not None and _is_opencode_conn(conn_by_name.get(conn_name)):
            page.run_task(_fetch_usage, conn_name, True)

    def _open_connections(_e: object) -> None:
        if on_open_connections is None:
            return
        _close()
        on_open_connections()

    settings_btn.on_click = _open_connections
    refresh_btn.on_click = _refresh_active
    search_field.on_change = _on_search
    search_field.on_submit = _apply

    header_actions: list[ft.Control] = []
    if on_open_connections is not None:
        header_actions.append(settings_btn)
    header_actions.extend([refresh_btn, close_btn])

    header = ft.Row(
        [
            ft.Row(
                [
                    ft.Text(
                        title,
                        size=palette.fs(14),
                        weight=ft.FontWeight.W_600,
                        color=palette.text,
                        style=ft.TextStyle(letter_spacing=-0.2),
                    ),
                    subtitle_text,
                ],
                spacing=8,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            ft.Row(
                header_actions,
                spacing=0,
                tight=True,
            ),
        ],
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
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
    apply_btn = ft.Container(
        data=confirm_label,
        height=28,
        bgcolor=palette.accent,
        border_radius=7,
        padding=ft.Padding.symmetric(horizontal=14),
        alignment=ft.Alignment.CENTER,
        on_click=_apply,
        content=ft.Text(
            confirm_label,
            size=palette.fs(11.5),
            weight=ft.FontWeight.W_600,
            color=palette.accent_text,
        ),
    )

    footer = ft.Column(
        [
            form_error_text,
            ft.Container(
                padding=ft.Padding.only(top=2),
                content=ft.Row(
                    [
                        ctx_host,
                        ft.Row(
                            [cancel_btn, apply_btn],
                            spacing=8,
                            tight=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ),
        ],
        spacing=6,
        tight=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )

    _render_dynamic()

    dialog = ft.AlertDialog(
        modal=False,
        bgcolor=(palette.surface if palette.is_dark else palette.surface_raised),
        shape=ft.RoundedRectangleBorder(radius=14),
        actions_padding=0,
        content_padding=ft.Padding.only(left=16, right=16, top=12, bottom=12),
        content=ft.Container(
            width=520,
            content=ft.Column(
                [
                    header,
                    tabs_host,
                    search_field,
                    stale_host,
                    list_host,
                    ft.Divider(height=1, thickness=1, color=palette.border),
                    footer,
                ],
                spacing=7,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        ),
        on_dismiss=lambda _e: _close(),
    )
    dialog_ref["dialog"] = dialog
    if default_conn:
        page.run_task(_fetch, default_conn, False)
        if on_get_usage is not None and _is_opencode_conn(initial_conn_obj):
            page.run_task(_fetch_usage, default_conn, False)
    return dialog
