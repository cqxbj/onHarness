"""Tool layer: tool definitions grouped by purpose plus the static roster.

Tools are organized into six domain packages:
- ``files/``: project file access (``read``, ``glob``, ``grep``, ``edit``,
  ``write``, plus ``_lines.py`` and ``_line_endings.py``).
- ``web/``: read-only public web tools (``web_search``, ``web_fetch``, plus
  ``_search.py``, ``_fetch.py``, and ``_extract.py``).
- ``shell/``: local shell execution (``shell`` and ``_executor.py``; ``EXEC``).
- ``mcp/``: external MCP meta-tools (``mcp_list`` ``READ``, ``mcp_call`` ``EXEC``).
- ``context/``: cross-session assets (``skill``, ``memory_search``,
  ``memory_write``).
- ``agent/``: session collaboration and orchestration (``ask_user``,
  ``checklist``, ``subagent``, ``manage_tasks``).

Within each package, a bare filename is a model-facing tool and an underscore
filename is shared machinery behind it. Permission level is driven solely by
``Tool.capability`` (``READ`` / ``WRITE`` / ``EXEC``; ``EXEC`` pinned to
``{"shell", "mcp_call"}`` by ``tests/test_architecture.py``).
"""

from ._base import MAX_OUTPUT_CHARS, SessionToolView, Tool, ToolMode, spill_file_path
from ._toolset import PRIMARY_TOOLS, SUBAGENT_TOOLS
from .agent.ask_user import ASK_USER_TOOL, ASK_USER_TOOL_NAME
from .agent.checklist import CHECKLIST_TOOL, CHECKLIST_TOOL_NAME
from .agent.manage_tasks import MANAGE_TASKS_TOOL, MANAGE_TASKS_TOOL_NAME
from .agent.subagent import SUBAGENT_TOOL, SUBAGENT_TOOL_NAME
from .context.memory_search import MEMORY_SEARCH_TOOL, MEMORY_SEARCH_TOOL_NAME
from .context.memory_write import MEMORY_WRITE_TOOL, MEMORY_WRITE_TOOL_NAME
from .context.skill import SKILL_TOOL_NAME
from .mcp.mcp_call import MCP_CALL_TOOL, MCP_CALL_TOOL_NAME
from .mcp.mcp_list import MCP_LIST_TOOL, MCP_LIST_TOOL_NAME
from .shell.shell import SHELL_TOOL_NAME

__all__ = [
    "ASK_USER_TOOL",
    "ASK_USER_TOOL_NAME",
    "CHECKLIST_TOOL",
    "CHECKLIST_TOOL_NAME",
    "MANAGE_TASKS_TOOL",
    "MANAGE_TASKS_TOOL_NAME",
    "MAX_OUTPUT_CHARS",
    "MCP_CALL_TOOL",
    "MCP_CALL_TOOL_NAME",
    "MCP_LIST_TOOL",
    "MCP_LIST_TOOL_NAME",
    "MEMORY_SEARCH_TOOL",
    "MEMORY_SEARCH_TOOL_NAME",
    "MEMORY_WRITE_TOOL",
    "MEMORY_WRITE_TOOL_NAME",
    "PRIMARY_TOOLS",
    "SHELL_TOOL_NAME",
    "SKILL_TOOL_NAME",
    "SUBAGENT_TOOL",
    "SUBAGENT_TOOL_NAME",
    "SUBAGENT_TOOLS",
    "SessionToolView",
    "Tool",
    "ToolMode",
    "spill_file_path",
]
