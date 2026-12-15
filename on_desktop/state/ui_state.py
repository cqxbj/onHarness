"""The chrome's view-state snapshot, derived from the live session."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

Page = Literal["chat", "browser", "settings"]


@dataclass(frozen=True)
class ActivitySnapshot:
    """Run-level status: duration and aggregate work, never tool details."""

    active: bool = False
    elapsed_seconds: int | None = None
    phase: str = ""
    waiting: bool = False
    agents_running: int = 0
    tool_calls: int = 0
    agent_calls: int = 0
    model_calls: int = 0
    work_seconds: int | None = None


@dataclass(frozen=True)
class SessionTab:
    """One open conversation in the sidebar."""

    id: str
    title: str
    workspace_name: str
    workspace_path: str = ""
    active: bool = False
    busy: bool = False
    unseen: bool = False  # finished while in the background
    last_active_at: float = 0.0  # wall-clock seconds since epoch


@dataclass(frozen=True)
class ProjectItem:
    """One tracked project in the sidebar and workspace switcher."""

    name: str
    path: str
    raw_path: str = ""
    active: bool = False
    sessions: tuple[SessionTab, ...] = ()


@dataclass(frozen=True)
class BrowserTab:
    """One open tab inside the managed Chromium browser."""

    index: int
    url: str
    title: str = ""
    active: bool = False


@dataclass(frozen=True)
class BrowserSnapshot:
    """Immutable view state for the managed Chromium browser panel."""

    installed: bool = False
    installing: bool = False
    launching: bool = False
    running: bool = False
    clearing: bool = False
    chromium_version: str = ""
    download_progress: float | None = None
    download_detail: str = ""
    current_url: str = ""
    current_title: str = ""
    tabs: tuple[BrowserTab, ...] = ()
    browsers_dir: str = ""
    browsers_bytes: int = 0
    profile_dir: str = ""
    profile_bytes: int = 0
    notice: str = ""
    error: str = ""
    playwright_available: bool = True


@dataclass(frozen=True)
class UiState:
    """Everything the chrome displays, derived from the live session."""

    busy: bool = False
    page: Page = "chat"
    sidebar_open: bool = True
    window_fullscreen: bool = False
    configured: bool = False
    active_session_id: str = ""
    is_draft: bool = False
    viewport_width: float = 0.0
    viewport_height: float = 0.0
    workspace_name: str = ""
    workspace_path: str = ""
    connection_name: str = ""
    connections: tuple[Mapping[str, object], ...] = ()
    agent_names: tuple[str, ...] = ()
    agent_name: str = ""
    effort: str = ""
    web_search_enabled: bool = False
    usage: Mapping[str, object] | None = None
    activity: ActivitySnapshot = ActivitySnapshot()
    title: str = "New conversation"
    projects: tuple[ProjectItem, ...] = ()
    sessions: tuple[SessionTab, ...] = ()
    skills: tuple[Mapping[str, object], ...] = ()
    user_skills_path: str = ""
    config_dir: str = ""
    any_busy: bool = False
    mcp_servers: tuple[Mapping[str, object], ...] = ()
    mcp_config_path: str = ""
    permissions: Mapping[str, object] | None = None
    browser: BrowserSnapshot = BrowserSnapshot()


@dataclass(frozen=True)
class Suggestion:
    """One autocomplete item; non-executable commands open their children."""

    label: str
    value: str
    executable: bool = True


@dataclass(frozen=True)
class Suggestions:
    """Active composer autocomplete for the trailing /command or @file token."""

    mode: str  # "command" | "file"
    token: str  # the trailing token being completed
    items: tuple[Suggestion, ...]
