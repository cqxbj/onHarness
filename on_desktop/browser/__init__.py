"""High-cohesion built-in browser subsystem for the desktop app.

Owns the managed Chromium runtime, unified browser tool actions/schema, tool
backend + session lease, browser panel UI, and browser-specific dialogs.
Imports are lazy so pure helper modules (for example ``browser.actions`` used
by formatting) do not trigger Flet or Playwright initialization.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "ACTION_NAMES": ("actions", "ACTION_NAMES"),
    "ACTION_SPECS": ("actions", "ACTION_SPECS"),
    "BROWSER_TOOL_DESCRIPTION": ("actions", "BROWSER_TOOL_DESCRIPTION"),
    "BROWSER_TOOL_NAME": ("actions", "BROWSER_TOOL_NAME"),
    "BROWSER_TOOL_PARAMETERS": ("actions", "BROWSER_TOOL_PARAMETERS"),
    "BrowserActionSpec": ("actions", "BrowserActionSpec"),
    "BrowserManager": ("manager", "BrowserManager"),
    "BrowserToolBackend": ("tools", "BrowserToolBackend"),
    "BrowserView": ("view", "BrowserView"),
    "ChromiumDescriptor": ("manager", "ChromiumDescriptor"),
    "DEFAULT_BROWSER_URL": ("urls", "DEFAULT_BROWSER_URL"),
    "action_is_read_only": ("actions", "action_is_read_only"),
    "browser_action_label": ("actions", "browser_action_label"),
    "browser_action_summary": ("actions", "browser_action_summary"),
    "browser_action_target": ("actions", "browser_action_target"),
    "build_browser_setup_dialog": ("dialogs", "build_browser_setup_dialog"),
    "build_clear_browser_dialog": ("dialogs", "build_clear_browser_dialog"),
    "build_close_browser_dialog": ("dialogs", "build_close_browser_dialog"),
    "display_browser_host": ("urls", "display_browser_host"),
    "format_bytes": ("urls", "format_bytes"),
    "normalize_browser_url": ("urls", "normalize_browser_url"),
    "parse_action": ("actions", "parse_action"),
    "validate_browser_args": ("actions", "validate_browser_args"),
}


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(f".{target[0]}", __name__)
    return getattr(module, target[1])


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))


__all__ = sorted(_EXPORTS)
