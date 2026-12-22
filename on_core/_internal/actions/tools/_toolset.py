"""Static primary and subagent tool rosters."""

from __future__ import annotations

from ._base import Tool
from .ask_user import ASK_USER_TOOL
from .edit import EDIT_TOOL, WRITE_TOOL
from .glob import GLOB_TOOL
from .grep import GREP_TOOL
from .mcp_call import MCP_CALL_TOOL
from .mcp_list import MCP_LIST_TOOL
from .memory_search import MEMORY_SEARCH_TOOL
from .memory_write import MEMORY_WRITE_TOOL
from .multi_edit import MULTI_EDIT_TOOL
from .read import READ_TOOL
from .shell import SHELL_TOOL
from .skill import SKILL_TOOL
from .subagent import SUBAGENT_TOOL
from .todo import TODO_TOOL
from .web_fetch import WEB_FETCH_TOOL
from .web_search import WEB_SEARCH_TOOL

PRIMARY_TOOLS: tuple[Tool, ...] = (
    READ_TOOL,
    GLOB_TOOL,
    GREP_TOOL,
    WEB_SEARCH_TOOL,
    WEB_FETCH_TOOL,
    EDIT_TOOL,
    MULTI_EDIT_TOOL,
    WRITE_TOOL,
    SHELL_TOOL,
    SKILL_TOOL,
    TODO_TOOL,
    MEMORY_SEARCH_TOOL,
    MEMORY_WRITE_TOOL,
    ASK_USER_TOOL,
    SUBAGENT_TOOL,
    MCP_LIST_TOOL,
    MCP_CALL_TOOL,
)

# Tools exposed to a child subagent session (derived from Tool.allow_in_subagent).
SUBAGENT_TOOLS: tuple[Tool, ...] = tuple(
    tool for tool in PRIMARY_TOOLS if tool.allow_in_subagent
)
