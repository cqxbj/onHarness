"""Per-session orchestrator behind the public :class:`on_core.Session`."""

from __future__ import annotations

import asyncio
import html
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ...events import (
    NoticeSessionEvent,
    TurnFinishedSessionEvent,
    TurnStartedSessionEvent,
    _make_checklist_updated,
    _make_tasks_updated,
    _make_usage_updated,
)
from ..actions.tools import (
    PRIMARY_TOOLS,
    SUBAGENT_TOOLS,
    SessionToolView,
    Tool,
)
from ..guards import permissions_store as _permissions_store
from ..guards.hooks import (
    SessionStartHookEvent,
    SessionStopHookEvent,
)
from ..guards.permissions import ShellRule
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
)
from ..model.llm import LLMClient
from ..primitives import persistence as _persistence
from ..primitives.sandbox import sandbox_status
from ..primitives.shell_env import shell_environment
from ..primitives.tasks import TaskRegistry, TaskResult, TaskSnapshot
from ..state import memory as _memory
from ..state import skills as _skills
from ..state.checklist import (
    ChecklistItemInternal,
)
from ..state.config import (
    ConnectionInternal,
    CoreInternal,
    find_connection,
    validate_context_window,
)
from ..state.constants import (
    ASK_USER_TIMEOUT_S,
    BACKGROUND_TASK_MAX_RUNNING,
    EFFORT_CHOICES,
    EFFORT_DEFAULT,
    WEB_SEARCH_DEFAULT_ENABLED,
    WINDOW_DEFAULT,
)
from ..state.skills import SkillInternal
from ..state.types import ApprovalMode
from . import session_store as store
from .queue import QueuedInput, TurnQueue
from .session_bridge import SessionBridge, silent_bridge
from .session_environment import SessionEnvironment, SessionOverrides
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
    # Session-owned step checklist, newest state from the checklist tool.
    checklist: tuple[ChecklistItemInternal, ...] = ()
    # Currently running background tasks owned by this session.
    tasks: tuple[TaskSnapshot, ...] = ()
    # Per-session toggle for the OS shell sandbox (effective only when available).
    sandbox_enabled: bool = True


_NO_MODEL_CONNECTION_MESSAGE = "No model connection is configured; add a connection in Settings."
_BRIDGE_NOT_BOUND_MESSAGE = (
    "SessionOrchestrator session bridge is not bound; call bind_bridge() first"
)
_TASK_LABEL_LIMIT = 80


def _noop() -> None:
    """Release hook for sessions that hold no config subscription."""


def _short_task_label(text: str) -> str:
    single = " ".join(text.split())
    return single if len(single) <= _TASK_LABEL_LIMIT else single[: _TASK_LABEL_LIMIT - 1] + "…"


def _format_task_prompt(item: TaskResult) -> str:
    """Wrap one background task completion as untrusted harness-delivered data."""
    label = html.escape(_short_task_label(item.label), quote=True)
    body = item.output.rstrip()
    return (
        f'<task-result id="{html.escape(item.id, quote=True)}" '
        f'kind="{html.escape(item.kind, quote=True)}" '
        f'status="{html.escape(item.status, quote=True)}" '
        f'label="{label}">\n{body}\n</task-result>'
    )


