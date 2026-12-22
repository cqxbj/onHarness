"""Application-level coordinator: public Engine facade.

Query and configuration results are frozen dataclasses from :mod:`on_core.views`,
input specs also accept typed dataclasses from :mod:`on_core.views` (or plain
mappings), and hook events are frozen dataclasses from :mod:`on_core.events`.
Frontends never import ``on_core._internal``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import fields, is_dataclass, replace
from pathlib import Path
from typing import Literal

from . import _internal, events, views
from . import version as _version
from .session import Session

# Internal modules used by this public facade (see on_core/_internal/__init__.py).
_session = _internal.loop
_session_store = _internal.session_store
_mcp = _internal.mcp
_llm = _internal.llm
_permissions_decision = _internal.permissions_decision
_permissions_rules = _internal.permissions_rules
_permissions_store = _internal.permissions_store
_HookDispatcher = _internal.HookDispatcher
_HookEventSpec = _internal.HookEventSpec
_memory = _internal.memory
_skills = _internal.skills
_config = _internal.config
_constants = _internal.constants
_persistence = _internal.persistence
_host_tool = _internal.host_tools

__all__ = ["Engine"]

_LIVE_CONFIG_SCOPE = "live_config"
_LIVE_RULES_SCOPE = "live_rules"
_LIVE_MEMORY_SCOPE = "live_memory"
_LIVE_SKILLS_SCOPE = "live_skills"
_SERVICE_IDLE_SCOPE = "service_idle"
_SETTINGS_CAPABILITY_SCOPES = (
    ("runtime_config", _LIVE_CONFIG_SCOPE),
    ("connections", _LIVE_CONFIG_SCOPE),
    ("permissions", _LIVE_RULES_SCOPE),
    ("skills", _LIVE_SKILLS_SCOPE),
    ("mcp_servers", _SERVICE_IDLE_SCOPE),
    ("memories", _LIVE_MEMORY_SCOPE),
)


def _spec_mapping(spec: object, *, omit_none: bool = False) -> Mapping[str, object]:
    """Convert a typed view spec dataclass to a plain field mapping."""
    if isinstance(spec, Mapping):
        return spec
    if is_dataclass(spec) and not isinstance(spec, type):
        payload: dict[str, object] = {}
        for field in fields(spec):
            value = getattr(spec, field.name)
            if omit_none and value is None:
                continue
            payload[field.name] = value
        return payload
    raise TypeError(f"unsupported spec type: {type(spec).__name__}")


def _memory_view(entry: _memory.MemoryEntry) -> views.MemoryOutput:
    """Project one internal memory record to the public view contract."""
    return views.MemoryOutput(
        id=entry.id,
        content=entry.content,
        scope=entry.scope.value,
        project=entry.project,
        kind=entry.kind.value,
        tags=entry.tags,
        pinned=entry.pinned,
        source=entry.source.value,
        source_session_id=entry.source_session_id,
        created_at=entry.created_at,
        updated_at=entry.updated_at,
    )

def _provider_preset_view(preset: _config.ProviderPresetInternal) -> views.ProviderPresetOutput:
    """Project one internal provider preset to the public view."""
    return views.ProviderPresetOutput(
        provider=preset.id,
        provider_label=preset.label,
        base_url=preset.base_url,
        model_hint=preset.model_hint,
    )


def _connection_view(
    connection: _config.ConnectionInternal,
    *,
    is_default: bool,
) -> views.ConnectionOutput:
    """Project one saved connection to the public view (never exposing the key)."""
    return views.ConnectionOutput(
        name=connection.name,
        provider=connection.provider,
        provider_label=_config.PROVIDER_LABELS[connection.provider],
        base_url=connection.base_url,
        has_api_key=bool(connection.api_key),
        is_default=is_default,
        default_model=connection.default_model,
        default_context_window=connection.default_context_window,
    )


def _model_option_view(option: _llm.ModelOptionInternal) -> views.ModelOptionOutput:
    """Project one discovered model to the public view."""
    return views.ModelOptionOutput(
        id=option.id,
        name=option.name,
        context=option.context,
        featured=option.featured,
    )


def _quota_window_view(window: _llm.QuotaWindowInternal) -> views.QuotaWindowOutput:
    """Project one provider quota window to the public view."""
    return views.QuotaWindowOutput(
        label=window.label,
        percent=window.percent,
        status=window.status,
        resets_at=window.resets_at,
    )


def _connection_usage_view(usage: _llm.ConnectionUsageInternal) -> views.ConnectionUsageOutput:
    """Project provider quota usage to the public view."""
    return views.ConnectionUsageOutput(
        windows=tuple(_quota_window_view(window) for window in usage.windows)
    )


def _shell_rules_view(shell_rules: Mapping[str, Sequence[str]]) -> views.ShellRules:
    """Project raw deny/confirm shell rule lists to the public view."""
    return views.ShellRules(
        deny=tuple(shell_rules.get("deny", ())),
        confirm=tuple(shell_rules.get("confirm", ())),
    )


def _permissions_view(
    *,
    path: str,
    exists: bool,
    is_default: bool,
    shell_rules: Mapping[str, Sequence[str]],
    default_shell_rules: Mapping[str, Sequence[str]],
    warnings: Sequence[str],
) -> views.PermissionsOutput:
    """Project a permissions store snapshot to the public view."""
    return views.PermissionsOutput(
        path=path,
        exists=exists,
        is_default=is_default,
        shell_rules=_shell_rules_view(shell_rules),
        default_shell_rules=_shell_rules_view(default_shell_rules),
        warnings=tuple(warnings),
    )


def _permission_decision_view(
    decision: _permissions_decision.ToolPermissionDecision,
) -> views.PermissionDecisionOutput:
    """Project one internal permission decision to the public view."""
    return views.PermissionDecisionOutput(
        action=decision.action.value,
        stage=decision.stage,
        reason=decision.reason,
        rule_id=decision.rule_id,
    )


def _shell_preview_view(
    raw: Mapping[str, _permissions_decision.ToolPermissionDecision],
) -> views.ShellPermissionPreviewOutput:
    """Project plan/confirm/auto shell preview decisions to the public view."""
    return views.ShellPermissionPreviewOutput(
        plan=_permission_decision_view(raw["plan"]),
        confirm=_permission_decision_view(raw["confirm"]),
        auto=_permission_decision_view(raw["auto"]),
    )


def _skill_view(info: _skills.SkillInternal) -> views.SkillOutput:
    """Project one discovered skill to the public view."""
    return views.SkillOutput(name=info.name, description=info.description, scope=info.scope)


def _mcp_server_view(
    config: _mcp.McpServerInternal,
    status: _mcp.McpServerStatus | None,
) -> views.McpServerOutput:
    """Merge one MCP server's config and live status into the public view."""
    if status is not None:
        state = status.state
        tools = tuple(tool.tool_name for tool in status.tools)
        error = status.error
    else:
        state = "disabled" if not config.enabled else "connecting"
        tools = ()
        error = ""
    return views.McpServerOutput(
        name=config.name,
        transport=config.transport,
        command=config.command,
        args=config.args,
        env=config.env,
        cwd=config.cwd,
        url=config.url,
        headers=config.headers,
        enabled=config.enabled,
        auto_approve=config.auto_approve,
        timeout_s=config.timeout_s,
        state=state,
        tools=tools,
        error=error,
    )


