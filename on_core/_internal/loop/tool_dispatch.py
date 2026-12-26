"""Tool-call pipeline for one assistant reply.

``process_tool_calls`` schedules one reply's calls.
``process_one_tool_call`` handles one call:
    parse args -> validate_tool_args -> pre_tool_use hook
    -> authorize_tool_call -> call_tool_function -> post_tool_use hook -> UI result
``authorize_tool_call`` evaluates permission and handles confirmation/session allows.
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Mapping
from pathlib import Path

from ...events import ToolCallSessionEvent, ToolResultSessionEvent
from ..actions.tools import SessionToolView, Tool, ToolMode, spill_file_path
from ..guards.hooks import HookDispatcher, PostToolUseHookEvent, PreToolUseHookEvent
from ..guards.permissions import (
    PermissionDecision,
    ShellRule,
    decide_permission,
    default_shell_rules,
    session_allow_key,
)
from ..input.messages import Messages, append_tool_result
from ..state.constants import PARALLEL_TOOL_MAX
from ..state.types import ToolCall, ToolPermission
from . import session_store as store
from .session_bridge import SessionBridge

CANCELLED_TOOL_RESULT = "Error: tool call cancelled before it finished."


def _active_shell_rules(session) -> tuple[ShellRule, ...]:
    """Return the session's compiled shell rules, falling back to built-in defaults."""
    rules = session.shell_rules()
    return rules if rules is not None else default_shell_rules()


def _decide_current_permission(
    session,
    tool,
    tool_args: Mapping[str, object],
) -> PermissionDecision:
    """Single loop-side evaluation path used before and inside confirm_lock."""
    return decide_permission(
        tool,
        tool_args,
        workspace=session.workspace,
        mode=session.approval_mode,
        shell_rules=_active_shell_rules(session),
        session_allows=session.session_allows,
        web_search_enabled=session.web_search_enabled,
        workspace_is_resolved=True,
    )


def _resolve_tool_mode(tool: Tool | None, call: ToolCall) -> ToolMode:
    """Resolve one call's effective execution mode from ``tool.modes``."""
    if tool is None or not tool.modes:
        return ToolMode.SERIAL
    default = tool.modes[0]
    if len(tool.modes) == 1:
        return default
    raw_args = (call.get("function") or {}).get("arguments")
    if not isinstance(raw_args, str) or not raw_args.strip():
        return default
    try:
        parsed: object = json.loads(raw_args)
    except ValueError:
        return default
    if not isinstance(parsed, dict):
        return default
    raw_mode = parsed.get("mode")
    if isinstance(raw_mode, str):
        for candidate in tool.modes:
            if candidate.value == raw_mode:
                return candidate
    return default


async def process_tool_calls(
    tool_calls: list[ToolCall],
    *,
    messages: Messages,
    tools: Mapping[str, Tool],
    session,
    hooks: HookDispatcher,
    bridge: SessionBridge,
) -> None:
    """Execute one reply's calls in order, batching adjacent ``parallel`` calls.

    Each call's mode comes from ``tool.modes`` (defaulting to the first entry;
    multi-mode tools accept ``mode``). Adjacent ``parallel`` calls run
    concurrently in place, capped by PARALLEL_TOOL_MAX; ``serial`` and
    ``background`` calls flush earlier parallel calls and run in place
    (``background`` detaches immediately and returns its task id). Results
    retain the model's emitted order, and cancellation leaves a matching tool
    result for every assistant call.
    """
    parallel_pending: list[tuple[int, ToolCall]] = []
    answered: set[int] = set()
    active_tasks: list[tuple[int, asyncio.Task[tuple[str | None, str]]]] = []

    def record(index: int, tool_call_id: str | None, result: str) -> None:
        answered.add(index)
        append_tool_result(messages, tool_call_id, result)

    async def run_batch(
        batch: list[tuple[int, ToolCall]],
        *,
        max_concurrency: int | None = None,
    ) -> None:
        # A failing task becomes Error text instead of aborting its batch.
        # `active_tasks` tracks the in-flight batch for cancellation salvage.
        nonlocal active_tasks
        gate = asyncio.Semaphore(max_concurrency) if max_concurrency is not None else None

        async def execute(call: ToolCall) -> tuple[str | None, str]:
            if gate is None:
                return await process_one_tool_call(
                    call,
                    tools=tools,
                    session=session,
                    hooks=hooks,
                    bridge=bridge,
                )
            async with gate:
                return await process_one_tool_call(
                    call,
                    tools=tools,
                    session=session,
                    hooks=hooks,
                    bridge=bridge,
                )

        active_tasks = [
            (index, asyncio.create_task(execute(call)))
            for index, call in batch
        ]
        outcomes = await asyncio.gather(
            *(task for _, task in active_tasks),
            return_exceptions=True,
        )
        for (index, call), outcome in zip(batch, outcomes):
            if isinstance(outcome, BaseException):
                record(
                    index,
                    call.get("id"),
                    f"Error: {type(outcome).__name__}: {outcome}",
                )
            else:
                record(index, *outcome)

    async def flush_parallel() -> None:
        if not parallel_pending:
            return
        batch = list(parallel_pending)
        parallel_pending.clear()
        await run_batch(batch, max_concurrency=PARALLEL_TOOL_MAX)

    try:
        for index, call in enumerate(tool_calls):
            tool = tools.get((call.get("function") or {}).get("name", ""))
            if _resolve_tool_mode(tool, call) is ToolMode.PARALLEL:
                parallel_pending.append((index, call))
            else:
                await flush_parallel()
                tool_call_id, result = await process_one_tool_call(
                    call,
                    tools=tools,
                    session=session,
                    hooks=hooks,
                    bridge=bridge,
                )
                record(index, tool_call_id, result)
        await flush_parallel()
    except asyncio.CancelledError:
        # gather settles every task before propagating cancellation; salvage
        # finished results, then answer every remaining call as cancelled.
        for index, task in active_tasks:
            if task.done() and not task.cancelled() and task.exception() is None:
                tool_call_id, result = task.result()
                if index not in answered:
                    record(index, tool_call_id, result)
        for index, call in enumerate(tool_calls):
            if index not in answered:
                record(index, call.get("id"), CANCELLED_TOOL_RESULT)
        raise


