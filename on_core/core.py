"""Public core facade: Engine (app coordinator) and Session (one conversation).

All data crossing this boundary is plain Python built-in types (dict / tuple /
primitives); frontends never import on_core._internal.

Engine()
  lifecycle:   open(), close(), async with Engine()
  config:      config, config_dir, skills_dir, mcp_config_path,
               permissions_config_path, update_config(...)
  permissions: permissions(), save_permissions(command_rules),
               reset_permissions(), reload_permissions(),
               preview_shell_permission(shell_command, ...)
  connections: provider_presets(), connections(), save_connection(...),
               delete_connection(connection_name),
               set_default_connection(connection_name)
  sessions:    create_session(workspace), restore_sessions(fallback_workspace),
               save_session(session, metadata=...), delete_session(session)
  mcp:         mcp_servers(), save_mcp_server(...),
               set_mcp_server_enabled(server_name, enabled),
               delete_mcp_server(server_name), reload_mcp()
  constants:   version_label, reasoning_effort_choices,
               mcp_transport_choices, compact_at_percent_max

Session (created via Engine)
  lifecycle:   open(...), close()
  turns:       submit(text), compact()
  settings:    switch_agent(agent_name), set_reasoning_effort(reasoning_effort),
               set_web_search_enabled(enabled),
               set_connection(connection_name)
  views:       session_id, busy, snapshot(), context_usage(),
               commands(), suggest_files(query), skills()
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Final, Literal

from . import version as _version
from ._internal import config as _config
from ._internal import context as _context
from ._internal import factory as _factory
from ._internal import llm as _llm
from ._internal import mcp as _mcp
from ._internal import persistence as _persistence
from ._internal.callbacks import UIBridge as _UIBridge
from ._internal.input import CommandInfo as _CommandInfo
from ._internal.policy import engine as _policy_engine
from ._internal.policy import rules as _policy_rules
from ._internal.session import SessionRuntime as _SessionRuntime
from ._internal.session import archive as _archive
from ._internal.session.store import SessionStore as _SessionStore

__all__ = ["Engine", "Session"]


class Engine:
    """Single application-level coordinator over ``on_core._internal``.

    Owns configuration, user paths, session creation/persistence, and MCP
    lifecycle. Every frontend creates one ``Engine`` instance at startup, awaits
    :meth:`open` (or uses ``async with Engine() as engine:``), and awaits
    :meth:`close` on exit (which automatically closes any remaining active
    sessions before shutting down shared services).
    """

    # Static version label and option bounds supported by core.
    version_label: Final[str] = _version.DISPLAY_VERSION
    reasoning_effort_choices: Final[tuple[str, ...]] = _llm.EFFORT_CHOICES
    mcp_transport_choices: Final[tuple[str, ...]] = _mcp.MCP_TRANSPORT_CHOICES
    compact_at_percent_max: Final[int] = _config.COMPACT_PERCENT_MAX

    def __init__(self) -> None:
        """Initialize the engine using the active application data directory.

        Source checkouts use ``<repo>/.on-harness``; packaged builds use the
        platform user directory.
        """
        self._config = _config.load_core_config(_persistence.config_path())
        self._store = _SessionStore(_persistence.sessions_dir())
        self._mcp = _mcp.McpManager(_persistence.mcp_path())
        self._sessions: dict[str, Session] = {}
        self._closed = False

    def _require_open(self) -> None:
        # Used directly by operations allowed while another session runs
        # (creating, restoring, saving/deleting idle sessions, reloading rules).
        if self._closed:
            raise RuntimeError("Engine is closed")

    def _require_idle(self, action: str) -> None:
        # Check open state first: close() clears _sessions, so an idle scan
        # alone would silently pass on a closed Engine.
        self._require_open()
        if any(session.busy for session in list(self._sessions.values())):
            raise RuntimeError(
                f"Cannot {action} while a conversation is running"
            )

    # -- lifecycle -------------------------------------------------------

    async def open(self) -> tuple[str, ...]:
        """Open shared services (seed default permissions, connect enabled MCP servers).

        Returns:
            ``tuple[str, ...]`` of non-fatal startup warnings (empty when clean).
        """
        self._require_open()
        perm_warnings: list[str] = []
        perm_path = self.permissions_config_path
        try:
            _policy_rules.ensure_permissions_config(perm_path)
        except OSError as exc:
            perm_warnings.append(
                f"permissions.json: could not initialize {perm_path}: {exc}"
            )
        _policy_rules.load_permissions_config(
            perm_path,
            perm_warnings,
        )
        mcp_warnings = await self._mcp.start()
        return (*perm_warnings, *mcp_warnings)

    async def close(self) -> None:
        """Close every remaining active session owned by this Engine, then shut down MCP.

        Idempotent and safe to call on application exit even if some sessions
        were already closed individually.
        """
        if self._closed:
            return
        self._closed = True
        for session in list(self._sessions.values()):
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

    # -- config & paths --------------------------------------------------

    @property
    def config(self) -> dict[str, object]:
        """Return a copy of the active core runtime configuration.

        Returns:
            ``dict`` with keys::

                {
                    "default_connection": str,   # Name of the default connection ("" if none)
                    "context_window": int,       # Global context token budget
                    "compact_at_percent": int,   # Compaction threshold (1..compact_at_percent_max)
                }
        """
        return {
            "default_connection": self._config.default_connection,
            "context_window": self._config.context_window,
            "compact_at_percent": self._config.compact_at_percent,
        }

    @property
    def config_dir(self) -> Path:
        """Directory holding ``config.json`` and sibling frontend configs.

        ``<repo>/.on-harness`` during development, the platform user directory
        in packaged builds.
        """
        return _persistence.user_dir()

    @property
    def skills_dir(self) -> Path:
        """User-level skills directory."""
        return _persistence.skills_dir()

    @property
    def mcp_config_path(self) -> Path:
        """Path to ``mcp.json``."""
        return _persistence.mcp_path()

    @property
    def permissions_config_path(self) -> Path:
        """Path to ``permissions.json``."""
        return _persistence.permissions_path()

    def update_config(
        self,
        *,
        context_window: int | None = None,
        compact_at_percent: int | None = None,
    ) -> None:
        """Update selected runtime configuration fields, persist, and sync live sessions.

        Refuses updates while any owned session is actively running a turn.
        Only passed keyword arguments are modified; omitted arguments (or
        ``None``) stay unchanged. ``default_connection`` is not handled here:
        change it with :meth:`set_default_connection` or
        :meth:`save_connection` (``set_default=True``).

        Raises:
            ValueError: If a supplied value is invalid.
            RuntimeError: If the engine is closed or a conversation is busy.

        Returns:
            ``None``. Read the updated values from :attr:`config`.
        """
        self._require_idle("update configuration")
        updated = _config.update_core_config(
            self._config,
            context_window=context_window,
            compact_at_percent=compact_at_percent,
        )
        self._apply_config_update(updated)

    def _apply_config_update(
        self,
        updated: _config.CoreConfig,
        *,
        renamed_connection: tuple[str, str] | None = None,
    ) -> None:
        _config.save_core_config(_persistence.config_path(), updated)
        self._config = updated
        for session in list(self._sessions.values()):
            session._runtime.apply_config(
                updated,
                renamed_connection=renamed_connection,
            )

    # -- connections -----------------------------------------------------

    def provider_presets(self) -> tuple[dict[str, str], ...]:
        """Return built-in LLM provider presets for connection setup.

        Returns:
            ``tuple[dict[str, str], ...]`` where each item has keys::

                {
                    "provider": str,        # "opencode" | "deepseek" | "openai" | "custom"
                    "provider_label": str,  # Display label, e.g. "OpenCode Go"
                    "base_url": str,        # Pre-filled base URL ("" for OpenAI default / Custom)
                    "model_hint": str,      # Example model placeholder
                }
        """
        return tuple(
            {
                "provider": preset.id,
                "provider_label": preset.label,
                "base_url": preset.base_url,
                "model_hint": preset.model_hint,
            }
            for preset in _llm.PROVIDER_PRESETS
        )

    def connections(self) -> tuple[dict[str, object], ...]:
        """Return all saved LLM connections in config order.

        Secrets are never exposed in list views; ``has_api_key`` reports
        whether a key is stored.

        Returns:
            ``tuple[dict, ...]`` where each item has keys::

                {
                    "name": str,            # Unique connection name
                    "provider": str,        # Preset id ("opencode"|"deepseek"|"openai"|"custom")
                    "provider_label": str,  # Display label, e.g. "OpenCode Go"
                    "base_url": str,        # Endpoint base URL ("" for OpenAI default)
                    "model": str,           # Model identifier
                    "has_api_key": bool,    # Whether an API key is configured
                    "is_default": bool,     # True for the default connection
                }
        """
        default = _llm.resolve_connection(
            self._config.connections, self._config.default_connection
        )
        default_name = default.name if default is not None else ""
        return tuple(
            {
                "name": conn.name,
                "provider": conn.provider,
                "provider_label": _llm.PROVIDER_LABELS[conn.provider],
                "base_url": conn.base_url,
                "model": conn.model,
                "has_api_key": bool(conn.api_key),
                "is_default": conn.name == default_name,
            }
            for conn in self._config.connections
        )

    def save_connection(
        self,
        connection: Mapping[str, object],
        *,
        existing_name: str | None = None,
        set_default: bool = False,
    ) -> None:
        """Add or update one saved connection, persist, and sync live sessions.

        Refuses updates while any owned session is actively running a turn.
        When editing an existing connection (``existing_name`` set), omitting
        ``api_key`` or passing ``""`` preserves the stored key (if one exists).

        Args:
            connection: Dict describing the connection::

                {
                    "name": str,       # Required, unique
                    "provider": str,   # Optional; "opencode"|"deepseek"|"openai"|"custom"
                    "base_url": str,   # Optional ("" for OpenAI default)
                    "model": str,      # Required
                    "api_key": str,    # Required for new/keyless; optional on edit to keep existing
                }
                Unknown fields raise ``ValueError``.

            existing_name: Existing connection name when editing or renaming
                (``None`` to add).
            set_default: Also mark this connection as the default.

        Raises:
            ValueError: If the connection spec is invalid, unknown fields are
                supplied, or a name conflicts.
            RuntimeError: If the engine is closed or a conversation is busy.

        Returns:
            ``None``. Read the updated list from :meth:`connections`.
        """
        self._require_idle("update connections")
        conns, default, renamed = _llm.save_connection_config(
            self._config.connections,
            self._config.default_connection,
            connection,
            existing_name=existing_name,
            set_default=set_default,
        )
        updated = replace(
            self._config, connections=conns, default_connection=default
        )
        self._apply_config_update(updated, renamed_connection=renamed)

    def delete_connection(self, connection_name: str) -> None:
        """Delete one saved connection, persist, and sync live sessions.

        Sessions pinned to the deleted connection fall back to the new default.
        Refuses updates while any owned session is actively running a turn.

        Raises:
            ValueError: If ``connection_name`` does not exist.
            RuntimeError: If the engine is closed or a conversation is busy.

        Returns:
            ``None``. Read the updated list from :meth:`connections`.
        """
        self._require_idle("delete connections")
        conns, default = _llm.delete_connection_config(
            self._config.connections,
            self._config.default_connection,
            connection_name,
        )
        updated = replace(
            self._config, connections=conns, default_connection=default
        )
        self._apply_config_update(updated)

    def set_default_connection(self, connection_name: str) -> None:
        """Set one saved connection as the default for new conversations.

        Refuses updates while any owned session is actively running a turn.

        Raises:
            ValueError: If ``connection_name`` does not exist.
            RuntimeError: If the engine is closed or a conversation is busy.

        Returns:
            ``None``. Read the updated list from :meth:`connections`.
        """
        self._require_idle("change default connection")
        default = _llm.set_default_connection_config(
            self._config.connections, connection_name
        )
        updated = replace(self._config, default_connection=default)
        self._apply_config_update(updated)

    # -- sessions & persistence ------------------------------------------

    def _wrap(self, runtime: _SessionRuntime) -> Session:
        def _detach(closed: Session) -> None:
            if self._sessions.get(closed.session_id) is closed:
                self._sessions.pop(closed.session_id, None)

        session = Session(runtime, _detach=_detach)
        self._sessions[session.session_id] = session
        return session

    def create_session(self, workspace: Path | str) -> Session:
        """Create a new ``created`` primary :class:`Session`.

        Args:
            workspace: Working directory for file and shell tools.

        Returns:
            A fresh :class:`Session` wired to this ``Engine``'s config and MCP.
            Views and settings mutators work immediately; call
            ``await session.open(...)`` before running turns.
        """
        self._require_open()
        archive = _archive.new_session_archive(workspace)
        return self._wrap(
            _factory.build_session_runtime(self._config, archive, mcp=self._mcp)
        )

    def restore_sessions(
        self,
        fallback_workspace: Path | str | None = None,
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
            - ``sessions``: ``list[(Session, metadata)]`` in creation order,
              where ``metadata`` is the host metadata passed to :meth:`save_session`.
            - ``warnings``: ``list[str]`` of non-fatal restore notices.
        """
        self._require_open()
        fallback = (
            Path(fallback_workspace).expanduser()
            if fallback_workspace is not None
            else None
        )
        warnings: list[str] = []
        order = self._store.read_index(warnings)
        sessions: list[tuple[Session, dict[str, object]]] = []

        for session_id in order:
            loaded = self._store.read_record(session_id, warnings)
            if loaded is None:
                continue
            workspace, archive, metadata = loaded

            existing = self._sessions.get(session_id)
            if existing is not None:
                sessions.append((existing, metadata))
                continue

            if not workspace.is_dir() and fallback is not None:
                warnings.append(
                    f"Workspace for saved session {session_id} is "
                    f"missing ({workspace}); using {fallback}."
                )
                workspace = fallback

            try:
                session_archive = _archive.decode_archive(archive)
                session_archive = replace(
                    session_archive, workspace=Path(workspace).expanduser()
                )
                session = self._wrap(
                    _factory.build_session_runtime(
                        self._config, session_archive, mcp=self._mcp
                    )
                )
            except Exception as exc:  # noqa: BLE001 - skip one bad archive
                warnings.append(
                    f"Could not restore session {session_id}: "
                    f"{type(exc).__name__}: {exc}"
                )
                continue
            sessions.append((session, metadata))

        return sessions, warnings

    def save_session(
        self,
        session: Session | str,
        metadata: Mapping[str, object] | None = None,
    ) -> None:
        """Atomically persist one tracked idle primary session and keep creation order in sync.

        Writes the session record **first** and updates ``index.json``
        **second** so a crash between writes never leaves the index pointing at
        a missing record. New sessions are automatically appended to the end of
        the saved creation order; already-indexed sessions keep their position.

        Args:
            session: A live primary :class:`Session` owned by this ``Engine``,
                or its ``session_id`` string.
            metadata: Optional JSON-serializable dict owned by the frontend
                (for example transcript, title, timestamps), returned verbatim
                by :meth:`restore_sessions`.

        Raises:
            ValueError: If ``session`` does not belong to an active session
                owned by this ``Engine`` (including closed sessions).
            RuntimeError: If the engine is closed, the session is busy, or
                ``metadata`` cannot be serialized.
        """
        self._require_open()
        live = self._resolve_live_session(session, required=True)
        assert live is not None
        if live.busy:
            raise RuntimeError("Cannot save a session while a turn is running")
        self._store.save(
            live.session_id,
            live._runtime.snapshot().workspace,
            live._runtime.export_archive(),
            metadata,
        )

    def delete_session(self, session: Session | str) -> None:
        """Delete one persisted session and remove it from the saved index.

        Refuses deletion while a tracked live session is actively running a
        turn. Updates ``index.json`` **first** and deletes the record file
        **second** so a crash between writes never leaves the index pointing at
        a deleted record. Missing record files are ignored. Deleting does not
        close or detach a live :class:`Session`; callers that own one should
        close it separately.

        Args:
            session: A :class:`Session` owned by this ``Engine`` (its id is
                used), or a persisted session id string.

        Raises:
            ValueError: If a :class:`Session` object is not tracked by this
                ``Engine`` (including closed sessions).
            RuntimeError: If the engine is closed or the live session is busy.
        """
        self._require_open()
        session_id = (
            session.session_id if isinstance(session, Session) else session
        )
        live = self._sessions.get(session_id)
        if isinstance(session, Session) and live is not session:
            raise ValueError(f"Unknown session: {session_id!r}")
        if live is not None and live.busy:
            raise RuntimeError("Cannot delete a session while a turn is running")
        self._store.remove(session_id)

    def _resolve_live_session(
        self,
        session: Session | str,
        *,
        required: bool,
    ) -> Session | None:
        """Resolve a Session handle or id to this Engine's tracked live handle."""
        if isinstance(session, Session):
            live = self._sessions.get(session.session_id)
            if live is not session:
                raise ValueError(f"Unknown session: {session.session_id!r}")
            return live
        live = self._sessions.get(session)
        if live is None and required:
            raise ValueError(f"Unknown session: {session!r}")
        return live

    # -- permissions -----------------------------------------------------

    def permissions(self) -> dict[str, object]:
        """Return configured shell command rules from ``permissions.json``.

        Returns:
            ``dict`` with keys::

                {
                    "exists": bool,
                    "is_default": bool,
                    "command_rules": {
                        "deny": tuple[str, ...],
                        "confirm": tuple[str, ...],
                        "allow": tuple[str, ...],
                    },
                    "default_command_rules": {
                        "deny": tuple[str, ...],
                        "confirm": tuple[str, ...],
                        "allow": tuple[str, ...],
                    },
                    "warnings": tuple[str, ...],
                }
        """
        path = self.permissions_config_path
        command_rules, warnings = _policy_rules.read_permissions_commands(path)
        defaults = _policy_rules.default_permissions_commands()
        return {
            "exists": path.exists(),
            "is_default": not warnings and command_rules == defaults,
            "command_rules": command_rules,
            "default_command_rules": defaults,
            "warnings": warnings,
        }

    def _clear_session_allows(self) -> None:
        # Clear temporary per-session approvals after rule saves/resets so
        # newly added deny/confirm rules take effect immediately.
        for session in list(self._sessions.values()):
            session._runtime.clear_session_allows()

    def save_permissions(
        self,
        command_rules: Mapping[str, Sequence[str]],
    ) -> None:
        """Validate and atomically write shell command rules to ``permissions.json``.

        Refuses updates while any owned session is actively running a turn.
        Clears session-scoped temporary approvals on live sessions so updated
        rules take effect cleanly.

        Args:
            command_rules: Mapping with optional ``"deny"``, ``"confirm"``,
                and ``"allow"`` keys, each holding a sequence of rule strings.

        Raises:
            ValueError: If a rule or the mapping shape is invalid.
            RuntimeError: If the engine is closed or a conversation is busy.

        Returns:
            ``None``. Read the normalized result from :meth:`permissions`.
        """
        self._require_idle("update permissions")
        _policy_rules.save_permissions_commands(
            self.permissions_config_path, command_rules
        )
        self._clear_session_allows()

    def reset_permissions(self) -> None:
        """Reset ``permissions.json`` to built-in defaults while idle.

        Raises:
            RuntimeError: If the engine is closed or a conversation is busy.

        Returns:
            ``None``. Read the reset result from :meth:`permissions`.
        """
        self._require_idle("reset permissions")
        _policy_rules.reset_permissions_commands(
            self.permissions_config_path
        )
        self._clear_session_allows()

    def reload_permissions(self) -> tuple[str, ...]:
        """Re-read ``permissions.json`` from disk and return any warnings.

        Refuses changes while any owned session is actively running a turn.

        Raises:
            RuntimeError: If the engine is closed or a conversation is busy.

        Returns:
            ``tuple[str, ...]`` of non-fatal parse warnings (empty when clean).
        """
        self._require_idle("reload permissions")
        warnings: list[str] = []
        _policy_rules.load_permissions_config(
            self.permissions_config_path, warnings
        )
        return tuple(warnings)

    def preview_shell_permission(
        self,
        shell_command: str,
        *,
        command_rules: Mapping[str, Sequence[str]] | None = None,
    ) -> dict[str, dict[str, str]]:
        """Evaluate one shell command across ``plan``, ``build``, and ``auto``.

        Args:
            shell_command: Shell command text to evaluate.
            command_rules: Optional draft rule mapping (same shape as
                :meth:`save_permissions`) to preview without writing. When
                ``None``, the rules currently loaded from ``permissions.json``
                are used (falling back to built-in strict defaults in ``auto``
                when ``permissions.json`` is unavailable).

        Returns:
            ``dict`` keyed by mode (``"plan"``, ``"build"``, ``"auto"``), each
            value a dict with keys::

                {
                    "action": str,   # "allow" | "confirm" | "deny"
                    "reason": str,   # Human-readable explanation
                    "rule_id": str,  # Matched rule id ("" when unmatched)
                }

            Invalid draft rules are ignored rather than raising.
        """
        if command_rules is not None:
            rules = _policy_rules.compile_command_mapping(command_rules)
            return _policy_engine.preview_command_policy(shell_command, rules)

        loaded = _policy_rules.load_permissions_cached(
            self.permissions_config_path
        )
        return _policy_engine.preview_command_policy(shell_command, loaded)

    # -- MCP -------------------------------------------------------------

    def mcp_servers(self) -> tuple[dict[str, object], ...]:
        """Return configured MCP servers merged with their live runtime status.

        Returns:
            ``tuple[dict, ...]`` in config order, each item with keys::

                {
                    "name": str,                        # Unique server name
                    "transport": str,                   # One of Engine.mcp_transport_choices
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
        return self._mcp.server_views()

    async def save_mcp_server(
        self,
        server: Mapping[str, object],
        *,
        existing_name: str | None = None,
    ) -> tuple[str, ...]:
        """Validate, persist, and reload one MCP server configuration.

        Refuses changes while any owned session is actively running a turn.

        Args:
            server: Dict describing the server::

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
                Unknown fields raise ``ValueError``.

            existing_name: Existing server name when editing or renaming.

        Raises:
            ValueError: If the server spec is invalid, unknown fields are
                supplied, or a name conflicts/does not exist.
            RuntimeError: If the engine is closed or a conversation is busy.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._require_idle("change MCP servers")
        return await self._mcp.save_server(
            _mcp.parse_mcp_server_spec(server), existing_name=existing_name
        )

    async def set_mcp_server_enabled(
        self, server_name: str, enabled: bool
    ) -> tuple[str, ...]:
        """Set one configured MCP server's enabled flag and reload connections.

        Refuses changes while any owned session is actively running a turn.

        Raises:
            ValueError: If ``server_name`` does not exist.
            RuntimeError: If the engine is closed or a conversation is busy.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._require_idle("change MCP servers")
        return await self._mcp.toggle_server(server_name, enabled)

    async def delete_mcp_server(self, server_name: str) -> tuple[str, ...]:
        """Delete a configured MCP server from ``mcp.json`` and reload connections.

        Refuses changes while any owned session is actively running a turn.

        Raises:
            ValueError: If ``server_name`` does not exist.
            RuntimeError: If the engine is closed or a conversation is busy.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._require_idle("change MCP servers")
        return await self._mcp.delete_server(server_name)

    async def reload_mcp(self) -> tuple[str, ...]:
        """Re-read ``mcp.json`` from disk and reconnect all enabled servers.

        Refuses changes while any owned session is actively running a turn.

        Raises:
            RuntimeError: If the engine is closed or a conversation is busy.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._require_idle("reload MCP servers")
        return await self._mcp.reload()


class Session:
    """Host-facing handle for one conversation.

    Strict 3-state lifecycle:
    ``created`` (views and settings usable) -> ``open`` (bound UI & active
    turns) -> ``closed`` (stopped hooks, detached UI & released HTTP client).

    In ``created`` and ``open`` states views (``snapshot``,
    ``context_usage``, ``commands``, ``suggest_files``, ``skills``) and
    settings mutators (``switch_agent``, ``set_reasoning_effort``,
    ``set_web_search_enabled``, ``set_connection``) work while idle;
    ``submit`` and ``compact`` require ``open``. ``closed`` is terminal.

    Created or restored through :class:`Engine`. Call :meth:`open` once with UI
    callbacks, drive turns via :meth:`submit`, and release via :meth:`close`
    (or let :meth:`Engine.close` shut down every remaining session).
    """

    def __init__(
        self,
        runtime: _SessionRuntime,
        *,
        _detach: Callable[[Session], None] | None = None,
    ) -> None:
        """Internal constructor: create sessions through :class:`Engine`.

        Do not instantiate directly; use :meth:`Engine.create_session` or
        :meth:`Engine.restore_sessions` so the session is tracked and
        persisted correctly.
        """
        self._runtime = runtime
        self._state: Literal["created", "open", "closed"] = "created"
        self._detach = _detach

    @property
    def session_id(self) -> str:
        """Stable opaque identifier for this conversation."""
        return self._runtime.session_id

    @property
    def busy(self) -> bool:
        """``True`` while a model turn or compaction is actively executing."""
        return self._runtime.busy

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
        on_text: Callable[[str], None],
        on_tool: Callable[[str, dict[str, object], str | None], None],
        on_confirm: Callable[[str, dict[str, object]], Awaitable[bool | str]],
        on_tool_result: Callable[[str, str, str | None], None],
        on_thinking: Callable[[str], None] | None = None,
        on_notice: Callable[[str], None] | None = None,
        on_usage: Callable[[], None] | None = None,
        on_ask_user: (
            Callable[[dict[str, object]], Awaitable[dict[str, object]]] | None
        ) = None,
    ) -> None:
        """Bind UI callbacks, warm the shell environment, and open the session.

        Must be called once on a ``created`` session before :meth:`submit` /
        :meth:`compact`. Transitions the session to ``open``. Raises
        ``RuntimeError`` if the session is already open or closed. If startup
        fails, UI bindings are rolled back cleanly so the session remains in
        ``created`` state.

        Callbacks (all synchronous except ``on_confirm``):
            on_text(delta): Streamed assistant text chunk.
            on_tool(tool_name, tool_args, tool_call_id): Tool invocation started.
            on_confirm(tool_name, tool_args) -> Awaitable[bool | str]:
                Interactive approval prompt. Return values are normalized as:
                ``True`` / ``"allow_once"`` -> allow once;
                ``"allow_session"`` -> allow and remember the exact requested
                target for this session in memory;
                ``False`` / ``"deny"`` / any other value -> deny.
            on_tool_result(tool_name, result, tool_call_id): Tool execution
                finished (always follows a matching ``on_tool``).
            on_thinking(delta): Optional streamed reasoning chunk.
            on_notice(text): Optional informational/status notice (e.g.
                command output, compaction result, or startup warnings).
            on_usage(): Optional signal that :meth:`context_usage` changed;
                call :meth:`context_usage` to pull the fresh values.
            on_ask_user(request) -> Awaitable[dict[str, object]]:
                Optional interactive prompt used by the ``ask_user`` tool.
                ``request`` has keys ``"question"`` (str), ``"options"``
                (list of ``{"label": str, "detail": str}``), ``"allow_free_text"``
                (bool), and ``"default_if_no_answer"`` (str). Return a dict
                with ``"answer"`` (str) and ``"selected_option"``
                (the chosen option label, or None for free text); an optional
                boolean ``"timed_out"`` is honored. The answer is returned to
                the model as the ask_user tool result in the same turn. When
                omitted, ask_user returns ``default_if_no_answer`` immediately
                with ``timed_out: true``.
        """
        if self._state == "closed":
            raise RuntimeError("Session is closed")
        if self._state == "open":
            raise RuntimeError("Session is already open")
        self._runtime.bind_ui_bridge(
            _UIBridge(
                on_text=on_text,
                on_tool=on_tool,
                on_confirm=on_confirm,
                on_tool_result=on_tool_result,
                on_thinking=on_thinking,
                on_notice=on_notice,
                on_usage=on_usage,
                on_ask_user=on_ask_user,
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
        detach = self._detach
        self._detach = None
        if detach is not None:
            detach(self)
        await self._runtime.close()

    # -- turns -----------------------------------------------------------

    async def submit(self, text: str) -> str | None:
        """Handle one user input (slash command, ``@file`` mention, or prompt).

        Requires the session to be ``open``. Streamed output and notes are
        delivered through the callbacks bound in :meth:`open`; a UI that binds
        callbacks should treat those as the display channel and may ignore the
        return value.

        Returns:
            ``str`` final assistant reply for a model turn (for non-streaming
            callers and tests), or ``None`` when handled locally (slash
            command; its feedback is emitted via ``on_notice``).

        Raises:
            RuntimeError: If the session is not open.
        """
        self._require_open()
        return await self._runtime.submit(text)

    async def compact(self) -> str:
        """Summarize earlier messages to free context budget.

        Requires the session to be ``open``. The returned text is identical to
        the message emitted through ``on_notice`` when bound (including
        ``"Nothing to compact"`` when history was not changed).

        Returns:
            Human-readable result string (e.g. ``"Compacted 6 messages..."`` or
            ``"Nothing to compact"``).

        Raises:
            RuntimeError: If the session is not open.
        """
        self._require_open()
        return (
            _context.format_compaction_result(await self._runtime.compact())
            or "Nothing to compact"
        )

    # -- settings --------------------------------------------------------

    def switch_agent(self, agent_name: str) -> None:
        """Switch active agent profile while idle.

        Args:
            agent_name: Must be in ``snapshot()["agent_names"]``.

        Raises:
            RuntimeError: If the session is closed or busy.
            ValueError: If ``agent_name`` is unknown.
        """
        self._require_mutable()
        self._runtime.switch_agent(agent_name)

    def set_reasoning_effort(self, reasoning_effort: str) -> None:
        """Set reasoning effort while idle.

        Args:
            reasoning_effort: One of ``Engine.reasoning_effort_choices``.

        Raises:
            RuntimeError: If the session is closed or busy.
            ValueError: If ``reasoning_effort`` is unknown.
        """
        self._require_mutable()
        self._runtime.set_reasoning_effort(reasoning_effort)

    def set_web_search_enabled(self, enabled: bool) -> None:
        """Toggle opt-in web tools (``web_search`` / ``web_fetch``) while idle.

        Raises:
            RuntimeError: If the session is closed or busy.
            ValueError: If ``enabled`` is not a boolean.
        """
        self._require_mutable()
        self._runtime.set_web_search_enabled(enabled)

    def set_connection(self, connection_name: str) -> None:
        """Switch this conversation's saved LLM connection while idle.

        Args:
            connection_name: Must match one entry from
                :meth:`Engine.connections`, or ``""`` to clear the pin and
                follow the default connection. The selection is stored in the
                session archive when saved.

        Raises:
            RuntimeError: If the session is closed or busy.
            ValueError: If ``connection_name`` is unknown (and not ``""``).
        """
        self._require_mutable()
        self._runtime.set_connection(connection_name)

    # -- views -----------------------------------------------------------

    def snapshot(self) -> dict[str, object]:
        """Return a read-only snapshot of live session settings.

        ``connection_name`` is the effective active connection, resolved from
        the session's pinned connection or the engine default (``""`` when no
        connections are configured).

        Returns:
            ``dict`` with keys::

                {
                    "agent_names": tuple[str, ...],   # Available profiles
                    "agent_name": str,                # Active profile name
                    "model": str,                     # Active model identifier
                    "connection_name": str,           # Effective connection ("" if none)
                    "reasoning_effort": str,          # One of Engine.reasoning_effort_choices
                    "workspace": str,                 # Resolved workspace directory
                    "web_search_enabled": bool,       # Whether web tools are enabled
                    "approval": str,                  # Active mode: "plan" | "build" | "auto"
                }
        """
        data = asdict(self._runtime.snapshot())
        approval = data.pop("approval")
        data["model"] = data.pop("model_name")
        data["workspace"] = str(data["workspace"])
        data["approval"] = (
            approval.value if hasattr(approval, "value") else str(approval)
        )
        return data

    def context_usage(self) -> dict[str, object]:
        """Return token usage and prompt-cache statistics for this session.

        Returns:
            ``dict`` with keys::

                {
                    "last_prompt_tokens": int,        # Most recent request prompt tokens
                    "last_completion_tokens": int,    # Most recent request completion tokens
                    "total_cached_tokens": int,       # Session-cumulative cached prompt tokens
                    "cache_hit_ratio": float | None,  # Cached / prompt ratio (cumulative), or None
                    "context_tokens": int,            # Effective tokens currently in context
                    "context_window": int,            # Configured context window limit
                    "context_ratio": float,           # context_tokens / context_window
                    "estimated": bool,                # True before provider usage is observed
                }
        """
        raw = asdict(self._runtime.context_usage())
        return {
            "last_prompt_tokens": raw["prompt_tokens"],
            "last_completion_tokens": raw["completion_tokens"],
            "total_cached_tokens": raw["cached_tokens"],
            "cache_hit_ratio": raw["cache_hit_ratio"],
            "context_tokens": raw["context_tokens"],
            "context_window": raw["window"],
            "context_ratio": raw["ratio"],
            "estimated": raw["estimated"],
        }

    def commands(self) -> tuple[dict[str, object], ...]:
        """Return the slash-command tree for composer autocomplete.

        Returns:
            ``tuple[dict, ...]`` where each node has keys::

                {
                    "name": str,                       # Segment name, e.g. "compact" or "skill"
                    "path": str,                       # Full path without "/", e.g. "skill/demo"
                    "description": str,                # Short description
                    "executable": bool,                # True for leaf command, False for group
                    "children": tuple[dict, ...],      # Nested child nodes (same shape)
                }
        """

        def project(info: _CommandInfo) -> dict[str, object]:
            return {
                "name": info.name,
                "path": info.path,
                "description": info.summary,
                "executable": info.executable,
                "children": tuple(project(child) for child in info.children),
            }

        return tuple(project(info) for info in self._runtime.commands())

    def suggest_files(self, query: str) -> tuple[str, ...]:
        """Return workspace-relative file paths matching ``query`` for ``@`` mentions.

        Matching is a case-sensitive substring test over workspace-relative
        paths; ``query`` does not need a leading ``@``. At most 50 candidates
        are returned.
        """
        return self._runtime.suggest_files(query)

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
        return tuple(asdict(skill) for skill in self._runtime.skills())
