"""Per-conversation handle: public Session facade.

All data crossing this boundary is plain Python built-in types (dict / tuple /
primitives); frontends never import on_core._internal.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from typing import Literal

from ._internal import context as _context
from ._internal import session as _session
from ._internal.callbacks import make_ui_bridge as _make_ui_bridge
from ._internal.input import CommandInfo as _CommandInfo

__all__ = ["Session"]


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
    Use :meth:`status` for a read-only lifecycle/queue snapshot.

    Callback contract (bound once in :meth:`open`):
      * Turn order for each queued batch: ``on_turn_started(raw_messages)`` ->
        streaming/tool callbacks -> ``on_turn_finished(cancelled, error)``.
      * ``submit(text)`` enqueues synchronously and returns a Future; UI
        callers normally ignore it, while scripts may await it. Precondition
        errors (session state, empty text, or a prompt without a configured
        model connection) raise synchronously before enqueueing. Runtime turn
        failures resolve through the Future and
        ``on_turn_finished(error=...)``.
      * Frontend-local commands (``on_local_command`` returning True) emit no
        turn callbacks and resolve their ``submit()`` Future with ``None``;
        command notes/errors flow through ``on_notice``.
      * Only ``on_confirm``, ``on_ask_user`` and ``on_local_command`` are
        awaitable; all other callbacks are synchronous.

    Created or restored through :class:`Engine`. Call :meth:`open` once with UI
    callbacks, drive turns via :meth:`submit`, and release via :meth:`close`
    (or let :meth:`Engine.shutdown` shut down every remaining session).
    The frontend owns its live handle while the session is active; after
    ``Session.close()`` / delete / ``Engine.shutdown()`` drop the reference and obtain a
    fresh handle via :meth:`Engine.create_session` or
    :meth:`Engine.restore_sessions`. Closed handles are inert tombstones: they
    cannot reopen or run turns, are no longer tracked by the engine, and must
    not be reused across engine restarts.
    """

    def __init__(
        self,
        orchestrator: _session.SessionOrchestrator,
        *,
        _detach: Callable[[Session], None] | None = None,
    ) -> None:
        """Internal constructor: create sessions through :class:`Engine`.

        Do not instantiate directly; use :meth:`Engine.create_session` or
        :meth:`Engine.restore_sessions` so the session is tracked and
        persisted correctly.
        """
        self._orchestrator = orchestrator
        self._state: Literal["created", "open", "closed"] = "created"
        self._detach = _detach

    @property
    def session_id(self) -> str:
        """Stable opaque identifier for this conversation."""
        return self._orchestrator.session_id

    @property
    def busy(self) -> bool:
        """``True`` while a model turn or compaction is actively executing."""
        return self._orchestrator.busy

    def _require_open(self) -> None:
        if self._state == "closed":
            raise RuntimeError("Session is closed")
        if self._state != "open":
            raise RuntimeError("Session must be opened before running turns")

    def _require_turn_ready(self) -> None:
        self._require_open()
        if self.busy or self._orchestrator.queue_active:
            raise RuntimeError(
                "Session is busy; wait for the current operation to complete"
            )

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
        on_text: Callable[[str], None] | None = None,
        on_tool: (
            Callable[[str, dict[str, object], str | None], None] | None
        ) = None,
        on_confirm: (
            Callable[[str, dict[str, object]], Awaitable[bool | str]] | None
        ) = None,
        on_tool_result: (
            Callable[[str, str, str | None], None] | None
        ) = None,
        on_thinking: Callable[[str], None] | None = None,
        on_tool_stream: Callable[[str, str], None] | None = None,
        on_notice: Callable[[str], None] | None = None,
        on_usage: Callable[[dict[str, object]], None] | None = None,
        on_ask_user: (
            Callable[[dict[str, object]], Awaitable[dict[str, object]]] | None
        ) = None,
        on_todos: Callable[[tuple[dict[str, str], ...]], None] | None = None,
        on_turn_started: Callable[[tuple[str, ...]], None] | None = None,
        on_turn_finished: Callable[[bool, str | None], None] | None = None,
        on_local_command: Callable[[str], Awaitable[bool]] | None = None,
    ) -> None:
        """Bind optional UI callbacks, warm the shell environment, and open.

        Must be called once on a ``created`` session before :meth:`submit` /
        :meth:`compact`. Transitions the session to ``open``. Raises
        ``RuntimeError`` if the session is already open or closed. If startup
        fails, UI bindings are rolled back cleanly so the session remains in
        ``created`` state.

        All callbacks are optional; omitted core callbacks default to safe
        no-ops (``on_confirm`` defaults to denying confirmation-required
        tools), so scripts can call ``await session.open()`` and read outcomes
        from ``submit()``.

        Callbacks (all synchronous except ``on_confirm``, ``on_ask_user`` and
        ``on_local_command``):
            on_text(delta): Optional streamed assistant text chunk.
            on_tool(tool_name, tool_args, tool_call_id): Optional tool
                invocation notification.
            on_confirm(tool_name, tool_args) -> Awaitable[bool | str]:
                Optional interactive approval prompt; omitted means deny.
                Return values are normalized as:
                ``True`` / ``"allow_once"`` -> allow once;
                ``"allow_session"`` -> allow and remember the exact requested
                target for this session in memory;
                ``False`` / ``"deny"`` / any other value -> deny.
            on_tool_result(tool_name, result, tool_call_id): Optional tool
                completion notification (follows a matching ``on_tool`` when
                that callback is supplied).
            on_thinking(delta): Optional streamed reasoning chunk.
            on_tool_stream(tool_name, arguments_so_far): Optional throttled
                signal while a tool call's JSON arguments are still being
                generated (before the tool starts); useful for showing live
                progress during a large write.
            on_notice(text): Optional informational/status notice (e.g.
                command output, compaction result, or startup warnings).
            on_usage(usage): Optional notification carrying the latest usage
                payload directly (same fields as :meth:`context_usage`).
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
            on_todos(todos): Optional notification carrying the latest todo
                list directly (tuple of ``{"content": str, "status": str}``
                dicts, same shape as ``snapshot()["todos"]``). Non-awaitable
                like all callbacks except ``on_confirm``, ``on_ask_user`` and
                ``on_local_command``.
            on_turn_started(user_messages): Optional queue-mode lifecycle
                callback fired when a queued input batch starts; ``user_messages``
                is the tuple of raw inputs now entering the turn.
            on_turn_finished(cancelled, error): Optional queue-mode lifecycle
                callback fired when that turn completes. ``cancelled`` is True
                for Stop cancellation; ``error`` is None on success or a
                formatted error string on failure.
            on_local_command(text) -> Awaitable[bool]: Optional frontend
                command hook. For slash-prefixed queued inputs it is awaited
                before core command dispatch; returning True means the
                frontend handled the input and core skips it. Local commands
                do not emit ``on_turn_started`` / ``on_turn_finished`` and
                resolve their ``submit()`` future with ``None``.
        """
        if self._state == "closed":
            raise RuntimeError("Session is closed")
        if self._state == "open":
            raise RuntimeError("Session is already open")
        self._orchestrator.bind_ui_bridge(
            _make_ui_bridge(
                on_text=on_text,
                on_tool=on_tool,
                on_confirm=on_confirm,
                on_tool_result=on_tool_result,
                on_thinking=on_thinking,
                on_tool_stream=on_tool_stream,
                on_notice=on_notice,
                on_usage=on_usage,
                on_ask_user=on_ask_user,
                on_todos=on_todos,
                on_turn_started=on_turn_started,
                on_turn_finished=on_turn_finished,
                on_local_command=on_local_command,
            )
        )
        try:
            await self._orchestrator.open()
        except BaseException:
            self._orchestrator.unbind_ui_bridge()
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
        await self._orchestrator.close()

    # -- turns -----------------------------------------------------------

    def submit(self, text: str) -> asyncio.Future[str | None]:
        """The single input entry: queue text and await its turn result.

        The input is appended to the core FIFO synchronously; core then runs
        queued inputs in order:
          * contiguous prompts batch into one multi-message turn;
          * slash commands are boundaries (handled by the frontend
            ``on_local_command`` hook or core ``InputInterpreter``);
          * while a turn is active, new inputs wait in the queue and live
            callbacks drive UI updates.

        Returns:
            An awaitable future resolving to the final assistant answer, or
            ``None`` for a local command. UI callers may ignore the future and
            rely only on the callbacks bound in :meth:`open`.

        Raises:
            RuntimeError: If the session is not open, no running loop exists,
                or a prompt is submitted without a configured model connection.
            ValueError: If ``text`` is not a non-empty string.
        """
        self._require_open()
        return self._orchestrator.submit(text)

    def stop_current_turn(self, *, discard_pending: bool = False) -> None:
        """Cancel only the currently executing turn.

        Queued inputs remain pending and continue after cancellation cleanup,
        unless ``discard_pending`` is True (used by shutdown/teardown).
        Requires the session to be ``open``.
        """
        self._require_open()
        self._orchestrator.stop_current_turn(discard_pending=discard_pending)

    def status(self) -> dict[str, object]:
        """Return this session's read-only lifecycle and queue status.

        Returns:
            ``dict`` with keys::

                {
                    "state": str,                 # "created" | "open" | "closed"
                    "busy": bool,                 # turn/compaction executing now
                    "pending_inputs": tuple[str, ...],  # FIFO queued raw inputs
                    "settings_editable": bool,    # session settings may change now
                    "model_configured": bool,     # effective connection can run turns
                }
        """
        return {
            "state": self._state,
            "busy": self.busy,
            "pending_inputs": self._orchestrator.pending_inputs,
            "settings_editable": self._state != "closed" and not self.busy,
            "model_configured": self._orchestrator.model_configured,
        }

    async def wait_until_idle(self) -> None:
        """Wait until no active operation or queued input remains."""
        await self._orchestrator.wait_until_idle()

    async def compact(self) -> str:
        """Summarize earlier messages to free context budget.

        Requires the session to be ``open``. The returned text is identical to
        the message emitted through ``on_notice`` when bound (including
        ``"Nothing to compact"`` when history was not changed).

        Returns:
            Human-readable result string (e.g. ``"Compacted 6 messages..."`` or
            ``"Nothing to compact"``).

        Raises:
            RuntimeError: If the session is not open or is already busy.
        """
        self._require_turn_ready()
        return (
            _context.format_compaction_result(await self._orchestrator.compact())
            or "Nothing to compact"
        )

    def clear_conversation(self) -> None:
        """Clear history, todos, and scratch outputs in this session.

        Session-scoped tool allows stay with the session. Requires the session
        to be open and no turn/compaction operation to be executing; a frontend
        local command hook may call it at a queue boundary.
        """
        self._require_open()
        if self.busy:
            raise RuntimeError(
                "Session is busy; wait for the current operation to complete"
            )
        self._orchestrator.clear_conversation()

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
        self._orchestrator.switch_agent(agent_name)

    def set_reasoning_effort(self, reasoning_effort: str) -> None:
        """Set reasoning effort while idle.

        Args:
            reasoning_effort: One of ``Engine.reasoning_effort_choices``.

        Raises:
            RuntimeError: If the session is closed or busy.
            ValueError: If ``reasoning_effort`` is unknown.
        """
        self._require_mutable()
        self._orchestrator.set_reasoning_effort(reasoning_effort)

    def set_web_search_enabled(self, enabled: bool) -> None:
        """Toggle opt-in web tools (``web_search`` / ``web_fetch``) while idle.

        Raises:
            RuntimeError: If the session is closed or busy.
            ValueError: If ``enabled`` is not a boolean.
        """
        self._require_mutable()
        self._orchestrator.set_web_search_enabled(enabled)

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
        self._orchestrator.set_connection(connection_name)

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
                    "approval_mode": str,             # Active mode: "plan" | "confirm" | "auto"
                    "todos": tuple[dict[str, str], ...],  # Current task list
                        # in order; each item has keys "content" (str) and
                        # "status" (str: "pending" | "in_progress" | "completed")
                }
        """
        snapshot = self._orchestrator.snapshot()
        return {
            "agent_names": snapshot.agent_names,
            "agent_name": snapshot.agent_name,
            "model": snapshot.model_name,
            "connection_name": snapshot.connection_name,
            "reasoning_effort": snapshot.reasoning_effort,
            "workspace": str(snapshot.workspace),
            "web_search_enabled": snapshot.web_search_enabled,
            "approval_mode": snapshot.approval.value,
            "todos": self._orchestrator.todos_payload(),
        }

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
        return self._orchestrator.usage_payload()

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

        return tuple(project(info) for info in self._orchestrator.commands())

    def suggest_files(self, query: str) -> tuple[str, ...]:
        """Return workspace-relative file paths matching ``query`` for ``@`` mentions.

        Matching is a case-sensitive substring test over workspace-relative
        paths; ``query`` does not need a leading ``@``. At most 50 candidates
        are returned.
        """
        return self._orchestrator.suggest_files(query)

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
        return tuple(asdict(skill) for skill in self._orchestrator.skills())
