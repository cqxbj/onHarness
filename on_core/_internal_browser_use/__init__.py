"""Built-in browser capability package for onHarness core.

Self-contained vertical package owned by ``Engine``: the managed Chromium
runtime (Playwright), the unified ``browser`` model tool, its action schema
and validation, and the standalone Browser Use session runtime. Frontends only
render this capability through ``Engine`` views and APIs.

Normal coding sessions live in ``_internal/loop/session_orchestrator.py``;
Browser Use sessions select :class:`BrowserSession` from the start via
``Engine.create_browser_session``. No browser logic lives in the coding
session path. Playwright is imported lazily when a browser operation runs.
"""

from __future__ import annotations

from .manager import BrowserManager, chromium_descriptor, find_installed_chromium
from .prompt import BROWSER_COMPACTION_PROMPT, BROWSER_SYSTEM_PROMPT
from .session import BrowserSession
from .state import BrowserStatusState, BrowserTabState
from .tool import BrowserToolRuntime, make_browser_tool
from .urls import DEFAULT_BROWSER_URL, normalize_browser_url

__all__ = [
    "BROWSER_COMPACTION_PROMPT",
    "BROWSER_SYSTEM_PROMPT",
    "BrowserManager",
    "BrowserSession",
    "BrowserStatusState",
    "BrowserTabState",
    "BrowserToolRuntime",
    "DEFAULT_BROWSER_URL",
    "chromium_descriptor",
    "find_installed_chromium",
    "make_browser_tool",
    "normalize_browser_url",
]
