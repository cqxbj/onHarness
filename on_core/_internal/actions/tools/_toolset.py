"""Static primary and subagent tool rosters."""

from __future__ import annotations

from ._base import Tool
from .controlled.ask_user import ASK_USER_TOOL
from .controlled.checklist import CHECKLIST_TOOL
from .controlled.edit import EDIT_TOOL, WRITE_TOOL
from .controlled.glob import GLOB_TOOL
from .controlled.grep import GREP_TOOL
from .controlled.mcp_list import MCP_LIST_TOOL
from .controlled.memory_search import MEMORY_SEARCH_TOOL
from .controlled.memory_write import MEMORY_WRITE_TOOL
from .controlled.multi_edit import MULTI_EDIT_TOOL
from .controlled.read import READ_TOOL
from .controlled.skill import SKILL_TOOL
from .controlled.subagent import SUBAGENT_TOOL
from .controlled.tasks import TASKS_TOOL
from .controlled.web_fetch import WEB_FETCH_TOOL
from .controlled.web_search import WEB_SEARCH_TOOL
from .uncontrolled.mcp_call import MCP_CALL_TOOL
from .uncontrolled.shell import SHELL_TOOL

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
    CHECKLIST_TOOL,
    MEMORY_SEARCH_TOOL,
    MEMORY_WRITE_TOOL,
    ASK_USER_TOOL,
    SUBAGENT_TOOL,
    TASKS_TOOL,
    MCP_LIST_TOOL,
    MCP_CALL_TOOL,
)

# Tools exposed to a child subagent session (derived from Tool.allow_in_subagent).
SUBAGENT_TOOLS: tuple[Tool, ...] = tuple(
    tool for tool in PRIMARY_TOOLS if tool.allow_in_subagent
)
