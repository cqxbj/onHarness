"""Public core coordinator (``Engine``) and per-conversation handle (``Session``).

``Engine`` is the single application-level coordinator over ``on_core._internal``;
``Session`` is the handle for one active conversation.

Design rules for this boundary:
- Frontends depend on only two classes: ``Engine`` and ``Session``.
- All data crossing the boundary (config, info, snapshots, usage, skills,
  commands, MCP servers) is plain Python built-in data (``dict`` / ``tuple`` /
  primitives).
- Every public method documents its exact input shape and return format.
- ``Engine`` and ``Session`` enforce their own lifecycle, concurrency (busy), and
  crash-safe persistence invariants rather than relying on frontends to uphold
  them.
"""

from __future__ import annotations

import weakref
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Literal

from . import version as _version
from ._internal import config as _config
from ._internal import context as _context
from ._internal import factory as _factory
from ._internal import mcp as _mcp
from ._internal import store as _store
from ._internal.callbacks import UIBridge as _UIBridge
from ._internal.input import CommandInfo as _CommandInfo
from ._internal.session import SessionRuntime as _SessionRuntime
from ._internal.session import archive as _archive

__all__ = ["Engine", "Session"]


class _UnsetType:
    """Sentinel distinguishing an omitted keyword argument from ``None``."""


_UNSET = _UnsetType()


