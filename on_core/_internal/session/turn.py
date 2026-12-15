"""One user turn: model requests, tool scheduling, and conversation writes."""

from __future__ import annotations

import asyncio
import json

from ..agent import AgentProfile
from ..callbacks import UIBridge
from ..config import PARALLEL_TOOL_MAX, SUBAGENT_MAX_PARALLEL
from ..context import (
    Context,
    ToolCall,
    append_assistant_message,
    append_interrupted_assistant,
    append_tool_result,
    append_user_turn,
    ensure_agent_status,
    format_compaction_result,
    is_context_overflow_error,
    needs_compaction,
    record_usage,
    summarize_context,
)
from ..llm import LLMClient
from ..policy.hook import (
    HookDispatcher,
    PostToolUseEvent,
    PreCompactEvent,
    PreToolUseEvent,
    StopEvent,
)
from ..prompts import COMPACTION_PROMPT
from ..tools import ToolManager, ToolSchedule


def _tool_call_name(call: ToolCall) -> str:
    function = call.get("function")
    return function.get("name") if function else ""


# Written for tool calls interrupted by cancellation so every assistant
# tool call keeps a matching tool message in the history.
_CANCELLED_TOOL_RESULT = "Error: tool call cancelled before it finished."


async def run_turn(
    user_input: str,
    *,
    context: Context,
    llm_client: LLMClient,
    tool_manager: ToolManager,
    hooks: HookDispatcher,
    ui_bridge: UIBridge,
    agent: AgentProfile,
    model: str,
    reasoning_effort: str,
    agent_status: str,
) -> str:
    """Run one user turn until the model answers or the step budget ends.

    Each loop iteration is one model request. A reply with no tool calls ends
    the turn. Otherwise every tool call runs, its result joins the history, and
    the loop asks the model again.
    """
    # Helpers used only by the main flow below; nesting keeps them from leaking
    # out of this function. They must be defined before it runs.
    async def _execute_tool_call(
        call: ToolCall,
    ) -> tuple[str | None, str]:
        """Parse, authorize, run one tool call, and report it to the UI.

        Returns the call id and the result text that goes back to the model as
        the tool message. Malformed arguments skip the tool but still produce a
        result, so the model can retry with valid JSON.
        """
        function = call.get("function")
        name = function.get("name") if function else ""
        raw_args = function.get("arguments") if function else ""
        tool_call_id = call.get("id")

        try:
            parsed: object = json.loads(raw_args) if raw_args.strip() else {}
            if not isinstance(parsed, dict):
                raise ValueError("Arguments must be a JSON object")
            tool_args: dict[str, object] = parsed
        except ValueError as exc:
            result = f"Error: failed to parse tool arguments: {exc}"
            ui_bridge.on_tool_result(name, result, tool_call_id)
            return tool_call_id, result
        else:
            ui_bridge.on_tool(name, tool_args, tool_call_id)
            # Once on_tool fired, a matching on_tool_result must always follow —
            # success, tool error, policy denial, or cancellation. Default to
            # the cancellation text so a Stop mid-execute still reports a result
            # to the UI; the caller's cancellation salvage pairs the same text
            # into history.
            result = _CANCELLED_TOOL_RESULT
            executed = False
            try:
                # pre_tool_use hooks run tool existence, deny list, plan mode,
                # and confirmation; the first truthy reason blocks.
                reason = await hooks.emit(
                    PreToolUseEvent(name, tool_args, tool_call_id),
                )
                if reason:
                    result = str(reason)
                else:
                    result = await tool_manager.execute(
                        name, tool_args, call_id=tool_call_id
                    )
                    executed = True
                await hooks.emit(
                    PostToolUseEvent(
                        name,
                        tool_args,
                        tool_call_id,
                        result,
                        executed,
                    ),
                )
            finally:
                ui_bridge.on_tool_result(name, result, tool_call_id)
            return tool_call_id, result

    async def _run_tool_calls(
        tool_calls: list[ToolCall],
    ) -> None:
        """Run one assistant reply's tool calls and append their results.

        Serial tools run one at a time, in reply order. PARALLEL (read-only)
        calls run concurrently in place: consecutive ones are batched up to
        PARALLEL_TOOL_MAX, and a serial/deferred call flushes the pending batch
        first so results keep the model's emitted order. DEFERRED_BATCH
        (subagent) calls are collected and launched after everything else, up
        to SUBAGENT_MAX_PARALLEL at a time. On cancellation every unanswered
        call still gets a result, so the history never leaves a tool call
        without its tool message.
        """
        subagent_calls: list[ToolCall] = []
        parallel_pending: list[ToolCall] = []
        answered: set[str | None] = set()
        tasks: list[asyncio.Task[tuple[str | None, str]]] = []

        def record(tool_call_id: str | None, result: str) -> None:
            answered.add(tool_call_id)
            append_tool_result(context, tool_call_id, result)

        async def run_batch(batch: list[ToolCall]) -> None:
            # Run a batch concurrently; a failing task becomes Error text
            # instead of aborting the batch. Results are recorded in the
            # batch's (emitted) order, not completion order. `tasks` tracks the
            # in-flight batch so the cancellation salvage below can settle it.
            nonlocal tasks
            tasks = [
                asyncio.create_task(_execute_tool_call(call)) for call in batch
            ]
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)
            for call, outcome in zip(batch, outcomes):
                if isinstance(outcome, BaseException):
                    record(
                        call.get("id"),
                        f"Error: {type(outcome).__name__}: {outcome}",
                    )
                else:
                    record(*outcome)

        async def flush_parallel() -> None:
            while parallel_pending:
                batch = parallel_pending[:PARALLEL_TOOL_MAX]
                del parallel_pending[:PARALLEL_TOOL_MAX]
                await run_batch(batch)

        try:
            # One pass: serial tools run now, PARALLEL calls batch in place,
            # deferred (subagent) calls are collected for the end.
            for call in tool_calls:
                tool = tool_manager.get(_tool_call_name(call))
                if (
                    tool is not None
                    and tool.schedule is ToolSchedule.DEFERRED_BATCH
                ):
                    await flush_parallel()
                    subagent_calls.append(call)
                elif tool is not None and tool.schedule is ToolSchedule.PARALLEL:
                    parallel_pending.append(call)
                else:
                    await flush_parallel()
                    tool_call_id, result = await _execute_tool_call(call)
                    record(tool_call_id, result)
            await flush_parallel()

            # Launch the deferred subagents concurrently, capped per batch;
            # each batch is recorded before the next one starts.
            for start in range(0, len(subagent_calls), SUBAGENT_MAX_PARALLEL):
                batch = subagent_calls[start : start + SUBAGENT_MAX_PARALLEL]
                await run_batch(batch)
        except asyncio.CancelledError:
            # The turn was cancelled. gather settles every task before
            # propagating it, so finished results are salvaged here and every
            # remaining call gets a cancellation result.
            for task in tasks:
                if (
                    task.done()
                    and not task.cancelled()
                    and task.exception() is None
                ):
                    tool_call_id, result = task.result()
                    if tool_call_id not in answered:
                        record(tool_call_id, result)
            for call in tool_calls:
                if call.get("id") not in answered:
                    record(call.get("id"), _CANCELLED_TOOL_RESULT)
            raise

    async def _compact() -> bool:
        reason = await hooks.emit(PreCompactEvent(context))
        if reason:
            if ui_bridge.on_notice is not None:
                ui_bridge.on_notice(f"Context compaction skipped: {reason}")
            return False
        result = await summarize_context(
            context, llm_client, model, COMPACTION_PROMPT
        )
        compaction_note = format_compaction_result(result)
        if compaction_note and ui_bridge.on_notice is not None:
            ui_bridge.on_notice(compaction_note)
        return result.changed

    # Start the turn with the user message and the current environment status,
    # so the model sees the policy even when compaction runs first.
    append_user_turn(context, user_input, agent_status)
    turn_tail = (context.messages[-2], context.messages[-1])

    # steps is reported to the stop hook, including when the turn fails.
    steps = 0
    has_assistant_reply = False
    answer: str | None = None
    failure: str | None = None
    try:
        for _ in range(agent.max_steps):
            steps += 1

            # Make room before the request when usage crosses the soft
            # compaction threshold; a pre_compact hook may veto.
            compacted = False
            if needs_compaction(context):
                compacted = await _compact()

            # Compaction keeps only the newest tool round, so mid-turn it
            # summarizes the status away. Re-inject it when that happened so
            # the next request still sees the current policy.
            ensure_agent_status(context, agent_status)

            # Ask the model; streaming output goes straight to the UI. On a
            # provider context-length rejection (when we haven't already
            # compacted this step), compact once and retry.
            try:
                assistant_message, usage, finish_reason = await llm_client.chat(
                    model,
                    reasoning_effort,
                    context.messages,
                    tool_manager.schemas(),
                    on_content=ui_bridge.on_text,
                    on_thinking=ui_bridge.on_thinking,
                    on_note=ui_bridge.on_notice,
                )
            except Exception as exc:
                if (
                    not compacted
                    and is_context_overflow_error(exc)
                    and await _compact()
                ):
                    ensure_agent_status(context, agent_status)
                    assistant_message, usage, finish_reason = (
                        await llm_client.chat(
                            model,
                            reasoning_effort,
                            context.messages,
                            tool_manager.schemas(),
                            on_content=ui_bridge.on_text,
                            on_thinking=ui_bridge.on_thinking,
                            on_note=ui_bridge.on_notice,
                        )
                    )
                else:
                    raise
            record_usage(context, usage)
            # Signal the UI after every request so it can pull fresh usage and
            # track each step live, not only at the turn boundary.
            if ui_bridge.on_usage is not None:
                ui_bridge.on_usage()

            # ----------------------------------------------------------
            # finish_reason: why the model stopped generating tokens.
            # OpenAI Chat Completions, choices[].finish_reason — official
            # enum and descriptions (openai/openai-openapi):
            #   stop           hit a natural stop point or a provided
            #                  stop sequence
            #   length         the maximum number of tokens specified in
            #                  the request was reached (output limit)
            #   tool_calls     the model called a tool
            #   content_filter content was omitted due to a flag from
            #                  the content filters
            #   function_call  (deprecated) the model called a function
            # Only length / content_filter mean "cut short": repair the
            # message and add an honest notice. stop / tool_calls are
            # complete replies and fall through to the normal flow.
            # ----------------------------------------------------------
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

            # stop / tool_calls (or None): a complete reply, normal flow.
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

            # Run this reply's tool calls, then loop for the next request.
            await _run_tool_calls(tool_calls)

            # Warn only near the step cap, appended to the newest tool message so
            # earlier prefix messages stay untouched for prompt caching.
            remaining = agent.max_steps - steps
            if remaining == 10 and agent.max_steps > 10:
                notice = (
                    "<harness-notice>\n"
                    f"STEP BUDGET WARNING: 10 steps remaining in this turn "
                    f"(out of {agent.max_steps}).\n"
                    "Plan ahead to finish key changes, run essential checks, "
                    "and prepare to wrap up.\n"
                    "</harness-notice>"
                )
            elif remaining == 1:
                notice = (
                    "<harness-notice>\n"
                    "FINAL STEP WARNING: 1 step remaining (final step in this turn).\n"
                    "Do NOT call more tools unless strictly necessary; reply directly "
                    "with a concise summary of completed work and remaining items.\n"
                    "</harness-notice>"
                )
            else:
                notice = ""
            if notice and context.messages:
                last_msg = context.messages[-1]
                if last_msg["role"] == "tool":
                    content = last_msg["content"]
                    last_msg["content"] = (
                        f"{content}\n\n{notice}" if content else notice
                    )

        answer = (
            f"(Reached max steps ({agent.max_steps}); "
            "the task may be incomplete. Ask a follow-up to continue.)"
        )
        if ui_bridge.on_notice is not None:
            ui_bridge.on_notice(answer)
        return answer
    except BaseException as exc:
        if not has_assistant_reply:
            for target in reversed(turn_tail):
                if context.messages and context.messages[-1] is target:
                    context.messages.pop()
        failure = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        await hooks.emit(StopEvent(steps, answer, failure))
