"""One user turn: model requests, tool scheduling, and conversation writes."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from ...agent import AgentProfile, ApprovalMode
from ...callbacks import UIBridge
from ...context import (
    Context,
    append_assistant_message,
    append_interrupted_assistant,
    append_user_turn,
    ensure_agent_status,
    format_compaction_result,
    has_agent_status,
    is_context_overflow_error,
    needs_compaction,
    record_usage,
    summarize_context,
    usage_payload,
)
from ...hook import (
    HookDispatcher,
    PreCompactEvent,
    StopEvent,
)
from ...llm import LLMClient
from ...prompts import COMPACTION_PROMPT
from ...tools import (
    TODO_CHECKPOINT_CALL_THRESHOLD,
    TODO_CHECKPOINT_MAX_CALL_THRESHOLD,
    TODO_CHECKPOINT_MAX_NOTICES,
    TODO_CHECKPOINT_MAX_REPLY_THRESHOLD,
    TODO_CHECKPOINT_REPLY_THRESHOLD,
    TODO_TOOL_NAME,
    Tool,
    format_todo_checkpoint,
    is_todo_success_result,
)
from ..contracts import TurnSession
from .tool_call import process_tool_calls, tool_schemas


async def run_turn(
    user_inputs: Sequence[str],
    *,
    context: Context,
    llm_client: LLMClient,
    tools: Mapping[str, Tool],
    session: TurnSession,
    hooks: HookDispatcher,
    ui_bridge: UIBridge,
    agent: AgentProfile,
    reasoning_effort: str,
    agent_status: str | Callable[[], str],
) -> str:
    """Run one user turn: user message(s) -> model reply/tool loop -> final answer.

    Multiple queued user inputs are appended in order and followed by a single
    agent-status message before the first model request.

    Main loop (one iteration == one model request):
      1. If context is above the soft threshold, compact history.
      2. Ask the model; if it reports a context overflow, compact and retry once.
      3. Record usage and handle truncated replies as a final answer.
      4. Save the assistant reply. With no tool_calls, return its text.
      5. Run all tool_calls in the reply, then append step-budget and todo
         checkpoint notices to the newest tool result.

    Before any assistant reply is stored, an ordinary failure removes the
    user messages and agent-status message again; a cancellation keeps them
    so stopped user input stays in history. ``StopEvent`` is always emitted
    last. ``agent_status`` may be a live renderer so compaction can refresh it.
    """
    def _ensure_agent_status() -> None:
        if not has_agent_status(context):
            status = (
                agent_status
                if isinstance(agent_status, str)
                else agent_status()
            )
            ensure_agent_status(context, status)

    async def _compact() -> bool:
        # ----------------------------------------------------------
        # Hook: pre_compact
        # ----------------------------------------------------------
        reason = await hooks.emit(PreCompactEvent(session.session_id))
        if reason:
            if ui_bridge.on_notice is not None:
                ui_bridge.on_notice(f"Context compaction skipped: {reason}")
            return False
        result = await summarize_context(context, llm_client, COMPACTION_PROMPT)
        compaction_note = format_compaction_result(result)
        if compaction_note and ui_bridge.on_notice is not None:
            ui_bridge.on_notice(compaction_note)
        return result.changed

    # 1. Add all user messages and initialize per-turn state.
    status = agent_status if isinstance(agent_status, str) else agent_status()
    append_user_turn(context, user_inputs, status)
    # Saved so a failure before any assistant reply can roll back this turn's
    # user message(s) and its injected agent-status message.
    turn_tail = tuple(
        context.messages[-(len(user_inputs) + 1) :]
    )
    steps = 0
    has_assistant_reply = False
    answer: str | None = None
    failure: str | None = None
    # Mid-turn todo checkpoint state; a valid todo call resets all counters.
    todo_calls_since_update = 0
    todo_replies_since_update = 0
    todo_notices_sent = 0
    todo_call_threshold = TODO_CHECKPOINT_CALL_THRESHOLD
    todo_reply_threshold = TODO_CHECKPOINT_REPLY_THRESHOLD

    # 2. Alternate model requests and tool execution until the model finishes.
    try:
        for _ in range(agent.max_steps):
            steps += 1

            # 2.1 Compact first if the context crossed the soft threshold.
            compacted = False
            if needs_compaction(context):
                compacted = await _compact()

            # Compaction keeps only the newest tool round, so mid-turn it
            # summarizes the status away. Re-inject it when that happened so
            # the next request still sees the current policy.
            _ensure_agent_status()

            # 2.2 Ask the model; retry once after an overflow compaction.
            stream_extra: dict[str, Any] = {}
            if ui_bridge.on_tool_stream is not None:
                stream_extra["on_tool_stream"] = ui_bridge.on_tool_stream
            try:
                assistant_message, usage, finish_reason = await llm_client.chat(
                    reasoning_effort,
                    context.messages,
                    tool_schemas(tools),
                    on_content=ui_bridge.on_text,
                    on_thinking=ui_bridge.on_thinking,
                    on_note=ui_bridge.on_notice,
                    **stream_extra,
                )
            except Exception as exc:
                if (
                    not compacted
                    and is_context_overflow_error(exc)
                    and await _compact()
                ):
                    # Reactive compaction succeeded: reinject status and retry
                    # the same request once.
                    _ensure_agent_status()
                    assistant_message, usage, finish_reason = (
                        await llm_client.chat(
                            reasoning_effort,
                            context.messages,
                            tool_schemas(tools),
                            on_content=ui_bridge.on_text,
                            on_thinking=ui_bridge.on_thinking,
                            on_note=ui_bridge.on_notice,
                            **stream_extra,
                        )
                    )
                else:
                    raise
            # 2.2b Record this request's token/cache usage.
            record_usage(context, usage)
            if ui_bridge.on_usage is not None:
                ui_bridge.on_usage(usage_payload(context))

            # 2.3 Store the assistant reply, or return it if it was truncated.

            # Only length/content_filter are truncations; all other replies
            # follow the normal store-and-continue path below.
            tool_calls = assistant_message.get("tool_calls") or []
            if finish_reason in ("length", "content_filter"):
                # Both reasons cut the reply short. The context layer repairs
                # the message before storing it; the returned text still shows
                # what the model managed to produce.
                text = append_interrupted_assistant(context, assistant_message)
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
                        "The provider's content filter stopped this "
                        "response; it may be incomplete."
                    )
                return f"{text}\n\n({detail})".strip()

            # A complete reply is saved. With no tool calls it is the final
            # answer; otherwise its tools run and the loop asks the model again.
            append_assistant_message(context, assistant_message)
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
            tool_message_start = len(context.messages)
            await process_tool_calls(
                tool_calls,
                context=context,
                tools=tools,
                session=session,
                hooks=hooks,
                ui_bridge=ui_bridge,
            )

            # 2.5 Track todo progress. A valid todo call resets the stale
            # counters; otherwise nudge the model when an unfinished list has
            # gone untouched for too many tool calls or replies.
            todo_call_ids = {
                call.get("id")
                for call in tool_calls
                if (call.get("function") or {}).get("name") == TODO_TOOL_NAME
            }
            todo_updated = any(
                message.get("role") == "tool"
                and message.get("tool_call_id") in todo_call_ids
                and is_todo_success_result(message.get("content"))
                for message in context.messages[tool_message_start:]
            )
            non_todo_calls = sum(
                1
                for call in tool_calls
                if (call.get("function") or {}).get("name") != TODO_TOOL_NAME
            )
            todo_notice = ""
            if todo_updated:
                todo_calls_since_update = 0
                todo_replies_since_update = 0
                todo_call_threshold = TODO_CHECKPOINT_CALL_THRESHOLD
                todo_reply_threshold = TODO_CHECKPOINT_REPLY_THRESHOLD
            else:
                todo_calls_since_update += non_todo_calls
                todo_replies_since_update += 1
                todos = session.todos
                has_unfinished = any(
                    item.status != "completed" for item in todos
                )
                if (
                    has_unfinished
                    and agent.approval is not ApprovalMode.PLAN
                    and todo_notices_sent < TODO_CHECKPOINT_MAX_NOTICES
                    and (
                        todo_calls_since_update >= todo_call_threshold
                        or todo_replies_since_update >= todo_reply_threshold
                    )
                ):
                    todo_notice = format_todo_checkpoint(
                        todos,
                        tool_calls_since_update=todo_calls_since_update,
                    )
                    todo_calls_since_update = 0
                    todo_replies_since_update = 0
                    todo_notices_sent += 1
                    todo_call_threshold = min(
                        todo_call_threshold * 2,
                        TODO_CHECKPOINT_MAX_CALL_THRESHOLD,
                    )
                    todo_reply_threshold = min(
                        todo_reply_threshold * 2,
                        TODO_CHECKPOINT_MAX_REPLY_THRESHOLD,
                    )

            # 2.6 Append step-budget and todo checkpoint notices to the newest
            # tool result.
            remaining = agent.max_steps - steps
            budget_notice = ""
            if remaining == 10 and agent.max_steps > 10:
                budget_notice = (
                    "<harness-notice>\n"
                    f"STEP BUDGET WARNING: 10 steps remaining in this turn "
                    f"(out of {agent.max_steps}).\n"
                    "Plan ahead to finish key changes, run essential checks, "
                    "and prepare to wrap up.\n"
                    "</harness-notice>"
                )
            elif remaining == 1:
                budget_notice = (
                    "<harness-notice>\n"
                    "FINAL STEP WARNING: 1 step remaining (final step in this turn).\n"
                    "Do NOT call more tools unless strictly necessary; reply directly "
                    "with a concise summary of completed work and remaining items.\n"
                    "</harness-notice>"
                )
            notices = [
                notice for notice in (budget_notice, todo_notice) if notice
            ]
            if notices and context.messages:
                last_msg = context.messages[-1]
                if last_msg["role"] == "tool":
                    content = last_msg["content"]
                    appended = "\n\n".join(notices)
                    last_msg["content"] = (
                        f"{content}\n\n{appended}" if content else appended
                    )

        # 3. The step budget ran out before the model produced a final answer.
        answer = (
            f"(Reached max steps ({agent.max_steps}); "
            "the task may be incomplete. Ask a follow-up to continue.)"
        )
        if ui_bridge.on_notice is not None:
            ui_bridge.on_notice(answer)
        return answer
    except BaseException as exc:
        # An ordinary failure before any assistant reply rolls back this
        # turn's user message and status pair; later failures keep stored
        # history. Cancellation keeps the user's input and status so the
        # stopped request remains part of the conversation.
        if not has_assistant_reply and not isinstance(
            exc, asyncio.CancelledError
        ):
            for target in reversed(turn_tail):
                if context.messages and context.messages[-1] is target:
                    context.messages.pop()
        failure = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        # ----------------------------------------------------------
        # Hook: stop (always emitted, including on failure/cancellation)
        # ----------------------------------------------------------
        await hooks.emit(StopEvent(session.session_id, steps, answer, failure))
