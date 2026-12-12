"""Tool-call input validation and unified policy enforcement."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path

from ..agent import ApprovalMode, ToolPermission
from ..tools._base import Tool
from .engine import build_policy_request, evaluate_policy
from .rules import EMPTY_RULES, PolicyRuleSet

ConfirmTool = Callable[[str, dict[str, object]], Awaitable[bool]]

_TYPE_CHECKS: dict[str, tuple[str, tuple[type, ...]]] = {
    "string": ("a string", (str,)),
    "integer": ("an integer", (int,)),
    "number": ("a number", (int, float)),
    "boolean": ("a boolean", (bool,)),
    "object": ("an object", (dict,)),
    "array": ("an array", (list,)),
}


def validate_tool_call(
    tool: Tool | None,
    name: str,
    args: Mapping[str, object],
    workspace: Path,
) -> str | None:
    """Check tool existence, JSON Schema types/required, and absolute paths."""
    if tool is None:
        return f"Error: unknown tool {name}"

    # Lightweight JSON Schema check (never mutates args).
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

    # Declared absolute-path contract.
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


async def enforce_tool_policy(
    tool: Tool,
    args: dict[str, object],
    *,
    workspace: Path,
    approval: ApprovalMode,
    confirm: ConfirmTool,
    web_search_enabled: bool = True,
    session_allows: PolicyRuleSet = EMPTY_RULES,
    rule_overrides: PolicyRuleSet = EMPTY_RULES,
    mcp_auto_approve: Callable[[str], bool] | None = None,
) -> str | None:
    """Run the four-layer policy engine and apply DENY / CONFIRM / ALLOW."""
    request = build_policy_request(tool, args, workspace)
    decision = evaluate_policy(
        request,
        approval=approval,
        web_search_enabled=web_search_enabled,
        session_allows=session_allows,
        rule_overrides=rule_overrides,
        mcp_auto_approve=mcp_auto_approve,
    )

    if decision.action is ToolPermission.DENY:
        if decision.rule_id.startswith("mode."):
            return f"Error: {decision.reason}"
        return f"Error: tool '{tool.name}' denied: {decision.reason}"

    if decision.action is ToolPermission.CONFIRM:
        if await confirm(tool.name, args):
            return None
        return (
            "The user declined this tool call. "
            "Consider another approach or ask the user."
        )

    return None
