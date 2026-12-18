"""DesktopHost: the imperative lifecycle owner (the desktop controller).

One page owns several Sessions (one active at a time). The host owns creation,
switching, closing,
config persistence, the approval dialog, the file picker, and window events --
page-level services orthogonal to the render tree, so they stay imperative.

All view refreshes flow through here: ``_push``/``_refresh`` call ``set_ui`` and
``_event``/``_text`` call ``set_transcript`` (via TranscriptStream). The setters
are registered once by ``App`` after the first render; UIBridge events from the
core flow through the host into state. Nothing calls ``page.update`` on tree
controls.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import flet as ft
from flet.controls.page import KeyboardEvent, TaskFuture

from on_core import (
    Engine,
    Session,
)

from .browser_manager import BrowserManager
from .config import DesktopConfig, save_desktop_config
from .formatting import (
    format_workspace,
    partial_tool_path,
    title_from_text,
    tool_target,
)
from .restore import RestoredSession
from .state.transcript import (
    Transcript,
    TranscriptStream,
    add_note,
    add_tool,
    add_user,
    end_turn,
    set_tool_result,
)
from .state.transcript_codec import encode_transcript
from .state.ui_state import (
    ActivitySnapshot,
    BrowserSnapshot,
    Page,
    ProjectItem,
    SessionTab,
    Suggestion,
    Suggestions,
    UiState,
)
from .ui.dialogs import (
    build_approval_dialog,
    build_ask_user_dialog,
    build_new_project_dialog,
    build_remove_project_dialog,
)
from .ui.dropdown import build_autocomplete_dropdown
from .ui.theme import (
    Palette,
    build_flet_theme,
    normalize_accent,
    normalize_appearance,
    normalize_font_size,
    resolve_palette,
)

_CLEAR_CONVERSATION_COMMAND = "/clear"
_DELETE_SESSION_COMMAND = "/delete-session"
_HOST_COMMANDS = (
    {
        "name": "delete-session",
        "path": "delete-session",
        "description": "Delete this session and its saved record",
        "executable": True,
        "children": (),
    },
)


def _normalize_project_path(path: str | Path) -> str:
    """Return a canonical absolute path string for project deduplication."""
    candidate = Path(path).expanduser()
    try:
        return str(candidate.resolve())
    except OSError:
        return str(candidate)


def _todos_from_snapshot(
    view: Mapping[str, object],
) -> tuple[dict[str, str], ...]:
    """Extract the session todo list from a public Session snapshot."""
    raw = view.get("todos")
    if not isinstance(raw, (list, tuple)):
        return ()
    items: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        content = item.get("content")
        status = item.get("status")
        if isinstance(content, str) and isinstance(status, str):
            items.append({"content": content, "status": status})
    return tuple(items)


def _resolve_new_project_dir(parent: str | Path, name: str) -> Path:
    """Validate and resolve a new project folder path without creating it."""
    folder_name = name.strip()
    if not folder_name:
        raise ValueError("Enter a project name.")
    if folder_name in {".", ".."} or "/" in folder_name or "\\" in folder_name:
        raise ValueError("Use a single folder name without path separators.")
    parent_dir = Path(parent).expanduser()
    if not parent_dir.is_dir():
        raise ValueError("Choose an existing parent folder.")
    target = parent_dir / folder_name
    if target.exists():
        raise ValueError(f"'{folder_name}' already exists in this folder.")
    return target


def _open_directory(path: Path) -> None:
    """Open ``path`` in the platform's file manager."""
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined] - Windows only
        return
    command = ["open" if sys.platform == "darwin" else "xdg-open", str(path)]
    subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def configure_window(page: ft.Page, config: DesktopConfig) -> None:
    """Apply initial desktop window size, minimum bounds, and macOS chrome."""
    window = page.window
    window.width = config.window_width
    window.height = config.window_height
    window.min_width = 960
    window.min_height = 640
    window.prevent_close = True
    if sys.platform == "darwin":
        # Native macOS unified chrome: traffic lights sit directly inside
        # the sidebar/topbar drag band with no separate OS titlebar strip.
        window.title_bar_hidden = True
        window.title_bar_buttons_hidden = False


@dataclass
class _SessionEntry:
    """One open conversation: its core Session and frontend run state."""

    session: Session
    transcript: Transcript
    stream: TranscriptStream | None = None
    title: str | None = None
    busy: bool = False
    unseen: bool = False
    last_active_at: float = 0.0
    activity_started: float | None = None
    activity_last_seconds: int | None = None
    work_finished_seconds: int | None = None
    activity_phase: str = "Thinking"
    activity_waiting: bool = False
    activity_agents: set[str] = field(default_factory=set)
    activity_tool_calls: int = 0
    activity_agent_calls: int = 0
    activity_model_calls: int = 0
    # Live work detail: arguments currently streaming out of the model, and
    # tools currently executing (call id -> (tool name, short target)).
    activity_stream_tool: str = ""
    activity_stream_path: str = ""
    activity_stream_chars: int = 0
    activity_running_tools: dict[str, tuple[str, str]] = field(
        default_factory=dict
    )
    # Avoid repeating the same storage failure on every save point.
    save_warning_shown: bool = False
    # Draft sessions stay memory-only and hidden from the sidebar until the
    # user sends a message; persisted tracks whether a record exists on disk.
    draft: bool = False
    persisted: bool = False
    # Set while the entry is being removed so turn-finished callbacks skip
    # UI updates and persistence for the closing session.
    closing: bool = False


