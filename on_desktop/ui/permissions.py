"""Permissions settings panel: mode spectrum, rule matching preview, and editor."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

import flet as ft

from .theme import (
    HOVER_ANIM,
    MONO_FONT,
    RADIUS_CARD,
    RADIUS_CONTROL,
    Palette,
    mono_style,
)
from .widgets import (
    action_button,
    empty_status,
    pill_tabs,
    tag,
)

_BUCKETS: tuple[str, ...] = ("deny", "confirm")

_BUCKET_META: dict[str, tuple[str, str, str]] = {
    "deny": (
        "Deny",
        "Blocked immediately in Confirm and Auto. "
        "Wildcards: * (same-line args/chars), \\* (literal *), re: (regex).",
        "e.g. terraform destroy or re:^rm\\b",
    ),
    "confirm": (
        "Confirm",
        "Always prompts in Confirm and Auto (never memorized by 'Allow for session').",
        "e.g. git push * --force* or npm publish",
    ),
}

_MODE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("plan", "Plan"),
    ("confirm", "Confirm"),
    ("auto", "Auto"),
)

_MODE_LABELS: dict[str, str] = dict(_MODE_OPTIONS)

# Relative allow / ask / deny widths for each mode's compact permission bar.
_MODE_WEIGHTS: dict[str, tuple[int, int, int]] = {
    "plan": (3, 2, 7),
    "confirm": (5, 6, 1),
    "auto": (9, 2, 1),
}

_MODE_PIPELINES: dict[str, tuple[tuple[str, str, str], ...]] = {
    "plan": (
        ("1. Mode gate", "Plan: Block", "red"),
        ("2. Deny rules", "Not reached", "muted"),
        ("3. Confirm rules", "Not reached", "muted"),
    ),
    "confirm": (
        ("1. Deny rules", "Block", "red"),
        ("2. Confirm rules", "Always ask", "yellow"),
        ("3. Session allows", "Auto-run", "green"),
        ("4. Unmatched", "Ask", "yellow"),
    ),
    "auto": (
        ("1. Deny rules", "Block", "red"),
        ("2. Confirm rules", "Always ask", "yellow"),
        ("3. Unmatched", "Auto-run", "green"),
    ),
}


def _matched_pipeline_step(mode_id: str, action: str, stage: str) -> int | None:
    """Map a core decision stage onto the displayed pipeline step.

    Unknown stages return ``None`` so the UI degrades to showing the verdict
    without highlighting a guessed step.
    """
    if mode_id == "plan":
        return 0 if stage == "mode_gate" else None
    if stage == "rule":
        if action == "deny":
            return 0
        if action == "confirm":
            return 1
        return None
    if mode_id == "confirm":
        if stage == "session_allow":
            return 2
        if stage == "unmatched":
            return 3
        return None
    if mode_id == "auto":
        if stage == "auto_allow":
            return 2
        return None
    return None


def _normalize_commands(
    raw: object,
) -> dict[str, tuple[str, ...]]:
    commands = raw if isinstance(raw, Mapping) else {}
    result: dict[str, tuple[str, ...]] = {}
    for bucket in _BUCKETS:
        entries = commands.get(bucket, ())
        if isinstance(entries, (list, tuple)):
            result[bucket] = tuple(
                str(item).strip() for item in entries if isinstance(item, str) and item.strip()
            )
        else:
            result[bucket] = ()
    return result


def _copy_commands(
    commands: Mapping[str, Sequence[str]],
) -> dict[str, tuple[str, ...]]:
    return {bucket: tuple(commands.get(bucket, ())) for bucket in _BUCKETS}


def _pattern_kind(pattern: str) -> str:
    return "regex" if pattern.startswith("re:") else "wildcard"


# Rule syntax validation belongs to core (Engine.validate_shell_permission_rule);
# the panel receives it through ``on_validate_rule`` instead of reimplementing it.


def _card(palette: Palette, controls: Sequence[ft.Control]) -> ft.Container:
    return ft.Container(
        content=ft.Column(list(controls), spacing=13, tight=True),
        bgcolor=palette.surface if palette.is_dark else palette.surface_raised,
        border=ft.Border.all(1, palette.border),
        border_radius=RADIUS_CARD,
        padding=ft.Padding.all(20),
    )


def _action_colors(action: str, palette: Palette) -> tuple[str, str]:
    if action == "allow":
        return palette.green, ft.Colors.with_opacity(0.12, palette.green)
    if action == "confirm":
        return palette.yellow, ft.Colors.with_opacity(0.12, palette.yellow)
    return palette.red, ft.Colors.with_opacity(0.12, palette.red)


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


def _permission_bar(weights: tuple[int, int, int], palette: Palette) -> ft.Container:
    """Inset capsule track with rounded, evenly spaced allow/ask/deny segments."""
    colors = (palette.green, palette.yellow, palette.red)
    segments = [
        ft.Container(
            height=8,
            bgcolor=color,
            border_radius=999,
            expand=weight,
        )
        for weight, color in zip(weights, colors)
        if weight > 0
    ]
    return ft.Container(
        content=ft.Row(
            segments,
            spacing=2,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        height=12,
        padding=ft.Padding.all(2),
        border_radius=999,
        bgcolor=palette.surface_hover,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        expand=True,
    )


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
        hint_style=ft.TextStyle(size=palette.fs(11.5), color=palette.text_tertiary),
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
    on_submit: Callable[[], None],
    register: Callable[[ft.TextField], None],
):
    """Uncontrolled memoized rule input so mode/probe updates keep draft text."""
    field = _rule_text_field(
        palette,
        key=f"perm-add-{bucket}-{nonce}",
        data="perm-add",
        hint_text=hint,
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
    permissions: Any | None = None,
    on_open_config_folder: Callable[[], None] | None = None,
    on_save: Callable[[Mapping[str, Sequence[str]]], tuple[str, bool]] | None = None,
    on_reload: Callable[[], tuple[str, bool]] | None = None,
    on_preview: Callable[[str, Mapping[str, Sequence[str]]], Any] | None = None,
    on_validate_rule: Callable[[str, str], Any] | None = None,
):
    if permissions is not None:
        raw_commands = {
            "deny": permissions.shell_rules.deny,
            "confirm": permissions.shell_rules.confirm,
        }
        raw_defaults = {
            "deny": permissions.default_shell_rules.deny,
            "confirm": permissions.default_shell_rules.confirm,
        }
        config_path = str(permissions.path or "~/.on-harness/permissions.json")
        load_warnings = tuple(str(w) for w in permissions.warnings)
        is_default = bool(permissions.is_default)
    else:
        raw_commands = None
        raw_defaults = None
        config_path = "~/.on-harness/permissions.json"
        load_warnings = ()
        is_default = True
    saved_commands = _normalize_commands(raw_commands)
    default_commands = _normalize_commands(raw_defaults) if raw_defaults is not None else None

    draft, set_draft = ft.use_state(lambda: _copy_commands(saved_commands))
    advanced_open, set_advanced_open = ft.use_state(lambda: (not is_default) or bool(load_warnings))
    test_mode, set_test_mode = ft.use_state("confirm")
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
            probe_handler_ref.current(val) if probe_handler_ref.current is not None else None
        ),
        [],
    )
    on_add_submit = ft.use_callback(
        lambda: add_submit_ref.current() if add_submit_ref.current is not None else None,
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
        field = add_field_ref.current
        raw_text = field.value if field is not None and field.value else ""
        if on_validate_rule is None:
            set_status(("Rule validation is unavailable", True))
            return
        result = on_validate_rule(bucket, raw_text)
        if not result.valid:
            set_status((str(result.error or "Invalid rule"), True))
            return
        pattern = str(result.pattern or "")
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
        if on_save is None or not dirty:
            return
        force_sync_ref.current = True
        result = on_save(draft)
        set_status(result)
        if result[1]:
            force_sync_ref.current = False

    def handle_reset(_e: object = None) -> None:
        if default_commands is None:
            return
        if draft == default_commands:
            set_status(("Already matching built-in defaults", False))
            return
        set_draft(_copy_commands(default_commands))
        set_status(("Defaults loaded into draft — click Save to apply", False))

    def handle_reload(_e: object = None) -> None:
        if on_reload is None:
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
    # Header card: status + compact per-mode permission bars (no prose
    # explanations of the modes).
    # ------------------------------------------------------------------
    mode_rows: list[ft.Control] = []
    label_column_width = 68
    row_spacing = 12
    for mode_id, mode_title in _MODE_OPTIONS:
        selected_mode = mode_id == test_mode
        mode_rows.append(
            ft.Container(
                data=f"perm-mode-{mode_id}",
                content=ft.Row(
                    [
                        ft.Container(
                            width=label_column_width,
                            content=ft.Text(
                                mode_title,
                                size=palette.fs(12.5),
                                weight=(
                                    ft.FontWeight.W_600 if selected_mode else ft.FontWeight.W_500
                                ),
                                color=(palette.accent if selected_mode else palette.text_secondary),
                            ),
                        ),
                        _permission_bar(_MODE_WEIGHTS[mode_id], palette),
                    ],
                    spacing=row_spacing,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=palette.accent_soft if selected_mode else "transparent",
                border_radius=8,
                padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                animate=HOVER_ANIM,
                ink=not selected_mode,
                on_click=(None if selected_mode else (lambda _e, m=mode_id: set_test_mode(m))),
            )
        )

    overview_card = _card(
        palette,
        [
            ft.Row(
                [
                    ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Icon(
                                        ft.Icons.SHIELD_OUTLINED,
                                        size=15,
                                        color=palette.accent,
                                    ),
                                    ft.Text(
                                        "Permissions",
                                        size=palette.fs(15),
                                        weight=ft.FontWeight.W_600,
                                        color=palette.text,
                                        style=ft.TextStyle(letter_spacing=-0.25),
                                    ),
                                ],
                                spacing=7,
                                tight=True,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Text(
                                "Shell command rules by approval mode.",
                                size=palette.fs(12),
                                color=palette.text_secondary,
                            ),
                        ],
                        spacing=4,
                        tight=True,
                        expand=True,
                    ),
                    _status_badge(palette, is_default=is_default, dirty=dirty),
                ],
                spacing=12,
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            ft.Column(mode_rows, spacing=2, tight=True),
            ft.Row(
                [
                    ft.Container(width=label_column_width),
                    ft.Row(
                        [
                            _legend_dot("Allow", palette.green, palette),
                            _legend_dot("Ask", palette.yellow, palette),
                            _legend_dot("Deny", palette.red, palette),
                        ],
                        spacing=12,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=row_spacing,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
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
                            "Customize shell deny / confirm rules or test commands by mode.",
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
                    border_radius=RADIUS_CONTROL,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=12,
        ),
        bgcolor=palette.surface if palette.is_dark else palette.surface_raised,
        border=(
            ft.Border.all(1, palette.accent) if advanced_open else ft.Border.all(1, palette.border)
        ),
        border_radius=RADIUS_CARD,
        padding=ft.Padding.symmetric(horizontal=18, vertical=14),
        animate=HOVER_ANIM,
        ink=True,
        on_click=handle_toggle_advanced,
    )

    # ------------------------------------------------------------------
    # Card 2: Shell Matching Pipeline + Live Command Tester
    # ------------------------------------------------------------------
    outcomes: Any = None
    if probe_cmd.strip() and on_preview is not None:
        outcomes = on_preview(probe_cmd, draft)

    pipeline_steps = _MODE_PIPELINES.get(test_mode, _MODE_PIPELINES["confirm"])
    active_info = getattr(outcomes, test_mode, None) if outcomes is not None else None
    matched_idx: int | None = None
    active_action = str(active_info.action) if active_info is not None else "confirm"
    active_fg, active_bg = _action_colors(active_action, palette)
    if active_info is not None:
        matched_idx = _matched_pipeline_step(
            test_mode,
            active_action,
            str(active_info.stage),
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
                    ft.Border.all(1.4, active_fg) if is_hit else ft.Border.all(1, palette.border)
                ),
                border_radius=7,
                padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                expand=True,
            )
        )

    probe_verdict_card: ft.Control | None = None
    if outcomes:
        mode_label = _MODE_LABELS.get(test_mode, test_mode.title())
        action_label = "Ask" if active_action == "confirm" else active_action.title()
        reason = str(active_info.reason) if active_info is not None else ""
        hit_label = pipeline_steps[matched_idx][0] if matched_idx is not None else ""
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
            other_info = getattr(outcomes, other_id, None)
            other_action = str(other_info.action) if other_info is not None else "confirm"
            o_fg, o_bg = _action_colors(other_action, palette)
            o_text = "Ask" if other_action == "confirm" else other_action.title()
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
        verdict_header.append(tag(action_label, active_fg, active_bg, palette=palette))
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
        kind = _pattern_kind(pattern)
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
            disabled=not dirty or on_save is None,
            on_click=handle_save,
        ),
    ]
    if dirty:
        header_actions.append(
            action_button(
                palette,
                "Discard",
                on_click=handle_discard,
            )
        )
    header_actions.extend(
        [
            action_button(
                palette,
                "Reload",
                icon=ft.Icons.REFRESH_ROUNDED,
                disabled=on_reload is None,
                on_click=handle_reload,
            ),
            action_button(
                palette,
                "Reset",
                disabled=(default_commands is None or draft == default_commands),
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
                            [
                                ft.Icon(
                                    ft.Icons.RULE_ROUNDED,
                                    size=15,
                                    color=palette.accent,
                                ),
                                *title_badges,
                            ],
                            spacing=7,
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
                                    style=mono_style(palette, size=11, color=palette.text_tertiary),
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
            spacing=12,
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
                    on_click=handle_add,
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ft.Column(rule_rows, spacing=6, tight=True),
    ]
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
