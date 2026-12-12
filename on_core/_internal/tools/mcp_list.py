"""mcp_list tool: discover connected MCP servers, tools, and input schemas."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..agent import ToolCapability
from ._base import Tool, ToolSchedule

if TYPE_CHECKING:
    from ..mcp import McpManager

MCP_LIST_TOOL_NAME = "mcp_list"


def list_mcp_tools(
    server: str | None = None,
    tool: str | None = None,
    query: str | None = None,
    mcp_manager: McpManager | None = None,
) -> str:
    """List connected MCP tools and return their JSON input schemas on demand."""
    if mcp_manager is None:
        return "No MCP servers configured."
    if server is not None and not isinstance(server, str):
        return "Error: mcp_list.server must be a string"
    if tool is not None and not isinstance(tool, str):
        return "Error: mcp_list.tool must be a string"
    if query is not None and not isinstance(query, str):
        return "Error: mcp_list.query must be a string"
    return mcp_manager.list_tools(
        server=server.strip() if server and server.strip() else None,
        tool=tool.strip() if tool and tool.strip() else None,
        query=query.strip() if query and query.strip() else None,
    )


MCP_LIST_TOOL = Tool(
    name=MCP_LIST_TOOL_NAME,
    description=(
        "List connected MCP servers and inspect available tools and their "
        "input JSON schemas. Call this before mcp_call to get exact server "
        "and tool names and required arguments."
    ),
    parameters={
        "type": "object",
        "properties": {
            "server": {
                "type": "string",
                "description": "Optional MCP server name to inspect.",
            },
            "tool": {
                "type": "string",
                "description": "Optional exact tool name to inspect.",
            },
            "query": {
                "type": "string",
                "description": "Optional keyword to filter tools by name or description.",
            },
        },
    },
    func=list_mcp_tools,
    # Plan mode forbids MCP entirely.
    capability=ToolCapability.MCP_READ,
    inject=("mcp_manager",),
    schedule=ToolSchedule.SERIAL,
)
