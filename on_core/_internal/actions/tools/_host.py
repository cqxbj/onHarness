"""Adapter turning host-provided callables into model-facing tools."""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Awaitable, Callable, Mapping

from ...state.types import ToolCapability
from ._base import Tool, ToolSchedule

_HOST_TOOL_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")

HostToolHandler = Callable[[dict[str, object]], str | Awaitable[str]]


def make_host_tool(
    name: str,
    *,
    description: str,
    parameters: Mapping[str, object],
    handler: HostToolHandler,
    read_only: bool | Callable[[Mapping[str, object]], bool] = False,
    allow_in_subagent: bool = False,
    requires_web: bool = False,
    require_confirmation: bool = True,
    validate: Callable[[Mapping[str, object]], str | None] | None = None,
    available: Callable[[], bool] | None = None,
    status: Callable[[str], str | None] | None = None,
) -> Tool:
    """Build one internal ``Tool`` bound to a host-provided async/sync handler.

    The handler receives the model arguments as one dict and must return a
    string (or an awaitable resolving to a string). Parameter validation,
    hooks, confirmation, output spilling, and event emission all remain in
    the regular tool dispatch pipeline.
    """
    if not isinstance(name, str) or not _HOST_TOOL_NAME_RE.fullmatch(name):
        raise ValueError(
            "host tool name must start with a letter/underscore and use only "
            "letters, digits, '_' or '-' (max 64 chars)"
        )
    if not isinstance(description, str) or not description.strip():
        raise ValueError("host tool description must be a non-empty string")
    if not isinstance(parameters, Mapping):
        raise TypeError("host tool parameters must be a JSON-schema mapping")
    if not callable(handler):
        raise TypeError("host tool handler must be callable")
    if not isinstance(read_only, bool) and not callable(read_only):
        raise TypeError("read_only must be a boolean or predicate")
    if not isinstance(allow_in_subagent, bool):
        raise TypeError("allow_in_subagent must be a boolean")
    if not isinstance(requires_web, bool):
        raise TypeError("requires_web must be a boolean")
    if not isinstance(require_confirmation, bool):
        raise TypeError("require_confirmation must be a boolean")
    if validate is not None and not callable(validate):
        raise TypeError("validate must be callable or None")
    if available is not None and not callable(available):
        raise TypeError("available must be callable or None")
    if status is not None and not callable(status):
        raise TypeError("status must be callable or None")

    # Local import keeps the tool catalog free of import-time cycles.
    from ._toolset import PRIMARY_TOOLS

    if name in {tool.name for tool in PRIMARY_TOOLS}:
        raise ValueError(f"host tool name conflicts with built-in tool: '{name}'")

    schema = dict(parameters)
    if schema.get("type", "object") != "object":
        raise ValueError("host tool parameters must describe a JSON object schema")
    raw_properties = schema.get("properties")
    if raw_properties is not None and not isinstance(raw_properties, Mapping):
        raise ValueError("host tool parameters.properties must be an object")
    raw_required = schema.get("required")
    if raw_required is not None and (
        not isinstance(raw_required, (list, tuple))
        or any(not isinstance(item, str) for item in raw_required)
    ):
        raise ValueError("host tool parameters.required must be an array of strings")
    try:
        json.dumps(schema, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("host tool parameters must be JSON-serializable") from exc

    if isinstance(read_only, bool):
        capability = ToolCapability.HOST_READ if read_only else ToolCapability.HOST_ACTION
        capability_for_args = None
    else:
        capability = ToolCapability.HOST_ACTION

        def capability_for_args(arguments: Mapping[str, object]) -> ToolCapability:
            return (
                ToolCapability.HOST_READ
                if read_only(dict(arguments))
                else ToolCapability.HOST_ACTION
            )

    async def invoke(**arguments: object) -> str:
        result = handler(dict(arguments))
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, str):
            raise TypeError("host tool handler must return a string")
        return result

    return Tool(
        name=name,
        description=description.strip(),
        parameters=schema,
        func=invoke,
        capability=capability,
        schedule=ToolSchedule.SERIAL,
        allow_in_subagent=allow_in_subagent,
        requires_web=requires_web,
        require_confirmation=require_confirmation,
        capability_for_args=capability_for_args,
        validate_args=validate,
        available=available,
        status=status,
    )
