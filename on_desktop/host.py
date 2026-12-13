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
from concurrent.futures import Future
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
from .formatting import format_workspace, title_from_text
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
    SessionTab,
    Suggestion,
    Suggestions,
    UiState,
)
from .ui.approval import approval_content, approval_title
from .ui.theme import (
    MONO_FONT,
    SIDEBAR_WIDTH,
    Palette,
    build_flet_theme,
    content_width_for,
    mono_style,
    normalize_accent,
    normalize_appearance,
    popover_shadow,
    resolve_palette,
)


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
    task: TaskFuture | None = None
    activity_started: float | None = None
    activity_last_seconds: int | None = None
    activity_phase: str = "Thinking"
    activity_waiting: bool = False
    activity_agents: set[str] = field(default_factory=set)
    activity_tool_calls: int = 0
    activity_agent_calls: int = 0
    activity_model_calls: int = 0
    # Avoid repeating the same storage failure on every save point.
    save_warning_shown: bool = False
    # Draft sessions stay memory-only and hidden from the sidebar until the
    # user sends a message; persisted tracks whether a record exists on disk.
    draft: bool = False
    persisted: bool = False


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
        if (
            entry.session.session_id == self._active_id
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
                extra={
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
        """Cancel and await an entry's active task before closing or saving."""
        task = entry.task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 - cancellation is expected
                pass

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
        """Derived from the live config, so it can never go stale."""
        return any(
            bool(item.get("has_api_key") and item.get("model"))
            for item in self.engine.connections()
        )

    def _palette(self) -> Palette:
        return resolve_palette(
            normalize_appearance(self.desktop_config.appearance),
            normalize_accent(self.desktop_config.accent),
            self.page.platform_brightness,
        )

    def _snapshot(self) -> UiState:
        entry = self.active
        view = entry.session.snapshot()
        workspace = Path(str(view["workspace"]))
        tabs: list[SessionTab] = []
        for item in self._entries.values():
            # Uncommitted blank drafts live in the main area only and do not
            # appear in the sidebar until the user sends a message.
            if item.draft:
                continue
            item_view = item.session.snapshot()
            item_workspace = Path(str(item_view["workspace"]))
            tabs.append(
                SessionTab(
                    id=item.session.session_id,
                    title=item.title or "New conversation",
                    workspace_name=item_workspace.name or str(item_workspace),
                    workspace_path=format_workspace(item_workspace),
                    active=item is entry,
                    busy=item.busy,
                    unseen=item.unseen,
                    last_active_at=item.last_active_at,
                )
            )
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
            sessions=tuple(tabs),
            shell_backend=str(view["shell_backend"]),
            skills=entry.session.skills(),
            user_skills_path=format_workspace(self.engine.skills_dir),
            config_dir=format_workspace(self.engine.config_dir),
            any_busy=any(item.busy for item in self._entries.values()),
            mcp_servers=self.engine.mcp_servers(),
            mcp_config_path=format_workspace(self.engine.mcp_path),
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
        """First-render follow-up: open settings or focus the composer."""
        if not self.configured:
            self.open_settings()
        else:
            self.page.run_task(self._focus_composer)

    def _push(self, **changes: object) -> None:
        if self._set_ui is not None:
            self._set_ui(lambda s: replace(s, **changes))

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
        return ActivitySnapshot(
            active=True,
            elapsed_seconds=elapsed,
            phase=entry.activity_phase,
            waiting=entry.activity_waiting,
            agents_running=len(entry.activity_agents),
            tool_calls=entry.activity_tool_calls,
            agent_calls=entry.activity_agent_calls,
            model_calls=entry.activity_model_calls,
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
            self._push(activity=self._activity_snapshot(entry))

    def _text(self, entry: _SessionEntry, kind: str, delta: str) -> None:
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
            on_content=lambda text: self._text(entry, "answer", text),
            on_thinking=(
                lambda text: self._text(entry, "thinking", text)
                if self.desktop_config.show_thinking
                else None
            ),
            on_tool=lambda name, args, call_id: self._on_tool(
                entry, name, args, call_id
            ),
            on_confirm=lambda name, args: self.confirm_tool(entry, name, args),
            on_tool_result=lambda name, output, call_id: self._on_tool_result(
                entry, name, output, call_id
            ),
            on_note=lambda text: self._event(entry, add_note, text),
            on_usage=lambda: self._on_usage(entry),
        )

    def _on_usage(self, entry: _SessionEntry) -> None:
        if entry.activity_started is not None:
            entry.activity_model_calls += 1
        if entry.session.session_id == self._active_id:
            self._push(
                usage=entry.session.context_usage(),
                activity=self._activity_snapshot(entry),
            )

    async def _on_tool(
        self,
        entry: _SessionEntry,
        name: str,
        args: dict[str, object],
        tool_call_id: str | None,
    ) -> None:
        self._event(entry, add_tool, name, args, tool_call_id or "")
        if entry.activity_started is not None:
            entry.activity_tool_calls += 1
            if name == "subagent":
                entry.activity_agent_calls += 1
                entry.activity_agents.add(tool_call_id or name)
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
        if name == "subagent":
            entry.activity_agents.discard(tool_call_id or name)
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

        self._startup_warnings.extend(await self.engine.open())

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
        if self._startup_warnings:
            self._event(self.active, add_note, "\n".join(self._startup_warnings))
            self._startup_warnings.clear()

        self._picker = ft.FilePicker()
        self.page.services.append(self._picker)
        self.snapshot = self._snapshot()

    def _configure_page(self) -> None:
        self.page.title = "On Harness"
        self._apply_theme_properties()
        self.page.padding = 0
        self.page.spacing = 0
        self.page.on_platform_brightness_change = self._on_brightness_change
        self.page.on_resize = self._on_resize

        window = self.page.window
        window.width = self.desktop_config.window_width
        window.height = self.desktop_config.window_height
        window.min_width = 1080
        window.min_height = 640
        window.prevent_close = True
        if sys.platform == "darwin":
            # Native macOS unified chrome: traffic lights sit directly inside
            # the sidebar/topbar drag band with no separate OS titlebar strip.
            window.title_bar_hidden = True
            window.title_bar_buttons_hidden = False
        window.on_event = self._on_window_event

    def _apply_theme_properties(self) -> None:
        palette = self._palette()
        mode = normalize_appearance(self.desktop_config.appearance)
        self.page.theme_mode = {
            "light": ft.ThemeMode.LIGHT,
            "dark": ft.ThemeMode.DARK,
        }.get(mode, ft.ThemeMode.SYSTEM)
        self.page.theme = build_flet_theme(palette)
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

    async def send_current(self) -> None:
        entry = self.active
        if entry.busy or self._closing:
            return
        # Autocomplete open: Enter completes the highlighted item instead of
        # sending; the next Enter then sends the completed input.
        if self._suggestions is not None and self._suggestions.items:
            self.pick_suggestion(
                self._suggestions.items[self._highlight].value
            )
            return
        if self._page != "chat":
            self.close_page()
        field = self.composer_input
        text = ((field.value if field is not None else "") or "").strip()
        if not text:
            return
        if not self.configured:
            self.open_settings()
            return

        session = entry.session
        self._seed_composer("")
        # Sending the first message promotes a blank draft into a real session
        # so it immediately appears in the sidebar and persists at turn end.
        entry.draft = False
        self._set_busy(entry, True)
        self._event(entry, add_user, text)
        if entry.title is None:
            entry.title = title_from_text(text)
        self._refresh()
        try:
            await session.submit(text)
        except asyncio.CancelledError:
            self._event(entry, add_note, "Task cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - keep the turn loop alive
            self._event(entry, add_note, f"{type(exc).__name__}: {exc}")
        finally:
            self._event(entry, end_turn)
            self._set_busy(entry, False)
            self._save_entry(entry)
            self._refresh()
            if entry.session.session_id == self._active_id:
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
            # nothing-to-compact) through on_note, so the UI only displays strings.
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
        await self._open_session(workspace)
        self.desktop_config = replace(
            self.desktop_config,
            workspace=str(workspace),
        )
        save_desktop_config(self.desktop_path, self.desktop_config)
        if self._set_desktop is not None:
            self._set_desktop(self.desktop_config)
        self._refresh()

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
        await self._cancel_task(entry)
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
        try:
            await entry.session.close()
        except Exception as exc:  # noqa: BLE001 - already removed from the UI
            self._note_active_failure("Session close failed", exc)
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

    async def install_browser(self) -> None:
        await self.browser.install_chromium()

    async def cancel_browser_install(self) -> None:
        await self.browser.cancel_install()

    async def launch_browser(self, url: str | None = None) -> None:
        await self.browser.launch(url)

    async def navigate_browser(self, url: str) -> None:
        await self.browser.navigate(url)

    async def browser_back(self) -> None:
        await self.browser.go_back()

    async def browser_forward(self) -> None:
        await self.browser.go_forward()

    async def browser_reload(self) -> None:
        await self.browser.reload()

    async def browser_home(self) -> None:
        await self.browser.navigate("")

    async def browser_new_tab(self) -> None:
        await self.browser.new_tab()

    async def browser_activate_tab(self, index: int) -> None:
        await self.browser.activate_tab(index)

    async def browser_close_tab(self, index: int) -> None:
        await self.browser.close_tab(index)

    async def browser_focus(self) -> None:
        await self.browser.focus_window()

    async def close_browser(self) -> None:
        await self.browser.close_browser()

    async def clear_browser_data(self) -> None:
        await self.browser.clear_data()

    def dismiss_browser_message(self) -> None:
        self.browser.clear_messages()

    def open_browser_profile_folder(self) -> None:
        """Open the managed Chromium profile directory in the OS file manager."""
        self.browser.profile_dir.mkdir(parents=True, exist_ok=True)
        try:
            _open_directory(self.browser.profile_dir)
        except Exception:  # noqa: BLE001 - best-effort OS launcher
            pass

    def open_browser_binaries_folder(self) -> None:
        """Open the managed Chromium binaries directory in the OS file manager."""
        self.browser.browsers_dir.mkdir(parents=True, exist_ok=True)
        try:
            _open_directory(self.browser.browsers_dir)
        except Exception:  # noqa: BLE001 - best-effort OS launcher
            pass

    def open_settings(self) -> None:
        if self._closing or any(entry.busy for entry in self._entries.values()):
            return
        self._page = "settings"
        self._push(
            page="settings",
            shell_backend=str(self.session.snapshot()["shell_backend"]),
        )

    def close_page(self) -> None:
        if self._page == "chat":
            return
        self._page = "chat"
        self._push(page="chat")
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
            infos = self.session.commands()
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
                    f"{info['summary']}",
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
        if self.active.busy or self._closing or self._suggestions is None:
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
            palette = self._palette()
            # Sit directly above the composer inside the framed canvas pane.
            page_width = float(getattr(self.page, "width", 0) or 0)
            sidebar_w = SIDEBAR_WIDTH if self._sidebar_open else 0
            left_frame = 0 if self._sidebar_open else 8
            right_frame = 8
            if page_width > sidebar_w + left_frame + right_frame:
                main_width = page_width - sidebar_w - left_frame - right_frame
                column = content_width_for(
                    page_width, sidebar_open=self._sidebar_open
                )
                side = max(24.0, (main_width - column) / 2)
                left = sidebar_w + left_frame + side
                right = right_frame + side
            else:
                left = sidebar_w + left_frame + 24
                right = right_frame + 24
            lines = min(8, max(1, self._composer_text.count("\n") + 1))
            bottom = 152 + (lines - 1) * 21
            is_command = suggestions.mode == "command"
            mode_icon = (
                ft.Icons.TERMINAL_ROUNDED
                if is_command
                else ft.Icons.INSERT_DRIVE_FILE_OUTLINED
            )
            header = ft.Container(
                content=ft.Row(
                    [
                        ft.Text(
                            "COMMANDS" if is_command else "WORKSPACE FILES",
                            size=9.5,
                            weight=ft.FontWeight.W_600,
                            color=palette.text_tertiary,
                            style=ft.TextStyle(letter_spacing=1.0),
                            expand=True,
                        ),
                        ft.Text(
                            "↑↓ navigate · ↵ select",
                            size=9.5,
                            font_family=MONO_FONT,
                            style=mono_style(
                                palette, size=9.5, color=palette.text_tertiary
                            ),
                        ),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding.only(left=10, right=10, top=6, bottom=6),
                border=ft.Border.only(
                    bottom=ft.BorderSide(1, palette.border)
                ),
            )
            rows = []
            for index, item in enumerate(suggestions.items):
                selected = index == self._highlight
                if is_command and "  ·  " in item.label:
                    cmd_part, desc_part = item.label.split("  ·  ", 1)
                    label_controls: list[ft.Control] = [
                        ft.Text(
                            cmd_part,
                            size=12,
                            font_family=MONO_FONT,
                            style=mono_style(
                                palette,
                                size=12,
                                weight=ft.FontWeight.W_600,
                                color=(
                                    palette.accent
                                    if selected
                                    else palette.text
                                ),
                            ),
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        ft.Text(
                            desc_part,
                            size=11.5,
                            color=palette.text_tertiary,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                            expand=True,
                        ),
                    ]
                else:
                    label_controls = [
                        ft.Text(
                            item.label,
                            size=12,
                            font_family=MONO_FONT,
                            style=mono_style(
                                palette,
                                size=12,
                                weight=(
                                    ft.FontWeight.W_600
                                    if selected
                                    else ft.FontWeight.W_400
                                ),
                                color=(
                                    palette.text
                                    if selected
                                    else palette.text_secondary
                                ),
                            ),
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                            expand=True,
                        )
                    ]
                rows.append(
                    ft.Container(
                        content=ft.Row(
                            [
                                ft.Container(
                                    width=2.5,
                                    height=14,
                                    border_radius=2,
                                    bgcolor=(
                                        palette.accent
                                        if selected
                                        else "transparent"
                                    ),
                                ),
                                ft.Icon(
                                    mode_icon,
                                    size=14,
                                    color=(
                                        palette.accent
                                        if selected
                                        else palette.text_tertiary
                                    ),
                                ),
                                *label_controls,
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        padding=ft.Padding.only(
                            left=6, right=10, top=7, bottom=7
                        ),
                        border_radius=7,
                        ink=True,
                        bgcolor=(palette.accent_soft if selected else None),
                        on_click=lambda _e, v=item.value: self.pick_suggestion(v),
                    )
                )
            self._dropdown = ft.Container(
                content=ft.Column(
                    [
                        header,
                        ft.Container(
                            content=ft.Column(
                                rows,
                                spacing=2,
                                tight=True,
                                scroll=ft.ScrollMode.AUTO,
                                # Grow with content, cap so a long list scrolls
                                # instead of overflowing the window.
                                height=min(len(rows) * 35 + 4, 320),
                            ),
                            padding=ft.Padding.all(5),
                        ),
                    ],
                    spacing=0,
                    tight=True,
                ),
                left=left,
                right=right,
                bottom=bottom,
                bgcolor=palette.surface_raised
                if palette.is_dark
                else palette.surface,
                border=ft.Border.all(1, palette.border_strong),
                border_radius=10,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                shadow=popover_shadow(palette),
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
    ) -> bool:
        """Ask the user to approve a mutating tool call."""
        previous_phase = entry.activity_phase
        self._update_activity(
            entry,
            phase=f"{name} requires confirmation",
            waiting=True,
        )
        palette = self._palette()
        loop = asyncio.get_running_loop()
        decision: asyncio.Future[bool] = loop.create_future()

        closed = False

        def close_dialog() -> None:
            nonlocal closed
            if not closed:
                closed = True
                self.page.pop_dialog()

        def resolve(allowed: bool) -> None:
            if decision.done():
                return
            decision.set_result(allowed)
            close_dialog()

        view = entry.session.snapshot()
        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=palette.surface,
            elevation=4,
            shape=ft.RoundedRectangleBorder(
                radius=14, side=ft.BorderSide(1, palette.border_strong)
            ),
            title_padding=ft.Padding.only(left=22, right=22, top=20, bottom=8),
            content_padding=ft.Padding.symmetric(horizontal=22, vertical=8),
            actions_padding=ft.Padding.only(
                left=22, right=22, top=14, bottom=18
            ),
            title=ft.Text(
                approval_title(name),
                color=palette.text,
                size=17,
                weight=ft.FontWeight.W_700,
                style=ft.TextStyle(letter_spacing=-0.3),
            ),
            content=approval_content(
                palette,
                name,
                args,
                Path(str(view["workspace"])),
                str(view["shell_backend"]),
            ),
            actions=[
                ft.OutlinedButton(
                    "Deny",
                    style=ft.ButtonStyle(
                        color=palette.text_secondary,
                        bgcolor=palette.code_bg,
                        side=ft.BorderSide(1, palette.border_strong),
                        shape=ft.RoundedRectangleBorder(radius=9),
                        padding=ft.Padding.symmetric(
                            horizontal=18, vertical=11
                        ),
                        text_style=ft.TextStyle(
                            size=12.5, weight=ft.FontWeight.W_500
                        ),
                    ),
                    on_click=lambda _e: resolve(False),
                ),
                ft.FilledButton(
                    "Allow once",
                    bgcolor=palette.accent,
                    color=palette.accent_text,
                    style=ft.ButtonStyle(
                        elevation=0,
                        shape=ft.RoundedRectangleBorder(radius=9),
                        padding=ft.Padding.symmetric(
                            horizontal=20, vertical=11
                        ),
                        text_style=ft.TextStyle(
                            size=12.5, weight=ft.FontWeight.W_600
                        ),
                    ),
                    on_click=lambda _e: resolve(True),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
            on_dismiss=lambda _e: resolve(False),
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

    # -- settings callbacks ---------------------------------------------

    def save_appearance(self, desktop: DesktopConfig) -> None:
        self.desktop_config = desktop
        save_desktop_config(self.desktop_path, desktop)
        if self._set_desktop is not None:
            self._set_desktop(desktop)
        self._apply_theme_properties()
        self.page.update()

    def save_chat_options(self, desktop: DesktopConfig) -> None:
        self.desktop_config = desktop
        save_desktop_config(self.desktop_path, desktop)
        if self._set_desktop is not None:
            self._set_desktop(desktop)

    def _update_core(self, **changes: object) -> None:
        """Persist selected core config fields; Engine pushes them to live sessions."""
        updated = self.engine.update_config(**changes)  # type: ignore[arg-type]
        if self._set_core is not None:
            self._set_core(updated)

    def save_context(self, changes: Mapping[str, object]) -> None:
        self._update_core(
            context_window=changes["context_window"],
            compact_at_percent=changes["compact_at_percent"],
        )
        self._refresh()

    def _run_connection_action(
        self,
        action: Callable[[], object],
        *,
        success: str,
        failure: str,
    ) -> tuple[str, bool]:
        """Run one synchronous Engine connection mutation and refresh the UI."""
        if self._closing:
            return ("Settings are not available", True)
        try:
            action()
        except Exception as exc:  # noqa: BLE001 - surface validation/save errors
            return (f"{failure}: {exc}", True)
        self._refresh()
        return (success, False)

    def save_connection(
        self,
        spec: Mapping[str, object],
        previous_name: str | None = None,
        set_default: bool = False,
    ) -> tuple[str, bool]:
        """Add or update one saved connection; returns a (message, error) status."""
        return self._run_connection_action(
            lambda: self.engine.save_connection(
                spec,
                previous_name=previous_name,
                set_default=set_default,
            ),
            success="Saved",
            failure="Save failed",
        )

    def delete_connection(self, name: str) -> tuple[str, bool]:
        """Delete one saved connection; returns a (message, error) status."""
        return self._run_connection_action(
            lambda: self.engine.delete_connection(name),
            success="Deleted",
            failure="Delete failed",
        )

    def set_default_connection(self, name: str) -> tuple[str, bool]:
        """Mark one saved connection as the default; returns a status tuple."""
        return self._run_connection_action(
            lambda: self.engine.set_default_connection(name),
            success="Saved",
            failure="Update failed",
        )

    def save_shell(self, shell_backend_mode: str) -> str:
        """Persist sandbox mode, apply it to the live session, return the backend."""
        self._update_core(shell_backend_mode=shell_backend_mode)
        self._refresh()
        return str(self.session.snapshot()["shell_backend"])

    def open_config_folder(self) -> None:
        """Open the folder holding config.json and desktop.json."""
        folder = self.engine.config_dir
        # The files appear only after the first save; opening the folder should
        # still work before that.
        folder.mkdir(parents=True, exist_ok=True)
        _open_directory(folder)

    # -- MCP settings callbacks ------------------------------------------

    async def _run_mcp_action(
        self,
        action: Callable[[], Awaitable[tuple[str, ...]]],
        success_text: str,
    ) -> tuple[str, bool]:
        if self._closing:
            return ("MCP is not available", True)
        if any(item.busy for item in self._entries.values()):
            return ("Stop active conversations before changing MCP servers", True)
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
        spec: Mapping[str, object],
        previous_name: str | None = None,
    ) -> tuple[str, bool]:
        return await self._run_mcp_action(
            lambda: self.engine.save_mcp_server(spec, previous_name=previous_name),
            "Saved and connected",
        )

    async def toggle_mcp_server(
        self, name: str, enabled: bool
    ) -> tuple[str, bool]:
        return await self._run_mcp_action(
            lambda: self.engine.toggle_mcp_server(name, enabled),
            "Saved and connected",
        )

    async def delete_mcp_server(self, name: str) -> tuple[str, bool]:
        return await self._run_mcp_action(
            lambda: self.engine.delete_mcp_server(name),
            "Saved and connected",
        )

    async def reload_mcp(self) -> tuple[str, bool]:
        return await self._run_mcp_action(self.engine.reload_mcp, "Reloaded")

    # -- state -----------------------------------------------------------

    def _launch(self, handler: Callable[[], Awaitable[None]]) -> None:
        entry = self.active
        if self._closing or entry.busy or entry.task is not None:
            return
        task = self.page.run_task(handler)
        entry.task = task

        def clear(done: Future[None]) -> None:
            if entry.task is done:
                entry.task = None

        task.add_done_callback(clear)

    def _cancel_current(self) -> None:
        task = self.active.task
        if task is not None and not task.done():
            task.cancel()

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
            entry.activity_phase = phase
            entry.activity_waiting = False
            entry.activity_agents.clear()
            entry.activity_tool_calls = 0
            entry.activity_agent_calls = 0
            entry.activity_model_calls = 0
            self._start_activity_ticker()
        else:
            if entry.activity_started is not None:
                entry.activity_last_seconds = max(
                    0, int(time.monotonic() - entry.activity_started)
                )
            entry.activity_started = None
            entry.activity_waiting = False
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
                self._push(activity=self._activity_snapshot(entry))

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
        for entry in list(self._entries.values()):
            await self._cancel_task(entry)
        # Every turn's finally already saved its entry; save once more so a
        # cancellation that raced the save still leaves stable state.
        for entry in list(self._entries.values()):
            self._save_entry(entry)
        try:
            try:
                await self.browser.close()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                pass
            try:
                await self.engine.close()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                pass
        finally:
            try:
                await self.page.window.destroy()
            except Exception:  # noqa: BLE001 - the client may already be gone
                pass
