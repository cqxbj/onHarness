"""Browser UI for the desktop app: workbench, Browser Use subpage, dialogs.

The browser runtime, ``browser`` tool, and standalone Browser Use session
runtime live in core (``on_core._internal_browser_use``) and are reached
through ``Engine``. This package owns only Flet views and presentation
helpers. Imports stay lazy so helper modules (for example
``browser.formatting`` used by formatting) do not initialize Flet.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "BrowserUseView": ("use_view", "BrowserUseView"),
    "browser_action_label": ("formatting", "browser_action_label"),
    "browser_action_summary": ("formatting", "browser_action_summary"),
    "browser_action_target": ("formatting", "browser_action_target"),
    "build_clear_browser_dialog": ("dialogs", "build_clear_browser_dialog"),
    "build_close_browser_dialog": ("dialogs", "build_close_browser_dialog"),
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
