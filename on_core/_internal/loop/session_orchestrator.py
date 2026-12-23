"""Per-session orchestrator behind the public :class:`on_core.Session`."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ...events import (
    NoticeSessionEvent,
    TurnFinishedSessionEvent,
    TurnStartedSessionEvent,
    _make_todos_updated,
    _make_usage_updated,
)
from ..actions.tools import (
    PRIMARY_TOOLS,
    SUBAGENT_TOOLS,
    SessionToolView,
    Tool,
)
from ..guards.hooks import (
    HookDispatcher,
    SessionStartHookEvent,
    SessionStopHookEvent,
)
from ..guards.permissions_rules import (
    PermissionRule,
    SessionAllows,
    ToolSessionAllow,
    default_policy_path_rules,
    merge_tool_session_allow,
)
from ..guards.permissions_store import PermissionStore
from ..input.agent import (
    DEFAULT_AGENT_PROFILES,
    DEFAULT_SUBAGENT_PROFILES,
    AgentProfile,
    load_project_instructions,
)
from ..input.commands import CommandInternal, build_input_interpreter, is_command
from ..input.messages import (
    CompactionInternal,
    UsageSnapshot,
    clear_messages,
    format_compaction_result,
    new_messages,
    restore_messages,
    summarize_messages,
    update_limits,
    usage,
)
from ..input.prompt import (
    COMPACTION_PROMPT,
    render_agent_status,
    render_system_prompt,
)
from ..input.tool_schemas import (
    PRIMARY_TOOL_SCHEMA_TOKENS,
    PRIMARY_TOOL_SCHEMAS,
    SUBAGENT_TOOL_SCHEMA_TOKENS,
    SUBAGENT_TOOL_SCHEMAS,
    build_tool_schemas,
    estimate_tool_schema_tokens,
)
from ..model.llm import LLMClient
from ..primitives import persistence as _persistence
from ..primitives.shell_env import shell_environment
from ..state import skills as _skills
from ..state.config import (
    ConfigStore,
    ConnectionInternal,
    CoreInternal,
    find_connection,
    validate_context_window,
)
from ..state.constants import (
    ASK_USER_TIMEOUT_S,
    EFFORT_CHOICES,
    EFFORT_DEFAULT,
    WEB_SEARCH_DEFAULT_ENABLED,
    WINDOW_DEFAULT,
)
from ..state.skills import SkillInternal
from ..state.todo import (
    TodoInternal,
)
from ..state.types import ApprovalMode
from . import session_store as store
from .queue import QueuedInput, TurnQueue
from .session_bridge import SessionBridge, silent_bridge
from .session_models import SessionArchive, encode_archive
from .subagent import run_subagent_session
from .turn import run_turn

__all__ = [
    "SessionOrchestrator",
    "SessionSnapshotInternal",
]


@dataclass(frozen=True, slots=True)
class SessionSnapshotInternal:
    """A point-in-time session state snapshot, never a live reference."""

    agent_names: tuple[str, ...]
    agent_name: str
    approval: ApprovalMode
    model_name: str
    reasoning_effort: str
    workspace: Path
    # Per-session web opt-in. Web tools stay in the model schema for
    # prompt-cache stability; when false, the pre-tool policy rejects calls.
    web_search_enabled: bool = False
    connection_name: str = ""
    # Session-owned task list, newest state from the todo tool.
    todos: tuple[TodoInternal, ...] = ()


_NO_MODEL_CONNECTION_MESSAGE = "No model connection is configured; add a connection in Settings."
_BRIDGE_NOT_BOUND_MESSAGE = (
    "SessionOrchestrator session bridge is not bound; call bind_bridge() first"
)
_UNSET_OUTPUTS_ROOT: object = object()


def _noop() -> None:
    """Release hook for sessions that hold no config subscription."""


def _resolve_outputs_dir(
    session_id: str,
    *,
    is_child: bool,
    outputs_root: Path | None | object,
) -> tuple[Path, bool]:
    """Return ``(outputs_dir, cleanup_on_close)`` for one session."""
    if is_child:
        raw = _persistence.outputs_dir(session_id, subagent=True)
        return raw.expanduser().resolve(), False
    if outputs_root is None:
        raw = _persistence.ephemeral_outputs_dir(session_id)
        return raw.expanduser().resolve(), True
    if outputs_root is _UNSET_OUTPUTS_ROOT:
        raw = _persistence.outputs_dir(session_id, subagent=False)
    else:
        assert isinstance(outputs_root, Path)
        raw = outputs_root / session_id / _persistence.OUTPUTS_DIR_NAME
    return raw.expanduser().resolve(), False


class SessionOrchestrator:
    """Private runtime behind the public Session facade.

    State model:
      * Selection: ``_ephemeral_connection`` or ``_pinned_connection_name``
        plus ``_pinned_model`` / ``_pinned_context_window``.
      * Resolved selection: ``_resolved_connection()`` / ``_resolved_model()``
        / ``_resolved_context_window()`` apply config defaults to the
        selection.
      * Live binding: ``llm_client`` and ``Messages`` limits, updated by
        ``_apply_selection()``.
      * Pending changes: while an operation is active, selection/config
        changes mark ``_pending_config_sync`` (and
        ``_pending_connection_switch`` for snapshots) and are applied once
        when the outermost operation scope exits.

    Lifecycle: ``created -> started -> closed``. ``_bridge_bound`` records
    whether host handlers were bound via ``bind_bridge``. ``busy`` is true
    while an operation scope (direct prompt/command/compaction) is active;
    queued inputs live in ``_turn_queue`` and execute inside their own
    operation scope.
    """

    def __init__(
        self,
        config_store: ConfigStore,
        state: SessionArchive,
        *,
        mcp_manager=None,
        memory_manager=None,
        permissions: PermissionStore | None = None,
        outputs_root: Path | None | object = _UNSET_OUTPUTS_ROOT,
        user_skills_dir: Path | None | object = _skills.DEFAULT_USER_SKILLS_DIR,
        ephemeral_connection: ConnectionInternal | None = None,
        model: str | None = None,
        context_window: int | None = None,
        hooks: HookDispatcher,
        host_tools: Sequence[Tool] = (),
        parent: SessionOrchestrator | None = None,
    ) -> None:
        self._host_tools: tuple[Tool, ...] = tuple(host_tools)
        self._init_identity(
            config_store,
            state,
            mcp_manager=mcp_manager,
            memory_manager=memory_manager,
            permissions=permissions,
            outputs_root=outputs_root,
            user_skills_dir=user_skills_dir,
            hooks=hooks,
            parent=parent,
        )
        self._init_selection(
            state,
            ephemeral_connection=ephemeral_connection,
            model=model,
            context_window=context_window,
            parent=parent,
        )
        self._init_context(state, parent=parent)
        self._init_tool_view()
        self._init_runtime(config_store)

    # -- construction phases ---------------------------------------------

    def _init_identity(
        self,
        config_store: ConfigStore,
        state: SessionArchive,
        *,
        mcp_manager: object,
        memory_manager: object,
        permissions: PermissionStore | None,
        outputs_root: Path | None | object,
        user_skills_dir: Path | None | object,
        hooks: HookDispatcher,
        parent: SessionOrchestrator | None,
    ) -> None:
        """Bind identity, environment, and shared domain services."""
        self.config_store = config_store
        self.hooks = hooks
        self._mcp_manager = mcp_manager
        self._permissions = permissions if permissions is not None else (
            parent._permissions if parent is not None else None
        )
        self._user_skills_dir: Path | None | object = (
            parent._user_skills_dir if parent is not None else user_skills_dir
        )
        self.session_id = state.session_id
        self.parent_id = parent.session_id if parent is not None else None
        self.workspace = Path(state.workspace).resolve()
        self._memory_coordinator = memory_manager if parent is None else None
        self.outputs_dir, self._cleanup_outputs_on_close = _resolve_outputs_dir(
            self.session_id,
            is_child=parent is not None,
            outputs_root=outputs_root,
        )
        # Session-fixed policy path rules, built once and reused per call.
        self.policy_path_rules = default_policy_path_rules(
            read_only_roots=(self.outputs_dir,)
        )

    def _init_selection(
        self,
        state: SessionArchive,
        *,
        ephemeral_connection: ConnectionInternal | None,
        model: str | None,
        context_window: int | None,
        parent: SessionOrchestrator | None,
    ) -> None:
        """Establish this session's connection/model/window selection.

        Primary sessions pin their own saved (or initial default) selection so
        changing global defaults in another session never mutates them. Child
        sessions snapshot the parent's live connection, model, and context
        window into an isolated LLMClient; they never subscribe to config
        changes or rebind the parent's client.
        """
        self._observed_config = self.config_store.config
        self._ephemeral_connection: ConnectionInternal | None = (
            ephemeral_connection if parent is None else None
        )
        self._snapshot_connection: ConnectionInternal | None = None
        if parent is not None:
            self._snapshot_connection = parent.llm_client.connection
            self._pinned_connection_name = (
                self._snapshot_connection.name
                if self._snapshot_connection is not None
                else ""
            )
            self._pinned_model = parent.llm_client.model
            self._pinned_context_window = parent._messages.context_window
        elif self._ephemeral_connection is not None:
            self._pinned_connection_name = ""
            self._pinned_model = (
                model.strip() if model is not None else self._ephemeral_connection.default_model
            )
            self._pinned_context_window = (
                validate_context_window(context_window)
                if context_window is not None
                else self._ephemeral_connection.default_context_window
            )
        else:
            has_saved_conn = bool(state.connection_name)
            saved_conn_exists = (
                has_saved_conn
                and find_connection(self._observed_config.connections, state.connection_name)
                is not None
            )
            conn_missing = has_saved_conn and not saved_conn_exists
            resolved_conn = self._observed_config.resolve_connection(
                state.connection_name if saved_conn_exists else ""
            )
            self._pinned_connection_name = (
                resolved_conn.name if resolved_conn is not None else ""
            )
            if model is not None:
                self._pinned_model = model.strip()
            elif not conn_missing and state.model:
                self._pinned_model = state.model
            else:
                self._pinned_model = (
                    resolved_conn.default_model if resolved_conn is not None else ""
                )
            if context_window is not None:
                self._pinned_context_window = validate_context_window(context_window)
            elif not conn_missing and state.context_window is not None:
                self._pinned_context_window = state.context_window
            else:
                self._pinned_context_window = (
                    resolved_conn.default_context_window
                    if resolved_conn is not None
                    else WINDOW_DEFAULT
                )
        # Config updates arriving during an active operation are applied at
        # its exit so a live LLM client is never swapped mid-request.
        self._pending_config_sync = False
        self._pending_connection_switch = False
        if parent is not None:
            self.llm_client = parent._build_child_client(
                self._snapshot_connection,
                self._pinned_model,
            )
        else:
            self.llm_client = LLMClient(
                self._resolved_connection(),
                model=self._resolved_model(),
            )

    def _build_toolset(
        self,
        host_tools: Sequence[Tool],
    ) -> tuple[dict[str, Tool], tuple[dict[str, object], ...], int]:
        """Compose base + host tools and their schema token estimate."""
        available_tools = tuple(
            tool for tool in host_tools if self._host_tool_available(tool)
        )
        if self.parent_id is None:
            base_tools = PRIMARY_TOOLS
            base_schemas = PRIMARY_TOOL_SCHEMAS
            base_tokens = PRIMARY_TOOL_SCHEMA_TOKENS
            extra_tools = available_tools
        else:
            base_tools = SUBAGENT_TOOLS
            base_schemas = SUBAGENT_TOOL_SCHEMAS
            base_tokens = SUBAGENT_TOOL_SCHEMA_TOKENS
            extra_tools = tuple(
                tool for tool in available_tools if tool.allow_in_subagent
            )
        if not extra_tools:
            return (
                {tool.name: tool for tool in base_tools},
                base_schemas,
                base_tokens,
            )
        combined = (*base_tools, *extra_tools)
        schemas = tuple(build_tool_schemas(combined))
        return (
            {tool.name: tool for tool in combined},
            schemas,
            estimate_tool_schema_tokens(schemas),
        )

    @staticmethod
    def _host_tool_available(tool: Tool) -> bool:
        check = tool.available
        if check is None:
            return True
        try:
            return bool(check())
        except Exception:  # noqa: BLE001 - failing predicate hides the tool safely
            return False

    def set_host_tools(self, host_tools: Sequence[Tool]) -> None:
        """Replace the host-tool registry; only created sessions rebuild now.

        Started sessions keep their creation-time schema for the lifetime of
        the session to protect the prompt-cache prefix.
        """
        self._host_tools = tuple(host_tools)
        if self._lifecycle_state != "created":
            return
        self._replace_tools()

    def _replace_tools(self) -> None:
        """Rebuild and install the current toolset (no-op when unchanged)."""
        if self._lifecycle_state == "closed":
            return
        tools, schemas, schema_tokens = self._build_toolset(self._host_tools)
        if tuple(self.tools) != tuple(tools) or self._tool_schemas != schemas:
            self.tools = tools
            self._tool_schemas = schemas
        self._messages.tool_schema_tokens = schema_tokens

    def _init_context(
        self,
        state: SessionArchive,
        *,
        parent: SessionOrchestrator | None,
    ) -> None:
        """Build messages, tools, agent profiles, and prompt context."""
        requested_agent = state.agent
        restored_messages = state.messages
        restored_usage = state.usage
        self._todos: tuple[TodoInternal, ...] = tuple(state.todos)

        if parent is None:
            self._agent_profiles = dict(DEFAULT_AGENT_PROFILES)
            self.subagent_profiles = dict(DEFAULT_SUBAGENT_PROFILES)
            self.startup_skill_index = _skills.render_index(
                self.workspace,
                directory=self._user_skills_dir,
            )
            self.project_instructions = load_project_instructions(self.workspace)
        else:
            self._agent_profiles = dict(parent.subagent_profiles)
            self.subagent_profiles = {}
            self.startup_skill_index = parent.startup_skill_index
            self.project_instructions = parent.project_instructions

        self.tools, self._tool_schemas, tool_schema_tokens = self._build_toolset(
            self._host_tools
        )

        if requested_agent and requested_agent in self._agent_profiles:
            self._agent_name = requested_agent
        elif "confirm" in self._agent_profiles:
            self._agent_name = "confirm"
        else:
            self._agent_name = next(iter(self._agent_profiles))

        self.reasoning_effort = EFFORT_DEFAULT
        self.web_search_enabled = WEB_SEARCH_DEFAULT_ENABLED
        self.session_allows: SessionAllows = state.session_allows

        initial_window = self._resolved_context_window()
        if restored_messages:
            self._messages = restore_messages(
                restored_messages,
                initial_window,
                self._observed_config.compact_at_percent,
                tool_schema_tokens=tool_schema_tokens,
                **restored_usage,
            )
        else:
            self._messages = new_messages(
                self._render_system_prompt(),
                initial_window,
                self._observed_config.compact_at_percent,
                tool_schema_tokens=tool_schema_tokens,
            )

    def _init_tool_view(self) -> None:
        """Build the narrow session view passed to session-aware tools."""
        use_default_skills = self._user_skills_dir is _skills.DEFAULT_USER_SKILLS_DIR
        resolved_user_skills = (
            self._user_skills_dir if isinstance(self._user_skills_dir, Path) else None
        )
        self._tool_view = SessionToolView(
            session_id=self.session_id,
            workspace=self.workspace,
            outputs_dir=self.outputs_dir,
            apply_todos=self.apply_todos,
            current_todos=self.current_todos,
            ask_user=self.ask_user,
            run_subagent=self.run_subagent,
            mcp_manager=self._mcp_manager,
            memory=self._memory_coordinator,
            user_skills_dir=resolved_user_skills,
            use_default_user_skills=use_default_skills,
        )

    def _init_runtime(self, config_store: ConfigStore) -> None:
        """Bind lifecycle state, the bridge, queue, input interpreter, config."""
        self._bridge = silent_bridge(self.session_id)
        self._bridge_bound = False
        self._lifecycle_state: Literal["created", "started", "closed"] = "created"
        self._operation_depth = 0
        # Serialize CONFIRM permission prompts within a session so parallel
        # calls re-evaluate freshly granted session allows before prompting.
        self.confirm_lock = asyncio.Lock()
        self._turn_queue = TurnQueue(
            execute_batch=self._run_queued_batch,
            is_closed=lambda: self._lifecycle_state == "closed",
            is_busy=lambda: self.busy,
            local_command=lambda: self._bridge.on_local_command,
            notice=self._emit_notice,
        )
        self._input_interpreter = (
            build_input_interpreter(
                self.workspace,
                self,
                agent_profiles=self._agent_profiles,
            )
            if self.parent_id is None
            else None
        )
        self._unsubscribe_config = (
            config_store.subscribe(self._on_config_changed)
            if self.parent_id is None
            else _noop
        )

    # ------------------------------------------------------------------
    # Runtime: lifecycle
    # ------------------------------------------------------------------

    def bind_bridge(self, bridge: SessionBridge) -> None:
        """Bind the session bridge exactly once, before the first turn."""
        if self._bridge_bound:
            raise RuntimeError("SessionOrchestrator session bridge is already bound")
        self._bridge = bridge
        self._bridge_bound = True

    def unbind_bridge(self) -> None:
        """Detach host handlers and revert to a silent session bridge."""
        self._bridge = silent_bridge(self.session_id)
        self._bridge_bound = False

    def _emit_notice(self, text: str) -> None:
        self._bridge.emit(NoticeSessionEvent(text=text))

    def _require_bridge_bound(self) -> None:
        if not self._bridge_bound:
            raise RuntimeError(_BRIDGE_NOT_BOUND_MESSAGE)

    async def start(self) -> None:
        """Warm the shell environment, then emit session_start once.

        The tool layer owns the login-shell snapshot; warming it here keeps the
        first shell command fast. A failed read falls back to the inherited
        environment and does not prevent the session from starting.
        """
        if self._lifecycle_state == "closed":
            raise RuntimeError("SessionOrchestrator is closed")
        if self._lifecycle_state == "started":
            return
        await shell_environment()
        # ----------------------------------------------------------
        # Hook: session_start
        # ----------------------------------------------------------
        await self.hooks.emit(
            SessionStartHookEvent(
                self.session_id,
                str(self.workspace),
                parent_session_id=self.parent_id,
            ),
        )
        self._lifecycle_state = "started"

    async def close(self) -> None:
        """Emit session_stop once (if opened), release resources, and unbind the bridge."""
        if self._lifecycle_state == "closed":
            return
        was_started = self._lifecycle_state == "started"
        self._lifecycle_state = "closed"
        try:
            await self._turn_queue.close()
            if was_started:
                # --------------------------------------------------
                # Hook: session_stop
                # --------------------------------------------------
                await self.hooks.emit(
                    SessionStopHookEvent(
                        self.session_id,
                        "shutdown",
                        parent_session_id=self.parent_id,
                    )
                )
        finally:
            self._unsubscribe_config()
            try:
                if self.parent_id is not None or self._cleanup_outputs_on_close:
                    store.clear_outputs(self.outputs_dir)
                # Every session owns its LLMClient: primary sessions close
                # their live client, children their snapshot client.
                await self.llm_client.close()
            finally:
                self.unbind_bridge()
                # Closed handles are inert tombstones: release heavy
                # conversation/tool state so a lingering frontend reference
                # cannot retain an entire conversation or tool registry.
                self._messages.messages.clear()
                self.tools.clear()
                self._input_interpreter = None
                self._turn_queue.notify_idle()

    # ------------------------------------------------------------------
    # Runtime: persistence
    # ------------------------------------------------------------------

    def _archive_state(self) -> SessionArchive:
        """Project live session state onto the archive record."""
        ephemeral = self._ephemeral_connection is not None
        return SessionArchive(
            session_id=self.session_id,
            workspace=self.workspace,
            agent=self._agent_name,
            messages=tuple(self._messages.messages),
            usage={
                "last_prompt_tokens": self._messages.last_prompt_tokens,
                "last_completion_tokens": self._messages.last_completion_tokens,
                "last_usage_available": self._messages.last_usage_available,
                "total_cached_tokens": self._messages.total_cached_tokens,
                "total_cache_prompt_tokens": self._messages.total_cache_prompt_tokens,
            },
            todos=self._todos,
            session_allows=self.session_allows,
            connection_name="" if ephemeral else self._pinned_connection_name,
            model="" if ephemeral else self._pinned_model,
            context_window=None if ephemeral else self._pinned_context_window,
        )

    def export_archive(self) -> dict[str, object]:
        """Return an opaque archive of this session's stable state.

        Only a primary session can be exported, and only while idle: a host
        must wait until ``submit()``/``run_prompt()``/``compact()`` returns.
        The returned mapping is a deep copy; mutating it cannot affect the
        live context.
        """
        if self.parent_id is not None:
            raise RuntimeError("child sessions cannot be exported")
        if self.busy:
            raise RuntimeError("session is busy; export after the current operation completes")
        return encode_archive(self._archive_state())

    @property
    def busy(self) -> bool:
        """Whether a turn or compaction operation is currently active."""
        return self._operation_depth > 0

    @property
    def state(self) -> Literal["created", "started", "closed"]:
        """Lifecycle state; the single source of truth for Session and runtime."""
        return self._lifecycle_state

    # ------------------------------------------------------------------
    # Runtime: model turns (the single request path)
    # ------------------------------------------------------------------
    # All user input enters through submit() (synchronous enqueue + Future):
    #   submit() -> TurnQueue -> _run_queued_batch()
    #            -> run_prompts() -> turn.run_turn() -> LLMClient.chat()
    # run_prompt() is an internal single-prompt helper for tests/subagents;
    # it converges on the same run_prompts() model-request entry.

    @property
    def model_configured(self) -> bool:
        """Whether the session's effective model connection can run turns."""
        configured = getattr(self.llm_client, "configured", None)
        if isinstance(configured, bool):
            return configured
        # Test/injected clients expose only a model name.
        return bool(str(getattr(self.llm_client, "model", "")).strip())

    async def run_prompt(self, text: str) -> str:
        """Run one prompt through the direct (non-queued) turn entry."""
        return await self.run_prompts((text,))

    async def run_prompts(self, texts: Sequence[str]) -> str:
        """Run prompts as one turn, bypassing the input queue.

        ``submit()`` is the queued entry used by frontends; this direct entry
        serves queued batches, slash-command prompts, tests, and child sessions.
        """
        self._require_bridge_bound()
        user_inputs = tuple(texts)
        if not user_inputs:
            raise ValueError("at least one prompt is required")
        with self._operation_scope():
            # Keep the session's system prompt immutable per turn so memory
            # edits never invalidate prompt caches mid-conversation; new
            # memories apply on new sessions (or via memory_search).
            self._clear_completed_todos_before_turn()
            return await run_turn(
                user_inputs,
                messages=self._messages,
                llm_client=self.llm_client,
                tools=self.tools,
                tool_schemas=self._tool_schemas,
                hooks=self.hooks,
                bridge=self._bridge,
                agent=self._agent,
                reasoning_effort=self.reasoning_effort,
                # Pass the renderer so compaction re-injection refreshes the
                # status block (including the current todo list) mid-turn.
                agent_status=self._render_agent_status,
                session=self,
            )

    # ------------------------------------------------------------------
    # Runtime: queued input (scheduling around model turns)
    # ------------------------------------------------------------------

    @property
    def pending_inputs(self) -> tuple[str, ...]:
        """Raw inputs waiting in this session's FIFO queue."""
        return self._turn_queue.pending_inputs

    @property
    def queue_active(self) -> bool:
        """Whether a queue runner or pending inputs still exist."""
        return self._turn_queue.active

    def submit(self, text: str) -> asyncio.Future[str | None]:
        """Queue one raw input and return a Future for its turn result.

        The input is queued synchronously: UI callers may ignore the returned
        future and rely on lifecycle events; script callers can await it to
        receive the final assistant answer (or None for local commands).
        """
        if self._lifecycle_state == "closed":
            raise RuntimeError("Session is closed")
        self._require_bridge_bound()
        if not isinstance(text, str):
            raise ValueError("input must be a string")
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("input must be a non-empty string")
        if not is_command(cleaned) and not self.model_configured:
            raise RuntimeError(_NO_MODEL_CONNECTION_MESSAGE)
        return self._turn_queue.enqueue(cleaned)

    def stop_current_turn(self, *, discard_pending: bool = False) -> None:
        """Cancel the current queued turn; pending inputs stay queued."""
        self._turn_queue.stop_current_turn(discard_pending=discard_pending)

    async def wait_until_idle(self) -> None:
        """Wait until no operation or queued input remains."""
        await self._turn_queue.wait_until_idle()

    async def _run_queued_batch(
        self,
        batch_entries: tuple[QueuedInput, ...],
        command_batch: bool,
    ) -> Callable[[], None]:
        """Execute one dequeued batch and return a deferred completion resolver.

        Returning the resolver lets ``TurnQueue`` settle idle state before
        waking ``await session.submit(...)``, so immediate follow-ups like
        ``await session.compact()`` or ``engine.save_session(session)`` never
        race with queue teardown.
        """
        batch = tuple(item.text for item in batch_entries)

        # Model-readiness admission: a prompt batch without a usable connection
        # fails before any turn event or context mutation.
        if not command_batch and not self.model_configured:
            readiness_error = RuntimeError(_NO_MODEL_CONNECTION_MESSAGE)
            self._emit_notice(f"Error: {_NO_MODEL_CONNECTION_MESSAGE}")

            def _fail_readiness() -> None:
                for item in batch_entries:
                    if not item.completion.done():
                        item.completion.set_exception(readiness_error)

            return _fail_readiness

        # 2. Tell the frontend which raw inputs entered this turn.
        self._bridge.emit(TurnStartedSessionEvent(user_messages=batch))

        cancelled = False
        error: str | None = None
        result: str | None = None
        raised: Exception | None = None
        try:
            # 3. Execute: slash command or batched user prompts.
            if command_batch:
                result = await self._run_command_batch(batch[0])
            else:
                prepared = self._prepare_prompt_batch(batch)
                if prepared:
                    result = await self.run_prompts(prepared)
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception as exc:  # noqa: BLE001 - turn error reported to UI
            error = f"{type(exc).__name__}: {exc}"
            raised = exc
        finally:
            # 4. Turn boundary: refresh files and report completion/cancellation.
            if self._input_interpreter is not None:
                self._input_interpreter.invalidate_files()
            self._bridge.emit(TurnFinishedSessionEvent(cancelled=cancelled, error=error))

        def _finalize() -> None:
            for item in batch_entries:
                if item.completion.done():
                    continue
                if raised is not None:
                    item.completion.set_exception(raised)
                else:
                    item.completion.set_result(result)

        return _finalize

    def _prepare_prompt_batch(self, batch: tuple[str, ...]) -> tuple[str, ...]:
        """Expand @file mentions for one batch; report invalid ones as notices."""
        interpreter = self._input_interpreter
        if interpreter is None:
            return batch
        collected: list[str] = []
        notes: list[str] = []
        for raw_prompt in batch:
            text = raw_prompt.strip()
            if not text:
                continue
            try:
                collected.append(interpreter.prepare_prompt(text))
            except ValueError as exc:
                notes.append(f"Error: {exc}")
        for note in notes:
            self._emit_notice(note)
        return tuple(collected)

    async def _run_command_batch(self, text: str) -> str | None:
        """Interpret and run one slash command (or its returned prompt)."""
        with self._operation_scope():
            if self._input_interpreter is None:
                return await self.run_prompt(text)
            outcome = await self._input_interpreter.handle(text)
            if outcome.note:
                self._emit_notice(outcome.note)
            if outcome.prompt is None:
                return None
            if not self.model_configured:
                raise RuntimeError(_NO_MODEL_CONNECTION_MESSAGE)
            try:
                return await self.run_prompt(outcome.prompt)
            finally:
                self._input_interpreter.invalidate_files()

    def cache_usage_totals(self) -> tuple[int, int]:
        """Return cumulative ``(cached_tokens, cache_prompt_tokens)``."""
        return (
            self._messages.total_cached_tokens,
            self._messages.total_cache_prompt_tokens,
        )

    def latest_assistant_text(self, limit: int = 2_000) -> str:
        """Return the latest non-empty assistant text produced so far."""
        for message in reversed(self._messages.messages):
            if message.get("role") != "assistant":
                continue
            content = message.get("content")
            if isinstance(content, str) and content.strip():
                text = content.strip()
                return text if len(text) <= limit else text[:limit] + "…"
        return ""

    @contextmanager
    def _operation_scope(self) -> Iterator[None]:
        """Enter a busy operation scope (reentrant).

        Direct operations (turns, compaction, command handling) enter this
        scope. Nested calls only increase the depth; when the outermost scope
        exits, pending config/selection changes are applied once and the turn
        queue is notified that the session is idle.
        """
        self._turn_queue.mark_busy()
        self._operation_depth += 1
        try:
            yield
        finally:
            self._operation_depth -= 1
            if self._operation_depth == 0 and self._pending_config_sync:
                self._apply_pending_changes()
            self._turn_queue.notify_idle()

    # ------------------------------------------------------------------
    # Runtime: commands
    # ------------------------------------------------------------------

    def clear_conversation(self) -> None:
        """Clear history, todos, and session scratch outputs.

        Session-scoped tool allows stay on the session; clearing only the
        conversation does not revoke approvals already bound to this session.
        """
        clear_messages(self._messages)
        store.clear_outputs(self.outputs_dir)
        self._set_todos(())

    async def compact(self) -> CompactionInternal:
        """Manual compaction, regardless of threshold.

        Emits the result as a NoticeSessionEvent (same channel as automatic
        compaction), so the host displays a string and never formats it.
        """
        with self._operation_scope():
            result = await summarize_messages(
                self._messages,
                self.llm_client,
                COMPACTION_PROMPT,
            )
            note = format_compaction_result(result) or "Nothing to compact"
            self._emit_notice(note)
            return result

    def switch_agent(self, name: str) -> None:
        """Switch the active profile; every built-in agent shares one template."""
        if name not in self._agent_profiles:
            available = ", ".join(self._agent_profiles)
            raise ValueError(f"unknown agent '{name}'; available: {available}")
        self._agent_name = name

    def set_reasoning_effort(self, effort: str) -> None:
        """Change the dynamic reasoning effort for this session."""
        if effort not in EFFORT_CHOICES:
            choices = ", ".join(EFFORT_CHOICES)
            raise ValueError(f"unknown reasoning effort '{effort}'; expected: {choices}")
        self.reasoning_effort = effort

    def set_web_search_enabled(self, enabled: bool) -> None:
        """Enable/disable web tool calls for this session (opt-in).

        The tools stay in the model schema; a pre_tool_use hook rejects calls
        while disabled. Takes effect on the next tool call. Hosts should call
        this only when idle.
        """
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        self.web_search_enabled = enabled

    def set_connection(
        self,
        connection: str | ConnectionInternal,
        *,
        model: str | None = None,
        context_window: int | None = None,
        reset_model: bool = False,
    ) -> None:
        """Pin to one saved connection name, an ephemeral ConnectionInternal, or ``""``.

        Optionally updates the active model and context window atomically.
        """
        if model is not None:
            if not isinstance(model, str):
                raise TypeError("model must be a str")
            next_model: str | None = model.strip()
        else:
            next_model = None
        next_window = (
            validate_context_window(context_window) if context_window is not None else None
        )
        prev_ephemeral = self._ephemeral_connection
        prev_pinned = self._pinned_connection_name
        prev_model = self._resolved_model()
        if isinstance(connection, ConnectionInternal):
            connection_changed = prev_ephemeral != connection
            self._ephemeral_connection = connection
            self._pinned_connection_name = ""
        else:
            if (
                connection
                and find_connection(self._observed_config.connections, connection) is None
            ):
                available = (
                    ", ".join(conn.name for conn in self._observed_config.connections) or "(none)"
                )
                raise ValueError(f"unknown connection '{connection}'; available: {available}")
            connection_changed = prev_ephemeral is not None or prev_pinned != connection
            self._ephemeral_connection = None
            self._pinned_connection_name = connection
        if reset_model:
            self._pinned_model = ""
            self._pinned_context_window = None
        else:
            if next_model is not None:
                self._pinned_model = next_model
            else:
                # Switching endpoint without specifying a model follows the new
                # connection's own default_model instead of carrying a stale id.
                self._pinned_model = ""
            model_changed = self._resolved_model() != prev_model
            if next_window is not None:
                self._pinned_context_window = next_window
            elif connection_changed or model_changed:
                self._pinned_context_window = None
        if self.busy:
            # Do not rebind/retire the provider client under an active stream.
            # Snapshot reports the selection immediately; the switch applies
            # once the current operation reaches its safe boundary.
            self._pending_connection_switch = True
            self._pending_config_sync = True
            return
        self._apply_pending_changes()

    def _resolved_connection(self) -> ConnectionInternal | None:
        if self.parent_id is not None:
            return self._snapshot_connection
        if self._ephemeral_connection is not None:
            return self._ephemeral_connection
        return self._observed_config.resolve_connection(self._pinned_connection_name)

    def _resolved_model(self) -> str:
        if self._pinned_model:
            return self._pinned_model
        desired = self._resolved_connection()
        return desired.default_model if desired is not None else ""

    def _resolved_context_window(self) -> int:
        if self._pinned_context_window is not None:
            return self._pinned_context_window
        desired = self._resolved_connection()
        return desired.default_context_window if desired is not None else WINDOW_DEFAULT

    def _apply_selection(self) -> None:
        """Bind the resolved selection to the live client and context limits."""
        if self.parent_id is not None:
            # A child keeps its spawn-time client snapshot for its whole run;
            # it never rebinds from config updates.
            return
        connection = self._resolved_connection()
        model = self._resolved_model()
        if self.llm_client.connection != connection or self.llm_client.model != model:
            self.llm_client.rebind(connection, model=model)
        window = self._resolved_context_window()
        compact_at = self._observed_config.compact_at_percent
        if (
            self._messages.context_window != window
            or self._messages.compact_at_percent != compact_at
        ):
            update_limits(self._messages, window, compact_at)

    def _on_config_changed(
        self,
        core_config: CoreInternal,
        renamed_connection: tuple[str, str] | None = None,
    ) -> None:
        """Record a core config snapshot and apply it at the safe boundary.

        Busy sessions keep their active LLM client and context limits until
        the current operation finishes, then converge once at operation exit.
        Child sessions never subscribe and keep their client snapshot.
        """
        if self.parent_id is not None or core_config == self._observed_config:
            return

        self._observed_config = core_config
        if (
            renamed_connection is not None
            and self._pinned_connection_name == renamed_connection[0]
        ):
            self._pinned_connection_name = renamed_connection[1]
        # If the pinned connection was deleted, fall back cleanly to the default
        # connection, its default model, and the runtime default context window.
        if (
            self._pinned_connection_name
            and find_connection(core_config.connections, self._pinned_connection_name) is None
        ):
            self._pinned_connection_name = ""
            self._pinned_model = ""
            self._pinned_context_window = None
        if self.busy:
            self._pending_config_sync = True
            return
        self._apply_pending_changes()

    def _apply_pending_changes(self) -> None:
        """Apply the latest observed config to the live client and limits."""
        self._pending_config_sync = False
        self._pending_connection_switch = False
        self._apply_selection()

    # ------------------------------------------------------------------
    # Runtime: queries
    # ------------------------------------------------------------------

    def _displayed_connection_names(self) -> tuple[str, str]:
        """Return (connection, model) to display; pending selection wins while busy."""
        connection_name = self.llm_client.name
        model_name = self.llm_client.model
        if self.busy and self._pending_connection_switch:
            connection = self._resolved_connection()
            connection_name = connection.name if connection is not None else ""
            model_name = self._resolved_model()
        return connection_name, model_name

    def snapshot(self) -> SessionSnapshotInternal:
        """Return a fresh read-only snapshot for UI rendering."""
        connection_name, model_name = self._displayed_connection_names()
        return SessionSnapshotInternal(
            agent_names=tuple(self._agent_profiles),
            agent_name=self._agent_name,
            approval=self._agent.approval,
            model_name=model_name,
            reasoning_effort=self.reasoning_effort,
            workspace=self.workspace,
            web_search_enabled=self.web_search_enabled,
            connection_name=connection_name,
            todos=self._todos,
        )

    def context_usage(self) -> UsageSnapshot:
        """Return the latest context usage (measured, or estimated fallback)."""
        return usage(self._messages)

    @property
    def todos(self) -> tuple[TodoInternal, ...]:
        """Current session task list as a read-only snapshot."""
        return self._todos

    # ------------------------------------------------------------------
    # Runtime: command tree and file completion
    # ------------------------------------------------------------------

    def commands(self) -> tuple[CommandInternal, ...]:
        """Available command tree for the UI's hierarchical / menu and /help."""
        if self._input_interpreter is None:
            return ()
        return self._input_interpreter.command_infos()

    def suggest_files(self, partial: str) -> tuple[str, ...]:
        """Project-level file candidates for @ completion."""
        if self._input_interpreter is None:
            return ()
        return self._input_interpreter.suggest_files(partial)

    def skills(self) -> tuple[SkillInternal, ...]:
        """Query current skill metadata directly from disk."""
        return _skills.entries(self.workspace, directory=self._user_skills_dir)

    def shell_rules(self) -> tuple[PermissionRule, ...] | None:
        """Return active compiled shell permission rules for this session's Engine."""
        if self._permissions is None:
            return None
        return self._permissions.shell_rules()

    # ------------------------------------------------------------------
    # Internal: accessors
    # ------------------------------------------------------------------

    @property
    def _agent(self) -> AgentProfile:
        return self._agent_profiles[self._agent_name]

    def _render_system_prompt(self) -> str:
        """Compose the active profile with project context and memories."""
        memories = (
            self._memory_coordinator.prompt_block(self.workspace)
            if self._memory_coordinator is not None
            else ""
        )
        return render_system_prompt(
            self._agent.prompt_template,
            self.startup_skill_index,
            self.project_instructions,
            memories=memories,
        )

    def _render_agent_status(self) -> str:
        """Environment and policy metadata injected before each request."""
        host_status: list[str] = []
        for tool in self._host_tools:
            if tool.name not in self.tools:
                continue
            provider = getattr(tool, "status", None)
            if not callable(provider):
                continue
            try:
                line = provider(self.session_id)
            except Exception:  # noqa: BLE001 - status is best-effort metadata
                continue
            if isinstance(line, str) and line.strip():
                host_status.append(line.strip())
        return render_agent_status(
            workspace=self.workspace,
            agent=self._agent,
            web_search_enabled=self.web_search_enabled,
            todos=self._todos,
            messages=self._messages,
            host_status=tuple(host_status),
        )

    # ------------------------------------------------------------------
    # Tool authorization and execution context
    # ------------------------------------------------------------------

    def tool_view(self) -> SessionToolView:
        """Return the narrow session view supplied to session-aware tools."""
        return self._tool_view

    @property
    def approval_mode(self) -> ApprovalMode:
        return self._agent.approval

    @property
    def on_session_allow(self) -> Callable[[ToolSessionAllow], None] | None:
        return self._remember_session_allows if self.parent_id is None else None

    # ------------------------------------------------------------------
    # Session help for tool effects
    # ------------------------------------------------------------------

    def apply_todos(self, todos: tuple[TodoInternal, ...]) -> None:
        """Replace the session task list and notify the bound host."""
        self._set_todos(todos)

    def _clear_completed_todos_before_turn(self) -> None:
        """Clear a fully completed checklist before the next user turn."""
        if self._todos and all(item.status == "completed" for item in self._todos):
            self._set_todos(())

    def _set_todos(self, todos: tuple[TodoInternal, ...]) -> None:
        """Replace the todo tuple and emit TodosUpdated when it changed."""
        normalized = tuple(todos)
        if normalized == self._todos:
            return
        self._todos = normalized
        self._notify_todos()

    def current_todos(self) -> tuple[TodoInternal, ...]:
        """Return the current task list for incremental todo updates."""
        return self._todos

    def _notify_todos(self) -> None:
        self._bridge.emit(
            _make_todos_updated([(item.content, item.status) for item in self._todos])
        )

    async def ask_user(self, request: dict[str, object]) -> object:
        """Ask the bound UI; ``None`` signals no UI or an answer timeout."""
        handler = self._bridge.on_ask_user
        if handler is None:
            return None
        try:
            return await asyncio.wait_for(
                handler(request),
                timeout=ASK_USER_TIMEOUT_S,
            )
        except TimeoutError:
            return None

    # ------------------------------------------------------------------
    # Session-owned state used by global policy hooks
    # ------------------------------------------------------------------

    def _remember_session_allows(self, added: ToolSessionAllow) -> None:
        self.session_allows = merge_tool_session_allow(self.session_allows, added)

    # ------------------------------------------------------------------
    # Child session coordination
    # ------------------------------------------------------------------

    async def run_subagent(
        self,
        *,
        agent: str | None,
        prompt: str,
    ) -> str:
        """Run one isolated child session for a delegated subagent call."""
        return await run_subagent_session(self, agent=agent, prompt=prompt)

    def _build_child_client(
        self,
        connection: ConnectionInternal | None,
        model: str,
    ) -> LLMClient:
        """Build the isolated client snapshot handed to a child session."""
        return LLMClient(connection, model=model)

    def spawn_child(self, archive: SessionArchive) -> SessionOrchestrator:
        """Build a child runtime that snapshots this session's live resources."""
        return SessionOrchestrator(
            self.config_store,
            archive,
            hooks=self.hooks,
            host_tools=self._host_tools,
            parent=self,
        )

    def is_mcp_server_auto_approved(self, server: str) -> bool:
        """Whether the injected MCP manager marks ``server`` auto-approved."""
        manager = self._mcp_manager
        return bool(manager is not None and manager.is_auto_approved(server))

    def mcp_auto_approved_servers(self) -> tuple[str, ...]:
        """Configured MCP servers with ``auto_approve=True`` for global rules."""
        manager = self._mcp_manager
        if manager is None:
            return ()
        getter = getattr(manager, "auto_approved_servers", None)
        if callable(getter):
            return tuple(getter())
        configs = getattr(manager, "_configs", ())
        return tuple(
            config.name
            for config in configs
            if getattr(config, "auto_approve", False)
        )

    def add_cache_usage(
        self,
        cached_tokens: int,
        cache_prompt_tokens: int,
    ) -> None:
        """Roll a finished child's cache counters into this session."""
        if cache_prompt_tokens <= 0:
            return
        self._messages.total_cached_tokens += cached_tokens
        self._messages.total_cache_prompt_tokens += cache_prompt_tokens
        snap = usage(self._messages)
        self._bridge.emit(
            _make_usage_updated(
                last_prompt_tokens=snap.prompt_tokens,
                last_completion_tokens=snap.completion_tokens,
                total_cached_tokens=snap.cached_tokens,
                cache_hit_ratio=snap.cache_hit_ratio,
                context_tokens=snap.context_tokens,
                context_window=snap.window,
                context_ratio=snap.ratio,
                estimated=snap.estimated,
            )
        )
