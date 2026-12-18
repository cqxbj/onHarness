"""Per-session orchestrator behind the public :class:`on_core.Session`."""

from __future__ import annotations

import asyncio
import shutil
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .. import persistence as _persistence
from ..agent import AgentProfile, ApprovalMode
from ..callbacks import UIBridge, silent_ui
from ..config import ConfigStore, CoreConfig
from ..constants import (
    ASK_USER_TIMEOUT_S,
    EFFORT_CHOICES,
    EFFORT_DEFAULT,
    WEB_SEARCH_DEFAULT_ENABLED,
)
from ..context import (
    CompactionResult,
    UsageSnapshot,
    clear_context,
    format_compaction_result,
    get_context_system_prompt,
    new_context,
    restore_context,
    set_context_system_prompt,
    summarize_context,
    update_limits,
    usage,
)
from ..context import usage_payload as _usage_payload
from ..hook import (
    HookDispatcher,
    SessionStartEvent,
    SessionStopEvent,
)
from ..input import CommandInfo, is_command
from ..llm import LLMClient, find_connection
from ..permissions import (
    ToolPermissionRuleSet,
    default_tool_path_rules,
    merge_tool_permission_rules,
)
from ..prompts import (
    COMPACTION_PROMPT,
    render_system_prompt,
)
from ..shell_env import shell_environment
from ..skills import SkillInfo, discover_prompt_skills
from ..tools import (
    PRIMARY_TOOLS,
    SUBAGENT_TOOLS,
    McpToolGateway,
    SessionToolView,
    TodoItem,
)
from .execution import run_subagent_session, run_turn
from .persistence import SessionArchive, encode_archive
from .support import (
    DEFAULT_AGENT_PROFILES,
    DEFAULT_SUBAGENT_PROFILES,
    build_input_interpreter,
    load_project_instructions,
    render_agent_status,
)

__all__ = [
    "SessionOrchestrator",
    "SessionSnapshot",
]


@dataclass(frozen=True, slots=True)
class SessionSnapshot:
    """A point-in-time session state snapshot, never a live reference."""

    agent_names: tuple[str, ...]
    agent_name: str
    approval: ApprovalMode
    model_name: str
    reasoning_effort: str
    workspace: Path
    # Per-session opt-in. Web tools stay in the model schema for prompt-cache
    # stability; when false, the pre-tool policy rejects calls and status says off.
    web_search_enabled: bool = False
    connection_name: str = ""
    # Session-owned task list, newest state from the todo tool.
    todos: tuple[TodoItem, ...] = ()


@dataclass(slots=True)
class _QueuedInput:
    """One raw input and the completion future returned by ``submit()``."""

    text: str
    completion: asyncio.Future[str | None]


_NO_MODEL_CONNECTION_MESSAGE = (
    "No model connection is configured; add a connection in Settings."
)


def _retrieve_completion_exception(
    completion: asyncio.Future[str | None],
) -> None:
    """Mark a never-awaited future exception retrieved (UI callers ignore it)."""
    if not completion.cancelled():
        completion.exception()