def _hook_event_view(spec: _HookEventSpec, fields: Sequence[str]) -> views.HookEventOutput:
    """Project one supported hook event's metadata to the public view."""
    return views.HookEventOutput(
        name=spec.name,
        description=spec.description,
        veto=spec.veto,
        fields=tuple(fields),
    )


def _restored_session_view(
    session: Session,
    metadata: dict[str, object],
) -> views.RestoredSessionOutput:
    """Pair one live restored Session handle with its stored metadata."""
    return views.RestoredSessionOutput(session=session, metadata=metadata)


def _restore_result_view(
    sessions: Sequence[views.RestoredSessionOutput] = (),
    warnings: Sequence[str] = (),
) -> views.RestoreSessionsOutput:
    """Project restored sessions and warnings to the public result view."""
    return views.RestoreSessionsOutput(
        sessions=tuple(sessions),
        warnings=tuple(warnings),
    )


class Engine:
    """Single application-level coordinator over ``on_core._internal``.

    Owns configuration, user paths, session creation/persistence, long-term
    memory, and MCP lifecycle. Every frontend creates one ``Engine`` instance
    at startup, awaits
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
      * runtime config, connections, permissions, skills, and memories are live-safe;
        busy sessions apply config/connection changes at their operation
        boundary, permission files take effect on the next tool authorization,
        and memory edits are visible to the next model turn
      * MCP server mutations require no active conversation (``service_idle``)
      * :meth:`settings_capabilities` reads the same scope gate used to enforce
        every write, so UI availability cannot drift from core policy
      * Pure writes return ``None`` and raise on validation/runtime failure;
        operations that may produce non-fatal warnings (``start``, ``reload_*``,
        MCP mutations) return ``tuple[str, ...]``
      * :meth:`subscribe` emits domain change notices (including background
        agent ``memory_write`` updates)
    """

    # Static version label and option bounds supported by core.
    version_label = _version.DISPLAY_VERSION
    reasoning_effort_choices = _constants.EFFORT_CHOICES
    mcp_transport_choices = _mcp.MCP_TRANSPORT_CHOICES
    compact_at_percent_max = _config.COMPACT_PERCENT_MAX
    context_window_max = _constants.WINDOW_MAX

    def __init__(self) -> None:
        """Initialize a local persisted engine using the default data directory.

        Equivalent to :meth:`Engine.local`. Two explicit modes are available:

        * :meth:`Engine.local` (default): reads and writes the local data
          directory (``<repo>/.on-harness``, packaged platform user dir, or a
          custom ``data_dir``). Every ``save_*`` persists to disk.
        * :meth:`Engine.ephemeral`: pure in-memory mode that never reads or
          writes any local data directory.
        """
        self._init_engine(
            mode="local",
            paths=_persistence.DataPaths.default(),
            config=None,
        )

    @classmethod
    def local(cls, data_dir: Path | str | None = None) -> Engine:
        """Create a local persisted engine backed by disk storage.

        Every ``save_*`` mutation persists to ``data_dir`` (or the default
        ``.on-harness`` directory when omitted). For a one-off model or API
        key without touching ``config.json``, pass an ephemeral
        :class:`views.ConnectionInput` to :meth:`create_session` or
        :meth:`Session.set_ephemeral_connection`.

        Args:
            data_dir: Optional custom directory replacing the default
                ``.on-harness`` data directory (useful for multi-profile or
                test isolation).

        Raises:
            TypeError: If ``data_dir`` is neither ``None``, ``str``, nor
                ``Path``.
        """
        if data_dir is not None and not isinstance(data_dir, (str, Path)):
            raise TypeError(
                f"data_dir must be str, Path, or None, got {type(data_dir).__name__}"
            )
        paths = (
            _persistence.DataPaths.from_dir(data_dir)
            if data_dir is not None
            else _persistence.DataPaths.default()
        )
        engine = cls.__new__(cls)
        engine._init_engine(mode="local", paths=paths, config=None)
        return engine

    @classmethod
    def ephemeral(cls, config: views.EngineInput | None = None) -> Engine:
        """Create a pure in-memory engine with zero local disk footprint.

        Never reads from or writes to ``.on-harness/``. Settings mutators
        (connections, runtime config, permissions, memories, MCP) operate in
        memory only. Path properties return ``""``, :meth:`restore_sessions`
        returns an empty :class:`views.RestoreSessionsOutput`, :meth:`save_session`,
        :meth:`delete_session`,
        and user-scoped skill mutations raise ``RuntimeError`` (project skills
        in the workspace still work), and spilled tool outputs go to OS temp
        and are removed when each session closes.

        Args:
            config: Optional :class:`views.EngineInput` specifying initial
                in-memory connections, runtime limits, shell rules, and/or MCP
                servers.

        Raises:
            TypeError: If ``config`` is neither ``None`` nor
                :class:`views.EngineInput`.
            ValueError: If any field inside ``config`` is invalid.
        """
        if config is not None and not isinstance(config, views.EngineInput):
            raise TypeError(
                f"config must be views.EngineInput or None, got {type(config).__name__}"
            )
        engine = cls.__new__(cls)
        engine._init_engine(mode="ephemeral", paths=None, config=config)
        return engine

    def _init_engine(
        self,
        *,
        mode: views.EngineMode,
        paths: _persistence.DataPaths | None,
        config: views.EngineInput | None,
    ) -> None:
        self._mode: views.EngineMode = mode
        self._paths = paths

        initial_core_config: _config.CoreInternal | None = None
        initial_shell_rules: Mapping[str, Sequence[str]] | None = None
        initial_mcp_servers: tuple[_mcp.McpServerInternal, ...] = ()
        if config is not None:
            if isinstance(config.connections, (str, bytes, Mapping)):
                raise ValueError("config.connections must be a sequence of ConnectionInput")
            initial_core_config = _config.build_ephemeral_config(
                connections=[_spec_mapping(item) for item in config.connections],
                default_connection=config.default_connection,
                compact_at_percent=config.compact_at_percent,
            )
            if config.shell_rules is not None:
                initial_shell_rules = _spec_mapping(config.shell_rules)  # type: ignore[assignment]
            if isinstance(config.mcp_servers, (str, bytes, Mapping)):
                raise ValueError("config.mcp_servers must be a sequence of McpServerInput")
            parsed_mcp: list[_mcp.McpServerInternal] = []
            seen_mcp: set[str] = set()
            for item in config.mcp_servers:
                srv = _mcp.parse_mcp_server_spec(_spec_mapping(item))
                if srv.name in seen_mcp:
                    raise ValueError(f"duplicate MCP server name '{srv.name}'")
                seen_mcp.add(srv.name)
                parsed_mcp.append(srv)
            initial_mcp_servers = tuple(parsed_mcp)

        self._config_store = _config.ConfigStore(
            path=paths.config_path if paths is not None else None,
            config=initial_core_config,
        )
        self._permissions = _permissions_store.PermissionStore(
            path=paths.permissions_path if paths is not None else None,
            initial_shell_rules=initial_shell_rules,
        )
        self._last_config = self._config_store.config
        self._sessions_dir: Path | None = paths.sessions_dir if paths is not None else None
        self._user_skills_dir: Path | None = paths.skills_dir if paths is not None else None
        self._change_listeners: list[Callable[[views.SettingsDomain], None]] = []
        self._unsubscribe_config_store = self._config_store.subscribe(
            self._on_config_store_changed
        )
        self._memory = _memory.MemoryManager(
            paths.memories_dir if paths is not None else None,
            on_change=lambda: self._emit_change("memories"),
        )
        self._mcp = _mcp.McpManager(
            config_path=paths.mcp_path if paths is not None else None,
            servers=initial_mcp_servers if paths is None else None,
        )
        self._hooks = _HookDispatcher()
        self._host_tools: dict[str, object] = {}
        self._sessions: dict[str, Session] = {}
        self._state: Literal["created", "running", "terminated"] = "created"

    def _on_config_store_changed(
        self,
        updated: _config.CoreInternal,
        _renamed: tuple[str, str] | None,
    ) -> None:
        previous = self._last_config
        self._last_config = updated
        if updated.compact_at_percent != previous.compact_at_percent:
            self._emit_change("config")
        if (
            updated.connections != previous.connections
            or updated.default_connection != previous.default_connection
        ):
            self._emit_change("connections")

    def subscribe(self, listener: Callable[[views.SettingsDomain], None]) -> Callable[[], None]:
        """Subscribe to settings/domain change notifications.

        Returns an unsubscribe callable. Listener exceptions are isolated so
        subscribers never break core mutations.
        """
        if not callable(listener):
            raise TypeError("listener must be callable")
        self._change_listeners.append(listener)

        def unsubscribe() -> None:
            try:
                self._change_listeners.remove(listener)
            except ValueError:
                pass

        return unsubscribe

    def _emit_change(self, domain: views.SettingsDomain) -> None:
        for listener in tuple(self._change_listeners):
            try:
                listener(domain)
            except Exception:  # noqa: BLE001 - isolate subscriber errors
                pass

    def _require_running(self) -> None:
        if self._state == "terminated":
            raise RuntimeError("Engine is terminated")
        if self._state != "running":
            raise RuntimeError("Engine is not running; await engine.start() first")

    def _mutation_scope_allows(self, scope: str) -> bool:
        """Return whether one mutation scope is currently allowed."""
        if scope in (
            _LIVE_CONFIG_SCOPE,
            _LIVE_RULES_SCOPE,
            _LIVE_MEMORY_SCOPE,
            _LIVE_SKILLS_SCOPE,
        ):
            return True
        if scope == _SERVICE_IDLE_SCOPE:
            return not any(session.busy for session in list(self._sessions.values()))
        raise ValueError(f"unknown mutation scope: {scope!r}")

    def _default_connection_configured(self) -> bool:
        conn = self._config_store.config.default_connection_config
        return bool(conn is not None and conn.api_key.strip() and conn.default_model.strip())

    def status(self) -> views.EngineStatusOutput:
        """Return this engine's read-only lifecycle and configuration status.

        Safe to call in any lifecycle state.

        Returns:
            ``views.EngineStatusOutput`` with ``state`` ("created" | "running" |
            "terminated"), ``model_configured`` (the default connection can
            run model turns), ``mode`` ("local" | "ephemeral"), and
            ``persisted`` (True for local mode, False for ephemeral mode).
        """
        return views.EngineStatusOutput(
            state=self._state,
            model_configured=self._default_connection_configured(),
            mode=self._mode,
            persisted=self._mode == "local",
        )

    def _ensure_mutation_allowed(self, scope: str, action: str) -> None:
        """Enforce one mutation scope; shared by every settings mutator."""
        self._require_running()
        if not self._mutation_scope_allows(scope):
            raise RuntimeError(f"Cannot {action} while a conversation is running")

    def settings_capabilities(self) -> views.SettingsCapabilitiesOutput:
        """Return read-only availability flags for settings groups.

        Requires a running Engine.

        Returns:
            ``views.SettingsCapabilitiesOutput`` with boolean fields
            ``runtime_config``, ``connections``, ``permissions``, ``skills``,
            ``mcp_servers``, and ``memories``. Values come from the same
            mutation-scope gate that enforces each write, so a stale UI can
            never bypass policy.
        """
        self._require_running()
        values = {
            capability_name: self._mutation_scope_allows(scope)
            for capability_name, scope in _SETTINGS_CAPABILITY_SCOPES
        }
        return views.SettingsCapabilitiesOutput(
            runtime_config=values["runtime_config"],
            connections=values["connections"],
            permissions=values["permissions"],
            skills=values["skills"],
            mcp_servers=values["mcp_servers"],
            memories=values["memories"],
        )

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
        perm_warnings = self._permissions.ensure_and_load()
        memory_warnings = self._memory.load()
        try:
            mcp_warnings = await self._mcp.start()
        except BaseException:
            try:
                await self._mcp.close()
            except Exception:  # noqa: BLE001 - best-effort startup rollback
                pass
            raise
        self._state = "running"
        return (*perm_warnings, *memory_warnings, *mcp_warnings)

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
        self._unsubscribe_config_store()
        self._change_listeners.clear()
        await self._mcp.close()
        await _internal.drain_retired_clients()

    async def __aenter__(self) -> Engine:
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.shutdown()

    # -- config & paths --------------------------------------------------

    @property
    def config(self) -> views.RuntimeOutput:
        """Return a snapshot of the active core runtime configuration.

        Returns:
            ``views.RuntimeOutput`` with ``default_connection`` ("" if none)
            and ``compact_at_percent``.
        """
        config = self._config_store.config
        return views.RuntimeOutput(
            default_connection=config.default_connection,
            compact_at_percent=config.compact_at_percent,
        )

    @property
    def config_dir(self) -> str:
        """Directory holding ``config.json`` and sibling frontend configs.

        ``<repo>/.on-harness`` during development, the platform user directory
        in packaged builds, the configured ``data_dir``, or ``""`` in
        ephemeral mode. Returned as a string at the public boundary.
        """
        return str(self._paths.root) if self._paths is not None else ""

    @property
    def skills_dir(self) -> str:
        """User-level skills directory as a string (``""`` in ephemeral mode)."""
        return str(self._paths.skills_dir) if self._paths is not None else ""

    @property
    def mcp_config_path(self) -> str:
        """Path to ``mcp.json`` as a string (``""`` in ephemeral mode)."""
        return str(self._paths.mcp_path) if self._paths is not None else ""

    @property
    def permissions_config_path(self) -> str:
        """Path to ``permissions.json`` as a string (``""`` in ephemeral mode)."""
        return str(self._paths.permissions_path) if self._paths is not None else ""

    def update_runtime_config(
        self,
        *,
        compact_at_percent: int | None = None,
    ) -> None:
        """Update global runtime compaction threshold, persist, and sync live sessions."""
        self._ensure_mutation_allowed(_LIVE_CONFIG_SCOPE, "update runtime configuration")
        self._config_store.update(compact_at_percent=compact_at_percent)

    # -- connections -----------------------------------------------------

    def provider_presets(self) -> tuple[views.ProviderPresetOutput, ...]:
        """Return built-in LLM provider presets for connection setup.

        Returns:
            ``tuple[views.ProviderPresetOutput, ...]`` with ``provider`` ("opencode" |
            "deepseek" | "openai" | "custom"), ``provider_label``, ``base_url``
            ("" for OpenAI default / Custom), and ``model_hint``.
        """
        return tuple(_provider_preset_view(preset) for preset in _config.PROVIDER_PRESETS)

    def connections(self) -> tuple[views.ConnectionOutput, ...]:
        """Return all saved LLM connections in config order.

        Secrets are never exposed in list views; ``has_api_key`` reports
        whether a key is stored.

        Returns:
            ``tuple[views.ConnectionOutput, ...]`` with ``name``, ``provider``,
            ``provider_label``, ``base_url``, ``has_api_key``, ``is_default``,
            ``default_model``, and ``default_context_window``.
        """
        self._require_running()
        config = self._config_store.config
        default = config.default_connection_config
        default_name = default.name if default is not None else ""
        return tuple(
            _connection_view(conn, is_default=conn.name == default_name)
            for conn in config.connections
        )

    def set_connection_default_model(
        self,
        connection_name: str,
        model: str,
        *,
        context_window: int | None = None,
    ) -> None:
        """Set one saved connection's default model and optional context window."""
        self._ensure_mutation_allowed(_LIVE_CONFIG_SCOPE, "update connection default model")
        self._config_store.set_connection_default_model(
            connection_name,
            model,
            context_window=context_window,
        )

    async def list_models(
        self,
        connection_name: str,
        *,
        force: bool = False,
    ) -> tuple[views.ModelOptionOutput, ...]:
        """Fetch available models for one saved connection using its stored key.

        Secrets never leave ``on_core``. OpenCode Go responses are filtered to
        tool-capable ``chat`` models; OpenAI, DeepSeek, and custom
        OpenAI-compatible endpoints parse standard ``data[].id`` lists.
        """
        self._require_running()
        conn = _config.find_connection(self._config_store.config.connections, connection_name)
        if conn is None:
            raise ValueError(f"unknown connection '{connection_name}'")
        models = await _internal.list_connection_models(conn, force=force)
        return tuple(_model_option_view(item) for item in models)

    async def get_connection_usage(
        self,
        connection_name: str,
        *,
        force: bool = False,
    ) -> views.ConnectionUsageOutput | None:
        """Fetch rolling quota usage for one saved connection when supported.

        Currently supported for OpenCode Go (``/v1/usage``). Secrets never leave
        ``on_core``.
        """
        self._require_running()
        conn = _config.find_connection(self._config_store.config.connections, connection_name)
        if conn is None:
            raise ValueError(f"unknown connection '{connection_name}'")
        usage = await _internal.fetch_connection_usage(conn, force=force)
        if usage is None:
            return None
        return _connection_usage_view(usage)

    def save_connection(
        self,
        connection: views.ConnectionInput | Mapping[str, object],
        *,
        existing_name: str | None = None,
        set_default: bool = False,
    ) -> None:
        """Add or update one saved connection, persist, and sync live sessions.

        Allowed while conversations run: idle sessions rebind immediately;
        busy sessions keep their current client for the active turn and switch
        at the next safe boundary.
        When editing an existing connection (``existing_name`` set), fields
        omitted or set to ``None`` preserve their stored values; omitting
        ``api_key`` or passing ``""``/``None`` also preserves the stored key.

        Args:
            connection: :class:`views.ConnectionInput` or dict describing the
                connection::

                {
                    "name": str,            # Required, unique
                    "provider": str,        # Optional: opencode|deepseek|openai|custom
                    "base_url": str,        # Optional ("" for OpenAI default)
                    "api_key": str,         # Required for new/keyless; optional on edit
                    "default_model": str,   # Optional (preserved on edit when omitted/None)
                    "default_context_window": int,  # Optional (default 300_000)
                }
                On edit, omitted or ``None`` fields keep their stored values.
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
        self._config_store.save_connection(
            _spec_mapping(connection, omit_none=existing_name is not None),
            existing_name=existing_name,
            set_default=set_default,
        )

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
        self._config_store.delete_connection(connection_name)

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
        self._ensure_mutation_allowed(_LIVE_CONFIG_SCOPE, "change default connection")
        self._config_store.set_default_connection(connection_name)

    # -- sessions & persistence ------------------------------------------

    def _wrap(self, runtime: _session.SessionOrchestrator) -> Session:
        def _detach(closed: Session) -> None:
            if self._sessions.get(closed.session_id) is closed:
                self._sessions.pop(closed.session_id, None)

        session = Session(runtime, _detach=_detach)
        self._sessions[session.session_id] = session
        return session

    def _create_session_orchestrator(
        self,
        state: _session.SessionArchive,
        *,
        ephemeral_connection: _config.ConnectionInternal | None = None,
        model: str | None = None,
        context_window: int | None = None,
    ) -> _session.SessionOrchestrator:
        return _session.SessionOrchestrator(
            self._config_store,
            state,
            mcp_manager=self._mcp,
            memory_manager=self._memory,
            permissions=self._permissions,
            outputs_root=self._sessions_dir,
            user_skills_dir=self._user_skills_dir,
            ephemeral_connection=ephemeral_connection,
            model=model,
            context_window=context_window,
            hooks=self._hooks,
            host_tools=tuple(self._host_tools.values()),
        )

    def create_session(
        self,
        workspace: Path | str,
        *,
        connection: views.ConnectionInput | Mapping[str, object] | None = None,
        model: str | None = None,
        context_window: int | None = None,
    ) -> Session:
        """Create a new ``created`` primary :class:`Session`.

        Optionally binds an ephemeral ``connection``, ``model``, and
        ``context_window`` exclusively to this session without persisting them.
        """
        self._require_running()
        ephemeral = (
            _config.validate_connection_spec(_spec_mapping(connection))
            if connection is not None
            else None
        )
        state = _session.new_session_archive(workspace)
        return self._wrap(
            self._create_session_orchestrator(
                state,
                ephemeral_connection=ephemeral,
                model=model,
                context_window=context_window,
            )
        )

    def restore_sessions(
        self,
        fallback_workspace: Path | str | None = None,
    ) -> views.RestoreSessionsOutput:
        """Load and restore all persisted sessions from disk in creation order.

        In ephemeral mode, returns an empty :class:`views.RestoreSessionsOutput`
        without touching disk.
        Corrupt or unsupported records are skipped with a warning and left
        untouched on disk. If a non-closed :class:`Session` with the same
        ``session_id`` is already tracked by this ``Engine``, that live
        instance is reused instead of creating a duplicate handle. Newly
        restored sessions are in ``created`` state until
        ``await session.start(...)`` is called.

        Args:
            fallback_workspace: Directory used when a saved session's original
                workspace no longer exists.

        Returns:
            :class:`views.RestoreSessionsOutput` containing:
            - ``sessions``: ``tuple[views.RestoredSessionOutput, ...]`` in creation
              order, each pairing a live ``Session`` handle with the host
              ``metadata`` passed to :meth:`save_session`.
            - ``warnings``: ``tuple[str, ...]`` of non-fatal restore notices.
        """
        self._require_running()
        if self._sessions_dir is None:
            return _restore_result_view()
        fallback = Path(fallback_workspace).expanduser() if fallback_workspace is not None else None
        warnings: list[str] = []
        order = _session_store.read_index(self._sessions_dir, warnings)
        sessions: list[views.RestoredSessionOutput] = []

        for session_id in order:
            loaded = _session_store.read_record(self._sessions_dir, session_id, warnings)
            if loaded is None:
                continue
            workspace, archive, metadata = loaded

            existing = self._sessions.get(session_id)
            if existing is not None:
                sessions.append(_restored_session_view(existing, metadata))
                continue

            if not workspace.is_dir() and fallback is not None:
                warnings.append(
                    f"Workspace for saved session {session_id} is "
                    f"missing ({workspace}); using {fallback}."
                )
                workspace = fallback

            try:
                state = _session.decode_archive(archive)
                state = replace(state, workspace=Path(workspace).expanduser())
                runtime = self._create_session_orchestrator(state)
                session = self._wrap(runtime)
            except Exception as exc:  # noqa: BLE001 - skip one bad archive
                warnings.append(
                    f"Could not restore session {session_id}: {type(exc).__name__}: {exc}"
                )
                continue
            sessions.append(_restored_session_view(session, metadata))

        return _restore_result_view(sessions, warnings)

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
            RuntimeError: If the engine is terminated, in ephemeral mode, the
                session is busy, or ``metadata`` cannot be serialized.
        """
        self._require_running()
        if self._sessions_dir is None:
            raise RuntimeError("Session persistence is disabled in ephemeral mode")
        live = self._require_live_session(session)
        if live.busy:
            raise RuntimeError("Cannot save a session while a turn is running")
        _session_store.save(
            self._sessions_dir,
            live.session_id,
            live._session_orchestrator.snapshot().workspace,
            live._session_orchestrator.export_archive(),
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
            RuntimeError: If the engine is terminated, in ephemeral mode, or
                the live session is busy.
        """
        self._require_running()
        if self._sessions_dir is None:
            raise RuntimeError("Session persistence is disabled in ephemeral mode")
        session_id = session.session_id if isinstance(session, Session) else session
        live = self._sessions.get(session_id)
        if isinstance(session, Session) and live is not session:
            raise ValueError(f"Unknown session: {session_id!r}")
        if live is not None and live.busy:
            raise RuntimeError("Cannot delete a session while a turn is running")
        _session_store.remove(self._sessions_dir, session_id)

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

    def permissions(self) -> views.PermissionsOutput:
        """Return configured shell command rules from ``permissions.json`` or memory.

        Returns:
            ``views.PermissionsOutput`` with ``exists``, ``is_default``,
            ``shell_rules`` / ``default_shell_rules`` (``views.ShellRules``
            with ``deny`` and ``confirm`` tuples), and ``warnings``.
        """
        self._require_running()
        exists, is_default, shell_rules, defaults, warnings = self._permissions.read_shell()
        return _permissions_view(
            path=self.permissions_config_path,
            exists=exists,
            is_default=is_default,
            shell_rules=shell_rules,
            default_shell_rules=defaults,
            warnings=warnings,
        )

    def save_permissions(
        self,
        shell_rules: views.ShellRules | Mapping[str, Sequence[str]],
    ) -> None:
        """Validate and save shell command rules (persisted or in-memory).

        Allowed while conversations run: the next tool authorization reads the
        updated rules. Temporary approvals stored on a session are session-owned:
        saving global rules does not clear them, but any new DENY/CONFIRM rule
        takes precedence over them.

        Args:
            shell_rules: :class:`views.ShellRules` or mapping with optional
                ``"deny"`` and ``"confirm"`` keys, each holding a sequence of
                rule strings.

        Raises:
            ValueError: If a rule or the mapping shape is invalid.
            RuntimeError: If the engine is terminated.

        Returns:
            ``None``. Read the normalized result from :meth:`permissions`.
        """
        self._ensure_mutation_allowed(_LIVE_RULES_SCOPE, "update permissions")
        self._permissions.save_shell(_spec_mapping(shell_rules))  # type: ignore[arg-type]
        self._emit_change("permissions")

    def reset_permissions(self) -> None:
        """Reset shell permission rules to built-in defaults.

        Allowed while conversations run; the next tool authorization reads the
        reset rules. This resets global rules only. Temporary approvals already
        stored on a live session are session-owned and are not cleared here.

        Raises:
            RuntimeError: If the engine is terminated.

        Returns:
            ``None``. Read the reset result from :meth:`permissions`.
        """
        self._ensure_mutation_allowed(_LIVE_RULES_SCOPE, "reset permissions")
        self._permissions.reset_shell()
        self._emit_change("permissions")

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
        warnings = self._permissions.reload()
        self._emit_change("permissions")
        return warnings

    def preview_shell_permission(
        self,
        shell_command: str,
        *,
        shell_rules: views.ShellRules | Mapping[str, Sequence[str]] | None = None,
    ) -> views.ShellPermissionPreviewOutput:
        """Evaluate one shell command across ``plan``, ``confirm``, and ``auto``.

        Args:
            shell_command: Shell command text to evaluate.
            shell_rules: Optional draft rule mapping or :class:`views.ShellRules`
                to preview without writing. When ``None``, the engine's active
                rules are used.

        Returns:
            ``views.ShellPermissionPreviewOutput`` with ``plan``, ``confirm``, and
            ``auto`` fields, each a ``views.PermissionDecisionOutput`` carrying
            ``action`` ("allow" | "confirm" | "deny"), ``stage`` (decision
            branch), ``reason``, and ``rule_id``.

            ``stage`` identifies which policy branch produced the decision so
            UIs can present it without parsing ``rule_id``. Invalid draft rules
            are ignored rather than raising.
        """
        self._require_running()
        draft = _spec_mapping(shell_rules) if shell_rules is not None else None
        raw = self._permissions.preview_shell(shell_command, shell_rules=draft)  # type: ignore[arg-type]
        return _shell_preview_view(raw)

    def validate_shell_permission_rule(
        self,
        action: str,
        pattern: str,
    ) -> views.RuleValidationOutput:
        """Validate one shell ``deny`` / ``confirm`` rule without writing.

        Uses the same syntax and error messages as :meth:`save_permissions`,
        so frontends can show inline feedback without reimplementing the rule
        compiler.

        Args:
            action: Rule bucket, ``"deny"`` or ``"confirm"``.
            pattern: Rule pattern text (wildcard syntax or ``re:`` regex).

        Returns:
            ``views.RuleValidationOutput`` with ``valid``, ``pattern`` (trimmed
            pattern, "" when invalid), and ``error`` ("" when valid). Invalid
            rules are returned instead of raising so callers can display the
            error inline.

        Raises:
            RuntimeError: If the engine is not running or is terminated.
        """
        self._require_running()
        try:
            normalized = _permissions_rules.validate_tool_shell_pattern(action, pattern)
        except ValueError as exc:
            return views.RuleValidationOutput(valid=False, pattern="", error=str(exc))
        return views.RuleValidationOutput(valid=True, pattern=normalized, error="")

    # -- skills ----------------------------------------------------------

    def skills(
        self,
        workspace: str | Path | None = None,
    ) -> tuple[views.SkillOutput, ...]:
        """Return discovered user skills and, for a workspace, project skills.

        Project skills override user skills with the same name; entries are
        sorted by name. When ``workspace`` is omitted only user-level skills
        are returned.

        Args:
            workspace: Optional absolute workspace path whose
                ``.on-harness/skills`` directory should be included.

        Raises:
            RuntimeError: If the engine is not running or is terminated.
            ValueError: If ``workspace`` is not an absolute path.

        Returns:
            ``tuple[views.SkillOutput, ...]`` with ``name``, ``description``,
            and ``scope`` (``"user"`` or ``"project"``).
        """
        self._require_running()
        return tuple(
            _skill_view(info)
            for info in _skills.entries(workspace, directory=self._user_skills_dir)
        )

    def reload_skills(
        self,
        workspace: str | Path | None = None,
    ) -> tuple[str, ...]:
        """Re-scan skill files from disk and return skipped-entry warnings.

        Skill listing and the ``skill`` tool already read disk on demand; this
        validates the current catalog (including an optional project root)
        and reports malformed or unsafe skill entries without touching them.

        Allowed while conversations run.

        Args:
            workspace: Optional absolute workspace path to include.

        Raises:
            RuntimeError: If the engine is not running or is terminated.
            ValueError: If ``workspace`` is not an absolute path.

        Returns:
            ``tuple[str, ...]`` of non-fatal discovery warnings (empty when
            clean).
        """
        self._ensure_mutation_allowed(_LIVE_SKILLS_SCOPE, "reload skills")
        warnings = _skills.reload_skills(workspace, directory=self._user_skills_dir)
        self._emit_change("skills")
        return warnings

    def save_skill(
        self,
        spec: views.SkillInput | Mapping[str, object],
        *,
        workspace: str | Path | None = None,
    ) -> None:
        """Create or update one skill's ``SKILL.md``.

        Allowed while conversations run; the new document is validated,
        written atomically, and read by the next skill listing/tool call.
        Bundled files already inside the skill directory are preserved.

        Args:
            spec: Skill fields with required ``name``, ``description``, and
                ``body`` plus optional ``scope`` (``"user"`` default or
                ``"project"``). ``workspace`` is required for the project
                scope.
            workspace: Optional absolute workspace path for project skills.

        Raises:
            ValueError: For invalid/unsupported fields, invalid scope, a
                missing project workspace, or unsafe skill paths.
            RuntimeError: If the engine is not running, is terminated, or
                ``scope="user"`` is used in ephemeral mode.

        Returns:
            ``None``. Read the normalized list from :meth:`skills`.
        """
        self._ensure_mutation_allowed(_LIVE_SKILLS_SCOPE, "change skills")
        _skills.save_skill(
            _spec_mapping(spec),
            workspace=workspace,
            directory=self._user_skills_dir,
        )
        self._emit_change("skills")

    def delete_skill(
        self,
        name: str,
        *,
        scope: str = "user",
        workspace: str | Path | None = None,
    ) -> None:
        """Delete one skill directory from the selected scope.

        Allowed while conversations run; the skill disappears from subsequent
        listings and skill-tool lookups. Bundled files in that skill directory
        are removed with ``SKILL.md``.

        Args:
            name: Exact skill identifier.
            scope: ``"user"`` (default) or ``"project"``.
            workspace: Optional absolute workspace path for project skills.

        Raises:
            ValueError: If the skill is unknown or the scope/workspace is
                invalid.
            RuntimeError: If the engine is not running, is terminated, or
                ``scope="user"`` is used in ephemeral mode.

        Returns:
            ``None``. Read the updated list from :meth:`skills`.
        """
        self._ensure_mutation_allowed(_LIVE_SKILLS_SCOPE, "delete skills")
        _skills.delete_skill(
            name,
            scope=scope,
            workspace=workspace,
            directory=self._user_skills_dir,
        )
        self._emit_change("skills")

    # -- memories --------------------------------------------------------

    def memories(self) -> tuple[views.MemoryOutput, ...]:
        """Return all persisted memories, newest update first.

        ``scope`` is ``"user"`` (visible in every session) or ``"project"``
        (visible only in sessions whose workspace equals ``project``).
        Settings manages all records across both scopes.

        Returns:
            ``tuple[views.MemoryOutput, ...]`` in newest-update-first order
            (fields: ``id``, ``content``, ``scope``, ``project``, ``kind``,
            ``tags``, ``pinned``, ``source``, ``source_session_id``,
            ``created_at``, ``updated_at``).

        Raises:
            RuntimeError: If the engine is not running or is terminated.
        """
        self._require_running()
        return tuple(_memory_view(entry) for entry in self._memory.entries())

    def reload_memories(self) -> tuple[str, ...]:
        """Re-read all memory records from disk, replacing the memory cache.

        Allowed while conversations run; reloaded records are visible to the
        next model turn. Invalid or newer-schema files are skipped and
        reported as warnings without modifying them.

        Raises:
            RuntimeError: If the engine is not running or is terminated.

        Returns:
            ``tuple[str, ...]`` of non-fatal load warnings (empty when clean).
        """
        self._ensure_mutation_allowed(_LIVE_MEMORY_SCOPE, "reload memories")
        return self._memory.load()

    def save_memory(
        self,
        spec: views.MemoryInput | views.MemoryUpdateInput | Mapping[str, object],
        memory_id: str | None = None,
    ) -> views.MemoryOutput:
        """Create or partially update one user-authored memory.

        Allowed while conversations run: edited memories are reflected in the
        next model turn. Unknown fields raise ``ValueError``; duplicates are
        rejected by normalized content.

        Args:
            spec: Memory fields. On create:

                {
                    "content": str,   # Required, normalized to one line
                    "scope": str,     # Optional, "user" (default) | "project"
                    "project": str,   # Required absolute path when scope="project"
                    "kind": str,      # Optional, default "fact"
                    "tags": Sequence[str],  # Optional, normalized lowercase
                    "pinned": bool,   # Optional, default False
                }

                On update, any subset of ``content``, ``kind``, ``tags``,
                ``pinned``. ``id``, scope, project, source, session id, and
                timestamps are never accepted on update.
            memory_id: Existing memory ID to edit; ``None`` creates a new
                manual memory.

        Raises:
            ValueError: If fields are unsupported, invalid, duplicated, the
                storage limit is reached, or ``memory_id`` is unknown.
            RuntimeError: If the engine is not running or is terminated.

        Returns:
            ``views.MemoryOutput`` for the created or updated memory.
        """
        self._ensure_mutation_allowed(_LIVE_MEMORY_SCOPE, "change memories")
        payload = _spec_mapping(spec, omit_none=memory_id is not None)
        if memory_id is None:
            entry = self._memory.create_manual(payload)
        else:
            entry = self._memory.update_manual(memory_id, payload)
        return _memory_view(entry)

    def delete_memory(self, memory_id: str) -> None:
        """Delete one long-term memory permanently.

        Allowed while conversations run; the memory disappears from the next
        model turn. Already-recorded conversation history and archives are not
        rewritten.

        Args:
            memory_id: Existing memory ID.

        Raises:
            ValueError: If ``memory_id`` is invalid or unknown.
            RuntimeError: If the engine is not running or is terminated.

        Returns:
            ``None``.
        """
        self._ensure_mutation_allowed(_LIVE_MEMORY_SCOPE, "delete memories")
        self._memory.delete(memory_id)

    # -- MCP -------------------------------------------------------------

    def mcp_servers(self) -> tuple[views.McpServerOutput, ...]:
        """Return configured MCP servers merged with their live runtime status.

        Returns:
            ``tuple[views.McpServerOutput, ...]`` in config order, with fields
            ``name``, ``transport``, ``command``, ``args``, ``env``, ``cwd``,
            ``url``, ``headers``, ``enabled``, ``auto_approve``, ``timeout_s``,
            ``state`` (connected|connecting|disabled|error), ``tools``, and
            ``error``.
        """
        self._require_running()
        status_by_name = {st.name: st for st in self._mcp.statuses()}
        return tuple(
            _mcp_server_view(cfg, status_by_name.get(cfg.name))
            for cfg in self._mcp.configs()
        )

    async def save_mcp_server(
        self,
        server: views.McpServerInput | Mapping[str, object],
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
        self._ensure_mutation_allowed(_SERVICE_IDLE_SCOPE, "change MCP servers")
        warnings = await self._mcp.save_server_spec(
            _spec_mapping(server), existing_name=existing_name
        )
        self._emit_change("mcp")
        return warnings

    async def set_mcp_server_enabled(self, server_name: str, enabled: bool) -> tuple[str, ...]:
        """Set one configured MCP server's enabled flag and reload connections.

        Refuses changes while any owned session is actively running a turn.

        Raises:
            ValueError: If ``server_name`` does not exist.
            RuntimeError: If the engine is terminated or a conversation is busy.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._ensure_mutation_allowed(_SERVICE_IDLE_SCOPE, "change MCP servers")
        warnings = await self._mcp.toggle_server(server_name, enabled)
        self._emit_change("mcp")
        return warnings

    async def delete_mcp_server(self, server_name: str) -> tuple[str, ...]:
        """Delete a configured MCP server from ``mcp.json`` and reload connections.

        Refuses changes while any owned session is actively running a turn.

        Raises:
            ValueError: If ``server_name`` does not exist.
            RuntimeError: If the engine is terminated or a conversation is busy.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._ensure_mutation_allowed(_SERVICE_IDLE_SCOPE, "change MCP servers")
        warnings = await self._mcp.delete_server(server_name)
        self._emit_change("mcp")
        return warnings

    async def reload_mcp(self) -> tuple[str, ...]:
        """Re-read ``mcp.json`` from disk and reconnect all enabled servers.

        Refuses changes while any owned session is actively running a turn.

        Raises:
            RuntimeError: If the engine is terminated or a conversation is busy.

        Returns:
            ``tuple[str, ...]`` of non-fatal reload warnings (empty when clean).
        """
        self._ensure_mutation_allowed(_SERVICE_IDLE_SCOPE, "reload MCP servers")
        warnings = await self._mcp.reload()
        self._emit_change("mcp")
        return warnings

    # -- host tools ------------------------------------------------------

    def register_host_tool(
        self,
        name: str,
        *,
        description: str,
        parameters: Mapping[str, object],
        handler: Callable[[dict[str, object]], str | Awaitable[str]],
        read_only: bool | Callable[[Mapping[str, object]], bool] = False,
        allow_in_subagent: bool = False,
        requires_web: bool = False,
        require_confirmation: bool = True,
        validate: Callable[[Mapping[str, object]], str | None] | None = None,
        available: Callable[[], bool] | None = None,
        status: Callable[[str], str | None] | None = None,
    ) -> None:
        """Register one host-provided model tool for sessions created afterwards.

        Host tools are an extension point for frontends that own a capability
        core should not depend on (for example, a frontend-owned capability).
        The handler receives the model-supplied arguments as one dict and must
        return a string or an awaitable string. Tool calls use the normal
        validation, hook, confirmation, dispatch, and output-spill pipeline.

        Registration order is preserved after the built-in tools. Host tools
        apply to sessions that have not started yet (including restored
        sessions in the ``created`` state); already-started sessions keep
        their tool snapshot to protect the prompt-cache prefix. ``read_only``
        host tools are allowed in plan mode; other host tools require
        confirmation in confirm mode (unless ``require_confirmation=False``)
        and pass in auto mode. ``available`` is an optional zero-argument
        predicate evaluated when a new (or created, not-yet-started) session
        builds its toolset; started sessions keep their existing schema for
        their lifetime. There is no API to mutate a started session's tool
        schema. ``status`` is an optional
        ``Callable[[session_id], str | None]`` whose non-empty
        return is appended to the per-turn ``<agent status>`` block for
        sessions that actually carry the tool.

        Raises:
            RuntimeError: If the engine is terminated.
            TypeError: If the schema or handler types are invalid.
            ValueError: If the name, description, or schema is invalid, or the
                name collides with a built-in or already-registered host tool.
        """
        if self._state == "terminated":
            raise RuntimeError("Engine is terminated")
        if name in self._host_tools:
            raise ValueError(f"host tool '{name}' is already registered")
        tool = _host_tool.make_host_tool(
            name,
            description=description,
            parameters=parameters,
            handler=handler,
            read_only=read_only,
            allow_in_subagent=allow_in_subagent,
            requires_web=requires_web,
            require_confirmation=require_confirmation,
            validate=validate,
            available=available,
            status=status,
        )
        self._host_tools[name] = tool
        self._refresh_session_host_tools()

    def _refresh_session_host_tools(self) -> None:
        tools = tuple(self._host_tools.values())
        for session in tuple(self._sessions.values()):
            update = getattr(session._session_orchestrator, "set_host_tools", None)
            if callable(update):
                update(tools)

    # -- hooks -----------------------------------------------------------

    def _require_hook_mutable(self) -> None:
        if self._state == "terminated":
            raise RuntimeError("Engine is terminated")

    def hook_events(self) -> tuple[views.HookEventOutput, ...]:
        """Return the supported app-global hook events and their fields.

        Safe to call in any lifecycle state.

        Returns:
            ``tuple[views.HookEventOutput, ...]`` with ``name``,
            ``description``, ``veto`` (True when a truthy handler return
            blocks), and ``fields`` (event dataclass field names).

        Handler event classes live in ``on_core.events`` (for example
        ``events.PreToolUseHookEvent`` for ``pre_tool_use``).
        """
        return tuple(
            _hook_event_view(spec, event_fields)
            for spec, event_fields in self._hooks.event_specs()
        )

    def add_hook(
        self,
        event: str,
        handler: Callable[[events.HookEvent], object],
        *,
        prepend: bool = False,
    ) -> None:
        """Register one app-global hook handler for ``event``.

        Handlers receive the frozen event object from ``on_core.events``
        (e.g. ``events.PreToolUseHookEvent``) with ``session_id``,
        ``parent_session_id`` (None for primary sessions, the parent session
        id for child subagent sessions), and the fields listed by
        :meth:`hook_events`. Handlers may be synchronous or async (awaitable
        return values are awaited).

        Ordering and results:
          * notification events (``session_start``, ``session_stop``,
            ``post_tool_use``, ``stop``): every handler runs in registration
            order; return values are ignored.
          * veto events (``pre_tool_use``, ``pre_compact``): the first truthy
            return stops the chain and becomes the veto reason (return a
            non-empty string).
          * handler exceptions are recorded in :meth:`hook_errors` and never
            break the agent; a veto event records/returns an error result.

        Allowed in ``created`` and ``running``; raises ``RuntimeError`` after
        ``shutdown()``. Unknown ``event`` raises ``ValueError``; a
        non-callable ``handler`` raises ``TypeError``.

        Returns:
            ``None``.
        """
        self._require_hook_mutable()
        self._hooks.register(event, handler, prepend=prepend)

    def remove_hook(
        self,
        event: str,
        handler: Callable[[events.HookEvent], object] | None = None,
    ) -> None:
        """Remove one hook handler, or every handler for ``event`` when omitted.

        Removing a handler that is not registered is a no-op. Allowed in
        ``created`` and ``running``; raises ``RuntimeError`` after
        ``shutdown()``. Unknown ``event`` raises ``ValueError``.
        """
        self._require_hook_mutable()
        self._hooks.unregister(event, handler)

    def hook_errors(self) -> tuple[str, ...]:
        """Return recorded hook-handler failures, oldest first.

        Bounded: at most ``HOOK_ERROR_MAX`` most-recent entries are kept.
        Safe to call in any lifecycle state.
        """
        return self._hooks.errors
