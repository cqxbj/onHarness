"""mcp_call tool: invoke a tool on a connected external MCP server."""

from __future__ import annotations

from ....state.types import ToolCapability
from .._base import SessionToolView, Tool, ToolMode

MCP_CALL_TOOL_NAME = "mcp_call"
_MCP_CALL_MODES = (ToolMode.SERIAL, ToolMode.PARALLEL)


async def call_mcp_tool(
    server: str,
    tool: str,
    arguments: dict[str, object] | None = None,
    mode: str = ToolMode.SERIAL.value,
    *,
    view: SessionToolView,
) -> str:
    """Invoke one MCP tool through the bound manager."""
    if not isinstance(mode, str) or mode not in _MCP_CALL_MODES:
        choices = ", ".join(item.value for item in _MCP_CALL_MODES)
        raise ValueError(f"mode must be one of: {choices}")
    mcp_manager = view.mcp_manager
    if mcp_manager is None:
        return "Error: no MCP servers configured."
    if not isinstance(server, str) or not server.strip():
        return "Error: mcp_call.server must be a non-empty string"
    if not isinstance(tool, str) or not tool.strip():
        return "Error: mcp_call.tool must be a non-empty string"
    if arguments is not None and not isinstance(arguments, dict):
        return "Error: mcp_call.arguments must be a JSON object"
    return await mcp_manager.call_tool(server.strip(), tool.strip(), arguments or {})


MCP_CALL_TOOL = Tool(
    name=MCP_CALL_TOOL_NAME,
    description=(
        "Invoke a tool on an enabled external MCP server (runs automatically "
        "in confirm/trust modes; denied in plan mode). Call mcp_list first for "
        "exact server/tool names and schema. Choose `mode`: 'serial' (default) "
        "or 'parallel' (only for independent calls that can run concurrently "
        "with other parallel calls in the same reply)."
    ),
    parameters={
        "type": "object",
        "properties": {
            "server": {
                "type": "string",
                "minLength": 1,
                "description": "Connected MCP server name.",
            },
            "tool": {
                "type": "string",
                "minLength": 1,
                "description": "Tool name on that MCP server.",
            },
            "arguments": {
                "type": "object",
                "description": "JSON object of tool arguments matching its schema.",
            },
            "mode": {
                "type": "string",
                "enum": [item.value for item in _MCP_CALL_MODES],
                "default": ToolMode.SERIAL.value,
                "description": (
                    "Execution mode: 'serial' (default) or 'parallel' "
                    "(independent/read-like calls in the same reply)."
                ),
            },
        },
        "required": ["server", "tool"],
    },
    func=call_mcp_tool,
    needs_view=True,
    capability=ToolCapability.EXEC,
    modes=_MCP_CALL_MODES,
)
