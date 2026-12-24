"""Internal browser runtime state snapshots (never exposed directly)."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["BrowserStatusState", "BrowserTabState"]


@dataclass(frozen=True, slots=True)
class BrowserTabState:
    """One open tab inside the managed Chromium browser."""

    index: int
    url: str
    title: str = ""
    active: bool = False


@dataclass(frozen=True, slots=True)
class BrowserStatusState:
    """Immutable internal state of the managed Chromium runtime."""

    installed: bool = False
    installing: bool = False
    launching: bool = False
    running: bool = False
    navigating: bool = False
    clearing: bool = False
    chromium_version: str = ""
    download_progress: float | None = None
    download_detail: str = ""
    current_url: str = ""
    current_title: str = ""
    tabs: tuple[BrowserTabState, ...] = ()
    browsers_dir: str = ""
    browsers_bytes: int = 0
    profile_dir: str = ""
    profile_bytes: int = 0
    notice: str = ""
    notice_kind: str = "success"
    error: str = ""
    playwright_available: bool = True
