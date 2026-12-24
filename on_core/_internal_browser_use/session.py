"""Independent Browser Use session.

This session type is deliberately minimal and separate from the coding
``Session``: only the browser tool, a browser prompt/status block, model and
reasoning-effort selection, the turn queue, and in-memory conversation state.
There is no workspace, persistence, skills, memories, MCP, todos, agents, or
slash-command surface.

It reuses only core conversation primitives (``Messages``, ``LLMClient``,
``TurnQueue``, ``run_turn``, tool dispatch, hooks) from ``_internal``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from .._internal.actions.tools._base import Tool
from .._internal.guards.hooks import HookDispatcher, SessionStartHookEvent, SessionStopHookEvent
from .._internal.input.agent import AgentProfile
from .._internal.input.messages import (
    CompactionInternal,
    clear_messages,
    format_compaction_result,
    format_context_capacity,
    new_messages,
    summarize_messages,
    update_limits,
    usage,
)
from .._internal.input.tool_schemas import build_tool_schemas, estimate_tool_schema_tokens
from .._internal.loop.queue import QueuedInput, TurnQueue
from .._internal.loop.session_bridge import (
    SessionBridge,
    make_session_bridge,
    silent_bridge,
)
from .._internal.loop.session_store import clear_outputs
from .._internal.loop.turn import run_turn
from .._internal.model.llm import LLMClient
from .._internal.primitives import persistence as _persistence
from .._internal.state.config import (
    ConfigStore,
    ConnectionInternal,
    CoreInternal,
    find_connection,
    validate_context_window,
)
from .._internal.state.constants import (
    DEFAULT_MAX_STEPS,
    EFFORT_CHOICES,
    EFFORT_DEFAULT,
    WINDOW_DEFAULT,
)
from .._internal.state.types import ApprovalMode
from ..events import (
    NoticeSessionEvent,
    SessionEvent,
    TurnFinishedSessionEvent,
    TurnStartedSessionEvent,
)
from ..views import BrowserSessionSnapshotOutput, ContextUsageOutput, SessionStatusOutput
from .prompt import BROWSER_COMPACTION_PROMPT, BROWSER_SYSTEM_PROMPT
from .tool import BrowserToolRuntime, make_browser_tool

__all__ = ["BrowserSession"]

_NO_MODEL_CONNECTION_MESSAGE = "No model connection is configured; add a connection in Settings."
_BROWSER_AGENT = AgentProfile(
    prompt_template=BROWSER_SYSTEM_PROMPT,
    max_steps=DEFAULT_MAX_STEPS,
    approval=ApprovalMode.AUTO,
    description="Browser Use: operates the built-in Chromium browser only.",
)


class BrowserSession:
    """Standalone Browser Use session handle and runtime.

    Create through ``Engine.create_browser_session``. Call :meth:`start` once
    with an event sink, drive turns with :meth:`submit`, and close with
    :meth:`close` (or let ``Engine.shutdown`` close it). Conversation history
    is in-memory only.
    """

    def __init__(
        self,
        config_store: ConfigStore,
        *,
        session_id: str,
        browser_tool: BrowserToolRuntime,
        hooks: HookDispatcher,
        ephemeral_connection: ConnectionInternal | None = None,
        model: str | None = None,
        context_window: int | None = None,
        detach: Callable[[BrowserSession], None] | None = None,
    ) -> None:
        self.session_id = session_id
        self.parent_id: str | None = None
        self.workspace: Path | None = None
        self.hooks = hooks
        self._browser_tool = browser_tool
        self._detach = detach
        self.outputs_dir = _persistence.temporary_outputs_dir(session_id).expanduser().resolve()

        self.tools: dict[str, Tool] = {}
        tool = make_browser_tool(browser_tool)
        self.tools[tool.name] = tool
        self._tool_schemas = tuple(build_tool_schemas(self.tools.values()))
        tool_schema_tokens = estimate_tool_schema_tokens(self._tool_schemas)

        self._config_store = config_store
        self._observed_config: CoreInternal = config_store.config
        self._ephemeral_connection = ephemeral_connection
        self._pinned_connection_name = ""
        self._pinned_model = ""
        self._pinned_context_window: int | None = None
        if ephemeral_connection is not None:
            self._pinned_model = (
                model.strip() if model is not None else ephemeral_connection.default_model
            )
            self._pinned_context_window = (
                validate_context_window(context_window)
                if context_window is not None
                else ephemeral_connection.default_context_window
            )
        else:
            resolved = self._observed_config.resolve_connection("")
            self._pinned_connection_name = resolved.name if resolved is not None else ""
            self._pinned_model = (
                model.strip()
                if model is not None
                else (resolved.default_model if resolved is not None else "")
            )
            self._pinned_context_window = (
                validate_context_window(context_window)
                if context_window is not None
                else (
                    resolved.default_context_window
                    if resolved is not None
                    else WINDOW_DEFAULT
                )
            )
        self._pending_config_sync = False
        self._pending_connection_switch = False
        self.llm_client = LLMClient(
            self._resolved_connection(),
            model=self._resolved_model(),
        )
        self.reasoning_effort = EFFORT_DEFAULT
        self._messages = new_messages(
            BROWSER_SYSTEM_PROMPT.rstrip() + "\n",
            self._resolved_context_window(),
            self._observed_config.compact_at_percent,
            tool_schema_tokens=tool_schema_tokens,
        )

        self._bridge: SessionBridge = silent_bridge(self.session_id)
        self._lifecycle_state: Literal["created", "started", "closed"] = "created"
        self._operation_depth = 0
        self._turn_queue = TurnQueue(
            execute_batch=self._run_queued_batch,
            is_closed=lambda: self._lifecycle_state == "closed",
            is_busy=lambda: self.busy,
            local_command=lambda: None,
            notice=self._emit_notice,
        )
        self._unsubscribe_config = config_store.subscribe(self._on_config_changed)

    # -- lifecycle --------------------------------------------------------

    @property
    def state(self) -> Literal["created", "started", "closed"]:
        return self._lifecycle_state

    @property
    def busy(self) -> bool:
        return self._operation_depth > 0

    @property
    def pending_inputs(self) -> tuple[str, ...]:
        return self._turn_queue.pending_inputs

    @property
    def todos(self) -> tuple[object, ...]:
        """Browser sessions have no todo tool; run_turn reads this hook."""
        return ()

    @property
    def model_configured(self) -> bool:
        configured = getattr(self.llm_client, "configured", None)
        if isinstance(configured, bool):
            return configured
        return bool(str(getattr(self.llm_client, "model", "")).strip())

    async def start(
        self,
        *,
        on_event: Callable[[SessionEvent], None] | None = None,
    ) -> None:
        """Bind the event sink and start this session (``created -> started``)."""
        if self._lifecycle_state == "closed":
            raise RuntimeError("Session is closed")
        if self._lifecycle_state == "started":
            raise RuntimeError("Session is already started")
        self._bridge = make_session_bridge(session_id=self.session_id, on_event=on_event)
        try:
            await self.hooks.emit(
                SessionStartHookEvent(self.session_id, "", parent_session_id=None)
            )
        except BaseException:
            self._bridge = silent_bridge(self.session_id)
            raise
        self._lifecycle_state = "started"

    async def close(self) -> None:
        """Stop the queue, release the model client, and detach the handle."""
        if self._lifecycle_state == "closed":
            return
        detach = self._detach
        self._detach = None
        was_started = self._lifecycle_state == "started"
        self._lifecycle_state = "closed"
        try:
            await self._turn_queue.close()
            if was_started:
                await self.hooks.emit(
                    SessionStopHookEvent(
                        self.session_id,
                        "shutdown",
                        parent_session_id=None,
                    )
                )
        finally:
            self._unsubscribe_config()
            clear_outputs(self.outputs_dir)
            await self.llm_client.close()
            self._bridge = silent_bridge(self.session_id)
            self._messages.messages.clear()
            self.tools.clear()
            self._turn_queue.notify_idle()
            if detach is not None:
                detach(self)

    def _emit_notice(self, text: str) -> None:
        self._bridge.emit(NoticeSessionEvent(text=text))

    # -- model selection / config sync -----------------------------------

    def _resolved_connection(self) -> ConnectionInternal | None:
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
        if core_config == self._observed_config:
            return
        self._observed_config = core_config
        if (
            renamed_connection is not None
            and self._pinned_connection_name == renamed_connection[0]
        ):
            self._pinned_connection_name = renamed_connection[1]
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
        self._pending_config_sync = False
        self._pending_connection_switch = False
        self._apply_selection()

    def set_connection(
        self,
        connection_name: str,
        *,
        model: str | None = None,
        context_window: int | None = None,
    ) -> None:
        """Switch this Browser Use conversation to a saved connection."""
        if not isinstance(connection_name, str):
            raise TypeError("connection_name must be a str")
        if model is not None:
            if not isinstance(model, str):
                raise TypeError("model must be a str")
            next_model: str | None = model.strip()
        else:
            next_model = None
        next_window = (
            validate_context_window(context_window) if context_window is not None else None
        )
        prev_pinned = self._pinned_connection_name
        prev_model = self._resolved_model()
        if (
            connection_name
            and find_connection(self._observed_config.connections, connection_name) is None
        ):
            available = (
                ", ".join(conn.name for conn in self._observed_config.connections) or "(none)"
            )
            raise ValueError(f"unknown connection '{connection_name}'; available: {available}")
        connection_changed = (
            self._ephemeral_connection is not None or prev_pinned != connection_name
        )
        self._ephemeral_connection = None
        self._pinned_connection_name = connection_name
        if next_model is not None:
            self._pinned_model = next_model
        else:
            self._pinned_model = ""
        model_changed = self._resolved_model() != prev_model
        if next_window is not None:
            self._pinned_context_window = next_window
        elif connection_changed or model_changed:
            self._pinned_context_window = None
        if self.busy:
            self._pending_connection_switch = True
            self._pending_config_sync = True
            return
        self._apply_pending_changes()

    def _displayed_connection_names(self) -> tuple[str, str]:
        connection_name = self.llm_client.name
        model_name = self.llm_client.model
        if self.busy and self._pending_connection_switch:
            connection = self._resolved_connection()
            connection_name = connection.name if connection is not None else ""
            model_name = self._resolved_model()
        return connection_name, model_name

    def set_reasoning_effort(self, effort: str) -> None:
        """Set reasoning effort; applies from the next turn."""
        if effort not in EFFORT_CHOICES:
            choices = ", ".join(EFFORT_CHOICES)
            raise ValueError(f"unknown reasoning effort '{effort}'; expected: {choices}")
        self.reasoning_effort = effort

    # -- queue / turns ---------------------------------------------------

    @contextmanager
    def _operation_scope(self):
        self._turn_queue.mark_busy()
        self._operation_depth += 1
        try:
            yield
        finally:
            self._operation_depth -= 1
            if self._operation_depth == 0 and self._pending_config_sync:
                self._apply_pending_changes()
            self._turn_queue.notify_idle()

    def submit(self, text: str) -> asyncio.Future[str | None]:
        """Queue one prompt and return a future for its turn result."""
        if self._lifecycle_state == "closed":
            raise RuntimeError("Session is closed")
        if self._lifecycle_state != "started":
            raise RuntimeError("Session must be started before running turns")
        if not isinstance(text, str):
            raise ValueError("input must be a string")
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("input must be a non-empty string")
        if not self.model_configured:
            raise RuntimeError(_NO_MODEL_CONNECTION_MESSAGE)
        return self._turn_queue.enqueue(cleaned)

    def stop_current_turn(self, *, discard_pending: bool = False) -> None:
        """Cancel the current turn; optionally discard queued pending inputs."""
        self._turn_queue.stop_current_turn(discard_pending=discard_pending)

    async def wait_until_idle(self) -> None:
        await self._turn_queue.wait_until_idle()

    async def _run_queued_batch(
        self,
        batch_entries: tuple[QueuedInput, ...],
        command_batch: bool,
    ) -> Callable[[], None]:
        del command_batch
        batch = tuple(item.text for item in batch_entries)
        if not self.model_configured:
            readiness_error = RuntimeError(_NO_MODEL_CONNECTION_MESSAGE)
            self._emit_notice(f"Error: {_NO_MODEL_CONNECTION_MESSAGE}")

            def _fail_readiness() -> None:
                for item in batch_entries:
                    if not item.completion.done():
                        item.completion.set_exception(readiness_error)

            return _fail_readiness

        self._bridge.emit(TurnStartedSessionEvent(user_messages=batch))
        cancelled = False
        error: str | None = None
        result: str | None = None
        raised: Exception | None = None
        try:
            result = await self._run_prompts(batch)
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception as exc:  # noqa: BLE001 - turn error reported to UI
            error = f"{type(exc).__name__}: {exc}"
            raised = exc
        finally:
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

    async def _run_prompts(self, texts: tuple[str, ...]) -> str:
        with self._operation_scope():
            return await run_turn(
                texts,
                messages=self._messages,
                llm_client=self.llm_client,
                tools=self.tools,
                tool_schemas=self._tool_schemas,
                session=self,
                hooks=self.hooks,
                bridge=self._bridge,
                agent=_BROWSER_AGENT,
                reasoning_effort=self.reasoning_effort,
                agent_status=self._render_agent_status,
                compaction_prompt=BROWSER_COMPACTION_PROMPT,
            )

    # -- conversation state / views --------------------------------------

    def clear_conversation(self) -> None:
        """Clear the in-memory conversation (same session, model, and effort)."""
        if self._lifecycle_state != "started":
            raise RuntimeError("Session must be started before clearing")
        if self.busy:
            raise RuntimeError("Session is busy; wait for the current operation to complete")
        clear_messages(self._messages)
        clear_outputs(self.outputs_dir)

    def snapshot(self) -> BrowserSessionSnapshotOutput:
        """Return the live connection/model/reasoning-effort selection."""
        connection_name, model_name = self._displayed_connection_names()
        return BrowserSessionSnapshotOutput(
            connection_name=connection_name,
            model=model_name,
            reasoning_effort=self.reasoning_effort,
        )

    def status(self) -> SessionStatusOutput:
        """Return lifecycle and queue status for the Browser Use session."""
        return SessionStatusOutput(
            state=self._lifecycle_state,
            busy=self.busy,
            pending_inputs=self.pending_inputs,
            settings_editable=self._lifecycle_state != "closed",
            model_configured=self.model_configured,
        )

    def context_usage(self) -> ContextUsageOutput:
        """Return token usage and context-capacity statistics."""
        snap = usage(self._messages)
        return ContextUsageOutput(
            last_prompt_tokens=snap.prompt_tokens,
            last_completion_tokens=snap.completion_tokens,
            total_cached_tokens=snap.cached_tokens,
            cache_hit_ratio=snap.cache_hit_ratio,
            context_tokens=snap.context_tokens,
            context_window=snap.window,
            context_ratio=snap.ratio,
            estimated=snap.estimated,
        )

    async def compact(self) -> CompactionInternal:
        """Summarize earlier messages to free context budget."""
        if self.busy:
            raise RuntimeError("Session is busy; wait for the current operation to complete")
        with self._operation_scope():
            result = await summarize_messages(
                self._messages,
                self.llm_client,
                BROWSER_COMPACTION_PROMPT,
            )
            self._emit_notice(format_compaction_result(result) or "Nothing to compact")
            return result

    def _render_agent_status(self) -> str:
        lines: list[str] = []
        try:
            text = self._browser_tool.status_line()
        except Exception:  # noqa: BLE001 - status is best-effort metadata
            text = ""
        for line in str(text).splitlines():
            stripped = line.strip()
            if stripped:
                lines.append(stripped)
        lines.append(format_context_capacity(self._messages))
        return "\n".join(lines)
