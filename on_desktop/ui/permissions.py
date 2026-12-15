"""Permissions settings panel: mode spectrum, rule matching preview, and editor."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import cast

import flet as ft

from .theme import HOVER_ANIM, MONO_FONT, Palette, mono_style
from .widgets import (
    action_button,
    empty_status,
    pill_tabs,
    tag,
)

_BUCKETS: tuple[str, ...] = ("deny", "confirm", "allow")

_BUCKET_META: dict[str, tuple[str, str, str]] = {
    "deny": (
        "Deny",
        "Blocked immediately in Build and Auto, even if an Allow rule also matches. "
        "Wildcards: * (same-line args/chars), \\* (literal *), re: (regex).",
        "e.g. terraform destroy or re:^rm\\b",
    ),
    "confirm": (
        "Confirm",
        "Always prompts in Build and Auto (never memorized by 'Allow for session'). "
        "Takes precedence over Allow.",
        "e.g. git push * --force* or npm publish",
    ),
    "allow": (
        "Allow",
        "Auto-runs without asking in Build mode "
        "(Auto already runs unmatched commands). "
        "Exact command, trailing ' *' for args, or re: regex; "
        "every segment in && / | must match.",
        "e.g. pytest * or npm run build",
    ),
}

# Mode comparison rows: (mode_id, title, subtitle, weights, tagline)
_MODE_BARS: tuple[
    tuple[str, str, str, tuple[int, int, int], str], ...
] = (
    (
        "plan",
        "Plan",
        "Read-only",
        (3, 2, 7),
        "Read-only; edits and commands are blocked.",
    ),
    (
        "build",
        "Build",
        "Default · Ask first",
        (5, 6, 1),
        "Workspace edits run; shell & MCP ask unless allowed.",
    ),
    (
        "auto",
        "Auto",
        "Mostly automatic",
        (9, 2, 1),
        "Runs automatically; Confirm & Deny rules still apply.",
    ),
)

_MODE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("plan", "Plan"),
    ("build", "Build"),
    ("auto", "Auto"),
)

_MODE_LABELS: dict[str, str] = dict(_MODE_OPTIONS)

_MODE_PIPELINES: dict[str, tuple[tuple[str, str, str], ...]] = {
    "plan": (
        ("1. Mode gate", "Plan: Block", "red"),
        ("2. Deny rules", "Not reached", "muted"),
        ("3. Confirm rules", "Not reached", "muted"),
        ("4. Allow rules", "Not reached", "muted"),
    ),
    "build": (
        ("1. Deny rules", "Block", "red"),
        ("2. Confirm rules", "Always ask", "yellow"),
        ("3. Allow rules", "Auto-run", "green"),
        ("4. Unmatched", "Ask", "yellow"),
    ),
    "auto": (
        ("1. Deny rules", "Block", "red"),
        ("2. Confirm rules", "Always ask", "yellow"),
        ("3. Allow rules", "Bypassed", "muted"),
        ("4. Unmatched", "Auto-run", "green"),
    ),
}


def _matched_pipeline_step(mode_id: str, action: str, rule_id: str) -> int:
    if mode_id == "plan":
        return 0
    if "deny" in rule_id or action == "deny":
        return 0
    if rule_id and "confirm" in rule_id and rule_id != "default.shell":
        return 1
    if mode_id == "build" and (
        "allow" in rule_id or (not rule_id and action == "allow")
    ):
        return 2
    return 3


def _normalize_commands(
    raw: object,
) -> dict[str, tuple[str, ...]]:
    commands = raw if isinstance(raw, Mapping) else {}
    result: dict[str, tuple[str, ...]] = {}
    for bucket in _BUCKETS:
        entries = commands.get(bucket, ())
        if isinstance(entries, (list, tuple)):
            result[bucket] = tuple(
                str(item).strip()
                for item in entries
                if isinstance(item, str) and item.strip()
            )
        else:
            result[bucket] = ()
    return result


def _copy_commands(
    commands: Mapping[str, Sequence[str]],
) -> dict[str, tuple[str, ...]]:
    return {bucket: tuple(commands.get(bucket, ())) for bucket in _BUCKETS}


def _pattern_kind(bucket: str, pattern: str) -> str:
    if pattern.startswith("re:"):
        return "regex"
    if bucket == "allow":
        tokens = pattern.split()
        if tokens and tokens[-1] == "*":
            return "prefix"
        return "exact"
    return "wildcard"


def _validate_local_pattern(bucket: str, raw: str) -> str:
    pattern = raw.strip()
    if not pattern:
        raise ValueError("Rule cannot be empty")
    if pattern.startswith("re:"):
        expr = pattern[3:].strip()
        if not expr:
            raise ValueError("Regex pattern after 're:' cannot be empty")
        try:
            re.compile(expr, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"Invalid regex: {exc}") from exc
        return pattern
    tokens = pattern.split()
    if not tokens or all(tok == "*" for tok in tokens):
        raise ValueError("Rule cannot be a bare wildcard '*'")
    return pattern


def _card(palette: Palette, controls: Sequence[ft.Control]) -> ft.Container:
    return ft.Container(
        content=ft.Column(list(controls), spacing=13, tight=True),
        bgcolor=palette.surface if palette.is_dark else palette.surface_raised,
        border_radius=10,
        padding=ft.Padding.all(20),
    )


def _action_colors(action: str, palette: Palette) -> tuple[str, str]:
    if action == "allow":
        return palette.green, ft.Colors.with_opacity(0.12, palette.green)
    if action == "confirm":
        return palette.yellow, ft.Colors.with_opacity(0.12, palette.yellow)
    return palette.red, ft.Colors.with_opacity(0.12, palette.red)


def _status_badge(
    palette: Palette,
    *,
    is_default: bool,
    dirty: bool,
) -> ft.Container:
    if dirty:
        fg = palette.yellow
        bg = ft.Colors.with_opacity(0.12, palette.yellow)
        label = "Custom draft"
    elif is_default:
        fg = palette.green
        bg = ft.Colors.with_opacity(0.12, palette.green)
        label = "Using built-in defaults"
    else:
        fg = palette.accent
        bg = palette.accent_soft
        label = "Custom rules active"
    return ft.Container(
        content=ft.Row(
            [
                ft.Container(width=6, height=6, border_radius=999, bgcolor=fg),
                ft.Text(
                    label,
                    size=palette.fs(11),
                    weight=ft.FontWeight.W_600,
                    color=fg,
                ),
            ],
            spacing=6,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=bg,
        border_radius=999,
        padding=ft.Padding.symmetric(horizontal=9, vertical=3.5),
    )


def _legend_dot(label: str, color: str, palette: Palette) -> ft.Row:
    return ft.Row(
        [
            ft.Container(width=8, height=8, border_radius=999, bgcolor=color),
            ft.Text(
                label,
                size=palette.fs(11),
                weight=ft.FontWeight.W_500,
                color=palette.text_secondary,
            ),
        ],
        spacing=5,
        tight=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def _segmented_bar(
    weights: tuple[int, int, int], palette: Palette
) -> ft.Container:
    colors = (palette.green, palette.yellow, palette.red)
    segments = [
        ft.Container(height=8, bgcolor=color, expand=weight)
        for weight, color in zip(weights, colors)
        if weight > 0
    ]
    return ft.Container(
        content=ft.Row(segments, spacing=2),
        height=8,
        border_radius=5,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        bgcolor=palette.code_bg,
    )


def _rule_text_field(
    palette: Palette,
    *,
    key: str,
    data: str,
    hint_text: str,
    disabled: bool = False,
    on_change: Callable[[object], None],
    on_submit: Callable[[object], None] | None = None,
) -> ft.TextField:
    return ft.TextField(
        key=key,
        data=data,
        value="",
        hint_text=hint_text,
        hint_style=ft.TextStyle(
            size=palette.fs(11.5), color=palette.text_tertiary
        ),
        multiline=False,
        min_lines=1,
        max_lines=1,
        dense=True,
        disabled=disabled,
        text_size=palette.fs(12),
        text_style=mono_style(palette, size=11.5, color=palette.text),
        color=palette.text,
        filled=True,
        fill_color=palette.code_bg if palette.is_dark else palette.surface,
        border_radius=7,
        border_color=palette.border,
        border_width=1,
        focused_border_color=palette.accent,
        focused_border_width=1.4,
        content_padding=ft.Padding.symmetric(horizontal=11, vertical=9),
        on_submit=on_submit,
        on_change=on_change,
    )


@ft.component
def _ProbeField(
    palette: Palette,
    on_change: Callable[[str], None],
):
    """Uncontrolled memoized probe field so typing never patches value to ''."""
    return ft.Container(
        content=_rule_text_field(
            palette,
            key="perm-probe",
            data="perm-probe",
            hint_text=(
                "Test a command in the selected mode against your draft "
                "(e.g. git push --force, python app.py)…"
            ),
            on_change=lambda e: on_change(str(e.control.value or "")),
        )
    )


@ft.component
def _RuleAddField(
    palette: Palette,
    bucket: str,
    nonce: int,
    hint: str,
    disabled: bool,
    on_submit: Callable[[], None],
    register: Callable[[ft.TextField], None],
):
    """Uncontrolled memoized rule input so mode/probe updates keep draft text."""
    field = _rule_text_field(
        palette,
        key=f"perm-add-{bucket}-{nonce}",
        data="perm-add",
        hint_text=hint,
        disabled=disabled,
        on_change=lambda _e: None,
        on_submit=lambda _e: on_submit(),
    )
    register(field)
    return ft.Container(content=field)


_MemoProbeField = ft.memo(_ProbeField)
_MemoRuleAddField = ft.memo(_RuleAddField)


@ft.component
def PermissionsPanel(
    palette: Palette,
    *,
    permissions: Mapping[str, object] | None = None,
    any_busy: bool = False,
    on_open_config_folder: Callable[[], None] | None = None,
    on_save: Callable[[Mapping[str, Sequence[str]]], tuple[str, bool]]
    | None = None,
    on_reload: Callable[[], tuple[str, bool]] | None = None,
    on_preview: Callable[
        [str, Mapping[str, Sequence[str]]], dict[str, dict[str, str]]
    ]
    | None = None,
):
    raw_commands = (
        permissions.get("command_rules")
        if isinstance(permissions, Mapping)
        else None
    )
    saved_commands = _normalize_commands(raw_commands)
    raw_defaults = (
        permissions.get("default_command_rules")
        if isinstance(permissions, Mapping)
        else None
    )
    default_commands = (
        _normalize_commands(raw_defaults)
        if isinstance(raw_defaults, Mapping)
        else None
    )
    config_path = str(
        (permissions or {}).get("path", "~/.on-harness/permissions.json")
    )
    raw_warnings = (permissions or {}).get("warnings", ())
    load_warnings = (
        tuple(str(w) for w in raw_warnings)
        if isinstance(raw_warnings, (list, tuple))
        else ()
    )
    has_default_flag = (
        isinstance(permissions, Mapping) and "is_default" in permissions
    )
    is_default = (
        bool(permissions["is_default"])
        if has_default_flag
        else not any(saved_commands.values())
    )

    draft, set_draft = ft.use_state(lambda: _copy_commands(saved_commands))
    advanced_open, set_advanced_open = ft.use_state(
        lambda: (not is_default) or bool(load_warnings)
    )
    test_mode, set_test_mode = ft.use_state("build")
    bucket, set_bucket = ft.use_state("confirm")
    add_nonce, set_add_nonce = ft.use_state(0)
    probe_cmd, set_probe_cmd = ft.use_state("")
    status, set_status = ft.use_state(empty_status)

    last_saved_ref = ft.use_ref(saved_commands)
    force_sync_ref = ft.use_ref(False)
    add_field_ref: ft.Ref[ft.TextField | None] = ft.use_ref(None)
    probe_handler_ref: ft.Ref[Callable[[str], None] | None] = ft.use_ref(None)
    probe_handler_ref.current = set_probe_cmd
    add_submit_ref: ft.Ref[Callable[[], None] | None] = ft.use_ref(None)

    on_probe_change = ft.use_callback(
        lambda val: (
            probe_handler_ref.current(val)
            if probe_handler_ref.current is not None
            else None
        ),
        [],
    )
    on_add_submit = ft.use_callback(
        lambda: (
            add_submit_ref.current()
            if add_submit_ref.current is not None
            else None
        ),
        [],
    )
    register_add_field = ft.use_callback(
        lambda field: setattr(add_field_ref, "current", field),
        [],
    )

    def _sync_saved() -> None:
        prev = last_saved_ref.current
        last_saved_ref.current = saved_commands
        if force_sync_ref.current or draft == prev:
            force_sync_ref.current = False
            set_draft(_copy_commands(saved_commands))

    ft.use_effect(_sync_saved, [saved_commands])

    dirty = draft != saved_commands

    def handle_add(_e: object = None) -> None:
        if any_busy:
            return
        field = add_field_ref.current
        raw_text = field.value if field is not None and field.value else ""
        try:
            pattern = _validate_local_pattern(bucket, raw_text)
        except ValueError as exc:
            set_status((str(exc), True))
            return
        current_list = draft.get(bucket, ())
        if pattern in current_list:
            set_status((f"Rule already exists in {bucket}", True))
            return
        updated = dict(draft)
        updated[bucket] = (*current_list, pattern)
        set_draft(updated)
        set_add_nonce(lambda n: n + 1)
        set_status(empty_status())

    add_submit_ref.current = handle_add

    def handle_remove(target_bucket: str, index: int) -> None:
        if any_busy:
            return
        items = list(draft.get(target_bucket, ()))
        if not (0 <= index < len(items)):
            return
        del items[index]
        updated = dict(draft)
        updated[target_bucket] = tuple(items)
        set_draft(updated)
        set_status(empty_status())

    def handle_discard(_e: object = None) -> None:
        set_draft(_copy_commands(saved_commands))
        set_status(("Changes discarded", False))

    def handle_save(_e: object = None) -> None:
        if on_save is None or any_busy or not dirty:
            return
        force_sync_ref.current = True
        result = on_save(draft)
        set_status(result)
        if result[1]:
            force_sync_ref.current = False

    def handle_reset(_e: object = None) -> None:
        if any_busy or default_commands is None:
            return
        if draft == default_commands:
            set_status(("Already matching built-in defaults", False))
            return
        set_draft(_copy_commands(default_commands))
        set_status(("Defaults loaded into draft — click Save to apply", False))

    def handle_reload(_e: object = None) -> None:
        if on_reload is None or any_busy:
            return
        force_sync_ref.current = True
        result = on_reload()
        set_status(result)
        if not result[1]:
            set_draft(_copy_commands(saved_commands))
        else:
            force_sync_ref.current = False

    def handle_toggle_advanced(_e: object = None) -> None:
        if advanced_open:
            set_probe_cmd("")
            set_advanced_open(False)
        else:
            set_advanced_open(True)

    # ------------------------------------------------------------------
    # Card 1: Mode Behavior spectrum (click any mode to inspect & test)
    # ------------------------------------------------------------------
    mode_rows: list[ft.Control] = []
    for mode_id, mode_title, summary, weights, tagline in _MODE_BARS:
        is_selected = mode_id == test_mode
        badges: list[ft.Control] = [
            ft.Text(
                mode_title,
                size=palette.fs(13.5),
                weight=ft.FontWeight.W_600,
                color=palette.accent if is_selected else palette.text,
            )
        ]
        if is_selected:
            badges.append(
                tag("Selected", palette.accent, palette.accent_soft, palette=palette)
            )
        mode_rows.append(
            ft.Container(
                data=f"perm-mode-{mode_id}",
                content=ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Row(
                                    badges,
                                    spacing=8,
                                    tight=True,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                ft.Text(
                                    summary,
                                    size=palette.fs(11.5),
                                    color=(
                                        palette.text_secondary
                                        if is_selected
                                        else palette.text_tertiary
                                    ),
                                    weight=ft.FontWeight.W_500,
                                ),
                            ],
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        _segmented_bar(weights, palette),
                        ft.Text(
                            tagline,
                            size=palette.fs(11.5),
                            color=palette.text_secondary,
                        ),
                    ],
                    spacing=7,
                    tight=True,
                ),
                bgcolor=(
                    (palette.surface_raised if palette.is_dark else palette.surface)
                    if is_selected
                    else palette.code_bg
                ),
                border_radius=8,
                border=(
                    ft.Border.all(1.2, palette.accent)
                    if is_selected
                    else ft.Border.all(1, palette.border)
                ),
                padding=ft.Padding.symmetric(horizontal=14, vertical=11),
                ink=not is_selected,
                animate=HOVER_ANIM,
                on_click=(
                    None
                    if is_selected
                    else (lambda _e, m=mode_id: set_test_mode(m))
                ),
            )
        )

    overview_card = _card(
        palette,
        [
            ft.Row(
                [
                    ft.Column(
                        [
                            ft.Text(
                                "Mode Behavior",
                                size=palette.fs(15),
                                weight=ft.FontWeight.W_600,
                                color=palette.text,
                                style=ft.TextStyle(letter_spacing=-0.25),
                            ),
                            ft.Text(
                                "Pick a mode to inspect or test rules.",
                                size=palette.fs(12.5),
                                color=palette.text_secondary,
                            ),
                        ],
                        spacing=3,
                        tight=True,
                        expand=True,
                    ),
                    _status_badge(palette, is_default=is_default, dirty=dirty),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            ft.Divider(height=1, thickness=1, color=palette.border),
            ft.Column(mode_rows, spacing=8, tight=True),
            ft.Row(
                [
                    _legend_dot("Allow", palette.green, palette),
                    _legend_dot("Ask", palette.yellow, palette),
                    _legend_dot("Deny", palette.red, palette),
                ],
                alignment=ft.MainAxisAlignment.END,
                spacing=12,
            ),
        ],
    )

    # ------------------------------------------------------------------
    # Progressive disclosure bar for custom rules & command tester
    # ------------------------------------------------------------------
    adv_badges: list[ft.Control] = [
        ft.Text(
            "Advanced Rule Editor & Tester",
            size=palette.fs(14.5),
            weight=ft.FontWeight.W_600,
            color=palette.text,
            style=ft.TextStyle(letter_spacing=-0.2),
        ),
        tag(
            "Advanced",
            palette.accent if advanced_open else palette.text_tertiary,
            palette.accent_soft if advanced_open else palette.surface_hover,
            palette=palette,
        ),
    ]
    if dirty and not advanced_open:
        adv_badges.append(
            tag(
                "Unsaved changes",
                palette.yellow,
                ft.Colors.with_opacity(0.14, palette.yellow),
                palette=palette,
            )
        )
    if load_warnings and not advanced_open:
        adv_badges.append(
            tag(
                "Config warning",
                palette.red,
                ft.Colors.with_opacity(0.14, palette.red),
                palette=palette,
            )
        )

    advanced_toggle_card = ft.Container(
        data="perm-advanced-toggle",
        content=ft.Row(
            [
                ft.Column(
                    [
                        ft.Row(
                            adv_badges,
                            spacing=8,
                            tight=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            wrap=True,
                        ),
                        ft.Text(
                            "Customize shell deny / confirm / allow rules "
                            "or test commands by mode.",
                            size=palette.fs(12),
                            color=palette.text_secondary,
                        ),
                    ],
                    spacing=3,
                    tight=True,
                    expand=True,
                ),
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Text(
                                "Hide rules" if advanced_open else "Customize rules",
                                size=palette.fs(12),
                                weight=ft.FontWeight.W_500,
                                color=palette.text_secondary,
                            ),
                            ft.Icon(
                                (
                                    ft.Icons.KEYBOARD_ARROW_UP_ROUNDED
                                    if advanced_open
                                    else ft.Icons.KEYBOARD_ARROW_DOWN_ROUNDED
                                ),
                                size=16,
                                color=palette.text_secondary,
                            ),
                        ],
                        spacing=4,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    bgcolor=palette.code_bg,
                    border=ft.Border.all(1, palette.border),
                    border_radius=7,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=12,
        ),
        bgcolor=palette.surface if palette.is_dark else palette.surface_raised,
        border=(
            ft.Border.all(1, palette.accent)
            if advanced_open
            else ft.Border.all(1, palette.border)
        ),
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=20, vertical=15),
        animate=HOVER_ANIM,
        ink=True,
        on_click=handle_toggle_advanced,
    )

    # ------------------------------------------------------------------
    # Card 2: Shell Matching Pipeline + Live Command Tester
    # ------------------------------------------------------------------
    outcomes: dict[str, dict[str, str]] = {}
    if probe_cmd.strip() and on_preview is not None:
        outcomes = on_preview(probe_cmd, draft)

    pipeline_steps = _MODE_PIPELINES.get(test_mode, _MODE_PIPELINES["build"])
    active_info = outcomes.get(test_mode, {}) if outcomes else {}
    matched_idx: int | None = None
    active_action = str(active_info.get("action", "confirm"))
    active_fg, active_bg = _action_colors(active_action, palette)
    if outcomes:
        matched_idx = _matched_pipeline_step(
            test_mode,
            active_action,
            str(active_info.get("rule_id", "")),
        )

    pipeline_controls: list[ft.Control] = []
    for idx, (step_title, step_outcome, tone) in enumerate(pipeline_steps):
        if idx > 0:
            pipeline_controls.append(
                ft.Icon(
                    ft.Icons.ARROW_FORWARD_ROUNDED,
                    size=14,
                    color=palette.text_tertiary,
                )
            )
        is_hit = matched_idx == idx
        tone_color = (
            palette.red
            if tone == "red"
            else palette.yellow
            if tone == "yellow"
            else palette.green
            if tone == "green"
            else palette.text_tertiary
        )
        pipeline_controls.append(
            ft.Container(
                content=ft.Column(
                    [
                        ft.Text(
                            step_title,
                            size=palette.fs(11.5),
                            weight=ft.FontWeight.W_600,
                            color=palette.text,
                            font_family=MONO_FONT,
                        ),
                        ft.Text(
                            step_outcome,
                            size=palette.fs(10.5),
                            weight=ft.FontWeight.W_600,
                            color=active_fg if is_hit else tone_color,
                        ),
                    ],
                    spacing=2,
                    tight=True,
                ),
                bgcolor=active_bg if is_hit else palette.code_bg,
                border=(
                    ft.Border.all(1.4, active_fg)
                    if is_hit
                    else ft.Border.all(1, palette.border)
                ),
                border_radius=7,
                padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                expand=True,
            )
        )

    probe_verdict_card: ft.Control | None = None
    if outcomes:
        mode_label = _MODE_LABELS.get(test_mode, test_mode.title())
        action_label = (
            "Ask" if active_action == "confirm" else active_action.title()
        )
        reason = str(active_info.get("reason", ""))
        hit_label = (
            pipeline_steps[matched_idx][0]
            if matched_idx is not None
            else ""
        )
        other_chips: list[ft.Control] = [
            ft.Text(
                "Other modes:",
                size=palette.fs(11),
                color=palette.text_tertiary,
            )
        ]
        for other_id, other_label in _MODE_OPTIONS:
            if other_id == test_mode:
                continue
            other_action = str(
                outcomes.get(other_id, {}).get("action", "confirm")
            )
            o_fg, o_bg = _action_colors(other_action, palette)
            o_text = (
                "Ask" if other_action == "confirm" else other_action.title()
            )
            other_chips.append(
                ft.Container(
                    data=f"perm-probe-other-{other_id}",
                    content=ft.Text(
                        f"{other_label}: {o_text}",
                        size=palette.fs(10.5),
                        weight=ft.FontWeight.W_600,
                        color=o_fg,
                    ),
                    bgcolor=o_bg,
                    border_radius=5,
                    padding=ft.Padding.symmetric(horizontal=7, vertical=2),
                    ink=True,
                    on_click=lambda _e, m=other_id: set_test_mode(m),
                )
            )

        verdict_header: list[ft.Control] = [
            ft.Text(
                f"{mode_label} mode",
                size=palette.fs(12.5),
                weight=ft.FontWeight.W_600,
                color=palette.text,
            )
        ]
        if hit_label:
            verdict_header.append(
                tag(
                    hit_label,
                    palette.text_secondary,
                    palette.surface_hover,
                    palette=palette,
                )
            )
        verdict_header.append(
            tag(action_label, active_fg, active_bg, palette=palette)
        )
        probe_verdict_card = ft.Container(
            data="perm-probe-verdict",
            content=ft.Column(
                [
                    ft.Row(
                        verdict_header,
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        wrap=True,
                    ),
                    ft.Text(
                        reason,
                        size=palette.fs(12),
                        color=palette.text_secondary,
                    ),
                    ft.Row(
                        other_chips,
                        spacing=6,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        wrap=True,
                    ),
                ],
                spacing=6,
                tight=True,
            ),
            bgcolor=palette.code_bg,
            border=ft.Border.all(1.2, active_fg),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
        )

    pipeline_controls_section: list[ft.Control] = [
        ft.Row(
            [
                ft.Column(
                    [
                        ft.Text(
                            "Shell Matching Pipeline",
                            size=palette.fs(15),
                            weight=ft.FontWeight.W_600,
                            color=palette.text,
                            style=ft.TextStyle(letter_spacing=-0.25),
                        ),
                        ft.Text(
                            "Select a mode to preview rule precedence "
                            "and test a command against your draft.",
                            size=palette.fs(12.5),
                            color=palette.text_secondary,
                        ),
                    ],
                    spacing=3,
                    tight=True,
                    expand=True,
                ),
                pill_tabs(
                    palette,
                    test_mode,
                    _MODE_OPTIONS,
                    set_test_mode,
                    data_prefix="perm-probe-mode-",
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        ft.Divider(height=1, thickness=1, color=palette.border),
        ft.Row(
            pipeline_controls,
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        cast(ft.Control, _MemoProbeField(palette, on_probe_change)),
    ]
    if probe_verdict_card is not None:
        pipeline_controls_section.append(probe_verdict_card)
    pipeline_card = _card(palette, pipeline_controls_section)

    # ------------------------------------------------------------------
    # Card 3: Shell Command Rules Editor (unified Save)
    # ------------------------------------------------------------------
    _, bucket_help, add_hint = _BUCKET_META[bucket]
    bucket_entries = draft.get(bucket, ())

    rule_rows: list[ft.Control] = []
    for idx, pattern in enumerate(bucket_entries):
        kind = _pattern_kind(bucket, pattern)
        rule_rows.append(
            ft.Container(
                content=ft.Row(
                    [
                        ft.Text(
                            pattern,
                            size=palette.fs(12),
                            color=palette.text,
                            font_family=MONO_FONT,
                            style=mono_style(palette, size=12, color=palette.text),
                            selectable=True,
                            expand=True,
                        ),
                        tag(
                            kind,
                            palette.text_tertiary,
                            palette.surface_hover,
                            palette=palette,
                        ),
                        ft.IconButton(
                            ft.Icons.CLOSE_ROUNDED,
                            icon_size=15,
                            icon_color=palette.text_tertiary,
                            hover_color=palette.surface_hover,
                            tooltip=f"Remove '{pattern}'",
                            width=26,
                            height=26,
                            padding=0,
                            disabled=any_busy,
                            on_click=lambda _e, b=bucket, i=idx: handle_remove(b, i),
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=palette.code_bg,
                border=ft.Border.all(1, palette.border),
                border_radius=7,
                padding=ft.Padding.only(left=11, right=5, top=5, bottom=5),
                animate=HOVER_ANIM,
            )
        )
    if not rule_rows:
        rule_rows.append(
            ft.Container(
                content=ft.Text(
                    f"No {bucket} command rules configured.",
                    size=palette.fs(12),
                    color=palette.text_tertiary,
                ),
                bgcolor=palette.code_bg,
                border_radius=7,
                padding=ft.Padding.all(12),
            )
        )

    title_badges: list[ft.Control] = [
        ft.Text(
            "Shell Command Rules",
            size=palette.fs(15),
            weight=ft.FontWeight.W_600,
            color=palette.text,
            style=ft.TextStyle(letter_spacing=-0.25),
        ),
    ]
    if dirty:
        title_badges.append(
            tag(
                "Unsaved changes",
                palette.yellow,
                ft.Colors.with_opacity(0.14, palette.yellow),
                palette=palette,
            )
        )

    header_actions: list[ft.Control] = [
        action_button(
            palette,
            "Save",
            icon=ft.Icons.CHECK_ROUNDED,
            primary=True,
            disabled=any_busy or not dirty or on_save is None,
            on_click=handle_save,
        ),
    ]
    if dirty:
        header_actions.append(
            action_button(
                palette,
                "Discard",
                disabled=any_busy,
                on_click=handle_discard,
            )
        )
    header_actions.extend(
        [
            action_button(
                palette,
                "Reload",
                icon=ft.Icons.REFRESH_ROUNDED,
                disabled=any_busy or on_reload is None,
                on_click=handle_reload,
            ),
            action_button(
                palette,
                "Reset",
                disabled=(
                    any_busy
                    or default_commands is None
                    or draft == default_commands
                ),
                on_click=handle_reset,
            ),
        ]
    )
    if on_open_config_folder is not None:
        header_actions.append(
            action_button(
                palette,
                "Folder",
                icon=ft.Icons.FOLDER_OPEN_ROUNDED,
                on_click=lambda _e: on_open_config_folder(),
            )
        )

    status_text, status_error = status
    editor_controls: list[ft.Control] = [
        ft.Row(
            [
                ft.Column(
                    [
                        ft.Row(
                            title_badges,
                            spacing=8,
                            tight=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Row(
                            [
                                ft.Icon(
                                    ft.Icons.DESCRIPTION_OUTLINED,
                                    size=13,
                                    color=palette.text_tertiary,
                                ),
                                ft.Text(
                                    config_path,
                                    size=palette.fs(11),
                                    color=palette.text_tertiary,
                                    font_family=MONO_FONT,
                                    style=mono_style(
                                        palette, size=11, color=palette.text_tertiary
                                    ),
                                    selectable=True,
                                ),
                            ],
                            spacing=5,
                            tight=True,
                        ),
                    ],
                    spacing=4,
                    tight=True,
                    expand=True,
                ),
                ft.Row(header_actions, spacing=6, tight=True, wrap=True),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        ft.Divider(height=1, thickness=1, color=palette.border),
        pill_tabs(
            palette,
            bucket,
            [
                ("deny", f"Deny ({len(draft['deny'])})"),
                ("confirm", f"Confirm ({len(draft['confirm'])})"),
                ("allow", f"Allow ({len(draft['allow'])})"),
            ],
            lambda key: (set_bucket(key), set_status(empty_status())),
            data_prefix="perm-tab-",
        ),
        ft.Text(
            bucket_help,
            size=palette.fs(12),
            color=palette.text_secondary,
            style=ft.TextStyle(height=1.42),
        ),
        ft.Row(
            [
                ft.Container(
                    content=cast(
                        ft.Control,
                        _MemoRuleAddField(
                            palette,
                            bucket,
                            add_nonce,
                            add_hint,
                            any_busy,
                            on_add_submit,
                            register_add_field,
                        ),
                    ),
                    expand=True,
                ),
                action_button(
                    palette,
                    "Add",
                    icon=ft.Icons.ADD_ROUNDED,
                    disabled=any_busy,
                    on_click=handle_add,
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ft.Column(rule_rows, spacing=6, tight=True),
    ]
    if any_busy:
        editor_controls.insert(
            2,
            ft.Text(
                "Stop active conversations before saving permission changes.",
                size=palette.fs(11.5),
                color=palette.yellow,
                weight=ft.FontWeight.W_500,
            ),
        )
    if load_warnings:
        editor_controls.insert(
            2,
            ft.Text(
                " · ".join(load_warnings),
                size=palette.fs(11.5),
                color=palette.red,
                weight=ft.FontWeight.W_500,
            ),
        )
    if status_text:
        editor_controls.append(
            ft.Text(
                status_text,
                size=palette.fs(11.5),
                weight=ft.FontWeight.W_500,
                color=palette.red if status_error else palette.green,
            )
        )

    editor_card = _card(palette, editor_controls)

    page_cards: list[ft.Control] = [overview_card, advanced_toggle_card]
    if advanced_open:
        page_cards.extend([pipeline_card, editor_card])

    return ft.Column(
        page_cards,
        spacing=16,
        tight=True,
    )
