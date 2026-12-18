"""mcp_call tool: invoke a tool on a connected external MCP server."""

from __future__ import annotations

from ..agent import ToolCapability
from ._base import SessionToolView, Tool, ToolSchedule

MCP_CALL_TOOL_NAME = "mcp_call"


async def call_mcp_tool(
    server: str,
    tool: str,
    arguments: dict[str, object] | None = None,
    *,
    view: SessionToolView,
) -> str:
    """Invoke one MCP tool through the bound manager."""
    mcp_manager = view.mcp_manager
    if mcp_manager is None:
        return "Error: no MCP servers configured."
    if not isinstance(server, str) or not server.strip():
        return "Error: mcp_call.server must be a non-empty string"
    if not isinstance(tool, str) or not tool.strip():
        return "Error: mcp_call.tool must be a non-empty string"
    if arguments is not None and not isinstance(arguments, dict):
        return "Error: mcp_call.arguments must be a JSON object"
    return await mcp_manager.call_tool(
        server.strip(), tool.strip(), arguments or {}
    )


MCP_CALL_TOOL = Tool(
    name=MCP_CALL_TOOL_NAME,
    description=(
        "Invoke a tool on a connected external MCP server. Call mcp_list first "
        "to confirm the exact server name, tool name, and argument schema."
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
        },
        "required": ["server", "tool"],
    },
    func=call_mcp_tool,
    needs_view=True,
    capability=ToolCapability.MCP_CALL,
    schedule=ToolSchedule.SERIAL,
)