async def process_one_tool_call(
    call: ToolCall,
    *,
    tools: Mapping[str, Tool],
    session,
    hooks: HookDispatcher,
    bridge: SessionBridge,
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
        bridge.emit(ToolResultSessionEvent(name=name, result=result, tool_call_id=tool_call_id))
        return tool_call_id, result

    bridge.emit(
        ToolCallSessionEvent(name=name, args=copy.deepcopy(tool_args), tool_call_id=tool_call_id)
    )
    # Once tool_call fired, a matching tool_result must always follow. Default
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
                PreToolUseHookEvent(
                    session.session_id,
                    name,
                    copy.deepcopy(tool_args),
                    tool_call_id,
                    parent_session_id=session.parent_id,
                )
            )
            if veto:
                veto_text = str(veto)
                error = (
                    veto_text
                    if veto_text.startswith("Error:")
                    else f"Error: {veto_text}"
                )

        if error is None:
            error = await authorize_tool_call(
                tool,
                name,
                tool_args,
                session=session,
                bridge=bridge,
            )
        if error is None:
            result = await call_tool_function(
                tools,
                name,
                tool_args,
                view=session.tool_view() if tool is not None and tool.needs_view else None,
                call_id=tool_call_id,
                outputs_dir=session.outputs_dir,
            )
            executed = True
        else:
            result = error

        # Hook: post_tool_use.
        await hooks.emit(
            PostToolUseHookEvent(
                session.session_id,
                name,
                copy.deepcopy(tool_args),
                tool_call_id,
                result,
                executed,
                parent_session_id=session.parent_id,
            )
        )
    finally:
        bridge.emit(ToolResultSessionEvent(name=name, result=result, tool_call_id=tool_call_id))
    return tool_call_id, result


_DIRECT_DENY_STAGES = frozenset({"feature_gate", "mode_gate", "workspace_gate"})


def _format_deny(tool_name: str, decision: PermissionDecision) -> str:
    """Format a DENY decision without double-prefixing gate rejections."""
    if decision.stage in _DIRECT_DENY_STAGES:
        return f"Error: {decision.reason}"
    return f"Error: tool '{tool_name}' denied: {decision.reason}"


async def authorize_tool_call(
    tool,
    name: str,
    tool_args: Mapping[str, object],
    *,
    session,
    bridge: SessionBridge,
) -> str | None:
    """Evaluate permission and ask for confirmation; return denial text or None."""
    # 1. Evaluate through the single loop-side decision path.
    decision = _decide_current_permission(session, tool, tool_args)

    # 2. DENY: return an error text to the model.
    if decision.result is ToolPermission.DENY:
        return _format_deny(tool.name, decision)

    # 3. ALLOW: run without asking the user.
    if decision.result is ToolPermission.ALLOW:
        return None

    # 4. CONFIRM: serialize confirmation per session and re-check policy
    #    inside the lock so an "allow_session" granted by an earlier parallel
    #    call immediately allows waiting calls without prompting again.
    async with session.confirm_lock:
        decision = _decide_current_permission(session, tool, tool_args)
        if decision.result is ToolPermission.DENY:
            return _format_deny(tool.name, decision)
        if decision.result is ToolPermission.ALLOW:
            return None

        try:
            user_choice = await bridge.confirm(
                name,
                copy.deepcopy(dict(tool_args)),
                reason=decision.reason,
                stage=decision.stage,
                rule_id=decision.rule_id,
                memorizable=decision.memorizable,
            )
        except Exception as exc:
            return f"Error: {type(exc).__name__}: {exc}"
        if user_choice is True or user_choice == "allow_once":
            return None
        if user_choice != "allow_session":
            return "The user declined this tool call. Consider another approach or ask the user."

        if decision.memorizable and session.on_session_allow is not None:
            key = session_allow_key(tool, tool_args, session.workspace)
            if key is not None:
                session.on_session_allow(key)
        return None


