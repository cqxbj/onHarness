"""Per-conversation handle: public Session facade.

Query results are frozen dataclasses from :mod:`on_core.views`, session events
are frozen dataclasses from :mod:`on_core.events`, and ``on_ask_user`` receives
``views.AskUserRequest`` and returns ``views.AskUserResponse`` (or a plain dict).
Frontends never import ``on_core._internal``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Literal

from . import _internal, views
from .events import SessionEvent

# Internal modules used by this public facade (see on_core/_internal/__init__.py).
_session = _internal.loop
_config = _internal.config
_messages = _internal.messages
_make_session_bridge = _internal.make_session_bridge
_CommandInfo = _internal.CommandInternal
_skills = _internal.skills

__all__ = ["Session"]


def _adapt_confirm(
    handler: (
        Callable[[views.ConfirmRequest], Awaitable[views.ConfirmDecision | bool | str]] | None
    ),
) -> Callable[[str, dict[str, object], str, str, str, bool], Awaitable[bool | str]] | None:
    """Adapt the typed public ``on_confirm`` handler to the internal bridge."""
    if handler is None:
        return None

    async def adapted(
        name: str,
        args: dict[str, object],
        reason: str,
        stage: str,
        rule_id: str,
        memorizable: bool,
    ) -> bool | str:
        request = views.ConfirmRequest(
            tool_name=name,
            args=args,
            reason=reason,
            stage=stage,
            rule_id=rule_id,
            memorizable=memorizable,
        )
        return await handler(request)

    return adapted


def _adapt_ask_user(
    handler: (
        Callable[
            [views.AskUserRequest],
            Awaitable[views.AskUserResponse | Mapping[str, object]],
        ]
        | None
    ),
) -> Callable[[dict[str, object]], Awaitable[dict[str, object]]] | None:
    """Adapt the typed public ``on_ask_user`` handler to the internal dict bridge."""
    if handler is None:
        return None

    async def adapted(raw: dict[str, object]) -> dict[str, object]:
        raw_options = raw.get("options")
        options: list[views.AskUserOption] = []
        if isinstance(raw_options, list):
            for item in raw_options:
                if not isinstance(item, Mapping):
                    continue
                label = str(item.get("label") or "").strip()
                if label:
                    options.append(
                        views.AskUserOption(
                            label=label,
                            detail=str(item.get("detail") or "").strip(),
                        )
                    )
        allow_free_text = raw.get("allow_free_text")
        request = views.AskUserRequest(
            question=str(raw.get("question") or ""),
            options=tuple(options),
            allow_free_text=allow_free_text if isinstance(allow_free_text, bool) else True,
            default_if_no_answer=str(raw.get("default_if_no_answer") or ""),
        )
        response = await handler(request)
        if isinstance(response, views.AskUserResponse):
            return {
                "answer": response.answer,
                "selected_option": response.selected_option,
                "timed_out": response.timed_out,
            }
        return dict(response)

    return adapted


class Session:
    """Host-facing handle for one conversation.

    Strict 3-state lifecycle:
    ``created`` (views and settings usable) -> ``started`` (bound bridge & active
    turns) -> ``closed`` (stopped hooks, detached bridge & released HTTP client).

    In ``created`` and ``started`` states views (``snapshot``,
    ``context_usage``, ``commands``, ``suggest_files``, ``skills``) and
    settings mutators (``switch_agent``, ``set_reasoning_effort``,
    ``set_web_search_enabled``, ``set_connection``,
    ``set_ephemeral_connection``,
    ``reset_connection``) work while idle or busy:
    profile/effort changes apply from the next turn, web opt-in applies from
    the next tool authorization, and a connection switch is reported
    immediately while its provider client rebinds at the current operation's
    end. ``submit`` and ``compact`` require ``started``. ``closed`` is terminal.
    Use :meth:`status` for a read-only lifecycle/queue snapshot.

    Session bridge contract (bound once in :meth:`start`):
      * Turn order for each queued batch: ``TurnStartedSessionEvent`` -> streaming/tool
        events -> ``TurnFinishedSessionEvent`` (typed dataclasses in ``on_core.events``).
      * One-way events are delivered to ``on_event`` synchronously;
        ``on_confirm`` / ``on_ask_user`` / ``on_local_command`` are awaitable
        request handlers.
      * ``submit(text)`` enqueues synchronously and returns a Future; UI
        callers normally ignore it, while scripts may await it. Precondition
        errors (session state, empty text, or a prompt without a configured
        model connection) raise synchronously before enqueueing. Runtime turn
        failures resolve through the Future and ``TurnFinishedSessionEvent(error=...)``.
      * Frontend-local commands (``on_local_command`` returning True) emit no
        turn events and resolve their ``submit()`` Future with ``None``;
        command notes/errors flow through ``NoticeSessionEvent`` events.

    Created or restored through :class:`Engine`. Call :meth:`start` once with UI
    handlers, drive turns via :meth:`submit`, and release via :meth:`close`
    (or let :meth:`Engine.shutdown` shut down every remaining session).
    The frontend owns its live handle while the session is active; after
    ``Session.close()`` / delete / ``Engine.shutdown()`` drop the reference and obtain a
    fresh handle via :meth:`Engine.create_session` or
    :meth:`Engine.restore_sessions`. Closed handles are inert tombstones: they
    cannot be reopened or run turns, are no longer tracked by the engine, and
    must not be reused across engine restarts.
    """

    def __init__(
        self,
        session_orchestrator: _session.SessionOrchestrator,
        *,
        _detach: Callable[[Session], None] | None = None,
    ) -> None:
        """Internal constructor: create sessions through :class:`Engine`.

        Do not instantiate directly; use :meth:`Engine.create_session` or
        :meth:`Engine.restore_sessions` so the session is tracked and
        persisted correctly.
        """
        self._session_orchestrator = session_orchestrator
        self._detach = _detach

    @property
    def _state(self) -> Literal["created", "started", "closed"]:
        """Lifecycle state; the orchestrator is its single source of truth."""
        return self._session_orchestrator.state

    @property
    def session_id(self) -> str:
        """Stable opaque identifier for this conversation."""
        return self._session_orchestrator.session_id

    @property
    def busy(self) -> bool:
        """``True`` while a model turn or compaction is actively executing."""
        return self._session_orchestrator.busy

    def _require_started(self) -> None:
        if self._state == "closed":
            raise RuntimeError("Session is closed")
        if self._state != "started":
            raise RuntimeError("Session must be started before running turns")

    def _require_turn_ready(self) -> None:
        self._require_started()
        if self.busy or self._session_orchestrator.queue_active:
            raise RuntimeError("Session is busy; wait for the current operation to complete")

    def _require_mutable(self) -> None:
        if self._state == "closed":
            raise RuntimeError("Session is closed")

    # -- lifecycle -------------------------------------------------------

    async def start(
        self,
        *,
        on_event: Callable[[SessionEvent], None] | None = None,
        on_confirm: (
            Callable[[views.ConfirmRequest], Awaitable[views.ConfirmDecision | bool | str]] | None
        ) = None,
        on_ask_user: (
            Callable[
                [views.AskUserRequest],
                Awaitable[views.AskUserResponse | Mapping[str, object]],
            ]
            | None
        ) = None,
        on_local_command: Callable[[str], Awaitable[bool]] | None = None,
    ) -> None:
        """Bind host handlers and start this session (``created -> started``).

        Call once before :meth:`submit` / :meth:`compact`; raises
        ``RuntimeError`` if already started or closed. Startup failure rolls
        handler bindings back and leaves the session ``created``.

        Session events are typed dataclasses defined in ``on_core.events``
        (``from on_core import events``). One-way events go to ``on_event``;
        the three request/response handlers stay separate awaitables.

        Complete wiring example::

            from on_core import events

            def on_event(event: events.SessionEvent) -> None:
                match event:
                    case events.TurnStartedSessionEvent(user_messages=messages):
                        begin_turn(messages)
                    case events.TextDeltaSessionEvent(text=text):
                        append_text(text)
                    case events.ThinkingDeltaSessionEvent(text=text):
                        append_thinking(text)
                    case events.ToolCallSessionEvent(name=name, args=args, tool_call_id=call_id):
                        add_tool(name, args, call_id)
                    case events.ToolStreamSessionEvent(name=name, arguments=partial):
                        tool_progress(name, partial)
                    case events.ToolResultSessionEvent(
                        name=name, result=result, tool_call_id=call_id
                    ):
                        finish_tool(name, result, call_id)
                    case events.NoticeSessionEvent(text=text):
                        add_notice(text)
                    case events.UsageUpdatedSessionEvent(usage=usage):
                        show_usage(usage)
                    case events.ChecklistUpdatedSessionEvent(checklist=checklist):
                        show_checklist(checklist)
                    case events.TasksUpdatedSessionEvent(tasks=tasks):
                        show_tasks(tasks)
                    case events.TurnFinishedSessionEvent(cancelled=cancelled, error=error):
                        end_turn(cancelled, error)

            # Asked when a tool needs confirmation; awaited.
            # request is views.ConfirmRequest(tool_name, args, reason, stage, rule_id).
            # Return True/"allow_once" -> allow once; "allow_session" -> allow
            # and remember for this session; False/"deny"/other -> deny.
            async def on_confirm(request: views.ConfirmRequest) -> views.ConfirmDecision:
                return await show_approval_dialog(request)

            # Used by the ask_user tool; awaited with a timeout.
            # request is views.AskUserRequest; return views.AskUserResponse (or dict).
            async def on_ask_user(request: views.AskUserRequest) -> views.AskUserResponse:
                return await show_question_dialog(request)

            # Slash-prefixed queued input: return True if handled locally
            # (core skips it, submit() resolves None), False to let core run it.
            async def on_local_command(text: str) -> bool:
                if text == "/clear":
                    await clear_view()
                    return True
                return False

            await session.start(
                on_event=on_event,
                on_confirm=on_confirm,
                on_ask_user=on_ask_user,
                on_local_command=on_local_command,
            )

        Rules:
          * Events per turn: ``TurnStartedSessionEvent`` first, ``TurnFinishedSessionEvent`` last;
            ``ToolResultSessionEvent`` pairs with every ``ToolCallSessionEvent`` (invalid argument
            JSON emits ``ToolResultSessionEvent`` alone); ``ToolStreamSessionEvent`` is emitted only
            when ``on_event`` is attached. Inputs consumed by
            ``on_local_command`` emit no turn events.
          * Handlers run on the session event loop inside core (not polled).
            ``on_event`` is synchronous; keep it fast and do not raise.
            Exceptions from ``on_confirm`` / ``on_ask_user`` become the tool
            error result; ``on_local_command`` exceptions become a ``NoticeSessionEvent``
            and the input is treated as handled.
          * Omitted handlers: no events, confirm denies, ask_user returns
            ``default_if_no_answer`` with ``timed_out: true``, local commands
            go to core.
        """
        if self._state == "closed":
            raise RuntimeError("Session is closed")
        if self._state == "started":
            raise RuntimeError("Session is already started")
        confirm_adapter = _adapt_confirm(on_confirm)
        confirm_fallback = (
            (lambda name, args: confirm_adapter(name, args, "", "", "", False))
            if confirm_adapter is not None
            else None
        )
        self._session_orchestrator.bind_bridge(
            _make_session_bridge(
                session_id=self.session_id,
                on_event=on_event,
                on_confirm=confirm_fallback,
                on_confirm_request=confirm_adapter,
                on_ask_user=_adapt_ask_user(on_ask_user),
                on_local_command=on_local_command,
            )
        )
        try:
            await self._session_orchestrator.start()
        except BaseException:
            self._session_orchestrator.unbind_bridge()
            raise

    async def close(self) -> None:
        """Stop session hooks, detach the bridge, and release the provider client (idempotent)."""
        if self._state == "closed":
            return
        detach = self._detach
        self._detach = None
        try:
            await self._session_orchestrator.close()
        finally:
            if detach is not None:
                detach(self)

    # -- turns -----------------------------------------------------------

    def submit(self, text: str) -> asyncio.Future[str | None]:
        """The single input entry: queue text and await its turn result.

        The input is appended to the core FIFO synchronously; core then runs
        queued inputs in order:
          * contiguous prompts batch into one multi-message turn;
          * slash commands are boundaries (handled by the frontend
            ``on_local_command`` hook or core ``InputInterpreter``);
          * while a turn is active, new inputs wait in the queue and live
            session events drive UI updates.

        Returns:
            An awaitable future resolving to the final assistant answer, or
            ``None`` for a local command. UI callers may ignore the future and
            rely only on the handlers bound in :meth:`start`.

        Raises:
            RuntimeError: If the session is not started, no running loop exists,
                or a prompt is submitted without a configured model connection.
            ValueError: If ``text`` is not a non-empty string.
        """
        self._require_started()
        return self._session_orchestrator.submit(text)

    def stop_current_turn(self, *, discard_pending: bool = False) -> None:
        """Cancel only the currently executing turn.

        Queued inputs remain pending and continue after cancellation cleanup,
        unless ``discard_pending`` is True (used by shutdown/teardown).
        Requires the session to be ``started``.
        """
        self._require_started()
        self._session_orchestrator.stop_current_turn(discard_pending=discard_pending)

    def status(self) -> views.SessionStatusOutput:
        """Return this session's read-only lifecycle and queue status.

        Returns:
            ``views.SessionStatusOutput`` with ``state`` ("created" | "started" |
            "closed"), ``busy``, ``pending_inputs``, ``settings_editable``, and
            ``model_configured``.
        """
        return views.SessionStatusOutput(
            state=self._state,
            busy=self.busy,
            pending_inputs=self._session_orchestrator.pending_inputs,
            settings_editable=self._state != "closed",
            model_configured=self._session_orchestrator.model_configured,
        )

    async def wait_until_idle(self) -> None:
        """Wait until no active operation or queued input remains."""
        await self._session_orchestrator.wait_until_idle()

    async def compact(self) -> views.CompactionOutput:
        """Summarize earlier messages to free context budget.

        Requires the session to be ``started``. Also emits the formatted
        message through ``on_notice`` when bound (including
        ``"Nothing to compact"`` when history was not changed).

        Returns:
            :class:`views.CompactionOutput` with structured counts/summary/error
            plus the formatted human-readable ``message``.

        Raises:
            RuntimeError: If the session is not started or is already busy.
        """
        self._require_turn_ready()
        raw = await self._session_orchestrator.compact()
        message = _messages.format_compaction_result(raw) or "Nothing to compact"
        return views.CompactionOutput(
            changed=raw.changed,
            summarized_messages=raw.summarized_messages,
            summary=raw.summary,
            error=raw.error,
            message=message,
        )

    async def cancel_background_tasks(self) -> None:
        """Cancel all running background tasks, drop queued completions, and await cleanup."""
        self._require_started()
        await self._session_orchestrator.cancel_background_tasks()

    def clear_conversation(self) -> None:
        """Clear history, checklist, and scratch outputs in this session.

        Session-scoped tool allows stay with the session. Requires the session
        to be started and no turn/compaction operation to be executing; a frontend
        local command hook may call it at a queue boundary.
        """
        self._require_started()
        if self.busy:
            raise RuntimeError("Session is busy; wait for the current operation to complete")
        self._session_orchestrator.clear_conversation()

    # -- settings --------------------------------------------------------

    def switch_agent(self, agent_name: views.ApprovalMode | str) -> None:
        """Switch the active agent mode/profile; allowed before start or while busy.

        A running turn keeps the profile it started with; the next turn uses
        the new profile. Built-in modes (default ``"confirm"``):

        - ``"plan"``: read-only mode (only controlled read tools run; writes,
          MCP calls, and shell commands are denied).
        - ``"confirm"``: controlled tools (file writes stay in workspace) and
          enabled MCP servers run automatically; shell commands ask via
          ``on_confirm`` (denied when unbound).
        - ``"trust"``: controlled tools, enabled MCP servers, and shell commands
          run without prompting; outside-workspace file writes remain denied and
          ``permissions.json`` shell ``deny``/``confirm`` rules still apply.

        Args:
            agent_name: Mode name (built-ins: ``"plan"``, ``"confirm"``,
                ``"trust"``; full list in ``snapshot().agent_names``).

        Raises:
            RuntimeError: If the session is closed.
            ValueError: If ``agent_name`` is unknown.
        """
        self._require_mutable()
        self._session_orchestrator.switch_agent(agent_name)

    def set_reasoning_effort(self, reasoning_effort: views.ReasoningEffort | str) -> None:
        """Set reasoning effort; allowed before start or while busy.

        A running turn keeps the effort it started with; the next turn uses
        the new choice (default ``"medium"``).

        Args:
            reasoning_effort: One of ``"none"``, ``"low"``, ``"medium"``,
                ``"high"``, ``"xhigh"``, ``"max"``
                (``Engine.reasoning_effort_choices``).

        Raises:
            RuntimeError: If the session is closed.
            ValueError: If ``reasoning_effort`` is unknown.
        """
        self._require_mutable()
        self._session_orchestrator.set_reasoning_effort(reasoning_effort)

    def set_web_search_enabled(self, enabled: bool) -> None:
        """Toggle opt-in web tools (``web_search`` / ``web_fetch``).

        Allowed while busy; the change takes effect at the next tool
        authorization.

        Raises:
            RuntimeError: If the session is closed.
            ValueError: If ``enabled`` is not a boolean.
        """
        self._require_mutable()
        self._session_orchestrator.set_web_search_enabled(enabled)

    def set_sandbox_enabled(self, enabled: bool) -> None:
        """Toggle the OS shell sandbox for this session (when available on the host).

        Allowed while busy; takes effect on the next shell command. No-op on
        hosts without an available sandbox backend.

        Raises:
            RuntimeError: If the session is closed.
            ValueError: If ``enabled`` is not a boolean.
        """
        self._require_mutable()
        self._session_orchestrator.set_sandbox_enabled(enabled)

    def has_tool(self, name: str) -> bool:
        """Whether this session's current model toolset includes ``name``.

        Read-only introspection for frontends that gate optional tool UI on
        the session's actual cache-stable schema. Closed sessions expose an
        empty toolset.

        Raises:
            ValueError: If ``name`` is not a non-empty string.
        """
        if not isinstance(name, str) or not name.strip():
            raise ValueError("tool name must be a non-empty string")
        return name in self._session_orchestrator.tools

    def set_connection(
        self,
        connection_name: str,
        *,
        model: str | None = None,
        context_window: int | None = None,
    ) -> None:
        """Switch this conversation to an existing engine connection by name.

        Optionally updates ``model`` and ``context_window`` atomically so a
        provider switch never sends the previous provider's model id to the new
        endpoint. Allowed while busy: reflected immediately in :meth:`snapshot`
        and applied at the next safe boundary.
        """
        self._require_mutable()
        if not isinstance(connection_name, str):
            raise TypeError(
                "connection_name must be a str; use set_ephemeral_connection() "
                "for a views.ConnectionInput or mapping"
            )
        self._session_orchestrator.set_connection(
            connection_name,
            model=model,
            context_window=context_window,
        )

    def set_ephemeral_connection(
        self,
        connection: views.ConnectionInput | Mapping[str, object],
        *,
        model: str | None = None,
        context_window: int | None = None,
    ) -> None:
        """Bind a one-off, session-only endpoint connection (never persisted).

        Optionally sets ``model`` and ``context_window`` atomically. Allowed
        while busy: reflected immediately in :meth:`snapshot` and applied at
        the next safe boundary.
        """
        self._require_mutable()
        if isinstance(connection, views.ConnectionInput):
            spec: Mapping[str, object] = {
                "name": connection.name,
                "provider": connection.provider,
                "base_url": connection.base_url,
                "api_key": connection.api_key,
                "default_model": connection.default_model,
                "default_context_window": connection.default_context_window,
            }
            self._session_orchestrator.set_connection(
                _config.validate_connection_spec(spec),
                model=model,
                context_window=context_window,
            )
            return
        if isinstance(connection, Mapping):
            self._session_orchestrator.set_connection(
                _config.validate_connection_spec(connection),
                model=model,
                context_window=context_window,
            )
            return
        raise TypeError("connection must be a views.ConnectionInput or mapping")

    def reset_connection(self) -> None:
        """Reset this session's connection, model, and window back to engine defaults.

        Leaves ``config.json``, :meth:`Engine.connections`, and other sessions
        untouched. Allowed while busy: applied at the next safe boundary.
        """
        self._require_mutable()
        self._session_orchestrator.set_connection("", reset_model=True)

    # -- views -----------------------------------------------------------

    def snapshot(self) -> views.SessionSnapshotOutput:
        """Return a read-only snapshot of live session settings.

        ``connection_name`` is the effective active connection, resolved from
        the session's pinned connection or the engine default (``""`` when no
        connections are configured).

        Returns:
            ``views.SessionSnapshotOutput`` with ``agent_names``, ``agent_name``,
            ``model``, ``connection_name``, ``reasoning_effort``, ``workspace``,
            ``web_search_enabled``, ``approval_mode``
            ("plan" | "confirm" | "trust"), ``checklist`` (tuple of
            ``views.ChecklistItemOutput``), and ``tasks`` (tuple of
            ``views.TaskOutput``).
        """
        snapshot = self._session_orchestrator.snapshot()
        checklist = tuple(
            views.ChecklistItemOutput(content=item.content, status=item.status)
            for item in snapshot.checklist
        )
        tasks = tuple(
            views.TaskOutput(
                id=item.id,
                kind=item.kind,
                label=item.label,
                started_at=item.started_at,
            )
            for item in snapshot.tasks
        )
        return views.SessionSnapshotOutput(
            agent_names=snapshot.agent_names,
            agent_name=snapshot.agent_name,
            model=snapshot.model_name,
            connection_name=snapshot.connection_name,
            reasoning_effort=snapshot.reasoning_effort,
            workspace=str(snapshot.workspace),
            web_search_enabled=snapshot.web_search_enabled,
            approval_mode=snapshot.approval.value,
            checklist=checklist,
            tasks=tasks,
            sandbox_enabled=snapshot.sandbox_enabled,
        )

    def context_usage(self) -> views.ContextUsageOutput:
        """Return token usage and prompt-cache statistics for this session.

        Returns:
            ``views.ContextUsageOutput`` with ``last_prompt_tokens``,
            ``last_completion_tokens``, ``total_cached_tokens``,
            ``cache_hit_ratio``, ``context_tokens``, ``context_window``,
            ``context_ratio``, and ``estimated``.
        """
        usage_snapshot = self._session_orchestrator.context_usage()
        return views.ContextUsageOutput(
            last_prompt_tokens=usage_snapshot.prompt_tokens,
            last_completion_tokens=usage_snapshot.completion_tokens,
            total_cached_tokens=usage_snapshot.cached_tokens,
            cache_hit_ratio=usage_snapshot.cache_hit_ratio,
            context_tokens=usage_snapshot.context_tokens,
            context_window=usage_snapshot.window,
            context_ratio=usage_snapshot.ratio,
            estimated=usage_snapshot.estimated,
        )

    def commands(self) -> tuple[views.CommandOutput, ...]:
        """Return the slash-command tree for composer autocomplete.

        Returns:
            ``tuple[views.CommandOutput, ...]`` where each node has ``name``,
            ``path`` (full path without ``/``, e.g. ``"skill/demo"``),
            ``description``, ``executable`` (True for leaf commands),
            and ``children`` (nested ``views.CommandOutput`` tuple).
        """

        def project(info: _CommandInfo) -> views.CommandOutput:
            return views.CommandOutput(
                name=info.name,
                path=info.path,
                description=info.summary,
                executable=info.executable,
                children=tuple(project(child) for child in info.children),
            )

        return tuple(project(info) for info in self._session_orchestrator.commands())

    def suggest_files(self, query: str) -> tuple[str, ...]:
        """Return workspace-relative file paths matching ``query`` for ``@`` mentions.

        Matching is a case-sensitive substring test over workspace-relative
        paths; ``query`` does not need a leading ``@``. At most 50 candidates
        are returned.
        """
        return self._session_orchestrator.suggest_files(query)

    def skills(self) -> tuple[views.SkillOutput, ...]:
        """Return discovered user and project skills for this session.

        Returns:
            ``tuple[views.SkillOutput, ...]`` with ``name``, ``description``,
            and ``scope`` ("user" or "project").
        """
        return tuple(
            views.SkillOutput(name=skill.name, description=skill.description, scope=skill.scope)
            for skill in self._session_orchestrator.skills()
        )
