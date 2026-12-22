"""Desktop-only preferences stored in ``desktop.json``.

Core settings (connection, model, context policy) stay in the core config file.
Appearance, window, and transcript preferences live here so the desktop shell
never rewrites runtime settings.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DESKTOP_CONFIG_NAME = "desktop.json"
TOOL_RESULT_PREVIEW_CHARS_DEFAULT = 500
MIN_WINDOW_SIZE = 640

# Defaults mirror on_desktop.ui.theme; duplicated so config (data layer) stays
# independent of the UI layer.
DEFAULT_APPEARANCE = "light"
DEFAULT_ACCENT = "violet"
DEFAULT_FONT_SIZE = "medium"

# Older desktop builds stored a palette name in "theme". Migrate those values
# so an existing desktop.json does not reset to the default by surprise.
_LEGACY_ACCENT = {
    "tokyo-night": "blue",
    "catppuccin-mocha": "violet",
    "graphite": "blue",
    "nord": "teal",
    "gruvbox-dark": "orange",
    "one-dark": "blue",
    "dracula": "violet",
    "solarized-dark": "teal",
    "rose-pine": "rose",
    "kanagawa": "blue",
    "everforest": "green",
    "github-dark": "blue",
}


@dataclass(frozen=True, slots=True)
class DesktopConfig:
    """Preferences owned by the desktop shell."""

    appearance: str = DEFAULT_APPEARANCE
    accent: str = DEFAULT_ACCENT
    font_size: str = DEFAULT_FONT_SIZE
    font_family: str = ""
    markdown: bool = True
    show_work: bool = True
    tool_result_preview_chars: int = TOOL_RESULT_PREVIEW_CHARS_DEFAULT
    window_width: int = 1200
    window_height: int = 1000
    workspace: str | None = None
    projects: tuple[str, ...] = ()
    browser_use_enabled: bool = False

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "DesktopConfig":
        """Build desktop preferences from a raw JSON mapping."""
        values: dict[str, Any] = {}

        appearance = data.get("appearance")
        if isinstance(appearance, str) and appearance.strip():
            values["appearance"] = appearance.strip()

        accent = data.get("accent")
        if isinstance(accent, str) and accent.strip():
            values["accent"] = accent.strip()

        font_size = data.get("font_size")
        if isinstance(font_size, str) and font_size.strip():
            values["font_size"] = font_size.strip()

        font_family = data.get("font_family")
        if isinstance(font_family, str) and font_family.strip():
            values["font_family"] = font_family.strip()

        legacy_theme = data.get("theme")
        if isinstance(legacy_theme, str) and legacy_theme.strip():
            if "appearance" not in values:
                values["appearance"] = "dark"
            if "accent" not in values:
                values["accent"] = _LEGACY_ACCENT.get(legacy_theme, DEFAULT_ACCENT)

        for key in ("markdown", "show_work", "browser_use_enabled"):
            value = data.get(key)
            if isinstance(value, bool):
                values[key] = value

        preview_chars = _positive_int(data.get("tool_result_preview_chars"))
        if preview_chars is not None:
            values["tool_result_preview_chars"] = preview_chars

        width = _positive_int(data.get("window_width"))
        if width is not None and width >= MIN_WINDOW_SIZE:
            values["window_width"] = width

        height = _positive_int(data.get("window_height"))
        if height is not None and height >= MIN_WINDOW_SIZE:
            values["window_height"] = height

        workspace = data.get("workspace")
        if isinstance(workspace, str) and workspace.strip():
            values["workspace"] = workspace.strip()

        raw_projects = data.get("projects")
        if isinstance(raw_projects, list):
            seen: list[str] = []
            for item in raw_projects:
                if isinstance(item, str) and item.strip():
                    cleaned = item.strip()
                    if cleaned not in seen:
                        seen.append(cleaned)
            values["projects"] = tuple(seen)

        return cls(**values)

    def to_mapping(self) -> dict[str, Any]:
        """Serialize desktop preferences for ``desktop.json``."""
        return {
            "appearance": self.appearance,
            "accent": self.accent,
            "font_size": self.font_size,
            "font_family": self.font_family,
            "markdown": self.markdown,
            "show_work": self.show_work,
            "tool_result_preview_chars": self.tool_result_preview_chars,
            "window_width": self.window_width,
            "window_height": self.window_height,
            "workspace": self.workspace,
            "projects": list(self.projects),
            "browser_use_enabled": self.browser_use_enabled,
        }


def _positive_int(value: Any) -> int | None:
    """Accept real positive ints only; JSON true/false must not pass as 1/0."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def load_desktop_config(path: Path) -> DesktopConfig:
    """Load desktop preferences, falling back to defaults on bad input."""
    data = _read_mapping(path)
    return DesktopConfig.from_mapping(data or {})


def save_desktop_config(path: Path, config: DesktopConfig) -> None:
    """Write desktop preferences to their own JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(config.to_mapping(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _read_mapping(path: Path) -> Mapping[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None