_TYPE_CHECKS: dict[str, tuple[str, tuple[type, ...]]] = {
    "string": ("a string", (str,)),
    "integer": ("an integer", (int,)),
    "number": ("a number", (int, float)),
    "boolean": ("a boolean", (bool,)),
    "object": ("an object", (dict,)),
    "array": ("an array", (list,)),
}


def _validate_schema_value(
    label: str,
    value: object,
    prop: Mapping[str, object],
) -> str | None:
    """Validate one value against the small supported JSON Schema subset."""
    expected = prop.get("type")
    if isinstance(expected, str) and expected in _TYPE_CHECKS:
        type_label, types = _TYPE_CHECKS[expected]
        is_bool_for_num = expected in ("integer", "number") and isinstance(value, bool)
        if is_bool_for_num or not isinstance(value, types):
            return f"Error: {label} must be {type_label}"
    min_len = prop.get("minLength")
    if (
        expected == "string"
        and isinstance(value, str)
        and isinstance(min_len, int)
        and min_len >= 1
        and not value.strip()
    ):
        return f"Error: {label} must not be empty"
    if expected == "array" and isinstance(value, list):
        min_items = prop.get("minItems")
        if isinstance(min_items, int) and len(value) < min_items:
            return f"Error: {label} must contain at least {min_items} item(s)"
        items = prop.get("items")
        if isinstance(items, Mapping):
            for index, item in enumerate(value):
                error = _validate_schema_value(f"{label}[{index}]", item, items)
                if error is not None:
                    return error
    elif expected == "object" and isinstance(value, Mapping):
        raw_required = prop.get("required")
        nested_required = (
            tuple(k for k in raw_required if isinstance(k, str))
            if isinstance(raw_required, (list, tuple))
            else ()
        )
        for key in nested_required:
            if value.get(key) is None:
                return f"Error: {label}.{key} is required"
        raw_props = prop.get("properties")
        nested_props = raw_props if isinstance(raw_props, Mapping) else {}
        if nested_props:
            allow_extra = prop.get("additionalProperties") is not False
            for key, sub_value in value.items():
                if key not in nested_props:
                    if not allow_extra:
                        return f"Error: unknown argument {label}.{key}"
                    continue
                if sub_value is None:
                    continue
                sub_prop = nested_props[key]
                if isinstance(sub_prop, Mapping):
                    error = _validate_schema_value(f"{label}.{key}", sub_value, sub_prop)
                    if error is not None:
                        return error
    return None


def validate_tool_args(
    tool: Tool | None,
    name: str,
    args: Mapping[str, object],
    workspace: Path | None,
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
            error = _validate_schema_value(f"{name}.{key}", value, prop)
            if error is not None:
                return error

    # Central check for tools exposing multiple execution modes via `mode`.
    if len(tool.modes) > 1 and "mode" in args and args["mode"] is not None:
        allowed = tuple(item.value for item in tool.modes)
        mode_value = args["mode"]
        if not isinstance(mode_value, str) or mode_value not in allowed:
            return f"Error: {name}.mode must be one of: {', '.join(allowed)}"

    # Optional extra validator for domain rules beyond the generic subset,
    # still before hooks and permission authorization.
    validator = getattr(tool, "validate_args", None)
    if callable(validator):
        try:
            custom_error = validator(args)
        except Exception as exc:  # noqa: BLE001 - validator bug becomes tool error
            return f"Error: {type(exc).__name__}: {exc}"
        if custom_error:
            message = str(custom_error)
            return message if message.startswith("Error:") else f"Error: {message}"

    # Validate declared absolute paths as-is; never rewrite them against cwd.
    path_args = tool.path_args
    if not path_args:
        return None
    required_set = set(required_keys)
    for arg_name in path_args:
        raw = args.get(arg_name)
        if raw is None:
            if properties and arg_name not in required_set:
                continue
            return f"Error: {name}.{arg_name} is required"
        if not isinstance(raw, str):
            return f"Error: {name}.{arg_name} must be a string"
        if not raw or not Path(raw).is_absolute():
            cwd = f"cwd: {workspace}" if workspace is not None else "no workspace"
            return f"Error: {name}.{arg_name} must be an absolute path ({cwd})"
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

    # 3. Invoke the tool coroutine; turn failures into tool results.
    try:
        text = await func(**values)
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
        store.write_spill_text(spill_path, text)
    except OSError:
        return f"{head}\n... (output too long, {removals} chars omitted) ...\n{tail}"
    total_lines = len(text.splitlines())
    return (
        f"{head}\n"
        f"... (output too long: {removals} chars omitted; "
        f"full output saved to {spill_path} ({total_lines} lines) — "
        "use read tool with offset/limit to inspect) ...\n"
        f"{tail}"
    )