def _resolve_outputs_dir(
    session_id: str,
    *,
    is_child: bool,
    paths: _persistence.DataPaths,
) -> Path:
    """Return the per-session scratch directory derived from Engine paths."""
    raw = (
        _persistence.outputs_dir(session_id, subagent=True)
        if is_child
        else paths.outputs_dir(session_id)
    )
    return raw.expanduser().resolve()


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

    Resources:
      * Shared (``self._env``): Engine-owned data paths, live config store,
        global hooks, MCP runtime. Sessions use these but never close them.
      * Owned (``self.*``): archive-derived identity/work, selection and
        ``LLMClient``, messages/tools/checklist, queue/bridge, input interpreter,
        derived outputs/skills/memories dirs. ``close()`` releases only these.
      * Stateless modules: skills, memory reads/writes, permission rules,
        MCP parsing — called as functions with explicit paths/data.
    """

    def __init__(
        self,
        env: SessionEnvironment,
        state: SessionArchive,
        *,
        overrides: SessionOverrides | None = None,
        parent: SessionOrchestrator | None = None,
    ) -> None:
        self._env = env
        self._init_identity(state, parent=parent)
        self._init_selection(
            state,
            overrides=overrides or SessionOverrides(),
            parent=parent,
        )
        self._init_context(state, parent=parent)
        self._init_runtime()
        self._init_tool_view()

    # -- construction phases ---------------------------------------------

    def _init_identity(
        self,
        state: SessionArchive,
        *,
        parent: SessionOrchestrator | None,
    ) -> None:
        """Bind identity, derived session paths, and shared env references."""
        self.session_id = state.session_id
        self.parent_id = parent.session_id if parent is not None else None
        self.workspace = Path(state.workspace).resolve()
        self.outputs_dir = _resolve_outputs_dir(
            self.session_id,
            is_child=parent is not None,
            paths=self._env.paths,
        )
        self._user_skills_dir = self._env.paths.skills_dir
        self._memory_dir = self._env.paths.memories_dir if parent is None else None

    def _init_selection(
        self,
        state: SessionArchive,
        *,
        overrides: SessionOverrides,
        parent: SessionOrchestrator | None,
    ) -> None:
        """Establish this session's connection/model/window selection.

        Primary sessions pin their own saved (or initial default) selection so
        changing global defaults in another session never mutates them. Child
        sessions snapshot the parent's live connection, model, and context
        window into an isolated LLMClient; they never subscribe to config
        changes or rebind the parent's client.
        """
        self._observed_config = self._env.config_store.config
        self._ephemeral_connection: ConnectionInternal | None = (
            overrides.ephemeral_connection if parent is None else None
        )
        model = overrides.model
        context_window = overrides.context_window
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
    ) -> tuple[dict[str, Tool], tuple[dict[str, object], ...], int]:
        """Compose the static primary or subagent tool roster."""
        if self.parent_id is None:
            return (
                {tool.name: tool for tool in PRIMARY_TOOLS},
                PRIMARY_TOOL_SCHEMAS,
                PRIMARY_TOOL_SCHEMA_TOKENS,
            )
        return (
            {tool.name: tool for tool in SUBAGENT_TOOLS},
            SUBAGENT_TOOL_SCHEMAS,
            SUBAGENT_TOOL_SCHEMA_TOKENS,
        )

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
        self._checklist: tuple[ChecklistItemInternal, ...] = tuple(state.checklist)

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

        self.tools, self._tool_schemas, tool_schema_tokens = self._build_toolset()

        if requested_agent and requested_agent in self._agent_profiles:
            self._agent_name = requested_agent
        elif "confirm" in self._agent_profiles:
            self._agent_name = "confirm"
        else:
            self._agent_name = next(iter(self._agent_profiles))

        self.reasoning_effort = EFFORT_DEFAULT
        self.web_search_enabled = WEB_SEARCH_DEFAULT_ENABLED
        self.sandbox_enabled = True
        # In-memory exact (tool_name, target) approvals for this session only.
        self.session_allows: set[tuple[str, str]] = set()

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
        self._tool_view = SessionToolView(
            session_id=self.session_id,
            workspace=self.workspace,
            outputs_dir=self.outputs_dir,
            apply_checklist=self.apply_checklist,
            current_checklist=self.current_checklist,
            ask_user=self.ask_user,
            run_subagent=self.run_subagent,
            mcp_manager=self._env.mcp_manager if self.parent_id is None else None,
            memory_dir=self._memory_dir,
            user_skills_dir=self._user_skills_dir,
            tasks=self._tasks,
            on_task_claimed=self._on_task_claimed if self._tasks is not None else None,
            sandbox_enabled=lambda: self.sandbox_enabled,
        )

    def _init_runtime(self) -> None:
        """Bind lifecycle state, the bridge, queue, input interpreter, config."""
        self._bridge = silent_bridge(self.session_id)
        self._bridge_bound = False
        self._lifecycle_state: Literal["created", "started", "closed"] = "created"
        self._operation_depth = 0
        # Serialize CONFIRM permission prompts within a session so parallel
        # calls re-evaluate freshly granted session allows before prompting.
        self.confirm_lock = asyncio.Lock()
        self._tasks: TaskRegistry | None = (
            TaskRegistry(
                max_running=BACKGROUND_TASK_MAX_RUNNING,
                on_change=self._on_tasks_changed,
                on_complete=self._on_task_complete,
            )
            if self.parent_id is None
            else None
        )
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
            self._env.config_store.subscribe(self._on_config_changed)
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
        await self._env.hooks.emit(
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
            if self._tasks is not None:
                await self._tasks.cancel_all()
            if was_started:
                # --------------------------------------------------
                # Hook: session_stop
                # --------------------------------------------------
                await self._env.hooks.emit(
                    SessionStopHookEvent(
                        self.session_id,
                        "shutdown",
                        parent_session_id=self.parent_id,
                    )
                )
        finally:
            self._unsubscribe_config()
            try:
                if self.parent_id is not None:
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
            checklist=self._checklist,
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
            self._clear_completed_checklist_before_turn()
            return await run_turn(
                user_inputs,
                messages=self._messages,
                llm_client=self.llm_client,
                tools=self.tools,
                tool_schemas=self._tool_schemas,
                hooks=self._env.hooks,
                bridge=self._bridge,
                agent=self._agent,
                reasoning_effort=self.reasoning_effort,
                # Pass the renderer so compaction re-injection refreshes the
                # status block (including the current checklist) mid-turn.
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
        if batch_entries and batch_entries[0].background:
            return await self._run_background_batch(batch_entries)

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

    async def _run_background_batch(
        self,
        batch_entries: tuple[QueuedInput, ...],
    ) -> Callable[[], None]:
        """Claim undelivered task results and feed them into one model turn."""
        claimed: list[TaskResult] = []
        if self._tasks is not None:
            for entry in batch_entries:
                item = self._tasks.claim_completion(entry.text)
                if item is not None:
                    claimed.append(item)

        def _resolve(value: str | None = None, exc: Exception | None = None) -> None:
            for entry in batch_entries:
                if entry.completion.done():
                    continue
                if exc is not None:
                    entry.completion.set_exception(exc)
                else:
                    entry.completion.set_result(value)

        # Already pulled via tasks(id) or cleared before this batch ran.
        if not claimed:
            return _resolve

        notice_lines = [
            f"[{item.id}] {item.status} · {item.kind}: "
            f"{_short_task_label(item.label)}"
            for item in claimed
        ]
        self._emit_notice("\n".join(notice_lines))

        if not self.model_configured:
            self._emit_notice(f"Error: {_NO_MODEL_CONNECTION_MESSAGE}")
            return _resolve

        prompts = tuple(_format_task_prompt(item) for item in claimed)
        # Empty user_messages avoids rendering fake user bubbles for task outputs.
        self._bridge.emit(TurnStartedSessionEvent(user_messages=()))

        cancelled = False
        error: str | None = None
        result: str | None = None
        raised: Exception | None = None
        try:
            result = await self.run_prompts(prompts)
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception as exc:  # noqa: BLE001 - turn error reported to UI
            error = f"{type(exc).__name__}: {exc}"
            raised = exc
        finally:
            if self._input_interpreter is not None:
                self._input_interpreter.invalidate_files()
            self._bridge.emit(TurnFinishedSessionEvent(cancelled=cancelled, error=error))

        return lambda: _resolve(result, raised)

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

    async def cancel_background_tasks(self) -> None:
        """Cancel all running background tasks, drop queued deliveries, and await cleanup."""
        self._turn_queue.discard_background()
        if self._tasks is not None:
            await self._tasks.cancel_all()

    def clear_conversation(self) -> None:
        """Clear history, checklist, background tasks, and session scratch outputs.

        Session-scoped tool allows stay on the session; clearing only the
        conversation does not revoke approvals already bound to this session.
        """
        self._turn_queue.discard_background()
        if self._tasks is not None:
            self._tasks.cancel_all_nowait()
        clear_messages(self._messages)
        store.clear_outputs(self.outputs_dir)
        self._set_checklist(())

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

    def set_sandbox_enabled(self, enabled: bool) -> None:
        """Enable/disable the OS shell sandbox for this session."""
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        self.sandbox_enabled = enabled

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
            checklist=self._checklist,
            tasks=self._tasks.running() if self._tasks is not None else (),
            sandbox_enabled=self.sandbox_enabled,
        )

    def context_usage(self) -> UsageSnapshot:
        """Return the latest context usage (measured, or estimated fallback)."""
        return usage(self._messages)

    @property
    def checklist(self) -> tuple[ChecklistItemInternal, ...]:
        """Current session step checklist as a read-only snapshot."""
        return self._checklist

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

    def shell_rules(self) -> tuple[ShellRule, ...]:
        """Return active compiled shell permission rules for this session's Engine."""
        return _permissions_store.active_shell_rules(self._env.paths.permissions_path)

    # ------------------------------------------------------------------
    # Internal: accessors
    # ------------------------------------------------------------------

    @property
    def _agent(self) -> AgentProfile:
        return self._agent_profiles[self._agent_name]

    def _render_system_prompt(self) -> str:
        """Compose the active profile with project context and memories."""
        memories = (
            _memory.prompt_block(self._env.paths.memories_dir, self.workspace)
            if self.parent_id is None
            else ""
        )
        return render_system_prompt(
            self._agent.prompt_template,
            self.startup_skill_index,
            self.project_instructions,
            memories=memories,
            workspace=str(self.workspace),
        )

    def _render_agent_status(self) -> str:
        """Environment and policy metadata injected before each request."""
        sb = sandbox_status()
        if sb.enabled and self.sandbox_enabled:
            sandbox_label = (
                f"{sb.backend} (shell writes limited to cwd and temp dirs; "
                "reads and network allowed)"
            )
        elif sb.enabled:
            sandbox_label = "off (disabled for this session; shell can write outside cwd)"
        else:
            sandbox_label = "off (unavailable; shell can write outside cwd)"
        active_tasks = (
            tuple(
                f"{item.id} [{item.kind}] {item.status}: {_short_task_label(item.label)}"
                for item in self._tasks.active()
            )
            if self._tasks is not None
            else ()
        )
        return render_agent_status(
            workspace=self.workspace,
            agent=self._agent,
            web_search_enabled=self.web_search_enabled,
            checklist=self._checklist,
            messages=self._messages,
            sandbox=sandbox_label,
            tasks=active_tasks,
        )

    # ------------------------------------------------------------------
    # Tool authorization and execution context
    # ------------------------------------------------------------------

    def tool_view(self) -> SessionToolView:
        """Return the narrow session view supplied to session-aware tools."""
        return self._tool_view

    @property
    def memory_dir(self) -> Path | None:
        return self._memory_dir

    @property
    def approval_mode(self) -> ApprovalMode:
        return self._agent.approval

    @property
    def on_session_allow(self) -> Callable[[tuple[str, str]], None] | None:
        return self._remember_session_allows if self.parent_id is None else None

    # ------------------------------------------------------------------
    # Session help for tool effects
    # ------------------------------------------------------------------

    def apply_checklist(self, checklist: tuple[ChecklistItemInternal, ...]) -> None:
        """Replace the session step checklist and notify the bound host."""
        self._set_checklist(checklist)

    def _clear_completed_checklist_before_turn(self) -> None:
        """Clear a fully completed checklist before the next user turn."""
        if self._checklist and all(item.status == "completed" for item in self._checklist):
            self._set_checklist(())

    def _set_checklist(self, checklist: tuple[ChecklistItemInternal, ...]) -> None:
        """Replace the checklist tuple and emit ChecklistUpdated when it changed."""
        normalized = tuple(checklist)
        if normalized == self._checklist:
            return
        self._checklist = normalized
        self._notify_checklist()

    def current_checklist(self) -> tuple[ChecklistItemInternal, ...]:
        """Return the current step checklist for incremental updates."""
        return self._checklist

    def _notify_checklist(self) -> None:
        self._bridge.emit(
            _make_checklist_updated([(item.content, item.status) for item in self._checklist])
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

    def _remember_session_allows(self, key: tuple[str, str]) -> None:
        self.session_allows.add(key)

    # ------------------------------------------------------------------
    # Child session coordination
    # ------------------------------------------------------------------

    @property
    def tasks(self) -> TaskRegistry | None:
        """Background task registry for primary sessions (None in children)."""
        return self._tasks

    def _on_tasks_changed(self, tasks: tuple[TaskSnapshot, ...]) -> None:
        if self._lifecycle_state == "closed":
            return
        self._bridge.emit(
            _make_tasks_updated(
                [(item.id, item.kind, item.label, item.started_at) for item in tasks]
            )
        )

    def _on_task_complete(self, result: TaskResult) -> None:
        if self._lifecycle_state == "closed":
            return
        self._turn_queue.enqueue_background(result.id)

    def _on_task_claimed(self, task_id: str) -> None:
        self._turn_queue.discard_background(task_id)

    async def run_subagent(
        self,
        *,
        agent: str | None,
        prompt: str,
        description: str = "",
        background: bool = False,
    ) -> str:
        """Run one isolated child session inline or as a background task."""
        return await run_subagent_session(
            self,
            agent=agent,
            description=description,
            prompt=prompt,
            background=background,
        )

    def _build_child_client(
        self,
        connection: ConnectionInternal | None,
        model: str,
    ) -> LLMClient:
        """Build the isolated client snapshot handed to a child session."""
        return LLMClient(connection, model=model)

    @classmethod
    def child(
        cls,
        parent: SessionOrchestrator,
        archive: SessionArchive,
    ) -> SessionOrchestrator:
        """Build a child runtime that snapshots this session's live resources."""
        return cls(parent._env.for_child(), archive, parent=parent)

    def spawn_child(self, archive: SessionArchive) -> SessionOrchestrator:
        """Compatibility wrapper around :meth:`child`."""
        return SessionOrchestrator.child(self, archive)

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
