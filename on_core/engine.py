"""Application-level coordinator: public Engine facade.

All data crossing this boundary is plain Python built-in types (dict / tuple /
primitives); frontends never import on_core._internal.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Literal

from . import version as _version
from ._internal import config as _config
from ._internal import constants as _constants
from ._internal import llm as _llm
from ._internal import mcp as _mcp
from ._internal import permissions as _permissions
from ._internal import persistence as _persistence
from ._internal import session as _session
from ._internal.hook import HookDispatcher as _HookDispatcher
from .session import Session

__all__ = ["Engine"]

_LIVE_CONFIG_SCOPE = "live_config"
_LIVE_RULES_SCOPE = "live_rules"
_SERVICE_IDLE_SCOPE = "service_idle"
_SETTINGS_CAPABILITY_SCOPES = (
    ("runtime_config", _LIVE_CONFIG_SCOPE),
    ("connections", _LIVE_CONFIG_SCOPE),
    ("permissions", _LIVE_RULES_SCOPE),
    ("mcp_servers", _SERVICE_IDLE_SCOPE),
)


class Engine:
    """Single application-level coordinator over ``on_core._internal``.

    Owns configuration, user paths, session creation/persistence, and MCP
    lifecycle. Every frontend creates one ``Engine`` instance at startup, awaits
    :meth:`start` (or uses ``async with Engine() as engine:``), and awaits
    :meth:`shutdown` on exit (which automatically closes any remaining active
    sessions before shutting down shared services).

    Lifecycle: ``created -> running -> terminated``. Read-only config/path/static
    queries and :meth:`status` work in any state; session/config/MCP operations
    require ``running``. ``start()`` is idempotent while running. ``terminated``
    is terminal: a shut-down engine cannot be started again (create a new
    ``Engine`` for a new application run). ``shutdown()`` releases session
    tasks/clients and MCP connections and is idempotent; all previously returned
    ``Session`` handles become inert closed tombstones.

    Settings mutation contract:
      * runtime config, connections and permissions are live-safe; busy
        sessions apply config/connection changes at their operation boundary,
        and permission files take effect on the next tool authorization
      * MCP server mutations require no active conversation (``service_idle``)
      * :meth:`settings_capabilities` reads the same scope gate used to enforce
        every write, so UI availability cannot drift from core policy
    """

    # Static version label and option bounds supported by core.
    version_label = _version.DISPLAY_VERSION
    reasoning_effort_choices = _constants.EFFORT_CHOICES
    mcp_transport_choices = _mcp.MCP_TRANSPORT_CHOICES
    compact_at_percent_max = _config.COMPACT_PERCENT_MAX

    def __init__(self) -> None:
        """Initialize the engine using the active application data directory.

        Source checkouts use ``<repo>/.on-harness``; packaged builds use the
        platform user directory.
        """
        self._config_store = _config.ConfigStore(
            path=_persistence.config_path()
        )
        self._sessions_dir = _persistence.sessions_dir()
        self._mcp = _mcp.McpManager(_persistence.mcp_path())
        self._hooks = _HookDispatcher()
        self._sessions: dict[str, Session] = {}
        self._state: Literal["created", "running", "terminated"] = "created"

    def _require_running(self) -> None:
        if self._state == "terminated":
            raise RuntimeError("Engine is terminated")
        if self._state != "running":
            raise RuntimeError(
                "Engine is not running; await engine.start() first"
            )

    def _mutation_scope_allows(self, scope: str) -> bool:
        """Return whether one mutation scope is currently allowed."""
        if scope in (_LIVE_CONFIG_SCOPE, _LIVE_RULES_SCOPE):
            return True
        if scope == _SERVICE_IDLE_SCOPE:
            return not any(
                session.busy for session in list(self._sessions.values())
            )
        raise ValueError(f"unknown mutation scope: {scope!r}")

    def _default_connection_configured(self) -> bool:
        conn = self._config_store.config.default_connection_config
        return bool(
            conn is not None
            and conn.model.strip()
            and conn.api_key.strip()
        )

    def status(self) -> dict[str, object]:
        """Return this engine's read-only lifecycle and configuration status.

        Safe to call in any lifecycle state.

        Returns:
            ``dict`` with keys::

                {
                    "state": str,              # "created" | "running" | "terminated"
                    "model_configured": bool,  # default connection can run model turns
                }
        """
        return {
            "state": self._state,
            "model_configured": self._default_connection_configured(),
        }

    def _ensure_mutation_allowed(self, scope: str, action: str) -> None:
        """Enforce one mutation scope; shared by every settings mutator."""
        self._require_running()
        if not self._mutation_scope_allows(scope):
            raise RuntimeError(
                f"Cannot {action} while a conversation is running"
            )

    def settings_capabilities(self) -> dict[str, bool]:
        """Return read-only availability flags for settings groups.

        Requires a running Engine.

        Keys map to user-facing settings areas: ``runtime_config``,
        ``connections``, ``permissions``, and ``mcp_servers``. Values come from
        the same mutation-scope gate that enforces each write, so a stale UI
        can never bypass policy.
        """
        self._require_running()
        return {
            capability_name: self._mutation_scope_allows(scope)
            for capability_name, scope in _SETTINGS_CAPABILITY_SCOPES
        }

    # -- lifecycle -------------------------------------------------------

    async def start(self) -> tuple[str, ...]:
        """Start shared services (seed default permissions, connect enabled MCP servers).

        Lifecycle: ``created -> running``. Calling ``start()`` while already
        running is idempotent and returns ``()``. Calling ``start()`` after
        ``shutdown()`` raises ``RuntimeError`` because ``terminated`` is
        terminal; construct a new :class:`Engine` for a new application run.
        On startup failure, MCP resources are rolled back and the engine
        remains created so ``start()`` can be retried.

        Returns:
            ``tuple[str, ...]`` of non-fatal startup warnings (empty when clean).
        """
        if self._state == "terminated":
            raise RuntimeError("Engine is terminated")
        if self._state == "running":
            return ()
        perm_warnings: list[str] = []
        perm_path = self.permissions_config_path
        try:
            _permissions.ensure_tool_permissions_config()
        except OSError as exc:
            perm_warnings.append(
                f"permissions.json: could not initialize {perm_path}: {exc}"
            )
        _permissions.load_tool_permissions_config(
            warnings=perm_warnings
        )
        try:
            mcp_warnings = await self._mcp.start()
        except BaseException:
            try:
                await self._mcp.close()
            except Exception:  # noqa: BLE001 - best-effort startup rollback
                pass
            raise
        self._state = "running"
        return (*perm_warnings, *mcp_warnings)

    async def shutdown(self) -> None:
        """Close every remaining active session owned by this Engine, then shut down MCP.

        Idempotent and safe to call on application exit even if some sessions
        were already closed individually. Releases owned session tasks/clients
        and shared MCP connections; ``terminated`` is terminal (use a new
        :class:`Engine` to start again). All previously returned
        :class:`Session` handles become inert closed tombstones and are
        detached from this engine; frontends should drop those references.
        """
        if self._state == "terminated":
            return
        self._state = "terminated"
        for session in list(self._sessions.values()):
            try:
                await session.close()
            except Exception:  # noqa: BLE001 - best-effort cleanup across sessions
                pass
        self._sessions.clear()
        await self._mcp.close()

    async def __aenter__(self) -> Engine:
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.shutdown()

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
        config = self._config_store.config
        return {
            "default_connection": config.default_connection,
            "context_window": config.context_window,
            "compact_at_percent": config.compact_at_percent,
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

    def update_runtime_config(
        self,
        *,
        context_window: int | None = None,
        compact_at_percent: int | None = None,
    ) -> None:
        """Update runtime context limits, persist, and sync live sessions.

        Allowed while conversations run: busy sessions keep their active
        limits until the current operation completes, then apply the update.
        Only passed keyword arguments are modified; omitted arguments (or
        ``None``) stay unchanged. Connections and ``default_connection`` are
        managed by the connection methods.

        Raises:
            ValueError: If a supplied value is invalid.
            RuntimeError: If the engine is terminated.

        Returns:
            ``None``. Read the updated values from :attr:`config`.
        """
        self._ensure_mutation_allowed(
            _LIVE_CONFIG_SCOPE, "update runtime configuration"
        )
        self._config_store.update(
            context_window=context_window,
            compact_at_percent=compact_at_percent,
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
        self._require_running()
        config = self._config_store.config
        default = config.default_connection_config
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
            for conn in config.connections
        )

    def save_connection(
        self,
        connection: Mapping[str, object],
        *,
        existing_name: str | None = None,
        set_default: bool = False,
    ) -> None:
        """Add or update one saved connection, persist, and sync live sessions.

        Allowed while conversations run: idle sessions rebind immediately;
        busy sessions keep their current client for the active turn and switch
        at the next safe boundary.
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
            RuntimeError: If the engine is terminated.

        Returns:
            ``None``. Read the updated list from :meth:`connections`.
        """
        self._ensure_mutation_allowed(_LIVE_CONFIG_SCOPE, "update connections")
        config = self._config_store.config
        conns, default, renamed = _llm.save_connection_config(
            config.connections,
            config.default_connection,
            connection,
            existing_name=existing_name,
            set_default=set_default,
        )
        updated = replace(
            config, connections=conns, default_connection=default
        )
        self._config_store.replace(updated, renamed_connection=renamed)

    def delete_connection(self, connection_name: str) -> None:
        """Delete one saved connection, persist, and sync live sessions.

        Sessions pinned to the deleted connection fall back to the new default.
        Allowed while conversations run: busy sessions switch at their next
        safe boundary.

        Raises:
            ValueError: If ``connection_name`` does not exist.
            RuntimeError: If the engine is terminated.

        Returns:
            ``None``. Read the updated list from :meth:`connections`.
        """
        self._ensure_mutation_allowed(_LIVE_CONFIG_SCOPE, "delete connections")
        config = self._config_store.config
        conns, default = _llm.delete_connection_config(
            config.connections,
            config.default_connection,
            connection_name,
        )
        updated = replace(
            config, connections=conns, default_connection=default
        )
        self._config_store.replace(updated)

    def set_default_connection(self, connection_name: str) -> None:
        """Set one saved connection as the default for new conversations.

        Allowed while conversations run: busy sessions switch at their next
        safe boundary.

        Raises:
            ValueError: If ``connection_name`` does not exist.
            RuntimeError: If the engine is terminated.

        Returns:
            ``None``. Read the updated list from :meth:`connections`.
        """
        self._ensure_mutation_allowed(
            _LIVE_CONFIG_SCOPE, "change default connection"
        )
        config = self._config_store.config
        default = _llm.set_default_connection_config(
            config.connections, connection_name
        )
        updated = replace(config, default_connection=default)
        self._config_store.replace(updated)

    # -- sessions & persistence ------------------------------------------

    def _wrap(self, runtime: _session.SessionOrchestrator) -> Session:
        def _detach(closed: Session) -> None:
            if self._sessions.get(closed.session_id) is closed:
                self._sessions.pop(closed.session_id, None)

        session = Session(runtime, _detach=_detach)
        self._sessions[session.session_id] = session
        return session

    def _create_orchestrator(
        self,
        state: _session.SessionArchive,
    ) -> _session.SessionOrchestrator:
        return _session.SessionOrchestrator(
            self._config_store,
            state,
            mcp_manager=self._mcp,
            hooks=self._hooks,
        )

    def create_session(self, workspace: Path | str) -> Session:
        """Create a new ``created`` primary :class:`Session`.

        Args:
            workspace: Working directory for file and shell tools.

        Returns:
            A fresh :class:`Session` wired to this ``Engine``'s config and MCP.
            Views and settings mutators work immediately; call
            ``await session.open(...)`` before running turns. The frontend
            should hold this live handle for the lifetime of the open
            conversation and drop it after ``Session.close()`` / deletion (do not
            reuse closed handles across engine restarts).
        """
        self._require_running()
        state = _session.new_session_archive(workspace)
        return self._wrap(self._create_orchestrator(state))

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
              Each call returns fresh live handles; drop references to handles
              from an earlier terminated engine or closed session rather than reusing them.
            - ``warnings``: ``list[str]`` of non-fatal restore notices.
        """
        self._require_running()
        fallback = (
            Path(fallback_workspace).expanduser()
            if fallback_workspace is not None
            else None
        )
        warnings: list[str] = []
        order = _session.read_index(self._sessions_dir, warnings)
        sessions: list[tuple[Session, dict[str, object]]] = []

        for session_id in order:
            loaded = _session.read_record(
                self._sessions_dir, session_id, warnings
            )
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
                state = _session.decode_archive(archive)
                state = replace(
                    state, workspace=Path(workspace).expanduser()
                )
                runtime = self._create_orchestrator(state)
                session = self._wrap(runtime)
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
            RuntimeError: If the engine is terminated, the session is busy, or
                ``metadata`` cannot be serialized.
        """
        self._require_running()
        live = self._require_live_session(session)
        if live.busy:
            raise RuntimeError("Cannot save a session while a turn is running")
        _session.save(
            self._sessions_dir,
            live.session_id,
            live._orchestrator.snapshot().workspace,
            live._orchestrator.export_archive(),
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
            RuntimeError: If the engine is terminated or the live session is busy.
        """
        self._require_running()
        session_id = (
            session.session_id if isinstance(session, Session) else session
        )
        live = self._sessions.get(session_id)
        if isinstance(session, Session) and live is not session:
            raise ValueError(f"Unknown session: {session_id!r}")
        if live is not None and live.busy:
            raise RuntimeError("Cannot delete a session while a turn is running")
        _session.remove(self._sessions_dir, session_id)

    def _require_live_session(self, session: Session | str) -> Session:
        """Resolve a Session handle or id to this Engine's tracked live handle."""
        if isinstance(session, Session):
            live = self._sessions.get(session.session_id)
            if live is not session:
                raise ValueError(f"Unknown session: {session.session_id!r}")
            return live
        live = self._sessions.get(session)
        if live is None:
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
                    "shell_rules": {
                        "deny": tuple[str, ...],
                        "confirm": tuple[str, ...],
                    },
                    "default_shell_rules": {
                        "deny": tuple[str, ...],
                        "confirm": tuple[str, ...],
                    },
                    "warnings": tuple[str, ...],
                }
        """
        self._require_running()
        shell_rules, warnings = (
            _permissions.read_tool_permissions_shell()
        )
        defaults = _permissions.default_tool_permissions_shell()
        return {
            "exists": self.permissions_config_path.exists(),
            "is_default": not warnings and shell_rules == defaults,
            "shell_rules": shell_rules,
            "default_shell_rules": defaults,
            "warnings": warnings,
        }

    def save_permissions(
        self,
        shell_rules: Mapping[str, Sequence[str]],
    ) -> None:
        """Validate and atomically write shell command rules to ``permissions.json``.

        Allowed while conversations run: the next tool authorization reads the
        updated rules. Temporary approvals stored on a session are session-owned:
        saving global rules does not clear them, but any new DENY/CONFIRM rule
        takes precedence over them.

        Args:
            shell_rules: Mapping with optional ``"deny"`` and ``"confirm"``
                keys, each holding a sequence of rule strings.

        Raises:
            ValueError: If a rule or the mapping shape is invalid.
            RuntimeError: If the engine is terminated.

        Returns:
            ``None``. Read the normalized result from :meth:`permissions`.
        """
        self._ensure_mutation_allowed(_LIVE_RULES_SCOPE, "update permissions")
        _permissions.save_tool_permissions_shell(shell_rules)

    def reset_permissions(self) -> None:
        """Reset ``permissions.json`` to built-in defaults.

        Allowed while conversations run; the next tool authorization reads the
        reset rules. This resets global rules only. Temporary approvals already
        stored on a live session are session-owned and are not cleared here.

        Raises:
            RuntimeError: If the engine is terminated.

        Returns:
            ``None``. Read the reset result from :meth:`permissions`.
        """
        self._ensure_mutation_allowed(_LIVE_RULES_SCOPE, "reset permissions")
        _permissions.reset_tool_permissions_shell()

    def reload_permissions(self) -> tuple[str, ...]:
        """Re-read ``permissions.json`` from disk and return any warnings.

        Allowed while conversations run; future tool calls query the reloaded
        rules. Temporary approvals already stored on a live session are
        session-owned and are not cleared here.

        Raises:
            RuntimeError: If the engine is terminated.

        Returns:
            ``tuple[str, ...]`` of non-fatal parse warnings (empty when clean).
        """
        self._ensure_mutation_allowed(_LIVE_RULES_SCOPE, "reload permissions")
        warnings: list[str] = []
        _permissions.reload_tool_permissions_config(
            warnings=warnings
        )
        return tuple(warnings)

    def preview_shell_permission(
        self,
        shell_command: str,
        *,
        shell_rules: Mapping[str, Sequence[str]] | None = None,
    ) -> dict[str, dict[str, str]]:
        """Evaluate one shell command across ``plan``, ``confirm``, and ``auto``.

        Args:
            shell_command: Shell command text to evaluate.
            shell_rules: Optional draft rule mapping (same shape as
                :meth:`save_permissions`) to preview without writing. When
                ``None``, the rules currently loaded from ``permissions.json``
                are used (falling back to built-in strict defaults in ``auto``
                when ``permissions.json`` is unavailable).

        Returns:
            ``dict`` keyed by mode (``"plan"``, ``"confirm"``, ``"auto"``), each
            value a dict with keys::

                {
                    "action": str,   # "allow" | "confirm" | "deny"
                    "stage": str,    # Decision branch: "mode_gate" | "rule" |
                                     # "session_allow" | "auto_allow" |
                                     # "unmatched" | "missing_command" |
                                     # "default_allow"
                    "reason": str,   # Human-readable explanation
                    "rule_id": str,  # Opaque matched rule id ("" when unmatched)
                }

            ``stage`` identifies which policy branch produced the decision so
            UIs can present it without parsing ``rule_id``. Invalid draft rules
            are ignored rather than raising.
        """
        self._require_running()
        if shell_rules is not None:
            rules = _permissions.compile_tool_shell_rules(
                shell_rules
            )
            return _permissions.preview_shell_tool_permission(
                shell_command, rules
            )

        loaded = _permissions.load_tool_permissions_cached()
        return _permissions.preview_shell_tool_permission(
            shell_command, loaded
        )

    def validate_shell_permission_rule(
        self,
        action: str,
        pattern: str,
    ) -> dict[str, object]:
        """Validate one shell ``deny`` / ``confirm`` rule without writing.

        Uses the same syntax and error messages as :meth:`save_permissions`,
        so frontends can show inline feedback without reimplementing the rule
        compiler.

        Args:
            action: Rule bucket, ``"deny"`` or ``"confirm"``.
            pattern: Rule pattern text (wildcard syntax or ``re:`` regex).

        Returns:
            ``dict`` with keys::

                {
                    "valid": bool,    # True when the rule can be saved
                    "pattern": str,   # Trimmed pattern, "" when invalid
                    "error": str,     # Validation error, "" when valid
                }

            Invalid rules are returned in the result instead of raising so
            callers can display the error inline.

        Raises:
            RuntimeError: If the engine is not running or is terminated.
        """
        self._require_running()
        try:
            normalized = _permissions.validate_tool_shell_pattern(
                action, pattern
            )
        except ValueError as exc:
            return {"valid": False, "pattern": "", "error": str(exc)}
        return {"valid": True, "pattern": normalized, "error": ""}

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
        self._require_running()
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
            RuntimeError: If the engine is terminated or a conversation is busy.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._ensure_mutation_allowed(
            _SERVICE_IDLE_SCOPE, "change MCP servers"
        )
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
            RuntimeError: If the engine is terminated or a conversation is busy.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._ensure_mutation_allowed(
            _SERVICE_IDLE_SCOPE, "change MCP servers"
        )
        return await self._mcp.toggle_server(server_name, enabled)

    async def delete_mcp_server(self, server_name: str) -> tuple[str, ...]:
        """Delete a configured MCP server from ``mcp.json`` and reload connections.

        Refuses changes while any owned session is actively running a turn.

        Raises:
            ValueError: If ``server_name`` does not exist.
            RuntimeError: If the engine is terminated or a conversation is busy.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._ensure_mutation_allowed(
            _SERVICE_IDLE_SCOPE, "change MCP servers"
        )
        return await self._mcp.delete_server(server_name)

    async def reload_mcp(self) -> tuple[str, ...]:
        """Re-read ``mcp.json`` from disk and reconnect all enabled servers.

        Refuses changes while any owned session is actively running a turn.

        Raises:
            RuntimeError: If the engine is terminated or a conversation is busy.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._ensure_mutation_allowed(
            _SERVICE_IDLE_SCOPE, "reload MCP servers"
        )
        return await self._mcp.reload()
