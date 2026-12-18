"""Tool-call pipeline for one assistant reply.

``process_tool_calls`` schedules one reply's calls.
``process_one_tool_call`` handles one call:
    parse args -> validate_tool_args -> pre_tool_use hook
    -> authorize_tool_call -> call_tool_function -> post_tool_use hook -> UI result
``authorize_tool_call`` evaluates permission and handles confirmation/session allows.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
from collections.abc import Mapping
from pathlib import Path

from ...callbacks import UIBridge
from ...constants import PARALLEL_TOOL_MAX, SUBAGENT_MAX_PARALLEL
from ...context import Context, ToolCall, append_tool_result
from ...hook import HookDispatcher, PostToolUseEvent, PreToolUseEvent
from ...tools import SessionToolView, Tool, ToolSchedule, spill_file_path
from ..contracts import ToolCallSession
from .tool_authorization import authorize_tool_call

CANCELLED_TOOL_RESULT = "Error: tool call cancelled before it finished."


async def process_tool_calls(
    tool_calls: list[ToolCall],
    *,
    context: Context,
    tools: Mapping[str, Tool],
    session: ToolCallSession,
    hooks: HookDispatcher,
    ui_bridge: UIBridge,
) -> None:
    """Execute one reply's calls in order, batching only where declared.

    PARALLEL calls run concurrently in place, capped by PARALLEL_TOOL_MAX.
    DEFERRED_BATCH calls run after ordinary tools, capped by
    SUBAGENT_MAX_PARALLEL. Results retain the model's emitted order, and
    cancellation leaves a matching tool result for every assistant call.
    """
    subagent_calls: list[ToolCall] = []
    parallel_pending: list[ToolCall] = []
    answered: set[str | None] = set()
    tasks: list[asyncio.Task[tuple[str | None, str]]] = []

    def record(tool_call_id: str | None, result: str) -> None:
        answered.add(tool_call_id)
        append_tool_result(context, tool_call_id, result)

    async def run_batch(batch: list[ToolCall]) -> None:
        # A failing task becomes Error text instead of aborting its batch.
        # `tasks` tracks the in-flight batch for cancellation salvage below.
        nonlocal tasks
        tasks = [
            asyncio.create_task(
                process_one_tool_call(
                    call,
                    tools=tools,
                    session=session,
                    hooks=hooks,
                    ui_bridge=ui_bridge,
                )
            )
            for call in batch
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
        for call in tool_calls:
            tool = tools.get((call.get("function") or {}).get("name", ""))
            if tool is not None and tool.schedule is ToolSchedule.DEFERRED_BATCH:
                await flush_parallel()
                subagent_calls.append(call)
            elif tool is not None and tool.schedule is ToolSchedule.PARALLEL:
                parallel_pending.append(call)
            else:
                await flush_parallel()
                tool_call_id, result = await process_one_tool_call(
                    call,
                    tools=tools,
                    session=session,
                    hooks=hooks,
                    ui_bridge=ui_bridge,
                )
                record(tool_call_id, result)
        await flush_parallel()

        for start in range(0, len(subagent_calls), SUBAGENT_MAX_PARALLEL):
            batch = subagent_calls[start : start + SUBAGENT_MAX_PARALLEL]
            await run_batch(batch)
    except asyncio.CancelledError:
        # gather settles every task before propagating cancellation; salvage
        # finished results, then answer every remaining call as cancelled.
        for task in tasks:
            if task.done() and not task.cancelled() and task.exception() is None:
                tool_call_id, result = task.result()
                if tool_call_id not in answered:
                    record(tool_call_id, result)
        for call in tool_calls:
            if call.get("id") not in answered:
                record(call.get("id"), CANCELLED_TOOL_RESULT)
        raise


async def process_one_tool_call(
    call: ToolCall,
    *,
    tools: Mapping[str, Tool],
    session: ToolCallSession,
    hooks: HookDispatcher,
    ui_bridge: UIBridge,
) -> tuple[str | None, str]:
    """Parse, validate, hook, authorize, invoke one call, then report it."""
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

    ui_bridge.on_tool(name, tool_args, tool_call_id)
    # Once on_tool fired, a matching on_tool_result must always follow. Default
    # to cancellation text so Stop mid-execute still reports a result to the UI;
    # the caller's cancellation salvage pairs the same text into history.
    result = CANCELLED_TOOL_RESULT
    executed = False
    try:
        tool = tools.get(name)
        error = validate_tool_args(
            tool,
            name,
            tool_args,
            session.workspace,
        )

        # Hook: pre_tool_use; runs only for a known tool with valid arguments.
        if error is None:
            veto = await hooks.emit(
                PreToolUseEvent(
                    session.session_id,
                    name,
                    dict(tool_args),
                    tool_call_id,
                )
            )
            if veto:
                error = str(veto)

        if error is None:
            error = await authorize_tool_call(
                tool,
                name,
                tool_args,
                session=session,
                ui_bridge=ui_bridge,
            )
        if error is None:
            result = await call_tool_function(
                tools,
                name,
                tool_args,
                view=session.tool_view(),
                call_id=tool_call_id,
                outputs_dir=session.outputs_dir,
            )
            executed = True
        else:
            result = error

        # Hook: post_tool_use.
        await hooks.emit(
            PostToolUseEvent(
                session.session_id,
                name,
                dict(tool_args),
                tool_call_id,
                result,
                executed,
            )
        )
    finally:
        ui_bridge.on_tool_result(name, result, tool_call_id)
    return tool_call_id, result


_TYPE_CHECKS: dict[str, tuple[str, tuple[type, ...]]] = {
    "string": ("a string", (str,)),
    "integer": ("an integer", (int,)),
    "number": ("a number", (int, float)),
    "boolean": ("a boolean", (bool,)),
    "object": ("an object", (dict,)),
    "array": ("an array", (list,)),
}


def validate_tool_args(
    tool: Tool | None,
    name: str,
    args: Mapping[str, object],
    workspace: Path,
) -> str | None:
    """Validate call shape against the tool schema and absolute path args."""
    if tool is None:
        return f"Error: unknown tool {name}"

    # This is deliberately a small JSON Schema subset, not a general validator;
    # unsupported keywords are ignored rather than guessed at. Validation never
    # mutates the model-supplied arguments.
    schema = tool.parameters if isinstance(tool.parameters, Mapping) else {}
    raw_required = schema.get("required")
    required_keys = (
        tuple(k for k in raw_required if isinstance(k, str))
        if isinstance(raw_required, (list, tuple))
        else ()
    )
    for key in required_keys:
        if args.get(key) is None:
            return f"Error: {name}.{key} is required"

    raw_props = schema.get("properties")
    properties = raw_props if isinstance(raw_props, Mapping) else {}
    if properties:
        for key, value in args.items():
            if key not in properties:
                return f"Error: unknown argument {name}.{key}"
            if value is None:
                continue
            prop = properties[key]
            if not isinstance(prop, Mapping):
                continue
            expected = prop.get("type")
            if isinstance(expected, str) and expected in _TYPE_CHECKS:
                label, types = _TYPE_CHECKS[expected]
                is_bool_for_num = expected in ("integer", "number") and isinstance(
                    value, bool
                )
                if is_bool_for_num or not isinstance(value, types):
                    return f"Error: {name}.{key} must be {label}"
            min_len = prop.get("minLength")
            if (
                expected == "string"
                and isinstance(value, str)
                and isinstance(min_len, int)
                and min_len >= 1
                and not value.strip()
            ):
                return f"Error: {name}.{key} must not be empty"

    # Validate declared absolute paths as-is; never rewrite them against cwd.
    if not tool.path_args:
        return None
    required_set = set(required_keys)
    for arg_name in tool.path_args:
        raw = args.get(arg_name)
        if raw is None:
            if properties and arg_name not in required_set:
                continue
            return f"Error: {name}.{arg_name} is required"
        if not isinstance(raw, str):
            return f"Error: {name}.{arg_name} must be a string"
        if not raw or not Path(raw).is_absolute():
            return (
                f"Error: {name}.{arg_name} must be an absolute path "
                f"(cwd: {workspace})"
            )
    return None


async def call_tool_function(
    tools: Mapping[str, Tool],
    name: str,
    args: dict[str, object],
    *,
    view: SessionToolView | None = None,
    call_id: str | None = None,
    outputs_dir: Path,
) -> str:
    """Invoke one tool handler and return its final model-facing text."""
    # 1. Locate the tool function.
    tool = tools.get(name)
    if tool is None:
        return f"Error: unknown tool {name}"
    func = tool.func
    if func is None:
        return f"Error: tool '{name}' is not bound"

    # 2. Provide the session view only to tools that declare it.
    values = dict(args)
    if tool.needs_view:
        if view is None:
            return f"Error: missing session view for tool '{name}'"
        values["view"] = view

    # 3. Invoke sync or async implementation; turn failures into tool results.
    try:
        if inspect.iscoroutinefunction(func):
            text = await func(**values)
        else:
            text = await asyncio.to_thread(func, **values)
            if inspect.isawaitable(text):
                text = await text
        if not isinstance(text, str):
            raise TypeError(f"tool '{name}' must return a string")
    except Exception as exc:
        return f"Error: {type(exc).__name__}: {exc}"

    # 4. Return small outputs directly; spill oversized output to disk.
    limit = tool.max_output_chars
    if len(text) <= limit:
        return text
    removals = len(text) - limit
    head = text[: int(limit * 0.7)]
    tail = text[-int(limit * 0.3) :]
    spill_path = spill_file_path(outputs_dir, call_id)
    try:
        spill_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            spill_path.parent.chmod(0o700)
        except OSError:
            pass
        fd = os.open(
            spill_path,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            0o600,
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
    except OSError:
        return (
            f"{head}\n"
            f"... (output too long, {removals} chars omitted) ...\n"
            f"{tail}"
        )
    total_lines = len(text.splitlines())
    return (
        f"{head}\n"
        f"... (output too long: {removals} chars omitted; "
        f"full output saved to {spill_path} ({total_lines} lines) — "
        "use read tool with offset/limit to inspect) ...\n"
        f"{tail}"
    )


def tool_schemas(tools: Mapping[str, Tool]) -> list[dict[str, object]]:
    """Return the model tools parameter for a session tool mapping."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for tool in tools.values()
    ]
