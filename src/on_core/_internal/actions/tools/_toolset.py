"""Static primary and subagent tool rosters."""

from __future__ import annotations

from ._base import Tool
from .agent.ask_user import ASK_USER_TOOL
from .agent.checklist import CHECKLIST_TOOL
from .agent.manage_tasks import MANAGE_TASKS_TOOL
from .agent.subagent import SUBAGENT_TOOL
from .context.memory_search import MEMORY_SEARCH_TOOL
from .context.memory_write import MEMORY_WRITE_TOOL
from .context.skill import SKILL_TOOL
from .files.edit import EDIT_TOOL, WRITE_TOOL
from .files.glob import GLOB_TOOL
from .files.grep import GREP_TOOL
from .files.read import READ_TOOL
from .mcp.mcp_call import MCP_CALL_TOOL
from .mcp.mcp_list import MCP_LIST_TOOL
from .shell.shell import SHELL_TOOL
from .web.web_fetch import WEB_FETCH_TOOL
from .web.web_search import WEB_SEARCH_TOOL

PRIMARY_TOOLS: tuple[Tool, ...] = (
    # files/
    READ_TOOL,
    GLOB_TOOL,
    GREP_TOOL,
    EDIT_TOOL,
    WRITE_TOOL,
    # web/
    WEB_SEARCH_TOOL,
    WEB_FETCH_TOOL,
    # shell/
    SHELL_TOOL,
    # mcp/
    MCP_LIST_TOOL,
    MCP_CALL_TOOL,
    # context/
    SKILL_TOOL,
    MEMORY_SEARCH_TOOL,
    MEMORY_WRITE_TOOL,
    # agent/
    ASK_USER_TOOL,
    CHECKLIST_TOOL,
    SUBAGENT_TOOL,
    MANAGE_TASKS_TOOL,
)

# Tools exposed to a child subagent session (derived from Tool.allow_in_subagent).
SUBAGENT_TOOLS: tuple[Tool, ...] = tuple(
    tool for tool in PRIMARY_TOOLS if tool.allow_in_subagent
)