class DesktopHost:
    """Imperative lifecycle owner; one page owns several conversations."""

    def __init__(
        self,
        page: ft.Page,
        engine: Engine,
        desktop_config: DesktopConfig,
        desktop_path: Path,
        *,
        restored: Sequence[RestoredSession] = (),
        startup_warnings: Sequence[str] = (),
        persist: bool = True,
        fallback_workspace: Path,
    ) -> None:
        """Seed from restored entries; mount() opens a fresh in-memory draft.

        ``fallback_workspace`` is where that fresh conversation is created
        (and where restoration falls back when a saved workspace vanished).
        """
        self.page = page
        self.engine = engine
        self._entries: dict[str, _SessionEntry] = {}
        self._active_id = ""
        for item in restored:
            self._register_entry(
                item.session,
                transcript=item.transcript,
                title=item.title,
                last_active_at=item.last_active_at,
                persisted=True,
            )
        self.desktop_config = desktop_config
        self.desktop_path = desktop_path
        self._projects: list[str] = []
        for saved_project in desktop_config.projects:
            self._track_project(saved_project)
        if desktop_config.workspace:
            self._track_project(desktop_config.workspace)
        for entry in self._entries.values():
            self._track_project(str(entry.session.snapshot()["workspace"]))
        self.composer_input: ft.TextField | None = None
        self.browser = BrowserManager(
            engine.config_dir,
            on_change=self._on_browser_change,
        )
        self._persist = persist
        self._fallback_workspace = fallback_workspace
        self._startup_warnings: list[str] = [
            warning for warning in startup_warnings if warning
        ]

        self._closing = False
        self._page: Page = "chat"
        self._sidebar_open = True
        self._fullscreen = False
        self._activity_ticker: TaskFuture | None = None
        self._picker: ft.FilePicker | None = None

        # Setters registered by App once, after the first render.
        self._set_ui: Callable | None = None
        self._set_transcript: Callable | None = None
        self._set_desktop: Callable | None = None
        self._set_core: Callable | None = None
        self._set_seed: Callable | None = None
        self._set_brightness: Callable | None = None
        self._suggestions: Suggestions | None = None
        self._composer_text = ""
        self._dropdown: ft.Control | None = None
        self._highlight = 0

        # None only before mount(): with no restored entries the first
        # conversation is created there, and App renders after mount.
        self.snapshot: UiState | None = None
        if self._entries:
            self.snapshot = self._snapshot()

    @property
    def core_config(self) -> Mapping[str, object]:
        return self.engine.config

    @property
    def active(self) -> _SessionEntry:
        return self._entries[self._active_id]

    @property
    def session(self) -> Session:
        return self.active.session

    def _register_entry(
        self,
        session: Session,
        *,
        transcript: Transcript | None = None,
        title: str | None = None,
        last_active_at: float | None = None,
        draft: bool = False,
        persisted: bool = False,
    ) -> _SessionEntry:
        entry = _SessionEntry(
            session=session,
            transcript=transcript if transcript is not None else Transcript([]),
            title=title,
            last_active_at=(
                last_active_at
                if last_active_at is not None
                else time.time()
            ),
            draft=draft,
            persisted=persisted,
        )
        entry.stream = TranscriptStream(
            lambda mutator: self._apply_transcript(entry, mutator)
        )
        self._entries[session.session_id] = entry
        if not self._active_id:
            self._active_id = session.session_id
        return entry

    def _apply_transcript(
        self,
        entry: _SessionEntry,
        mutator: Callable[[Transcript], Transcript],
    ) -> None:
        entry.transcript = mutator(entry.transcript)
        # Keep background turns updating stored transcript data without pushing
        # high-frequency stream updates into Settings/Browser pages. Returning
        # to chat resyncs the active transcript in close_page/switch_session.
        if (
            self._page == "chat"
            and entry.session.session_id == self._active_id
            and self._set_transcript is not None
        ):
            self._set_transcript(lambda _t: entry.transcript)

    # -- persistence -----------------------------------------------------

    def _save_entry(self, entry: _SessionEntry) -> None:
        """Persist one idle entry through Engine.

        Untouched blank drafts stay in memory until the user sends a message.
        Storage failures never change a turn's outcome: they add one visible
        note and leave the previous record untouched.
        """
        if not self._persist or entry.draft:
            return
        try:
            self.engine.save_session(
                entry.session.session_id,
                metadata={
                    "title": entry.title,
                    "last_active_at": float(entry.last_active_at),
                    "transcript": encode_transcript(entry.transcript),
                },
            )
        except Exception as exc:  # noqa: BLE001 - keep the turn alive
            self._mark_save_failure(entry, exc)
        else:
            entry.persisted = True
            entry.save_warning_shown = False

    def _mark_save_failure(
        self,
        entry: _SessionEntry,
        exc: Exception,
    ) -> None:
        if entry.save_warning_shown:
            return
        entry.save_warning_shown = True
        self._event(
            entry,
            add_note,
            f"Could not save session: {type(exc).__name__}: {exc}",
        )

    async def _cancel_task(self, entry: _SessionEntry) -> None:
        """Stop queued work and wait briefly for core session idle."""
        try:
            entry.session.stop_current_turn(discard_pending=True)
            await asyncio.wait_for(
                entry.session.wait_until_idle(), timeout=2.0
            )
        except (Exception, asyncio.TimeoutError):  # noqa: BLE001 - shutdown continues
            return

    async def _close_quietly(self, session: Session) -> None:
        """Close a session during cleanup without letting errors mask callers."""
        try:
            await session.close()
        except Exception:  # noqa: BLE001 - best-effort cleanup
            pass

    def _note_active_failure(self, label: str, exc: Exception) -> None:
        """Surface a background failure on the active tab, if one exists."""
        if self._entries:
            self._event(
                self.active,
                add_note,
                f"{label}: {type(exc).__name__}: {exc}",
            )

    @property
    def configured(self) -> bool:
        """Whether the active session's effective connection can run turns."""
        if self._active_id not in self._entries:
            return False
        return bool(self.active.session.status().get("model_configured", False))

    def _any_session_busy(self) -> bool:
        return any(item.busy for item in self._entries.values())

    def _palette(self) -> Palette:
        return resolve_palette(
            normalize_appearance(self.desktop_config.appearance),
            normalize_accent(self.desktop_config.accent),
            self.page.platform_brightness,
            normalize_font_size(self.desktop_config.font_size),
        )

    def _track_project(self, path: str | Path) -> str:
        """Record a project directory in ``self._projects`` (deduplicated)."""
        key = _normalize_project_path(path)
        if key not in self._projects:
            self._projects.append(key)
        return key

    def _save_projects_config(
        self,
        *,
        workspace: str | None | object = ...,
    ) -> None:
        """Persist the tracked project list (and optional active workspace)."""
        if workspace is ...:
            updated = replace(
                self.desktop_config,
                projects=tuple(self._projects),
            )
        else:
            updated = replace(
                self.desktop_config,
                workspace=workspace,  # type: ignore[arg-type]
                projects=tuple(self._projects),
            )
        self.desktop_config = updated
        save_desktop_config(self.desktop_path, self.desktop_config)
        if self._set_desktop is not None:
            self._set_desktop(self.desktop_config)

    def _snapshot(self) -> UiState:
        entry = self.active
        view = entry.session.snapshot()
        workspace = Path(str(view["workspace"]))
        active_ws_key = _normalize_project_path(workspace)
        tabs: list[SessionTab] = []
        sessions_by_key: dict[str, list[SessionTab]] = {}
        for item in self._entries.values():
            # Uncommitted blank drafts live in the main area only and do not
            # appear in the sidebar until the user sends a message.
            if item.draft:
                continue
            item_view = item.session.snapshot()
            item_workspace = Path(str(item_view["workspace"]))
            item_key = _normalize_project_path(item_workspace)
            tab = SessionTab(
                id=item.session.session_id,
                title=item.title or "New conversation",
                workspace_name=item_workspace.name or str(item_workspace),
                workspace_path=format_workspace(item_workspace),
                active=item is entry,
                busy=item.busy,
                unseen=item.unseen,
                last_active_at=item.last_active_at,
            )
            tabs.append(tab)
            sessions_by_key.setdefault(item_key, []).append(tab)
        ordered_keys: list[str] = list(self._projects)
        for key in sessions_by_key:
            if key not in ordered_keys:
                ordered_keys.append(key)
        projects: list[ProjectItem] = []
        for key in ordered_keys:
            ws_path = Path(key)
            proj_tabs = tuple(sessions_by_key.get(key, ()))
            projects.append(
                ProjectItem(
                    name=ws_path.name or key,
                    path=format_workspace(ws_path),
                    raw_path=key,
                    active=any(t.active for t in proj_tabs)
                    or key == active_ws_key,
                    sessions=proj_tabs,
                )
            )
        perms = self.engine.permissions()
        perms["path"] = format_workspace(self.engine.permissions_config_path)
        return UiState(
            busy=entry.busy,
            page=self._page,
            sidebar_open=self._sidebar_open,
            window_fullscreen=self._fullscreen,
            configured=self.configured,
            active_session_id=self._active_id,
            is_draft=entry.draft,
            viewport_width=float(getattr(self.page, "width", 0) or 0),
            viewport_height=float(getattr(self.page, "height", 0) or 0),
            workspace_name=workspace.name or str(workspace),
            workspace_path=format_workspace(workspace),
            connection_name=str(view["connection_name"]),
            connections=self.engine.connections(),
            agent_names=tuple(view["agent_names"]),  # type: ignore[arg-type]
            agent_name=str(view["agent_name"]),
            effort=str(view["reasoning_effort"]),
            web_search_enabled=bool(view["web_search_enabled"]),
            todos=_todos_from_snapshot(view),
            pending_inputs=tuple(
                entry.session.status()["pending_inputs"]  # type: ignore[arg-type]
            ),
            # Hide usage until the conversation starts: before the first message
            # there is no real usage, only the system-prompt estimate, which would
            # otherwise show a token count before the user has said anything.
            usage=(
                entry.session.context_usage()
                if entry.title is not None
                else None
            ),
            activity=self._activity_snapshot(entry),
            title=entry.title or "New conversation",
            projects=tuple(projects),
            sessions=tuple(tabs),
            skills=entry.session.skills(),
            user_skills_path=format_workspace(self.engine.skills_dir),
            config_dir=format_workspace(self.engine.config_dir),
            sessions_busy=self._any_session_busy(),
            capabilities=dict(self.engine.settings_capabilities()),
            mcp_servers=self.engine.mcp_servers(),
            mcp_config_path=format_workspace(self.engine.mcp_config_path),
            permissions=perms,
            browser=self.browser.snapshot,
        )

    # -- wiring ----------------------------------------------------------

    def bind_ui(
        self,
        *,
        set_ui: Callable,
        set_transcript: Callable,
        set_desktop: Callable,
        set_core: Callable,
        set_seed: Callable,
        set_brightness: Callable,
    ) -> None:
        self._set_ui = set_ui
        self._set_transcript = set_transcript
        self._set_desktop = set_desktop
        self._set_core = set_core
        self._set_seed = set_seed
        self._set_brightness = set_brightness
        self._set_transcript(lambda _t: self.active.transcript)

    def after_bind(self) -> None:
        """First-render follow-up: focus the composer once a model is configured."""
        if self.configured:
            self.page.run_task(self._focus_composer)

    def _push(self, **changes: object) -> None:
        if self._set_ui is not None:
            self._set_ui(lambda s: replace(s, **changes))

    def _push_live_progress(self, **changes: object) -> None:
        """Push chat activity/usage only while the chat page is visible."""
        if self._page == "chat":
            self._push(**changes)

    def _refresh(self) -> None:
        if self._set_ui is not None:
            self._set_ui(lambda _s: self._snapshot())

    def _activity_snapshot(self, entry: _SessionEntry) -> ActivitySnapshot:
        if entry.activity_started is None:
            return ActivitySnapshot(
                elapsed_seconds=entry.activity_last_seconds,
                tool_calls=entry.activity_tool_calls,
                agent_calls=entry.activity_agent_calls,
                model_calls=entry.activity_model_calls,
            )
        elapsed = max(0, int(time.monotonic() - entry.activity_started))
        work_seconds = (
            entry.work_finished_seconds
            if entry.work_finished_seconds is not None
            else elapsed
        )
        running = [
            item
            for item in entry.activity_running_tools.values()
            if item[0] != "subagent"
        ]
        return ActivitySnapshot(
            active=True,
            elapsed_seconds=elapsed,
            phase=entry.activity_phase,
            waiting=entry.activity_waiting,
            agents_running=len(entry.activity_agents),
            tool_calls=entry.activity_tool_calls,
            agent_calls=entry.activity_agent_calls,
            model_calls=entry.activity_model_calls,
            work_seconds=work_seconds,
            stream_tool=entry.activity_stream_tool,
            stream_path=entry.activity_stream_path,
            stream_chars=entry.activity_stream_chars,
            running_tools=tuple(name for name, _ in running),
            running_detail=running[-1][1] if len(running) == 1 else "",
        )

    def _update_activity(
        self,
        entry: _SessionEntry,
        *,
        phase: str | None = None,
        waiting: bool | None = None,
    ) -> None:
        if entry.activity_started is None:
            return
        if phase is not None:
            entry.activity_phase = phase
        if waiting is not None:
            entry.activity_waiting = waiting
        if entry.session.session_id == self._active_id:
            self._push_live_progress(activity=self._activity_snapshot(entry))

    def _text(self, entry: _SessionEntry, kind: str, delta: str) -> None:
        if entry.activity_started is not None:
            phase_changed = False
            if kind == "answer" and delta.strip():
                # Freeze the process timer as soon as answer prose starts
                # streaming; if a tool call follows, _on_tool resumes it.
                if entry.work_finished_seconds is None:
                    entry.work_finished_seconds = max(
                        0, int(time.monotonic() - entry.activity_started)
                    )
                    phase_changed = True
                if (
                    not entry.activity_waiting
                    and entry.activity_phase != "Responding"
                ):
                    entry.activity_phase = "Responding"
                    phase_changed = True
            elif kind == "thinking" and delta:
                if entry.work_finished_seconds is not None:
                    entry.work_finished_seconds = None
                    phase_changed = True
                if (
                    not entry.activity_waiting
                    and entry.activity_phase != "Thinking"
                ):
                    entry.activity_phase = "Thinking"
                    phase_changed = True
            if phase_changed and entry.session.session_id == self._active_id:
                self._push_live_progress(activity=self._activity_snapshot(entry))
        stream = entry.stream
        if stream is not None:
            stream.emit_text(kind, delta)

    def _event(
        self, entry: _SessionEntry, fn: Callable[..., Transcript], *args: object
    ) -> None:
        stream = entry.stream
        if stream is not None:
            stream.emit_event(fn, *args)

    async def _start_session(self, entry: _SessionEntry) -> None:
        await entry.session.open(
            on_text=lambda text: self._text(entry, "answer", text),
            on_thinking=lambda text: self._text(entry, "thinking", text),
            on_tool=lambda name, args, call_id: self._on_tool(
                entry, name, args, call_id
            ),
            on_tool_stream=lambda name, raw_args: self._on_tool_stream(
                entry, name, raw_args
            ),
            on_confirm=lambda name, args: self.confirm_tool(entry, name, args),
            on_ask_user=lambda request: self.ask_user(entry, request),
            on_tool_result=lambda name, output, call_id: self._on_tool_result(
                entry, name, output, call_id
            ),
            on_notice=lambda text: self._event(entry, add_note, text),
            on_usage=lambda usage: self._on_usage(entry, usage),
            on_todos=lambda todos: self._on_todos(entry, todos),
            on_turn_started=lambda messages: self._on_turn_started(
                entry, messages
            ),
            on_turn_finished=lambda cancelled, error: self._on_turn_finished(
                entry, cancelled, error
            ),
            on_local_command=lambda text: self._handle_local_command(
                entry, text
            ),
        )

    def _on_todos(
        self,
        entry: _SessionEntry,
        todos: tuple[dict[str, str], ...],
    ) -> None:
        if entry.session.session_id != self._active_id:
            return
        self._push_live_progress(todos=todos)

    def _on_usage(
        self,
        entry: _SessionEntry,
        usage: dict[str, object],
    ) -> None:
        if entry.activity_started is not None:
            entry.activity_model_calls += 1
        if entry.session.session_id == self._active_id:
            self._push_live_progress(
                usage=usage,
                activity=self._activity_snapshot(entry),
            )

    def _on_tool_stream(
        self, entry: _SessionEntry, name: str, raw_args: str
    ) -> None:
        """Report throttled progress while a tool call's arguments stream."""
        if entry.activity_started is None:
            return
        # Generating a large write body is work; resume the work timer in case
        # a prose preamble had frozen it.
        entry.work_finished_seconds = None
        entry.activity_stream_tool = name
        entry.activity_stream_path = partial_tool_path(raw_args)
        entry.activity_stream_chars = len(raw_args)
        if entry.session.session_id == self._active_id:
            self._push_live_progress(activity=self._activity_snapshot(entry))

    def _on_tool(
        self,
        entry: _SessionEntry,
        name: str,
        args: dict[str, object],
        tool_call_id: str | None,
    ) -> None:
        self._event(entry, add_tool, name, args, tool_call_id or "")
        if entry.activity_started is not None:
            # Any prior prose was a preamble before a tool call; resume ticking.
            entry.work_finished_seconds = None
            entry.activity_tool_calls += 1
            entry.activity_stream_tool = ""
            entry.activity_stream_path = ""
            entry.activity_stream_chars = 0
            if name == "subagent":
                entry.activity_agent_calls += 1
                entry.activity_agents.add(tool_call_id or name)
            else:
                entry.activity_running_tools[tool_call_id or name] = (
                    name,
                    tool_target(name, args),
                )
        self._update_activity(
            entry,
            phase="Running agents" if name == "subagent" else "Running tools",
            waiting=False,
        )

    def _on_tool_result(
        self,
        entry: _SessionEntry,
        name: str,
        output: str,
        tool_call_id: str | None,
    ) -> None:
        self._event(
            entry,
            set_tool_result,
            tool_call_id or "",
            name,
            output,
        )
        # A call that failed argument parsing never reached _on_tool, so clear
        # any streaming state here too.
        entry.activity_stream_tool = ""
        entry.activity_stream_path = ""
        entry.activity_stream_chars = 0
        if name == "subagent":
            entry.activity_agents.discard(tool_call_id or name)
        else:
            entry.activity_running_tools.pop(tool_call_id or name, None)
        remaining = len(entry.activity_agents)
        self._update_activity(
            entry,
            phase=(
                f"{remaining} agent{'s' if remaining != 1 else ''} running"
                if remaining
                else "Thinking"
            ),
            waiting=False,
        )

    # -- lifecycle -------------------------------------------------------

    async def mount(self) -> None:
        """Configure the page; bind and start loaded sessions, or open one."""
        self._configure_page()
        # Page-level key events drive the autocomplete highlight (Arrow Up/Down).
        self.page.on_keyboard_event = self._on_keyboard
        # Deliver window props with an imperative-mode page patch, exactly
        # like the old page.add() flow did. Once page.render() switches the
        # session into components mode, window patches no longer reach the
        # client, so this must happen before render.
        self.page.update()
        await self._center_window()

        self._startup_warnings.extend(await self.engine.start())

        for session_id, entry in list(self._entries.items()):
            try:
                await self._start_session(entry)
            except Exception as exc:  # noqa: BLE001 - keep other sessions usable
                self._startup_warnings.append(
                    f"Could not restore session {session_id}: "
                    f"{type(exc).__name__}: {exc}"
                )
                self._entries.pop(session_id, None)
                await self._close_quietly(entry.session)

        # Always open a fresh in-memory blank conversation on launch; restored
        # entries remain in the sidebar and are never rewritten on mount, and
        # the blank draft is not persisted until the user sends a message.
        await self._open_session(self._fallback_workspace)
        if not self._entries:
            raise RuntimeError("could not open any session")
        if not self._projects:
            self._track_project(self._fallback_workspace)
        if self._startup_warnings:
            self._event(self.active, add_note, "\n".join(self._startup_warnings))
            self._startup_warnings.clear()

        self._picker = ft.FilePicker()
        self.page.services.append(self._picker)
        self.snapshot = self._snapshot()

    def _configure_page(self) -> None:
        self.page.title = "onHarness"
        self._apply_theme_properties()
        self.page.padding = 0
        self.page.spacing = 0
        self.page.on_platform_brightness_change = self._on_brightness_change
        self.page.on_resize = self._on_resize

        configure_window(self.page, self.desktop_config)
        self.page.window.on_event = self._on_window_event

    async def _center_window(self) -> None:
        center = getattr(self.page.window, "center", None)
        if not callable(center):
            return
        try:
            await asyncio.wait_for(center(), timeout=1.0)
        except Exception:  # noqa: BLE001 - best-effort window positioning
            pass

    def _apply_theme_properties(self) -> None:
        palette = self._palette()
        mode = normalize_appearance(self.desktop_config.appearance)
        self.page.theme_mode = {
            "light": ft.ThemeMode.LIGHT,
            "dark": ft.ThemeMode.DARK,
        }.get(mode, ft.ThemeMode.SYSTEM)
        self.page.theme = build_flet_theme(
            palette, self.desktop_config.font_family
        )
        self.page.bgcolor = palette.sidebar
        if self.page.window is not None:
            self.page.window.bgcolor = palette.sidebar

    def _on_brightness_change(self, _event: object = None) -> None:
        if normalize_appearance(self.desktop_config.appearance) != "system":
            return
        if self._set_brightness is not None:
            self._set_brightness(self.page.platform_brightness)
        self._apply_theme_properties()

    def _on_resize(self, event: ft.PageResizeEvent) -> None:
        """Keep the resolved content width in sync with the window size."""
        self._push(
            viewport_width=event.width,
            viewport_height=event.height,
        )

    # -- actions ---------------------------------------------------------

    def _read_composer_text(self) -> str:
        field = self.composer_input
        if field is None:
            return ""
        return str(field.value or "").strip()

    def _is_local_command_text(self, text: str) -> bool:
        return text in (
            _CLEAR_CONVERSATION_COMMAND,
            _DELETE_SESSION_COMMAND,
        )

    def _on_turn_started(
        self,
        entry: _SessionEntry,
        user_messages: tuple[str, ...],
    ) -> None:
        if entry.closing:
            return
        session = entry.session
        # Sending the first message promotes a blank draft into a real session
        # so it immediately appears in the sidebar and persists at turn end.
        entry.draft = False
        workspace_key = self._track_project(str(session.snapshot()["workspace"]))
        if workspace_key not in self.desktop_config.projects:
            self._save_projects_config()
        for text in user_messages:
            self._event(entry, add_user, text)
        if entry.title is None and user_messages:
            entry.title = title_from_text(user_messages[0])
        self._set_busy(entry, True)
        self._refresh()

    def _on_turn_finished(
        self,
        entry: _SessionEntry,
        cancelled: bool,
        error: str | None,
    ) -> None:
        if entry.closing:
            entry.busy = False
            return
        elapsed: int | None = None
        if entry.work_finished_seconds is not None:
            elapsed = entry.work_finished_seconds
        elif entry.activity_started is not None:
            elapsed = max(0, int(time.monotonic() - entry.activity_started))
        self._event(entry, end_turn, elapsed)
        note = "Task cancelled" if cancelled else error
        if note is not None:
            self._event(entry, add_note, note)
        self._set_busy(entry, False)
        self._save_entry(entry)
        self._refresh()
        if (
            entry.session.session_id == self._active_id
            and not self._closing
        ):
            self.page.run_task(self._focus_composer)

    async def _handle_local_command(
        self, entry: _SessionEntry, text: str
    ) -> bool:
        """Handle desktop-local slash commands at their queue boundary."""
        if text == _CLEAR_CONVERSATION_COMMAND:
            if not entry.draft:
                await self._clear_conversation(entry)
            return True
        if text == _DELETE_SESSION_COMMAND:
            await self._remove_session_entry(entry.session.session_id, entry)
            return True
        return False

    def submit_current(self) -> None:
        """Queue the composer text with core; rendering follows core callbacks."""
        if self._closing:
            return
        if self._suggestions is not None and self._suggestions.items:
            self.pick_suggestion(
                self._suggestions.items[self._highlight].value
            )
            return
        entry = self.active
        text = self._read_composer_text()
        if not text:
            return
        if not self.configured and not self._is_local_command_text(text):
            self.open_settings()
            return
        self._seed_composer("")
        try:
            entry.session.submit(text)
        except Exception as exc:  # noqa: BLE001 - surface submit rejection
            self._event(entry, add_note, f"{type(exc).__name__}: {exc}")
        self._refresh()

    async def send_current(self) -> None:
        """Compatibility helper: enqueue composer text and wait until idle."""
        if self._closing:
            return
        if self._suggestions is not None and self._suggestions.items:
            self.pick_suggestion(
                self._suggestions.items[self._highlight].value
            )
            return
        if self._page != "chat":
            self.close_page()
        entry = self.active
        text = self._read_composer_text()
        if not text:
            return
        if not self._is_local_command_text(text) and not self.configured:
            self.open_settings()
            return
        self._seed_composer("")
        completion = entry.session.submit(text)
        self._refresh()
        try:
            await completion
        except Exception:  # noqa: BLE001 - turn errors are reported via callbacks
            pass

    async def _clear_conversation(self, entry: _SessionEntry) -> None:
        """Clear core conversation state and reset desktop-side state."""
        try:
            entry.session.clear_conversation()
        except Exception as exc:  # noqa: BLE001 - report in the transcript
            self._event(entry, add_note, f"{type(exc).__name__}: {exc}")
            self._refresh()
            return
        # Core already emptied its context, todos, and spill outputs; session
        # allow rules stay with the session. The transcript, title, usage
        # readout, and run counters here follow so the tab reads as a fresh
        # conversation again.
        entry.title = None
        entry.unseen = False
        entry.last_active_at = time.time()
        entry.activity_last_seconds = None
        entry.activity_tool_calls = 0
        entry.activity_agent_calls = 0
        entry.activity_model_calls = 0
        entry.activity_phase = "Thinking"
        entry.activity_waiting = False
        entry.activity_stream_tool = ""
        entry.activity_stream_path = ""
        entry.activity_stream_chars = 0
        entry.activity_running_tools.clear()
        self._apply_transcript(entry, lambda _t: Transcript([]))
        self._save_entry(entry)
        self._refresh()
        await self._focus_composer()

    async def compact_current(self) -> None:
        entry = self.active
        if entry.busy or self._closing:
            return
        session = entry.session
        self._set_busy(entry, True, phase="Compacting context")
        self._event(entry, add_note, "Compacting context…")
        try:
            # compact emits the result note itself (success / failure /
            # nothing-to-compact) through on_notice, so the UI only displays strings.
            await session.compact()
        except asyncio.CancelledError:
            # History is replaced only after a successful summary, so a
            # cancelled compaction leaves the conversation untouched.
            self._event(entry, add_note, "Compaction cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - report in the transcript
            self._event(
                entry,
                add_note,
                f"Context compaction failed: {type(exc).__name__}: {exc}",
            )
        finally:
            self._set_busy(entry, False)
            self._save_entry(entry)
            self._refresh()

    async def new_chat(self, workspace: str | Path | None = None) -> None:
        if self._closing:
            return
        if self._page != "chat":
            self.close_page()
        target = (
            Path(workspace).expanduser()
            if workspace is not None
            else Path(str(self.active.session.snapshot()["workspace"]))
        )
        await self._open_session(target)
        if workspace is not None:
            key = self._track_project(target)
            if (
                self.desktop_config.workspace != key
                or key not in self.desktop_config.projects
            ):
                self._save_projects_config(workspace=key)
            self._refresh()

    async def _activate_workspace(self, workspace: Path) -> None:
        """Open a fresh draft session in ``workspace`` and remember it."""
        if self._closing:
            return
        if self._page != "chat":
            self.close_page()
        await self._open_session(workspace)
        key = self._track_project(workspace)
        self._save_projects_config(workspace=key)
        self._refresh()

    def open_project_folder(self, path: str | Path) -> None:
        """Reveal a tracked project folder in the OS file manager."""
        target = Path(path).expanduser()
        if target.is_dir():
            _open_directory(target)

    def _entries_for_project(
        self, normalized_path: str
    ) -> list[tuple[str, _SessionEntry]]:
        return [
            (sid, item)
            for sid, item in self._entries.items()
            if _normalize_project_path(str(item.session.snapshot()["workspace"]))
            == normalized_path
        ]

    def request_remove_project(self, path: str | Path) -> None:
        """Remove a project from onHarness (never deletes files on disk).

        Empty projects are removed immediately; projects with saved
        conversations show a confirmation dialog first.
        """
        if self._closing:
            return
        target = _normalize_project_path(path)
        matching = self._entries_for_project(target)
        if any(item.busy for _, item in matching):
            self._event(
                self.active,
                add_note,
                "Stop running conversations in this project before removing it.",
            )
            return
        committed = [item for _, item in matching if not item.draft]
        if not committed:
            self.page.run_task(self.remove_project, target)
            return

        name = Path(target).name or target
        closed = False

        def close_dialog() -> None:
            nonlocal closed
            if not closed:
                closed = True
                self.page.pop_dialog()

        def confirm() -> None:
            close_dialog()
            self.page.run_task(self.remove_project, target)

        self.page.show_dialog(
            build_remove_project_dialog(
                self._palette(),
                name=name,
                display_path=format_workspace(target),
                session_count=len(committed),
                on_cancel=close_dialog,
                on_confirm=confirm,
            )
        )

    async def remove_project(self, path: str | Path) -> None:
        """Unregister a project and delete its saved conversation records only.

        Never touches files inside the project directory on disk.
        """
        if self._closing:
            return
        target = _normalize_project_path(path)
        matching = self._entries_for_project(target)
        if any(item.busy for _, item in matching):
            return

        self._projects = [p for p in self._projects if p != target]
        matching_ids = {sid for sid, _ in matching}
        need_replacement = self._active_id in matching_ids or len(
            matching_ids
        ) >= len(self._entries)
        next_workspace = (
            Path(self._projects[0])
            if self._projects
            else self._fallback_workspace
        )
        if need_replacement:
            # Open a replacement draft before dropping the removed project's
            # sessions so the host always keeps one live active session.
            await self._open_session(next_workspace)

        for sid, item in matching:
            if sid not in self._entries:
                continue
            del self._entries[sid]
            if self._persist and item.persisted:
                try:
                    self.engine.delete_session(sid)
                except Exception as exc:  # noqa: BLE001 - record is orphaned
                    self._note_active_failure("Could not delete session", exc)
            await self._close_quietly(item.session)

        saved_ws = self.desktop_config.workspace
        next_saved_ws = (
            self._projects[0] if self._projects else None
            if saved_ws is None or _normalize_project_path(saved_ws) == target
            else saved_ws
        )
        self._save_projects_config(workspace=next_saved_ws)
        if need_replacement and self._entries:
            if self._set_transcript is not None:
                self._set_transcript(lambda _t: self.active.transcript)
            self._seed_composer("")
        self._refresh()

    async def pick_workspace(self) -> None:
        if self._closing or self._picker is None:
            return
        entry = self.active
        try:
            path = await self._picker.get_directory_path(
                dialog_title="Choose a workspace",
                initial_directory=str(entry.session.snapshot()["workspace"]),
            )
        except Exception as exc:  # noqa: BLE001 - platform picker failures
            self._event(
                entry,
                add_note,
                f"Workspace picker failed: {type(exc).__name__}: {exc}",
            )
            return
        if not path:
            return
        workspace = Path(path).expanduser()
        if not workspace.is_dir():
            self._event(entry, add_note, f"Not a directory: {workspace}")
            return
        await self._activate_workspace(workspace)

    async def create_workspace(
        self, parent: str | Path, name: str
    ) -> Path:
        """Create a brand-new project directory and open it as the active workspace."""
        target = _resolve_new_project_dir(parent, name)
        target.mkdir(parents=False, exist_ok=False)
        await self._activate_workspace(target)
        return target

    def open_new_project_dialog(self) -> None:
        """Open a modal dialog to create a new project folder and open it."""
        if self._closing:
            return
        current_ws = Path(
            str(self.active.session.snapshot()["workspace"])
        ).expanduser()
        parent_dir = (
            current_ws.parent
            if current_ws.parent != current_ws and current_ws.parent.is_dir()
            else Path.home()
        )
        closed = False

        def close_dialog() -> None:
            nonlocal closed
            if not closed:
                closed = True
                self.page.pop_dialog()

        async def browse_parent() -> None:
            nonlocal parent_dir
            if self._picker is None:
                return
            try:
                picked = await self._picker.get_directory_path(
                    dialog_title="Choose parent folder",
                    initial_directory=str(parent_dir),
                )
            except Exception as exc:  # noqa: BLE001 - platform picker failures
                set_error(f"Could not open folder picker: {exc}")
                return
            if not picked:
                return
            chosen = Path(picked).expanduser()
            if not chosen.is_dir():
                set_error("Choose an existing parent folder.")
                return
            parent_dir = chosen
            set_location(format_workspace(parent_dir), str(parent_dir))

        def submit(name: str) -> None:
            try:
                target = _resolve_new_project_dir(parent_dir, name)
                target.mkdir(parents=False, exist_ok=False)
            except (ValueError, OSError) as exc:
                set_error(str(exc))
                return
            close_dialog()
            self.page.run_task(self._activate_workspace, target)

        dialog, set_location, set_error = build_new_project_dialog(
            self._palette(),
            initial_location=format_workspace(parent_dir),
            initial_tooltip=str(parent_dir),
            can_browse=self._picker is not None,
            on_browse=lambda: self.page.run_task(browse_parent),
            on_submit=submit,
            on_cancel=close_dialog,
            on_update=self.page.update,
        )
        self.page.show_dialog(dialog)

    async def _discard_drafts(self, *, keep: str = "") -> None:
        """Close and drop any unused blank drafts other than ``keep``."""
        stale = [
            (sid, item)
            for sid, item in list(self._entries.items())
            if sid != keep and item.draft and not item.busy
        ]
        for sid, item in stale:
            self._entries.pop(sid, None)
            await self._close_quietly(item.session)

    async def _open_session(self, workspace: Path) -> None:
        """Create, bind, start, and activate an in-memory draft in ``workspace``."""
        if self._closing:
            return
        previous_active = self._active_id
        session: Session | None = None
        entry: _SessionEntry | None = None
        try:
            session = self.engine.create_session(workspace)
            entry = self._register_entry(session, draft=True)
            self._active_id = session.session_id
            await self._start_session(entry)
            await self._discard_drafts(keep=session.session_id)
            if self._set_transcript is not None:
                self._set_transcript(lambda _t: entry.transcript)
            self._page = "chat"
            self._seed_composer("")
        except Exception as exc:  # noqa: BLE001 - keep existing sessions usable
            if session is not None:
                self._entries.pop(session.session_id, None)
                await self._close_quietly(session)
            if previous_active in self._entries:
                self._active_id = previous_active
            elif self._entries:
                self._active_id = next(iter(self._entries))
            else:
                self._active_id = ""
            message = f"Could not open session: {type(exc).__name__}: {exc}"
            if self._entries:
                self._event(self.active, add_note, message)
            else:
                self._startup_warnings.append(message)
        finally:
            if self._entries:
                self._refresh()
                await self._focus_composer()

    def switch_session(self, session_id: str) -> None:
        """Activate an existing conversation; running turns keep going."""
        if self._closing:
            return
        entry = self._entries.get(session_id)
        if entry is None or session_id == self._active_id:
            return
        previous = self._entries.get(self._active_id)
        if previous is not None and previous.draft and not previous.busy:
            self._entries.pop(self._active_id, None)
            self.page.run_task(self._close_quietly, previous.session)
        entry.unseen = False
        entry.last_active_at = time.time()
        self._active_id = session_id
        self._page = "chat"
        self._suggestions = None
        self._seed_composer("")
        if self._set_transcript is not None:
            self._set_transcript(lambda _t: entry.transcript)
        self._refresh()
        self.page.run_task(self._focus_composer)

    def request_close_session(self, session_id: str) -> None:
        if self._closing:
            return
        self.page.run_task(self._close_session, session_id)

    async def _close_session(self, session_id: str) -> None:
        entry = self._entries.get(session_id)
        if entry is None:
            return
        await self._remove_session_entry(session_id, entry)

    async def _remove_session_entry(
        self,
        session_id: str,
        entry: _SessionEntry,
    ) -> None:
        """Remove one session entry, its record, and update the active tab."""
        workspace = Path(str(entry.session.snapshot()["workspace"]))
        was_active = session_id == self._active_id
        # Keep one conversation alive: open its replacement before dropping the
        # last entry, so host state always has an active session.
        if was_active and len(self._entries) == 1:
            await self._open_session(workspace)
            if len(self._entries) == 1:
                # The replacement failed; keep this session rather than
                # leaving the host without an active conversation.
                return
        entry.closing = True
        try:
            await entry.session.close()
        except Exception as exc:  # noqa: BLE001 - continue removing entry
            self._note_active_failure("Session close failed", exc)
        del self._entries[session_id]
        # Select the surviving tab before writing the index so active_id never
        # points at the session being deleted.
        if was_active and self._entries:
            self._active_id = next(reversed(self._entries))
        if self._persist and entry.persisted:
            try:
                self.engine.delete_session(session_id)
            except Exception as exc:  # noqa: BLE001 - record is orphaned
                self._note_active_failure("Could not delete session", exc)
        if was_active and self._entries:
            target = self.active
            if self._set_transcript is not None:
                self._set_transcript(lambda _t: target.transcript)
            self._seed_composer("")
        self._refresh()

    def set_agent(self, name: str) -> None:
        if self.active.busy or self._closing:
            return
        view = self.session.snapshot()
        if name not in view["agent_names"]:  # type: ignore[operator]
            return
        self.session.switch_agent(name)
        self._save_entry(self.active)
        self._refresh()

    def set_reasoning_effort(self, effort: str) -> None:
        if self.active.busy or self._closing:
            return
        try:
            self.session.set_reasoning_effort(effort)
        except ValueError:
            return
        self._save_entry(self.active)
        self._refresh()

    def set_web_search(self, enabled: bool) -> None:
        if self.active.busy or self._closing:
            return
        try:
            self.session.set_web_search_enabled(bool(enabled))
        except ValueError:
            return
        self._save_entry(self.active)
        self._refresh()

    def set_session_connection(self, name: str) -> None:
        """Switch the active conversation to one saved connection."""
        if self.active.busy or self._closing:
            return
        if name == str(self.session.snapshot()["connection_name"]):
            # Already using this endpoint; keep the session following the
            # default rather than pinning it for no visible change.
            return
        try:
            self.session.set_connection(name)
        except (RuntimeError, ValueError) as exc:
            self._event(
                self.active,
                add_note,
                f"Could not switch connection: {exc}",
            )
            return
        self._save_entry(self.active)
        self._refresh()

    @property
    def browser_context(self) -> object | None:
        """Live Playwright ``BrowserContext`` for future AI browser control."""
        return self.browser.context

    @property
    def browser_page(self) -> object | None:
        """Active Playwright ``Page`` for future AI browser control."""
        return self.browser.active_page

    def _on_browser_change(self, snapshot: BrowserSnapshot) -> None:
        self._push(browser=snapshot)

    def open_browser(self) -> None:
        """Switch the main pane to the managed Chromium browser workbench."""
        if self._closing:
            return
        if self._suggestions is not None:
            self._suggestions = None
            self._render_dropdown()
        self._page = "browser"
        snap = self.browser.refresh_status()
        self._push(page="browser", browser=snap)

    def open_browser_profile_folder(self) -> None:
        """Open the managed Chromium profile directory in the OS file manager."""
        self._open_folder(self.browser.profile_dir, ignore_errors=True)

    def open_browser_binaries_folder(self) -> None:
        """Open the managed Chromium binaries directory in the OS file manager."""
        self._open_folder(self.browser.browsers_dir, ignore_errors=True)

    def open_settings(self) -> None:
        if self._closing:
            return
        self._page = "settings"
        self._push(page="settings")

    def close_page(self) -> None:
        if self._page == "chat":
            return
        self._page = "chat"
        self._refresh()
        if self._entries and self._set_transcript is not None:
            target = self.active
            self._set_transcript(lambda _t: target.transcript)
        if not self.configured:
            return
        self.page.run_task(self._focus_composer)

    def fill_composer(self, prompt: str) -> None:
        if self._page != "chat":
            self.close_page()
        # Remount the input with the prompt as its seed; autofocus focuses it.
        self._seed_composer(prompt)

    def insert_mention(self) -> None:
        """Append @ and open the file completion list from the mention button."""
        if self._closing or self.active.busy or not self.configured:
            return
        text = self._composer_text
        mention = f"{text} @" if text and not text[-1].isspace() else f"{text}@"
        # fill_composer remounts the input with the caret at the end, then the
        # normal completion path lists workspace files for the trailing "@".
        self.fill_composer(mention)
        self.on_composer_change(mention)

    def insert_command(self) -> None:
        """Insert a leading / and open the slash-command completion list."""
        if self._closing or self.active.busy or not self.configured:
            return
        text = self._composer_text
        # Slash commands occupy the whole message, so the slash leads the text.
        if text.lstrip().startswith("/"):
            command = text
        elif text.strip():
            command = f"/{text.lstrip()}"
        else:
            command = "/"
        self.fill_composer(command)
        self.on_composer_change(command)

    def on_composer_change(self, text: str) -> None:
        """Detect a trailing /command or @file token and push autocomplete.

        Reads the live text only; the input stays uncontrolled (value prop is
        the seed), so IME composition is never disturbed. Suggestions render as
        a separate list, not by patching the field.
        """
        self._composer_text = text
        self._suggestions = self._compute_suggestions(text)
        self._highlight = 0
        self._render_dropdown()

    def _compute_suggestions(self, text: str) -> Suggestions | None:
        if not text or text[-1].isspace():
            return None
        token = text.rsplit(maxsplit=1)[-1]
        if token.startswith("/") and text.strip() == token:
            # Commands complete one path segment at a time. Selecting a group
            # inserts its trailing slash and reopens this menu for its children.
            infos = (*self.session.commands(), *_HOST_COMMANDS)
            *parents, query = token[1:].split("/")
            for parent in parents:
                group = next(
                    (
                        info
                        for info in infos
                        if info["name"] == parent and not info["executable"]
                    ),
                    None,
                )
                if group is None:
                    return None
                infos = group["children"]  # type: ignore[assignment]
            needle = query.lower()
            items = [
                Suggestion(
                    f"/{info['path']}{'' if info['executable'] else '/'}  ·  "
                    f"{info['description']}",
                    str(info["path"]),
                    bool(info["executable"]),
                )
                for info in infos
                if needle in str(info["name"]).lower()
                and (info["executable"] or info["children"])
            ]
            return Suggestions("command", token, tuple(items)) if items else None
        if token.startswith("@"):
            items = tuple(
                Suggestion(path, path)
                for path in self.session.suggest_files(token[1:])
            )[:8]
            return Suggestions("file", token, items) if items else None
        return None

    def pick_suggestion(self, value: str) -> None:
        """Complete a leaf, or enter a command group and show its children."""
        if self._closing or self._suggestions is None:
            return
        suggestions = self._suggestions
        item = next((item for item in suggestions.items if item.value == value), None)
        if item is None:
            return
        current = self._composer_text
        token = suggestions.token
        head = (
            current[: len(current) - len(token)]
            if current.endswith(token)
            else current
        )
        if suggestions.mode == "command":
            completed = f"{head}/{item.value}"
            if not item.executable:
                completed += "/"
        else:
            completed = f"{head}@{item.value} "
        self._suggestions = None
        self._render_dropdown()
        self.fill_composer(completed)
        if suggestions.mode == "command" and not item.executable:
            self.on_composer_change(completed)

    def toggle_sidebar(self) -> None:
        """Collapse or expand the navigation sidebar."""
        if self._closing:
            return
        self._sidebar_open = not self._sidebar_open
        self._push(sidebar_open=self._sidebar_open)
        if self._suggestions is not None and self._suggestions.items:
            self._render_dropdown()

    def _on_keyboard(self, e: KeyboardEvent) -> None:
        """Global shortcuts plus autocomplete highlight movement."""
        command = getattr(e, "meta", False) or getattr(e, "ctrl", False)
        if command and e.key.lower() == "b":
            self.toggle_sidebar()
            return
        if command and e.key.lower() == "n":
            self.page.run_task(self.new_chat)
            return
        if command and e.key.lower() == "o":
            self.page.run_task(self.pick_workspace)
            return
        if command and e.key.isdigit() and e.key != "0":
            ids = [
                sid
                for sid, item in self._entries.items()
                if not item.draft
            ]
            index = int(e.key) - 1
            if 0 <= index < len(ids):
                self.switch_session(ids[index])
            return
        if self._suggestions is None or not self._suggestions.items:
            return
        key = e.key.lower().replace(" ", "")
        count = len(self._suggestions.items)
        if key in ("arrowdown", "down"):
            self._highlight = (self._highlight + 1) % count
        elif key in ("arrowup", "up"):
            self._highlight = (self._highlight - 1) % count
        else:
            return
        self._render_dropdown()

    def _render_dropdown(self) -> None:
        """Show/hide the autocomplete as a page overlay, imperatively.

        The dropdown lives in ``page.overlay``, NOT in the composer's render
        tree, so showing it never re-renders (and thus never remounts or resets)
        the IME-sensitive TextField. Only page-level overlay + update here.
        """
        overlay = self.page.overlay
        if self._dropdown is not None:
            if self._dropdown in overlay:
                overlay.remove(self._dropdown)
            self._dropdown = None
        suggestions = self._suggestions
        if suggestions is not None and suggestions.items:
            self._dropdown = build_autocomplete_dropdown(
                self._palette(),
                suggestions=suggestions,
                highlight=self._highlight,
                page_width=float(getattr(self.page, "width", 0) or 0),
                sidebar_open=self._sidebar_open,
                composer_text=self._composer_text,
                on_pick=self.pick_suggestion,
            )
            overlay.append(self._dropdown)
        self.page.update()

    def _seed_composer(self, text: str) -> None:
        if self._set_seed is not None:
            self._set_seed(lambda s: (s[0] + 1, text))
        # A programmatic clear/fill remounts the field, so it never fires
        # on_change — dismiss the autocomplete explicitly here (send, fill,
        # pick all route through this).
        self._composer_text = text
        if self._suggestions is not None:
            self._suggestions = None
            self._render_dropdown()

    # -- approval dialog (page-level overlay, stays imperative) ----------

    async def confirm_tool(
        self,
        entry: _SessionEntry,
        name: str,
        args: dict[str, object],
    ) -> str:
        """Ask the user to approve a tool call (deny, allow_once, or allow_session)."""
        previous_phase = entry.activity_phase
        self._update_activity(
            entry,
            phase=f"{name} requires confirmation",
            waiting=True,
        )
        palette = self._palette()
        loop = asyncio.get_running_loop()
        decision: asyncio.Future[str] = loop.create_future()

        closed = False

        def close_dialog() -> None:
            nonlocal closed
            if not closed:
                closed = True
                self.page.pop_dialog()

        def resolve(choice: str) -> None:
            if decision.done():
                return
            decision.set_result(choice)
            close_dialog()

        view = entry.session.snapshot()
        dialog = build_approval_dialog(
            palette,
            name=name,
            args=args,
            workspace=Path(str(view["workspace"])),
            on_decision=resolve,
        )
        self.page.show_dialog(dialog)
        try:
            return await decision
        finally:
            # Stop (or a shutdown) cancels this await. Without closing here the
            # modal dialog would stay on screen and block the whole window.
            close_dialog()
            self._update_activity(
                entry,
                phase=previous_phase,
                waiting=False,
            )

    async def ask_user(
        self,
        entry: _SessionEntry,
        request: dict[str, object],
    ) -> dict[str, object]:
        """Show the ask_user modal and wait for the user's answer."""
        previous_phase = entry.activity_phase
        self._update_activity(
            entry,
            phase="Waiting for your answer",
            waiting=True,
        )
        palette = self._palette()
        loop = asyncio.get_running_loop()
        response: asyncio.Future[dict[str, object]] = loop.create_future()

        closed = False

        def close_dialog() -> None:
            nonlocal closed
            if not closed:
                closed = True
                self.page.pop_dialog()

        def resolve(result: dict[str, object]) -> None:
            if response.done():
                return
            response.set_result(result)
            close_dialog()

        raw_options = request.get("options")
        options: list[dict[str, str]] = []
        if isinstance(raw_options, list):
            for item in raw_options:
                if not isinstance(item, Mapping):
                    continue
                label = str(item.get("label") or "").strip()
                if label:
                    options.append(
                        {
                            "label": label,
                            "detail": str(item.get("detail") or "").strip(),
                        }
                    )
        raw_free_text = request.get("allow_free_text")
        allow_free_text = (
            raw_free_text if isinstance(raw_free_text, bool) else True
        )
        dialog = build_ask_user_dialog(
            palette,
            question=str(request.get("question") or ""),
            options=options,
            allow_free_text=allow_free_text,
            default_if_no_answer=str(
                request.get("default_if_no_answer") or ""
            ),
            on_answer=resolve,
        )
        self.page.show_dialog(dialog)
        try:
            return await response
        finally:
            # Stop (or a shutdown/timeout) cancels this await. Without closing
            # here the modal dialog would stay on screen and block the window.
            close_dialog()
            self._update_activity(
                entry,
                phase=previous_phase,
                waiting=False,
            )

    # -- settings callbacks ---------------------------------------------

    def save_appearance(self, desktop: DesktopConfig) -> None:
        self.save_chat_options(desktop)
        self._apply_theme_properties()
        self.page.update()

    def save_chat_options(self, desktop: DesktopConfig) -> None:
        self.desktop_config = desktop
        save_desktop_config(self.desktop_path, desktop)
        if self._set_desktop is not None:
            self._set_desktop(desktop)

    def _update_core(self, **changes: object) -> None:
        """Persist selected core config fields; Engine pushes them to live sessions."""
        self.engine.update_runtime_config(**changes)  # type: ignore[arg-type]
        if self._set_core is not None:
            self._set_core(self.engine.config)

    def save_context(self, changes: Mapping[str, object]) -> None:
        self._update_core(
            context_window=changes["context_window"],
            compact_at_percent=changes["compact_at_percent"],
        )
        self._refresh()

    def _run_settings_action(
        self,
        action: Callable[[], object],
        *,
        success: str,
        closed_message: str = "Settings are not available",
        failure_prefix: str = "",
        returns_warnings: bool = False,
    ) -> tuple[str, bool]:
        """Run one synchronous Engine settings mutation and refresh the UI."""
        if self._closing:
            return (closed_message, True)
        try:
            result = action()
        except Exception as exc:  # noqa: BLE001 - surface validation/save errors
            msg = f"{failure_prefix}: {exc}" if failure_prefix else str(exc)
            return (msg, True)
        self._refresh()
        if returns_warnings and isinstance(result, tuple) and result:
            return ("; ".join(str(item) for item in result), True)
        return (success, False)

    def save_connection(
        self,
        connection: Mapping[str, object],
        existing_name: str | None = None,
        set_default: bool = False,
    ) -> tuple[str, bool]:
        """Add or update one saved connection; returns a (message, error) status."""
        return self._run_settings_action(
            lambda: self.engine.save_connection(
                connection,
                existing_name=existing_name,
                set_default=set_default,
            ),
            success="Saved",
            failure_prefix="Save failed",
        )

    def delete_connection(self, connection_name: str) -> tuple[str, bool]:
        """Delete one saved connection; returns a (message, error) status."""
        return self._run_settings_action(
            lambda: self.engine.delete_connection(connection_name),
            success="Deleted",
            failure_prefix="Delete failed",
        )

    def set_default_connection(
        self, connection_name: str
    ) -> tuple[str, bool]:
        """Mark one saved connection as the default; returns a status tuple."""
        return self._run_settings_action(
            lambda: self.engine.set_default_connection(connection_name),
            success="Saved",
            failure_prefix="Update failed",
        )

    def _open_folder(self, folder: Path, *, ignore_errors: bool = False) -> None:
        # The directory may not exist before first use; create it so opening works.
        folder.mkdir(parents=True, exist_ok=True)
        try:
            _open_directory(folder)
        except Exception:  # noqa: BLE001 - best-effort OS launcher
            if not ignore_errors:
                raise

    def open_config_folder(self) -> None:
        """Open the folder holding config.json and desktop.json."""
        self._open_folder(self.engine.config_dir)

    def open_skills_folder(self) -> None:
        """Open the user skills folder (~/.on-harness/skills)."""
        self._open_folder(self.engine.skills_dir)

    # -- MCP settings callbacks ------------------------------------------

    async def _run_mcp_action(
        self,
        action: Callable[[], Awaitable[tuple[str, ...]]],
        success_text: str,
    ) -> tuple[str, bool]:
        if self._closing:
            return ("MCP is not available", True)
        try:
            warnings = await action()
        except Exception as exc:  # noqa: BLE001 - surface config/save errors
            return (f"Could not update MCP servers: {exc}", True)
        self._refresh()
        if warnings:
            return ("; ".join(warnings), True)
        return (success_text, False)

    async def save_mcp_server(
        self,
        server: Mapping[str, object],
        existing_name: str | None = None,
    ) -> tuple[str, bool]:
        return await self._run_mcp_action(
            lambda: self.engine.save_mcp_server(
                server, existing_name=existing_name
            ),
            "Saved and connected",
        )

    async def set_mcp_server_enabled(
        self, server_name: str, enabled: bool
    ) -> tuple[str, bool]:
        return await self._run_mcp_action(
            lambda: self.engine.set_mcp_server_enabled(server_name, enabled),
            "Saved and connected",
        )

    async def delete_mcp_server(self, server_name: str) -> tuple[str, bool]:
        return await self._run_mcp_action(
            lambda: self.engine.delete_mcp_server(server_name),
            "Saved and connected",
        )

    async def reload_mcp(self) -> tuple[str, bool]:
        return await self._run_mcp_action(self.engine.reload_mcp, "Reloaded")

    # -- permissions settings callbacks ----------------------------------

    def save_permissions(
        self, shell_rules: Mapping[str, Sequence[str]]
    ) -> tuple[str, bool]:
        return self._run_settings_action(
            lambda: self.engine.save_permissions(shell_rules),
            success="Saved",
            closed_message="Permissions are not available",
        )

    def reset_permissions(self) -> tuple[str, bool]:
        return self._run_settings_action(
            self.engine.reset_permissions,
            success="Reset to defaults",
            closed_message="Permissions are not available",
        )

    def reload_permissions(self) -> tuple[str, bool]:
        return self._run_settings_action(
            self.engine.reload_permissions,
            success="Reloaded",
            closed_message="Permissions are not available",
            returns_warnings=True,
        )

    def preview_shell_permission(
        self,
        shell_command: str,
        shell_rules: Mapping[str, Sequence[str]] | None = None,
    ) -> dict[str, dict[str, str]]:
        return self.engine.preview_shell_permission(
            shell_command, shell_rules=shell_rules
        )

    def validate_shell_permission_rule(
        self, action: str, pattern: str
    ) -> dict[str, object]:
        return self.engine.validate_shell_permission_rule(action, pattern)

    # -- state -----------------------------------------------------------

    def _cancel_current(self) -> None:
        """Stop only the current turn; queued pending inputs stay queued."""
        entry = self.active
        entry.session.stop_current_turn()

    def _set_busy(
        self,
        entry: _SessionEntry,
        busy: bool,
        *,
        phase: str = "Thinking",
    ) -> None:
        entry.busy = busy
        entry.last_active_at = time.time()
        if busy:
            entry.unseen = False
            entry.activity_started = time.monotonic()
            entry.work_finished_seconds = None
            entry.activity_phase = phase
            entry.activity_waiting = False
            entry.activity_agents.clear()
            entry.activity_tool_calls = 0
            entry.activity_agent_calls = 0
            entry.activity_model_calls = 0
            entry.activity_stream_tool = ""
            entry.activity_stream_path = ""
            entry.activity_stream_chars = 0
            entry.activity_running_tools.clear()
            self._start_activity_ticker()
        else:
            if entry.activity_started is not None:
                entry.activity_last_seconds = max(
                    0, int(time.monotonic() - entry.activity_started)
                )
            entry.activity_started = None
            entry.work_finished_seconds = None
            entry.activity_waiting = False
            entry.activity_stream_tool = ""
            entry.activity_stream_path = ""
            entry.activity_stream_chars = 0
            entry.activity_running_tools.clear()
            # A turn finishing in the background is the signal the row needs.
            if entry.session.session_id != self._active_id:
                entry.unseen = True
            if not any(item.busy for item in self._entries.values()):
                self._stop_activity_ticker()
        self._refresh()

    def _start_activity_ticker(self) -> None:
        task = self._activity_ticker
        if task is None or task.done():
            self._activity_ticker = self.page.run_task(self._tick_activity)

    def _stop_activity_ticker(self) -> None:
        task = self._activity_ticker
        self._activity_ticker = None
        if task is not None and not task.done():
            task.cancel()

    async def _tick_activity(self) -> None:
        while not self._closing and any(
            entry.busy for entry in self._entries.values()
        ):
            await asyncio.sleep(1)
            if self._closing:
                return
            entry = self.active
            if entry.busy:
                self._push_live_progress(
                    activity=self._activity_snapshot(entry)
                )

    async def _focus_composer(self) -> None:
        """Best-effort focus; the client may already be gone."""
        if self._closing or self.composer_input is None:
            return
        try:
            await self.composer_input.focus()
        except Exception:  # noqa: BLE001 - focus is best-effort
            pass

    # -- shutdown --------------------------------------------------------

    def quit(self) -> None:
        if self._closing:
            return
        self._closing = True
        self.page.run_task(self._shutdown)

    def _on_window_event(self, event: ft.WindowEvent) -> None:
        if event.type == ft.WindowEventType.ENTER_FULL_SCREEN:
            self._fullscreen = True
            self._push(window_fullscreen=True)
            return
        if event.type == ft.WindowEventType.LEAVE_FULL_SCREEN:
            self._fullscreen = False
            self._push(window_fullscreen=False)
            return
        if event.type != ft.WindowEventType.CLOSE or self._closing:
            return
        self._closing = True
        self.page.run_task(self._shutdown)

    async def _shutdown(self) -> None:
        self._stop_activity_ticker()
        try:
            for entry in list(self._entries.values()):
                await self._cancel_task(entry)
            # Every turn's finally already saved its entry; save once more so
            # a cancellation that raced the save still leaves stable state.
            for entry in list(self._entries.values()):
                self._save_entry(entry)
        finally:
            # Always release browser, engine sessions, provider clients, and
            # MCP transports even if a cancellation/save step failed.
            try:
                await self.browser.close()
            except BaseException:  # noqa: BLE001 - best-effort cleanup
                pass
            try:
                await self.engine.shutdown()
            except BaseException:  # noqa: BLE001 - best-effort cleanup
                pass
            try:
                await self.page.window.destroy()
            except BaseException:  # noqa: BLE001 - the client may be gone
                pass
