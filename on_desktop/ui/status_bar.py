"""Live status text for the composer's merged work/context indicator chip."""

from __future__ import annotations

from collections.abc import Mapping

from ..formatting import activity_headline, compact_tokens
from ..state.ui_state import ActivitySnapshot
from .theme import Palette


def _clock(seconds: int | None) -> str:
    total = max(0, int(seconds or 0))
    minutes, rest = divmod(total, 60)
    return f"{minutes:02d}:{rest:02d}"


def _activity_text(activity: ActivitySnapshot) -> str:
    if activity.active:
        label, detail = activity_headline(activity)
        phase = f"{label} · {detail}" if detail else label
        return f"{phase} · {_clock(activity.elapsed_seconds)}"
    if activity.elapsed_seconds is None:
        return "Idle"
    return f"Idle · last {_clock(activity.elapsed_seconds)}"


def _ratio(usage: Mapping[str, object]) -> float:
    return max(0.0, min(1.0, float(usage.get("context_ratio", 0.0))))


def _percent_color(ratio: float, palette: Palette) -> str:
    if ratio >= 0.9:
        return palette.red
    if ratio >= 0.75:
        return palette.yellow
    return palette.text_secondary


def _percent(ratio: float) -> str:
    return "<1%" if 0 < ratio < 0.01 else f"{ratio * 100:.0f}%"


def _cache_percent(value: object) -> str:
    """Format a cache-hit ratio without rounding sub-100% values up to 100%."""
    ratio = max(0.0, min(1.0, float(value)))
    if ratio >= 1.0:
        return "100%"
    percent = round(ratio * 100, 1)
    if percent >= 100.0:
        percent = 99.9
    return f"{percent:g}%"


def _token_range(usage: Mapping[str, object]) -> str:
    used = int(usage.get("context_tokens", 0))
    window = int(usage.get("context_window", 0))
    return f"{compact_tokens(used)} / {compact_tokens(window)}"


def usage_readout(
    usage: Mapping[str, object] | None, palette: Palette
) -> tuple[str, str] | None:
    """Compact ``(percent_text, color)`` for the chip; None when unknown."""
    if usage is None:
        return None
    ratio = _ratio(usage)
    return _percent(ratio), _percent_color(ratio, palette)


def status_details(
    usage: Mapping[str, object] | None,
    activity: ActivitySnapshot,
) -> str:
    """Hover tooltip: activity line, context budget, and run counts."""
    parts: list[str] = [_activity_text(activity)]
    if usage is not None:
        parts.append(
            f"Context {_token_range(usage)} "
            f"tokens ({_percent(_ratio(usage))})"
        )
        hit = usage.get("cache_hit_ratio")
        if hit is not None:
            parts.append(f"Cache hit {_cache_percent(hit)}")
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
    return "\n".join(parts)