class SessionOrchestrator:
    """Private implementation coordinated by the public Session facade."""

    def __init__(
        self,
        config_store: ConfigStore,
        state: SessionArchive,
        *,
        mcp_manager: McpToolGateway | None = None,
        hooks: HookDispatcher,
        parent: SessionOrchestrator | None = None,
    ) -> None:
        self.config_store = config_store
        self.hooks = hooks
        self._mcp_manager = mcp_manager

        self.session_id = state.session_id
        requested_agent = state.agent
        restored_messages = state.messages
        restored_usage = state.usage
        self._todos: tuple[TodoItem, ...] = tuple(state.todos)

        self.parent_id = parent.session_id if parent is not None else None
        self.workspace = Path(state.workspace).resolve()
        self.outputs_dir = (
            _persistence.outputs_dir(
                self.session_id,
                subagent=parent is not None,
            )
            .expanduser()
            .resolve()
        )
        # Session-fixed permission data, built once and reused per call.
        self.default_tool_path_ruleset = default_tool_path_rules(
            read_only_roots=(self.outputs_dir,)
        )
        self._tool_view = SessionToolView(
            workspace=self.workspace,
            outputs_dir=self.outputs_dir,
            apply_todos=self.apply_todos,
            current_todos=self.current_todos,
            ask_user=self.ask_user,
            run_subagent=self.run_subagent,
            mcp_manager=mcp_manager,
        )
        self._core_config = config_store.config
        # Config updates arriving during an active operation are applied at
        # its exit so a live LLM client is never swapped mid-request.
        self._runtime_config_dirty = False

        if parent is None:
            self.tools = {tool.name: tool for tool in PRIMARY_TOOLS}
            self._agent_profiles = dict(DEFAULT_AGENT_PROFILES)
            self.subagent_profiles = dict(DEFAULT_SUBAGENT_PROFILES)
            self.startup_skills = discover_prompt_skills(self.workspace)
            self.project_instructions = load_project_instructions(
                self.workspace
            )
            self.llm_client = LLMClient(
                self._core_config.resolve_connection()
            )
        else:
            self.tools = {tool.name: tool for tool in SUBAGENT_TOOLS}
            self._agent_profiles = dict(parent.subagent_profiles)
            self.subagent_profiles = {}
            self.startup_skills = list(parent.startup_skills)
            self.project_instructions = parent.project_instructions
            self.llm_client = parent.llm_client

        if requested_agent and requested_agent in self._agent_profiles:
            self._agent_name = requested_agent
        elif "confirm" in self._agent_profiles:
            self._agent_name = "confirm"
        else:
            self._agent_name = next(iter(self._agent_profiles))

        self.pinned_connection = ""
        self.reasoning_effort = EFFORT_DEFAULT
        self.web_search_enabled = WEB_SEARCH_DEFAULT_ENABLED
        self.session_allows: ToolPermissionRuleSet = state.session_allows

        if restored_messages:
            self._context = restore_context(
                restored_messages,
                self._core_config.context_window,
                self._core_config.compact_at_percent,
                **restored_usage,
            )
        else:
            self._context = new_context(
                self._render_system_prompt(),
                self._core_config.context_window,
                self._core_config.compact_at_percent,
            )

        self._ui_bridge = silent_ui()
        self._ui_bound = False
        self._state: Literal["created", "open", "closed"] = "created"
        self._active_operation_count = 0
        self._pending_inputs: deque[_QueuedInput] = deque()
        self._queue_runner_task: asyncio.Task[None] | None = None
        self._current_turn_task: asyncio.Task[None] | None = None
        self._idle_event = asyncio.Event()
        self._idle_event.set()
        self._input = (
            build_input_interpreter(
                self.workspace,
                self,
                agent_profiles=self._agent_profiles,
            )
            if self.parent_id is None
            else None
        )
        self._unsubscribe_config = config_store.subscribe(self.apply_config)

    # ------------------------------------------------------------------
    # Runtime: lifecycle
    # ------------------------------------------------------------------

    def bind_ui_bridge(self, ui: UIBridge) -> None:
        """Bind the UI bridge exactly once, before the first run_prompt()."""
        if self._ui_bound:
            raise RuntimeError("SessionOrchestrator UI bridge is already bound")
        self._ui_bridge = ui
        self._ui_bound = True

    def unbind_ui_bridge(self) -> None:
        """Detach UI callbacks and revert to a silent bridge."""
        self._ui_bridge = silent_ui()
        self._ui_bound = False

    async def open(self) -> None:
        """Warm the shell environment, then emit session_start once.

        The tool layer owns the login-shell snapshot; warming it here keeps the
        first shell command fast. A failed read falls back to the inherited
        environment and does not prevent the session from opening.
        """
        if self._state == "closed":
            raise RuntimeError("SessionOrchestrator is closed")
        if self._state == "open":
            return
        await shell_environment()
        # ----------------------------------------------------------
        # Hook: session_start
        # ----------------------------------------------------------
        await self.hooks.emit(
            SessionStartEvent(self.session_id, str(self.workspace)),
        )
        self._state = "open"

    async def close(self) -> None:
        """Emit session_stop once (if opened), release provider client, and unbind UI."""
        if self._state == "closed":
            return
        was_open = self._state == "open"
        self._state = "closed"
        self._discard_pending_inputs()
        current_task = asyncio.current_task()
        background_tasks: list[asyncio.Task[None]] = []
        for task in (self._current_turn_task, self._queue_runner_task):
            if task is not None and task is not current_task and not task.done():
                task.cancel()
                background_tasks.append(task)
        for task in background_tasks:
            try:
                await task
            except BaseException:  # noqa: BLE001 - cancellation is expected
                pass
        try:
            if was_open:
                # --------------------------------------------------
                # Hook: session_stop
                # --------------------------------------------------
                await self.hooks.emit(
                    SessionStopEvent(self.session_id, "shutdown")
                )
        finally:
            self._unsubscribe_config()
            try:
                if self.parent_id is not None:
                    shutil.rmtree(self.outputs_dir, ignore_errors=True)
                else:
                    # Children share the parent's client; only the root owns it.
                    await self.llm_client.close()
            finally:
                self.unbind_ui_bridge()
                # Closed handles are inert tombstones: release heavy
                # conversation/tool state so a lingering frontend reference
                # cannot retain an entire conversation or tool registry.
                self._context.messages.clear()
                self.tools.clear()
                self._input = None
                self._pending_inputs.clear()
                self._notify_if_idle()

    # ------------------------------------------------------------------
    # Runtime: persistence
    # ------------------------------------------------------------------

    def export_archive(self) -> dict[str, object]:
        """Return an opaque archive of this session's stable state.

        Only a primary session can be exported, and only while idle: a host
        must wait until ``submit()``/``run_prompt()``/``compact()`` returns.
        The returned mapping is a deep copy; mutating it cannot affect the
        live context.
        """
        if self.parent_id is not None:
            raise RuntimeError("child sessions cannot be exported")
        if self._active_operation_count:
            raise RuntimeError(
                "session is busy; export after the current operation completes"
            )
        # Project the live runtime onto SessionArchive; encode_archive owns the
        # deep copy that makes the returned archive safe to mutate.
        state = SessionArchive(
            session_id=self.session_id,
            workspace=self.workspace,
            agent=self._agent_name,
            messages=tuple(self._context.messages),
            usage={
                "last_prompt_tokens": self._context.last_prompt_tokens,
                "last_completion_tokens": self._context.last_completion_tokens,
                "last_usage_available": self._context.last_usage_available,
                "total_cached_tokens": self._context.total_cached_tokens,
                "total_cache_prompt_tokens": self._context.total_cache_prompt_tokens,
            },
            todos=self._todos,
            session_allows=self.session_allows,
        )
        return encode_archive(state)

    @property
    def busy(self) -> bool:
        """Whether a turn or compaction operation is currently active."""
        return self._active_operation_count > 0

    # ------------------------------------------------------------------
    # Runtime: model turns (the single request path)
    # ------------------------------------------------------------------
    # All user input enters through submit() (synchronous enqueue + Future):
    #   submit() -> input queue -> _drain_input_queue()
    #            -> _execute_queued_turn() -> run_prompts()
    #            -> turn.run_turn() -> LLMClient.chat()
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
        """Run one task in this session and return the final answer."""
        return await self.run_prompts((text,))

    async def run_prompts(self, texts: Sequence[str]) -> str:
        """Run one or more user prompts as a single model turn."""
        if not self._ui_bound:
            raise RuntimeError(
                "SessionOrchestrator UI bridge is not bound; "
                "call bind_ui_bridge() first"
            )
        user_inputs = tuple(texts)
        if not user_inputs:
            raise ValueError("at least one prompt is required")
        with self._operation():
            # A fully completed plan is finished work: clear it before the next
            # user turn so it does not linger as stale state or UI. Unfinished
            # lists persist so interrupted tasks can resume.
            if self._todos and all(
                item.status == "completed" for item in self._todos
            ):
                self._todos = ()
                self._notify_todos()
            return await run_turn(
                user_inputs,
                context=self._context,
                llm_client=self.llm_client,
                tools=self.tools,
                hooks=self.hooks,
                ui_bridge=self._ui_bridge,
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
        return tuple(item.text for item in self._pending_inputs)

    @property
    def queue_active(self) -> bool:
        """Whether a queue runner or pending inputs still exist."""
        runner = self._queue_runner_task
        return bool(self._pending_inputs) or (
            runner is not None and not runner.done()
        )

    def submit(self, text: str) -> asyncio.Future[str | None]:
        """Queue one raw input and return a Future for its turn result.

        The input is queued synchronously: UI callers may ignore the returned
        future and rely on lifecycle callbacks; script callers can await it to
        receive the final assistant answer (or None for local commands).
        """
        if self._state == "closed":
            raise RuntimeError("Session is closed")
        if not self._ui_bound:
            raise RuntimeError(
                "SessionOrchestrator UI bridge is not bound; "
                "call bind_ui_bridge() first"
            )
        if not isinstance(text, str):
            raise ValueError("input must be a string")
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("input must be a non-empty string")
        if not is_command(cleaned) and not self.model_configured:
            raise RuntimeError(_NO_MODEL_CONNECTION_MESSAGE)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError as exc:
            raise RuntimeError("submit requires a running event loop") from exc
        completion: asyncio.Future[str | None] = loop.create_future()
        completion.add_done_callback(_retrieve_completion_exception)
        self._idle_event.clear()
        self._pending_inputs.append(_QueuedInput(cleaned, completion))
        runner = self._queue_runner_task
        if runner is None or runner.done():
            self._queue_runner_task = loop.create_task(self._drain_input_queue())
        return completion

    def _discard_pending_inputs(self) -> None:
        while self._pending_inputs:
            item = self._pending_inputs.popleft()
            if not item.completion.done():
                item.completion.cancel()

    def stop_current_turn(self, *, discard_pending: bool = False) -> None:
        """Cancel the current queued turn; pending inputs stay queued."""
        if discard_pending:
            self._discard_pending_inputs()
        task = self._current_turn_task
        if task is not None and not task.done():
            task.cancel()

    async def wait_until_idle(self) -> None:
        """Wait until no operation or queued input remains."""
        while self.busy or self.queue_active:
            await self._idle_event.wait()

    def _notify_if_idle(self) -> None:
        if not self.busy and not self.queue_active:
            self._idle_event.set()

    async def _drain_input_queue(self) -> None:
        """Pick the next batch and run it as one cancellable turn.

        Batch boundary rules:
          * contiguous non-command inputs -> one multi-message turn
          * any slash-prefixed input -> one separate command boundary
          * a frontend local command hook may consume a command first
        """
        if self._input is not None:
            is_command = self._input.is_command
        else:

            def is_command(text: str) -> bool:
                return text.lstrip().startswith("/")

        try:
            while self._pending_inputs and self._state != "closed":
                # A direct compact()/prompt operation may still be finishing;
                # never start a queued turn on top of it.
                while self.busy and self._state != "closed":
                    await asyncio.sleep(0)
                if self._state == "closed":
                    break
                head_entry = self._pending_inputs[0]
                head = head_entry.text
                consumed_by_local = False
                if is_command(head) and self._ui_bridge.on_local_command:
                    # The frontend owns this command (e.g. desktop's /clear,
                    # /delete-session); remove it before awaiting the hook.
                    self._pending_inputs.popleft()
                    consumed_by_local = True
                    try:
                        handled = bool(
                            await self._ui_bridge.on_local_command(head)
                        )
                    except Exception as exc:  # noqa: BLE001 - isolate UI hook
                        if self._ui_bridge.on_notice is not None:
                            self._ui_bridge.on_notice(
                                f"{type(exc).__name__}: {exc}"
                            )
                        handled = True
                    if self._state == "closed":
                        if not head_entry.completion.done():
                            head_entry.completion.set_result(None)
                        break
                    if handled:
                        if not head_entry.completion.done():
                            head_entry.completion.set_result(None)
                        continue
                    # Not a frontend command: restore it so the regular command
                    # turn owns consumption/cancellation atomically.
                    self._pending_inputs.appendleft(head_entry)
                    consumed_by_local = False

                if is_command(head):
                    batch_entries = (head_entry,)
                    command_batch = True
                    consume_from_queue = not consumed_by_local
                else:
                    contiguous: list[_QueuedInput] = []
                    for pending_item in self._pending_inputs:
                        if is_command(pending_item.text):
                            break
                        contiguous.append(pending_item)
                    batch_entries = tuple(contiguous)
                    command_batch = False
                    consume_from_queue = True

                # Each batch runs in its own task so Stop can cancel only that
                # turn while the runner loop (and pending queue) survives.
                turn_task = asyncio.create_task(
                    self._execute_queued_turn(
                        batch_entries,
                        command_batch=command_batch,
                        consume_from_queue=consume_from_queue,
                    )
                )
                self._current_turn_task = turn_task
                try:
                    await turn_task
                except asyncio.CancelledError:
                    if self._state == "closed":
                        break
                    continue
                finally:
                    if self._current_turn_task is turn_task:
                        self._current_turn_task = None
        finally:
            if self._queue_runner_task is asyncio.current_task():
                self._queue_runner_task = None
            self._notify_if_idle()

    async def _execute_queued_turn(
        self,
        batch_entries: tuple[_QueuedInput, ...],
        *,
        command_batch: bool,
        consume_from_queue: bool,
    ) -> None:
        """Execute one dequeued batch and report its lifecycle to the UI."""
        # 1. Consume queue entries at the exact moment the turn starts; if Stop
        #    cancels before this task runs, the batch remains pending.
        if consume_from_queue:
            for expected in batch_entries:
                if (
                    self._pending_inputs
                    and self._pending_inputs[0] is expected
                ):
                    self._pending_inputs.popleft()
                else:
                    break
        batch = tuple(item.text for item in batch_entries)

        # Model-readiness admission: a prompt batch without a usable connection
        # fails before any turn callback or context mutation.
        if not command_batch and not self.model_configured:
            error = RuntimeError(_NO_MODEL_CONNECTION_MESSAGE)
            for item in batch_entries:
                if not item.completion.done():
                    item.completion.set_exception(error)
            if self._ui_bridge.on_notice is not None:
                self._ui_bridge.on_notice(f"Error: {_NO_MODEL_CONNECTION_MESSAGE}")
            return

        # 2. Tell the frontend which raw inputs entered this turn.
        if self._ui_bridge.on_turn_started is not None:
            self._ui_bridge.on_turn_started(batch)

        cancelled = False
        error: str | None = None
        result: str | None = None
        try:
            # 3. Execute: slash command or batched user prompts.
            if command_batch:
                result = await self._dispatch_command(batch[0])
            else:
                prepared: tuple[str, ...]
                if self._input is None:
                    prepared = batch
                else:
                    collected: list[str] = []
                    notes: list[str] = []
                    for raw_prompt in batch:
                        text = raw_prompt.strip()
                        if not text:
                            continue
                        try:
                            collected.append(self._input.prepare_prompt(text))
                        except ValueError as exc:
                            notes.append(f"Error: {exc}")
                    for note in notes:
                        if self._ui_bridge.on_notice is not None:
                            self._ui_bridge.on_notice(note)
                    prepared = tuple(collected)
                if prepared:
                    result = await self.run_prompts(prepared)
            for item in batch_entries:
                if not item.completion.done():
                    item.completion.set_result(result)
        except asyncio.CancelledError:
            cancelled = True
            for item in batch_entries:
                if not item.completion.done():
                    item.completion.cancel()
            raise
        except Exception as exc:  # noqa: BLE001 - turn error reported to UI
            error = f"{type(exc).__name__}: {exc}"
            for item in batch_entries:
                if not item.completion.done():
                    item.completion.set_exception(exc)
        finally:
            # 4. Turn boundary: refresh files and report completion/cancellation.
            if self._input is not None:
                self._input.invalidate_files()
            if self._ui_bridge.on_turn_finished is not None:
                self._ui_bridge.on_turn_finished(cancelled, error)

    async def _dispatch_command(self, text: str) -> str | None:
        """Interpret and run one slash command (or its returned prompt)."""
        with self._operation():
            if self._input is None:
                return await self.run_prompt(text)
            outcome = await self._input.handle(text)
            if outcome.note and self._ui_bridge.on_notice is not None:
                self._ui_bridge.on_notice(outcome.note)
            if outcome.prompt is None:
                return None
            if not self.model_configured:
                raise RuntimeError(_NO_MODEL_CONNECTION_MESSAGE)
            try:
                return await self.run_prompt(outcome.prompt)
            finally:
                self._input.invalidate_files()

    def cache_usage_totals(self) -> tuple[int, int]:
        """Return cumulative ``(cached_tokens, cache_prompt_tokens)``."""
        return (
            self._context.total_cached_tokens,
            self._context.total_cache_prompt_tokens,
        )

    def latest_assistant_text(self, limit: int = 2_000) -> str:
        """Return the latest non-empty assistant text produced so far."""
        for message in reversed(self._context.messages):
            if message.get("role") != "assistant":
                continue
            content = message.get("content")
            if isinstance(content, str) and content.strip():
                text = content.strip()
                return text if len(text) <= limit else text[:limit] + "…"
        return ""

    @contextmanager
    def _operation(self) -> Iterator[None]:
        """Mark a state-mutating operation; export requires depth zero."""
        self._idle_event.clear()
        self._active_operation_count += 1
        try:
            yield
        finally:
            self._active_operation_count -= 1
            if (
                self._active_operation_count == 0
                and self._runtime_config_dirty
            ):
                self._apply_runtime_config()
            self._notify_if_idle()

    # ------------------------------------------------------------------
    # Runtime: commands
    # ------------------------------------------------------------------

    def clear_conversation(self) -> None:
        """Clear history, todos, and session scratch outputs.

        Session-scoped tool allows stay on the session; clearing only the
        conversation does not revoke approvals already bound to this session.
        """
        clear_context(self._context)
        had_todos = bool(self._todos)
        self._todos = ()
        shutil.rmtree(self.outputs_dir, ignore_errors=True)
        if had_todos:
            self._notify_todos()

    async def compact(self) -> CompactionResult:
        """Manual compaction, regardless of threshold.

        Emits the result note via on_notice (same channel as automatic compaction),
        so the host displays a string and never formats the result itself.
        """
        with self._operation():
            result = await summarize_context(
                self._context,
                self.llm_client,
                COMPACTION_PROMPT,
            )
            note = format_compaction_result(result) or "Nothing to compact"
            if self._ui_bridge.on_notice is not None:
                self._ui_bridge.on_notice(note)
            return result

    def switch_agent(self, name: str) -> None:
        """Switch the active profile; every built-in agent shares one template."""
        if name not in self._agent_profiles:
            available = ", ".join(self._agent_profiles)
            raise ValueError(f"unknown agent '{name}'; available: {available}")
        self._agent_name = name
        self._refresh_system_prompt()

    def set_reasoning_effort(self, effort: str) -> None:
        """Change the dynamic reasoning effort for this session."""
        if effort not in EFFORT_CHOICES:
            choices = ", ".join(EFFORT_CHOICES)
            raise ValueError(
                f"unknown reasoning effort '{effort}'; expected: {choices}"
            )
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

    def set_connection(self, connection_name: str) -> None:
        """Pin this session to one saved connection, or ``""`` to follow default."""
        if (
            connection_name
            and find_connection(self._core_config.connections, connection_name)
            is None
        ):
            available = ", ".join(
                conn.name for conn in self._core_config.connections
            ) or "(none)"
            raise ValueError(
                f"unknown connection '{connection_name}'; available: {available}"
            )
        self.pinned_connection = connection_name
        self._sync_connection()

    def _sync_connection(self) -> None:
        """Resolve the active connection and bind the live client to it."""
        connection = self._core_config.resolve_connection(
            self.pinned_connection
        )
        self.llm_client.rebind(connection)

    def apply_config(
        self,
        core_config: CoreConfig,
        renamed_connection: tuple[str, str] | None = None,
    ) -> None:
        """Record a core config snapshot and apply it at the safe boundary.

        Busy sessions keep their active LLM client and context limits until
        the current operation finishes, then converge once at operation exit.
        """
        if core_config == self._core_config:
            return

        self._core_config = core_config
        if (
            renamed_connection is not None
            and self.pinned_connection == renamed_connection[0]
        ):
            self.pinned_connection = renamed_connection[1]
        # If the pinned connection was deleted, fall back to the default.
        if (
            self.pinned_connection
            and find_connection(core_config.connections, self.pinned_connection)
            is None
        ):
            self.pinned_connection = ""
        if self.busy:
            self._runtime_config_dirty = True
            return
        self._apply_runtime_config()

    def _apply_runtime_config(self) -> None:
        """Apply the latest desired config to the live client and limits."""
        self._runtime_config_dirty = False
        self._sync_connection()
        update_limits(
            self._context,
            self._core_config.context_window,
            self._core_config.compact_at_percent,
        )

    # ------------------------------------------------------------------
    # Runtime: queries
    # ------------------------------------------------------------------

    def snapshot(self) -> SessionSnapshot:
        """Return a fresh read-only snapshot for UI rendering."""
        return SessionSnapshot(
            agent_names=tuple(self._agent_profiles),
            agent_name=self._agent_name,
            approval=self._agent.approval,
            model_name=self.llm_client.model,
            reasoning_effort=self.reasoning_effort,
            workspace=self.workspace,
            web_search_enabled=self.web_search_enabled,
            connection_name=self.llm_client.name,
            todos=self._todos,
        )

    def context_usage(self) -> UsageSnapshot:
        """Return the latest context usage (measured, or estimated fallback)."""
        return usage(self._context)

    def usage_payload(self) -> dict[str, object]:
        """Return the public plain-data usage payload for views/callbacks."""
        return _usage_payload(self._context)

    @property
    def todos(self) -> tuple[TodoItem, ...]:
        """Current session task list as a read-only snapshot."""
        return self._todos

    def todos_payload(self) -> tuple[dict[str, str], ...]:
        """Return the public plain-data todo list for views/callbacks."""
        return tuple(
            {"content": item.content, "status": item.status}
            for item in self._todos
        )

    # ------------------------------------------------------------------
    # Runtime: command tree and file completion
    # ------------------------------------------------------------------

    def commands(self) -> tuple[CommandInfo, ...]:
        """Available command tree for the UI's hierarchical / menu and /help."""
        if self._input is None:
            return ()
        return self._input.command_infos()

    def suggest_files(self, partial: str) -> tuple[str, ...]:
        """Project-level file candidates for @ completion."""
        if self._input is None:
            return ()
        return self._input.suggest_files(partial)

    def skills(self) -> tuple[SkillInfo, ...]:
        """Query current skill metadata directly from disk."""
        return tuple(
            SkillInfo(skill.name, skill.description, skill.scope)
            for skill in discover_prompt_skills(self.workspace)
        )

    # ------------------------------------------------------------------
    # Internal: accessors
    # ------------------------------------------------------------------

    @property
    def _agent(self) -> AgentProfile:
        return self._agent_profiles[self._agent_name]

    def _render_system_prompt(self) -> str:
        """Compose the active profile with the discovered project context."""
        return render_system_prompt(
            self._agent.prompt_template,
            self.startup_skills,
            self.project_instructions,
        )

    def _refresh_system_prompt(self) -> None:
        """Store the composed prompt while preserving conversation history."""
        composed = self._render_system_prompt()
        if composed != get_context_system_prompt(self._context):
            set_context_system_prompt(self._context, composed)

    def _render_agent_status(self) -> str:
        """Environment and policy metadata injected before each request."""
        return render_agent_status(
            workspace=self.workspace,
            agent=self._agent,
            web_search_enabled=self.web_search_enabled,
            todos=self._todos,
            context=self._context,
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
    def on_session_allow(self) -> Callable[[ToolPermissionRuleSet], None] | None:
        return self._remember_session_allows if self.parent_id is None else None

    # ------------------------------------------------------------------
    # Session help for tool effects
    # ------------------------------------------------------------------

    def apply_todos(self, todos: tuple[TodoItem, ...]) -> None:
        """Replace the session task list and notify the bound UI."""
        normalized = tuple(todos)
        if normalized == self._todos:
            return
        self._todos = normalized
        self._notify_todos()

    def current_todos(self) -> tuple[TodoItem, ...]:
        """Return the current task list for incremental todo updates."""
        return self._todos

    def _notify_todos(self) -> None:
        if self._ui_bridge.on_todos is not None:
            self._ui_bridge.on_todos(self.todos_payload())

    async def ask_user(self, request: dict[str, object]) -> object:
        """Ask the bound UI; ``None`` signals no UI or an answer timeout."""
        handler = self._ui_bridge.on_ask_user
        if handler is None:
            return None
        try:
            return await asyncio.wait_for(
                handler(request),
                timeout=ASK_USER_TIMEOUT_S,
            )
        except asyncio.TimeoutError:
            return None

    # ------------------------------------------------------------------
    # Session-owned state used by global policy hooks
    # ------------------------------------------------------------------

    def _remember_session_allows(self, added: ToolPermissionRuleSet) -> None:
        self.session_allows = merge_tool_permission_rules(self.session_allows, added)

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

    def spawn_child(self, archive: SessionArchive) -> SessionOrchestrator:
        """Build a child runtime that shares this primary session's resources."""
        return SessionOrchestrator(
            self.config_store,
            archive,
            hooks=self.hooks,
            parent=self,
        )

    def is_mcp_server_auto_approved(self, server: str) -> bool:
        """Whether the injected MCP manager marks ``server`` auto-approved."""
        manager = self._mcp_manager
        return bool(manager is not None and manager.is_auto_approved(server))

    def add_cache_usage(
        self,
        cached_tokens: int,
        cache_prompt_tokens: int,
    ) -> None:
        """Roll a finished child's cache counters into this session."""
        if cache_prompt_tokens <= 0:
            return
        self._context.total_cached_tokens += cached_tokens
        self._context.total_cache_prompt_tokens += cache_prompt_tokens
        if self._ui_bridge.on_usage is not None:
            self._ui_bridge.on_usage(self.usage_payload())
