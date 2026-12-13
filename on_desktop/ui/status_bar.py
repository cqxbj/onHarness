"""Live status cluster for the composer's control row.

Visible surface is context usage (tokens + percentage); the activity line and
the detailed numbers live in the tooltip. The telemetry belongs to the input
box, not the conversation stream.
"""

from __future__ import annotations

from collections.abc import Mapping

import flet as ft

from ..formatting import compact_tokens
from ..state.ui_state import ActivitySnapshot
from .theme import MONO_FONT, Palette, mono_style


def _clock(seconds: int | None) -> str:
    total = max(0, int(seconds or 0))
    minutes, rest = divmod(total, 60)
    return f"{minutes:02d}:{rest:02d}"


def _activity_text(activity: ActivitySnapshot) -> str:
    if activity.active:
        phase = (
            "Waiting for approval"
            if activity.waiting
            else (activity.phase or "Running")
        )
        return f"{phase} · {_clock(activity.elapsed_seconds)}"
    if activity.elapsed_seconds is None:
        return "Idle"
    return f"Idle · last {_clock(activity.elapsed_seconds)}"


def _ratio(usage: Mapping[str, object]) -> float:
    return max(0.0, min(1.0, float(usage.get("ratio", 0.0))))


def _percent_color(ratio: float, palette: Palette) -> str:
    if ratio >= 0.9:
        return palette.red
    if ratio >= 0.75:
        return palette.yellow
    return palette.text_secondary


def _percent(ratio: float) -> str:
    return "<1%" if 0 < ratio < 0.01 else f"{ratio * 100:.0f}%"


def _token_range(usage: Mapping[str, object]) -> str:
    used = int(usage.get("context_tokens", 0))
    window = int(usage.get("window", 0))
    return f"{compact_tokens(used)} / {compact_tokens(window)}"


def _details(
    usage: Mapping[str, object] | None,
    activity: ActivitySnapshot,
    shell_backend: str,
) -> str:
    # The activity line is no longer visible, so the tooltip always carries it.
    parts: list[str] = [_activity_text(activity)]
    if usage is not None:
        parts.append(
            f"Context {_token_range(usage)} "
            f"tokens ({_percent(_ratio(usage))})"
        )
        hit = usage.get("cache_hit_ratio")
        if hit is not None:
            parts.append(f"Cache hit {hit * 100:.0f}%")
    if activity.active:
        counts: list[str] = []
        if activity.tool_calls:
            counts.append(
                f"{activity.tool_calls} tool"
                f"{'s' if activity.tool_calls != 1 else ''}"
            )
        if activity.agent_calls:
            counts.append(
                f"{activity.agent_calls} agent"
                f"{'s' if activity.agent_calls != 1 else ''}"
            )
        if activity.model_calls:
            counts.append(
                f"{activity.model_calls} step"
                f"{'s' if activity.model_calls != 1 else ''}"
            )
        if counts:
            parts.append(" · ".join(counts))
    if shell_backend:
        parts.append(f"Shell: {shell_backend}")
    return "\n".join(parts)


def status_pill(
    palette: Palette,
    *,
    usage: Mapping[str, object] | None,
    activity: ActivitySnapshot,
    shell_backend: str,
) -> ft.Container:
    """Compose the composer-row recessed telemetry capsule."""
    details = _details(usage, activity, shell_backend) or None
    controls: list[ft.Control] = []
    bg_color = palette.surface_raised
    if usage is not None:
        ratio = _ratio(usage)
        if ratio >= 0.9:
            bg_color = ft.Colors.with_opacity(0.10, palette.red)
        elif ratio >= 0.75:
            bg_color = ft.Colors.with_opacity(0.10, palette.yellow)
        # The model name lives on the connection chip; this slot carries
        # the raw context budget so the percentage has a clear scale.
        if int(usage.get("window", 0)) > 0:
            controls.extend(
                [
                    ft.Text(
                        _token_range(usage),
                        size=11,
                        font_family=MONO_FONT,
                        style=mono_style(
                            palette, size=11, color=palette.text_tertiary
                        ),
                    ),
                    ft.Text("·", size=11, color=palette.text_tertiary),
                ]
            )
        pct_color = _percent_color(ratio, palette)
        controls.append(
            ft.Text(
                _percent(ratio),
                size=11,
                weight=ft.FontWeight.W_600,
                font_family=MONO_FONT,
                style=mono_style(
                    palette,
                    size=11,
                    weight=ft.FontWeight.W_600,
                    color=pct_color,
                ),
            )
        )
    else:
        # No conversation yet: no usage to show, but keep the hover target.
        controls.append(
            ft.Text(
                "—",
                size=11,
                font_family=MONO_FONT,
                color=palette.text_tertiary,
            )
        )

    return ft.Container(
        content=ft.Row(
            controls,
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=bg_color,
        border_radius=7,
        padding=ft.Padding.symmetric(horizontal=9, vertical=4.5),
        tooltip=details,
    )