class Engine:
    """Single application-level coordinator over ``on_core._internal``.

    Owns configuration, user paths, session creation/persistence, and MCP
    lifecycle. Every frontend creates one ``Engine`` instance at startup, awaits
    :meth:`open` (or uses ``async with Engine(...) as engine:``), and awaits
    :meth:`close` on exit (which automatically closes any remaining active
    sessions before shutting down shared services).
    """

    def __init__(self, root: Path | None = None) -> None:
        """Initialize the engine.

        Args:
            root: Optional data directory holding ``config.json``, ``mcp.json``,
                ``sessions/``, and ``skills/``. Defaults to the platform user
                config directory (``~/.config/on-harness``).
        """
        if root is not None:
            base = Path(root).expanduser()
            self._config_path = base / "config.json"
            self._mcp_path = base / "mcp.json"
            self._sessions_dir = base / "sessions"
            self._skills_dir = base / "skills"
        else:
            self._config_path = _config.user_config_path()
            self._mcp_path = _config.user_mcp_path()
            self._sessions_dir = _config.user_sessions_dir()
            self._skills_dir = _config.user_skills_dir()

        self._config = _config.load_core_config(self._config_path)
        self._store = _store.SessionStore(self._sessions_dir)
        self._mcp = _mcp.McpManager(self._mcp_path)
        self._sessions: weakref.WeakSet[Session] = weakref.WeakSet()
        self._closed = False

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("Engine is closed")

    def _require_idle(self, action: str) -> None:
        if any(session.busy for session in list(self._sessions)):
            raise RuntimeError(
                f"Cannot {action} while a conversation is running"
            )

    # -- lifecycle -------------------------------------------------------

    async def open(self) -> tuple[str, ...]:
        """Open shared services (connect enabled MCP servers).

        Returns:
            ``tuple[str, ...]`` of non-fatal startup warnings (empty when clean).
        """
        self._require_open()
        return await self._mcp.start()

    async def close(self) -> None:
        """Close every remaining active session owned by this Engine, then shut down MCP.

        Idempotent and safe to call on application exit even if some sessions
        were already closed individually.
        """
        if self._closed:
            return
        self._closed = True
        for session in list(self._sessions):
            try:
                await session.close()
            except Exception:  # noqa: BLE001 - best-effort cleanup across sessions
                pass
        self._sessions.clear()
        await self._mcp.close()

    async def __aenter__(self) -> Engine:
        await self.open()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    def info(self) -> dict[str, object]:
        """Return static runtime version and option bounds supported by core.

        Returns:
            ``dict`` with keys::

                {
                    "version": str,                        # Semantic version, e.g. "0.1.0"
                    "display_version": str,                # UI label, e.g. "preview-v0.1.0"
                    "effort_choices": tuple[str, ...],     # Allowed reasoning effort values
                    "shell_mode_choices": tuple[str, ...], # Allowed shell_backend_mode values
                    "mcp_transport_choices": tuple[str, ...],  # Allowed MCP transport values
                    "compact_percent_max": int,            # Upper bound for compact_at_percent
                }
        """
        return {
            "version": _version.__version__,
            "display_version": _version.DISPLAY_VERSION,
            "effort_choices": _config.EFFORT_CHOICES,
            "shell_mode_choices": _config.SHELL_MODE_CHOICES,
            "mcp_transport_choices": _mcp.MCP_TRANSPORT_CHOICES,
            "compact_percent_max": _config.COMPACT_PERCENT_MAX,
        }

    # -- config & paths --------------------------------------------------

    @property
    def config(self) -> dict[str, object]:
        """Return a copy of the active core configuration.

        Returns:
            ``dict`` with keys::

                {
                    "model": str,                # Model identifier ("" if unset)
                    "base_url": str | None,      # Custom base URL, or None for OpenAI default
                    "api_key": str,              # Provider API key ("" if unset)
                    "context_window": int,       # Context token budget
                    "compact_at_percent": int,   # Compaction threshold (1..compact_percent_max)
                    "shell_backend_mode": str,   # One of engine.info()["shell_mode_choices"]
                }
        """
        return _serialize_config(self._config)

    @property
    def config_dir(self) -> Path:
        """Directory holding ``config.json`` and sibling frontend configs."""
        return self._config_path.parent

    @property
    def skills_dir(self) -> Path:
        """User-level skills directory."""
        return self._skills_dir

    @property
    def mcp_path(self) -> Path:
        """Path to ``mcp.json``."""
        return self._mcp_path

    def update_config(
        self,
        *,
        model: str | _UnsetType = _UNSET,
        base_url: str | None | _UnsetType = _UNSET,
        api_key: str | _UnsetType = _UNSET,
        context_window: int | _UnsetType = _UNSET,
        compact_at_percent: int | _UnsetType = _UNSET,
        shell_backend_mode: str | _UnsetType = _UNSET,
    ) -> dict[str, object]:
        """Update selected configuration fields, persist to disk, and sync live sessions.

        Refuses updates while any owned session is actively running a turn.
        Only passed keyword arguments are modified; omitted arguments stay
        unchanged. Passing ``base_url=None`` or ``base_url=""`` clears the
        custom base URL. Raises ``ValueError`` for invalid values and
        ``RuntimeError`` if the engine is closed or a conversation is busy.

        Returns:
            The updated configuration ``dict`` (same shape as :attr:`config`).
        """
        self._require_open()
        self._require_idle("update configuration")
        updates: dict[str, object] = {}
        if not isinstance(model, _UnsetType):
            updates["model"] = model.strip()
        if not isinstance(base_url, _UnsetType):
            cleaned = base_url.strip() if isinstance(base_url, str) else ""
            updates["base_url"] = cleaned or None
        if not isinstance(api_key, _UnsetType):
            updates["api_key"] = api_key.strip()
        if not isinstance(context_window, _UnsetType):
            if isinstance(context_window, bool) or context_window <= 0:
                raise ValueError("context_window must be a positive integer")
            updates["context_window"] = int(context_window)
        if not isinstance(compact_at_percent, _UnsetType):
            if (
                isinstance(compact_at_percent, bool)
                or not (1 <= compact_at_percent <= _config.COMPACT_PERCENT_MAX)
            ):
                raise ValueError(
                    f"compact_at_percent must be between 1 and {_config.COMPACT_PERCENT_MAX}"
                )
            updates["compact_at_percent"] = int(compact_at_percent)
        if not isinstance(shell_backend_mode, _UnsetType):
            updates["shell_backend_mode"] = shell_backend_mode

        updated = replace(self._config, **updates)  # type: ignore[arg-type]
        _config.save_core_config(self._config_path, updated)
        self._config = updated
        for session in list(self._sessions):
            if session._state != "closed":
                session._runtime.apply_config(updated)
        return _serialize_config(updated)

    # -- sessions & persistence ------------------------------------------

    def _wrap(self, runtime: _SessionRuntime) -> Session:
        session = Session(runtime)
        self._sessions.add(session)
        return session

    def create_session(
        self,
        workspace: Path,
        *,
        reasoning_effort: str = _config.EFFORT_DEFAULT,
        web_search_enabled: bool = _config.WEB_SEARCH_DEFAULT_ENABLED,
    ) -> Session:
        """Create a new ``created`` primary :class:`Session`.

        Args:
            workspace: Working directory for file and shell tools.
            reasoning_effort: Initial effort level (one of ``info()["effort_choices"]``).
            web_search_enabled: Initial opt-in state for web tools.

        Returns:
            A fresh :class:`Session` wired to this ``Engine``'s config and MCP.
            Call ``await session.open(...)`` before running turns.
        """
        self._require_open()
        state = _archive.new_session_state(
            workspace,
            reasoning_effort=reasoning_effort,
            web_search_enabled=web_search_enabled,
        )
        return self._wrap(
            _factory.assemble_session(
                self._config,
                state,
                mcp=self._mcp,
                user_skills_dir=self._skills_dir,
            )
        )

    def restore_sessions(
        self,
        fallback_workspace: Path | None = None,
    ) -> tuple[list[tuple[Session, dict[str, object]]], list[str]]:
        """Load and restore all persisted sessions from disk in creation order.

        Corrupt or unsupported records are skipped with a warning and left
        untouched on disk. If a non-closed :class:`Session` with the same
        ``session_id`` is already tracked by this ``Engine``, that live
        instance is reused instead of creating a duplicate handle. Newly
        restored sessions are in ``created`` state until
        ``await session.open(...)`` is called.

        Args:
            fallback_workspace: Directory used when a saved session's original
                workspace no longer exists.

        Returns:
            2-tuple ``(sessions, warnings)``:
            - ``sessions``: ``list[(Session, extra_dict)]`` in creation order,
              where ``extra_dict`` is the host metadata passed to :meth:`save_session`.
            - ``warnings``: ``list[str]`` of non-fatal restore notices.
        """
        self._require_open()
        warnings: list[str] = []
        order = self._store.read_index(warnings)
        live_by_id = {
            s.session_id: s
            for s in list(self._sessions)
            if s._state != "closed"
        }
        sessions: list[tuple[Session, dict[str, object]]] = []

        for session_id in order:
            loaded = self._store.read_record(session_id, warnings)
            if loaded is None:
                continue
            workspace, archive, extra = loaded

            existing = live_by_id.get(session_id)
            if existing is not None:
                sessions.append((existing, extra))
                continue

            if not workspace.is_dir() and fallback_workspace is not None:
                warnings.append(
                    f"Workspace for saved session {session_id} is "
                    f"missing ({workspace}); using {fallback_workspace}."
                )
                workspace = fallback_workspace

            try:
                state = _archive.decode_archive(archive)
                state = replace(state, workspace=Path(workspace).expanduser())
                session = self._wrap(
                    _factory.assemble_session(
                        self._config,
                        state,
                        mcp=self._mcp,
                        user_skills_dir=self._skills_dir,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - skip one bad archive
                warnings.append(
                    f"Could not restore session {session_id}: "
                    f"{type(exc).__name__}: {exc}"
                )
                continue
            live_by_id[session_id] = session
            sessions.append((session, extra))

        return sessions, warnings

    def save_session(
        self,
        session: Session,
        extra: Mapping[str, object] | None = None,
    ) -> None:
        """Atomically persist one idle primary session and keep creation order in sync.

        Writes the session record **first** and updates ``index.json``
        **second** so a crash between writes never leaves the index pointing at
        a missing record. New sessions are automatically appended to the end of
        the saved creation order; already-indexed sessions keep their position.

        Args:
            session: Idle primary session to save.
            extra: Optional JSON-serializable dict owned by the frontend (for
                example transcript, title, timestamps) returned verbatim by
                :meth:`restore_sessions`.
        """
        self._require_open()
        self._store.write_record(
            session.session_id,
            session._runtime.snapshot().workspace,
            session._runtime.export_archive(),
            {} if extra is None else extra,
        )
        order = self._store.read_index([])
        if session.session_id not in order:
            self._store.write_index((*order, session.session_id))

    def delete_session(self, session_id: str) -> None:
        """Delete one persisted session and remove it from the saved index.

        Refuses deletion while a tracked live session with ``session_id`` is
        actively running a turn. Updates ``index.json`` **first** and deletes
        the record file **second** so a crash between writes never leaves the
        index pointing at a deleted record. Missing record files are ignored.
        """
        self._require_open()
        if not _archive.is_valid_session_id(session_id):
            raise _store.SessionStoreError(f"invalid session id: {session_id!r}")
        if any(
            session.session_id == session_id and session.busy
            for session in list(self._sessions)
        ):
            raise RuntimeError("Cannot delete a session while a turn is running")
        order = self._store.read_index([])
        if session_id in order:
            self._store.write_index(
                tuple(sid for sid in order if sid != session_id)
            )
        self._store.delete(session_id)

    # -- MCP -------------------------------------------------------------

    def mcp_servers(self) -> tuple[dict[str, object], ...]:
        """Return configured MCP servers merged with their live runtime status.

        Returns:
            ``tuple[dict, ...]`` in config order, each item with keys::

                {
                    "name": str,                        # Unique server name
                    "transport": str,                   # One of info()["mcp_transport_choices"]
                    "enabled": bool,                    # Auto-connect when True
                    "auto_approve": bool,               # Skip confirmation on mcp_call
                    "timeout_s": float,                 # Per-call timeout in seconds
                    "command": str,                     # Stdio executable ("" for HTTP/SSE)
                    "args": tuple[str, ...],            # Stdio argv
                    "env": tuple[tuple[str, str], ...], # Stdio extra env pairs
                    "cwd": str | None,                  # Stdio working dir, or None
                    "url": str,                         # HTTP/SSE URL ("" for stdio)
                    "headers": tuple[tuple[str, str], ...],  # HTTP/SSE headers
                    "state": str,                       # connected|connecting|disabled|error
                    "tools": tuple[str, ...],           # Discovered tool names
                    "error": str,                       # Last error message ("" when ok)
                }
        """
        configs = self._mcp.configs()
        status_by_name = {st.name: st for st in self._mcp.statuses()}
        result: list[dict[str, object]] = []
        for cfg in configs:
            st = status_by_name.get(cfg.name)
            state: Literal["disabled", "connecting", "connected", "error"] = (
                st.state
                if st is not None
                else ("disabled" if not cfg.enabled else "connecting")
            )
            result.append(
                {
                    "name": cfg.name,
                    "transport": cfg.transport,
                    "enabled": cfg.enabled,
                    "auto_approve": cfg.auto_approve,
                    "timeout_s": cfg.timeout_s,
                    "command": cfg.command,
                    "args": cfg.args,
                    "env": cfg.env,
                    "cwd": cfg.cwd,
                    "url": cfg.url,
                    "headers": cfg.headers,
                    "state": state,
                    "tools": tuple(t.tool_name for t in st.tools) if st is not None else (),
                    "error": st.error if st is not None else "",
                }
            )
        return tuple(result)

    async def save_mcp_server(
        self,
        spec: Mapping[str, object],
        *,
        previous_name: str | None = None,
    ) -> tuple[str, ...]:
        """Validate, persist, and reload one MCP server configuration.

        Refuses changes while any owned session is actively running a turn.

        Args:
            spec: Dict describing the server::

                {
                    "name": str,                          # Required, unique
                    "transport": str,                     # "stdio" | "streamable_http" | "sse"
                    "command": str,                       # Required for stdio
                    "args": Sequence[str],                # Optional (stdio)
                    "env": Mapping | Sequence[pair],      # Optional (stdio)
                    "cwd": str | None,                    # Optional (stdio)
                    "url": str,                           # Required for HTTP/SSE
                    "headers": Mapping | Sequence[pair],  # Optional (HTTP/SSE)
                    "enabled": bool,                      # Default True
                    "auto_approve": bool,                 # Default False
                    "timeout_s": float,                   # Default 60.0
                }

            previous_name: Existing server name when editing or renaming.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._require_open()
        self._require_idle("change MCP servers")
        return await self._mcp.save_server(
            _mcp.parse_mcp_server_spec(spec), previous_name=previous_name
        )

    async def toggle_mcp_server(
        self, name: str, enabled: bool
    ) -> tuple[str, ...]:
        """Enable or disable a configured MCP server and reload connections.

        Refuses changes while any owned session is actively running a turn.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._require_open()
        self._require_idle("change MCP servers")
        return await self._mcp.toggle_server(name, enabled)

    async def delete_mcp_server(self, name: str) -> tuple[str, ...]:
        """Delete a configured MCP server from ``mcp.json`` and reload connections.

        Refuses changes while any owned session is actively running a turn.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._require_open()
        self._require_idle("change MCP servers")
        return await self._mcp.delete_server(name)

    async def reload_mcp(self) -> tuple[str, ...]:
        """Re-read ``mcp.json`` from disk and reconnect all enabled servers.

        Refuses changes while any owned session is actively running a turn.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._require_open()
        self._require_idle("reload MCP servers")
        return await self._mcp.reload()


class Session:
    """Host-facing handle for one conversation.

    Strict 3-state lifecycle:
    ``created`` (read-only snapshot) -> ``open`` (bound UI & active turns)
    -> ``closed`` (stopped hooks, detached UI & released HTTP client).

    Created or restored through :class:`Engine`. Call :meth:`open` once with UI
    callbacks, drive turns via :meth:`submit`, and release via :meth:`close`
    (or let :meth:`Engine.close` shut down every remaining session).
    """

    def __init__(self, runtime: _SessionRuntime) -> None:
        self._runtime = runtime
        self._state: Literal["created", "open", "closed"] = "created"

    @property
    def session_id(self) -> str:
        """Stable opaque identifier for this conversation."""
        return self._runtime.session_id

    @property
    def busy(self) -> bool:
        """``True`` while a model turn or compaction is actively executing."""
        return self._runtime._operation_depth > 0

    def _require_open(self) -> None:
        if self._state == "closed":
            raise RuntimeError("Session is closed")
        if self._state != "open":
            raise RuntimeError("Session must be opened before running turns")

    def _require_mutable(self) -> None:
        if self._state == "closed":
            raise RuntimeError("Session is closed")
        if self.busy:
            raise RuntimeError(
                "Cannot change session settings while a turn is running"
            )

    # -- lifecycle -------------------------------------------------------

    async def open(
        self,
        *,
        on_content: Callable[[str], None],
        on_tool: Callable[[str, dict[str, object], str | None], Awaitable[None]],
        on_confirm: Callable[[str, dict[str, object]], Awaitable[bool]],
        on_tool_result: Callable[[str, str, str | None], None],
        on_thinking: Callable[[str], None] | None = None,
        on_note: Callable[[str], None] | None = None,
        on_usage: Callable[[], None] | None = None,
    ) -> None:
        """Bind UI callbacks, warm the shell environment, and open the session.

        Must be called once on a ``created`` session before :meth:`submit`.
        Transitions the session to ``open``. Raises ``RuntimeError`` if the
        session is already open or closed. If startup fails, UI bindings are
        rolled back cleanly so the session remains in ``created`` state.

        Callbacks:
            on_content(delta): Streamed assistant text chunk.
            on_tool(name, args, call_id): Tool invocation started.
            on_confirm(name, args) -> bool: Interactive approval prompt.
            on_tool_result(name, output, call_id): Tool execution finished.
            on_thinking(delta): Optional streamed reasoning chunk.
            on_note(text): Optional informational/status note (e.g. compaction
                or context limit reached).
            on_usage(): Optional signal that :meth:`context_usage` changed.
        """
        if self._state == "closed":
            raise RuntimeError("Session is closed")
        if self._state == "open":
            raise RuntimeError("Session is already open")
        self._runtime.bind_ui_bridge(
            _UIBridge(
                on_content=on_content,
                on_tool=on_tool,
                on_confirm=on_confirm,
                on_tool_result=on_tool_result,
                on_thinking=on_thinking,
                on_note=on_note,
                on_usage=on_usage,
            )
        )
        try:
            await self._runtime.open()
        except BaseException:
            self._runtime.unbind_ui_bridge()
            raise
        self._state = "open"

    async def close(self) -> None:
        """Stop session hooks, detach UI, and release the provider client (idempotent)."""
        if self._state == "closed":
            return
        self._state = "closed"
        await self._runtime.close()

    # -- turns -----------------------------------------------------------

    async def submit(self, text: str) -> str | None:
        """Handle one user input (slash command, ``@file`` mention, or prompt).

        Requires the session to be ``open``. If the conversation hits the
        configured context limit, emits a friendly note via ``on_note`` and
        returns ``None`` instead of raising.

        Returns:
            ``str`` final assistant reply for a model turn, or ``None`` when
            handled locally (slash command or context limit notice).
        """
        self._require_open()
        try:
            return await self._runtime.submit(text)
        except _context.ContextLimitReached as exc:
            on_note = self._runtime._ui_bridge.on_note
            if on_note is not None:
                on_note(f"Context limit reached: {exc}")
            return None

    async def compact(self) -> str | None:
        """Summarize earlier messages to free context budget.

        Requires the session to be ``open``. Also emits the summary via
        ``on_note`` when bound.

        Returns:
            Human-readable summary string (e.g. ``"Compacted 6 messages..."``),
            or ``None`` if there was nothing to compact.
        """
        self._require_open()
        return _context.format_compaction_result(await self._runtime.compact()) or None

    # -- settings --------------------------------------------------------

    def switch_agent(self, name: str) -> None:
        """Switch active agent profile while idle (must be in ``snapshot()["agent_names"]``)."""
        self._require_mutable()
        self._runtime.switch_agent(name)

    def set_reasoning_effort(self, effort: str) -> None:
        """Set reasoning effort while idle (one of ``engine.info()["effort_choices"]``)."""
        self._require_mutable()
        self._runtime.set_reasoning_effort(effort)

    def set_web_search_enabled(self, enabled: bool) -> None:
        """Toggle opt-in web tools (``web_search`` / ``web_fetch``) while idle."""
        self._require_mutable()
        self._runtime.set_web_search_enabled(enabled)

    # -- views -----------------------------------------------------------

    def snapshot(self) -> dict[str, object]:
        """Return a read-only snapshot of live session settings.

        Returns:
            ``dict`` with keys::

                {
                    "agent_names": tuple[str, ...],   # Available profiles, e.g. ("build", "plan")
                    "agent_name": str,                # Active profile name
                    "model_name": str,                # Active model identifier
                    "reasoning_effort": str,          # One of engine.info()["effort_choices"]
                    "workspace": Path,                # Resolved workspace directory
                    "shell_backend": str,             # Active shell backend label
                    "web_search_enabled": bool,       # Whether web tools are enabled
                }
        """
        snap = self._runtime.snapshot()
        return {
            "agent_names": snap.agent_names,
            "agent_name": snap.agent_name,
            "model_name": snap.model_name,
            "reasoning_effort": snap.reasoning_effort,
            "workspace": snap.workspace,
            "shell_backend": snap.shell_backend,
            "web_search_enabled": snap.web_search_enabled,
        }

    def context_usage(self) -> dict[str, object]:
        """Return token usage and prompt-cache statistics for this session.

        Returns:
            ``dict`` with keys::

                {
                    "prompt_tokens": int,             # Last turn prompt tokens
                    "completion_tokens": int,         # Last turn completion tokens
                    "cached_tokens": int,             # Cumulative cached prompt tokens
                    "cache_hit_ratio": float | None,  # Cached / prompt ratio, or None
                    "context_tokens": int,            # Effective tokens currently in context
                    "window": int,                    # Configured context window limit
                    "ratio": float,                   # context_tokens / window
                    "estimated": bool,                # True before provider usage is observed
                }
        """
        return dict(self._runtime.context_usage())

    def commands(self) -> tuple[dict[str, object], ...]:
        """Return the slash-command tree for composer autocomplete.

        Returns:
            ``tuple[dict, ...]`` where each node has keys::

                {
                    "name": str,                       # Segment name, e.g. "compact" or "skill"
                    "path": str,                       # Full path without "/", e.g. "skill/demo"
                    "summary": str,                    # Short description
                    "executable": bool,                # True for leaf command, False for group
                    "children": tuple[dict, ...],      # Nested child nodes (same shape)
                }
        """
        return tuple(_serialize_command(info) for info in self._runtime.commands())

    def suggest_files(self, partial: str) -> tuple[str, ...]:
        """Return workspace-relative file paths matching ``partial`` for ``@`` mentions."""
        return self._runtime.suggest_files(partial)

    def skills(self) -> tuple[dict[str, str], ...]:
        """Return discovered user and project skills for this session.

        Returns:
            ``tuple[dict[str, str], ...]`` where each item has keys::

                {
                    "name": str,         # Skill identifier
                    "description": str,  # Short summary
                    "scope": str,        # "user" or "project"
                }
        """
        return tuple(
            {
                "name": skill.name,
                "description": skill.description,
                "scope": skill.scope,
            }
            for skill in self._runtime.skills()
        )


def _serialize_config(cfg: _config.CoreConfig) -> dict[str, object]:
    return {
        "model": cfg.model,
        "base_url": cfg.base_url,
        "api_key": cfg.api_key,
        "context_window": cfg.context_window,
        "compact_at_percent": cfg.compact_at_percent,
        "shell_backend_mode": cfg.shell_backend_mode,
    }


def _serialize_command(info: _CommandInfo) -> dict[str, object]:
    return {
        "name": info.name,
        "path": info.path,
        "summary": info.summary,
        "executable": info.executable,
        "children": tuple(_serialize_command(child) for child in info.children),
    }
