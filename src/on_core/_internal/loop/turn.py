"""One user turn: model requests, tool scheduling, and conversation writes."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from ...events import (
    NoticeSessionEvent,
    TextDeltaSessionEvent,
    ThinkingDeltaSessionEvent,
    ToolStreamSessionEvent,
    _make_usage_updated,
)
from ..actions.tools import Tool
from ..guards.hooks import (
    HookDispatcher,
    PreCompactHookEvent,
    StopHookEvent,
)
from ..input.agent import AgentProfile
from ..input.messages import (
    Messages,
    append_assistant_message,
    append_interrupted_assistant,
    append_user_turn,
    ensure_agent_status,
    format_compaction_result,
    has_agent_status,
    is_context_overflow_error,
    needs_compaction,
    record_usage,
    summarize_messages,
)
from ..input.messages import (
    usage as messages_usage,
)
from ..input.prompt import COMPACTION_PROMPT, step_budget_notice
from ..input.tool_schemas import build_tool_schemas
from ..model.llm import LLMClient
from ..state.checklist import ChecklistCheckpointTracker
from ..state.types import ApprovalMode
from .session_bridge import SessionBridge
from .tool_dispatch import process_tool_calls


async def run_turn(
    user_inputs: Sequence[str],
    *,
    messages: Messages,
    llm_client: LLMClient,
    tools: Mapping[str, Tool],
    tool_schemas: Sequence[dict[str, object]] | None = None,
    session,
    hooks: HookDispatcher,
    bridge: SessionBridge,
    agent: AgentProfile,
    reasoning_effort: str,
    agent_status: str | Callable[[], str],
    compaction_prompt: str = COMPACTION_PROMPT,
) -> str:
    """Run one user turn: user message(s) -> model reply/tool loop -> final answer.

    Multiple queued user inputs are appended in order and followed by a single
    agent-status message before the first model request.

    Main loop (one iteration == one model request):
      1. If messages usage is above the soft threshold, compact history.
      2. Ask the model with ``messages.messages`` and static ``tool_schemas``;
         if it reports a context overflow, compact and retry once.
      3. Record usage and handle truncated replies as a final answer.
      4. Save the assistant reply. With no tool_calls, return its text.
      5. Run all tool_calls in the reply, then append step-budget and checklist
         checkpoint notices to the newest tool result.

    Before any assistant reply is stored, an ordinary failure removes the
    user messages and agent-status message again; a cancellation keeps them
    so stopped user input stays in history. ``StopHookEvent`` is always emitted
    last. ``agent_status`` may be a live renderer so compaction can refresh it.
    """
    model_tool_schemas = (
        list(tool_schemas) if tool_schemas is not None else build_tool_schemas(tools)
    )

    def _notice(text: str) -> None:
        bridge.emit(NoticeSessionEvent(text=text))

    stream_extra: dict[str, Any] = {}
    if bridge.listens(ToolStreamSessionEvent):

        def _emit_tool_stream(name: str, arguments: str) -> None:
            bridge.emit(ToolStreamSessionEvent(name=name, arguments=arguments))

        stream_extra["on_tool_stream"] = _emit_tool_stream

    async def _request_model():
        return await llm_client.chat(
            reasoning_effort,
            messages.messages,
            model_tool_schemas,
            on_content=lambda text: bridge.emit(TextDeltaSessionEvent(text=text)),
            on_thinking=lambda text: bridge.emit(ThinkingDeltaSessionEvent(text=text)),
            on_note=lambda text: bridge.emit(NoticeSessionEvent(text=text)),
            **stream_extra,
        )

    def _ensure_agent_status() -> None:
        if not has_agent_status(messages):
            status = agent_status if isinstance(agent_status, str) else agent_status()
            ensure_agent_status(messages, status)

    async def _compact() -> bool:
        # ----------------------------------------------------------
        # Hook: pre_compact
        # ----------------------------------------------------------
        reason = await hooks.emit(
            PreCompactHookEvent(session.session_id, parent_session_id=session.parent_id)
        )
        if reason:
            _notice(f"Context compaction skipped: {reason}")
            return False
        result = await summarize_messages(messages, llm_client, compaction_prompt)
        compaction_note = format_compaction_result(result)
        if compaction_note:
            _notice(compaction_note)
        return result.changed

    # 1. Add all user messages and initialize per-turn state.
    status = agent_status if isinstance(agent_status, str) else agent_status()
    append_user_turn(messages, user_inputs, status)
    # Saved so a failure before any assistant reply can roll back this turn's
    # user message(s) and its injected agent-status message.
    turn_tail = tuple(messages.messages[-(len(user_inputs) + 1) :])
    steps = 0
    has_assistant_reply = False
    answer: str | None = None
    failure: str | None = None
    checklist_tracker = ChecklistCheckpointTracker()

    # 2. Alternate model requests and tool execution until the model finishes.
    try:
        for _ in range(agent.max_steps):
            steps += 1

            # 2.1 Compact first if usage crossed the soft threshold.
            compacted = False
            if needs_compaction(messages):
                compacted = await _compact()

            # Compaction keeps only the newest tool round, so mid-turn it
            # summarizes the status away. Re-inject it when that happened so
            # the next request still sees the current policy.
            _ensure_agent_status()

            # 2.2 Ask the model; retry once after an overflow compaction.
            try:
                assistant_message, usage, finish_reason = await _request_model()
            except Exception as exc:
                if not compacted and is_context_overflow_error(exc) and await _compact():
                    # Reactive compaction succeeded: reinject status and retry
                    # the same request once.
                    _ensure_agent_status()
                    assistant_message, usage, finish_reason = await _request_model()
                else:
                    raise
            # 2.2b Record this request's token/cache usage.
            record_usage(messages, usage)
            snap = messages_usage(messages)
            bridge.emit(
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

            # 2.3 Store the assistant reply, or return it if it was truncated.

            # Only length/content_filter are truncations; all other replies
            # follow the normal store-and-continue path below.
            tool_calls = assistant_message.get("tool_calls") or []
            if finish_reason in ("length", "content_filter"):
                # Both reasons cut the reply short. The messages layer repairs
                # the message before storing it; the returned text still shows
                # what the model managed to produce.
                text = append_interrupted_assistant(messages, assistant_message)
                has_assistant_reply = True

                # Reason-specific notice, appended to the returned answer only
                # (never stored in history).
                if finish_reason == "length":
                    detail = (
                        "Response was cut off by the provider's output "
                        "limit; the tool calls it was emitting were "
                        "discarded, retry the request."
                        if tool_calls
                        else "Response was cut off by the provider's "
                        "output limit; the answer may be incomplete, ask "
                        "to continue."
                    )
                else:  # content_filter
                    detail = (
                        "The provider's content filter stopped this response; it may be incomplete."
                    )
                return f"{text}\n\n({detail})".strip()

            # A complete reply is saved. With no tool calls it is the final
            # answer; otherwise its tools run and the loop asks the model again.
            append_assistant_message(messages, assistant_message)
            has_assistant_reply = True

            if not tool_calls:
                content = assistant_message.get("content")
                answer = (
                    content
                    if isinstance(content, str) and content
                    else "(the model returned no content)"
                )
                return answer

            # 2.4 Run this reply's tools, then start the next model request.
            tool_message_start = len(messages.messages)
            await process_tool_calls(
                tool_calls,
                messages=messages,
                tools=tools,
                session=session,
                hooks=hooks,
                bridge=bridge,
            )

            # 2.5 Let the progress policy decide whether this round needs a
            # checklist reminder or a step-budget warning.
            checklist_notice = checklist_tracker.observe(
                tool_calls,
                messages.messages[tool_message_start:],
                session.checklist,
                enabled=agent.approval is not ApprovalMode.PLAN,
            )
            budget_notice = step_budget_notice(
                remaining_steps=agent.max_steps - steps,
                max_steps=agent.max_steps,
            )
            # 2.6 Append policy notices to the newest tool result.
            notices = [notice for notice in (budget_notice, checklist_notice) if notice]
            if notices and messages.messages:
                last_msg = messages.messages[-1]
                if last_msg["role"] == "tool":
                    content = last_msg["content"]
                    appended = "\n\n".join(notices)
                    last_msg["content"] = f"{content}\n\n{appended}" if content else appended

        # 3. The step budget ran out before the model produced a final answer.
        answer = (
            f"(Reached max steps ({agent.max_steps}); "
            "the task may be incomplete. Ask a follow-up to continue.)"
        )
        _notice(answer)
        return answer
    except BaseException as exc:
        # An ordinary failure before any assistant reply rolls back this
        # turn's user message and status pair; later failures keep stored
        # history. Cancellation keeps the user's input and status so the
        # stopped request remains part of the conversation.
        if not has_assistant_reply and not isinstance(exc, asyncio.CancelledError):
            for target in reversed(turn_tail):
                if messages.messages and messages.messages[-1] is target:
                    messages.messages.pop()
        failure = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        # ----------------------------------------------------------
        # Hook: stop (always emitted, including on failure/cancellation)
        # ----------------------------------------------------------
        await hooks.emit(
            StopHookEvent(
                session.session_id,
                steps,
                answer,
                failure,
                parent_session_id=session.parent_id,
            )
        )
