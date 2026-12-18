"""mcp_list tool: discover connected MCP servers, tools, and input schemas."""

from __future__ import annotations

from ..agent import ToolCapability
from ._base import SessionToolView, Tool, ToolSchedule

MCP_LIST_TOOL_NAME = "mcp_list"


def _clean(value: str | None) -> str | None:
    return value.strip() if value and value.strip() else None


def list_mcp_tools(
    server: str | None = None,
    tool: str | None = None,
    query: str | None = None,
    *,
    view: SessionToolView,
) -> str:
    """List connected MCP servers and tools through the bound manager."""
    mcp_manager = view.mcp_manager
    if mcp_manager is None:
        return "No MCP servers configured."
    if server is not None and not isinstance(server, str):
        return "Error: mcp_list.server must be a string"
    if tool is not None and not isinstance(tool, str):
        return "Error: mcp_list.tool must be a string"
    if query is not None and not isinstance(query, str):
        return "Error: mcp_list.query must be a string"
    return mcp_manager.list_tools(
        server=_clean(server),
        tool=_clean(tool),
        query=_clean(query),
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
    needs_view=True,
    capability=ToolCapability.MCP_READ,
    schedule=ToolSchedule.SERIAL,
)
