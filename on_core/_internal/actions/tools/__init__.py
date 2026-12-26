"""Tool layer: tool definitions plus the static catalog that dispatches them.

Naming rule: tools are split into two packages by boundary control:
- ``controlled/``: tools implemented directly in Python whose exact boundaries
  our code enforces (session-only, local read, workspace-gated file writes,
  fixed-directory memory writes, and read-only public-web tools with ``_web/``).
- ``uncontrolled/``: tools that delegate arbitrary execution outside our
  Python code (``shell`` with ``_shell/``, and ``mcp_call``).

Within each package, a bare filename is one model-facing tool; an underscore
filename or package is machinery behind those tools (``_base.py``,
``_toolset.py``, ``controlled/_lines.py``, ``controlled/_line_endings.py``,
``controlled/_web/``, ``uncontrolled/_shell/``). Each tool file
writes its complete ``Tool`` declaration (description, schema, path rule,
modes, and implementation func) next to that implementation. Every tool
function receives model arguments plus, when needed, a keyword-only
``view: SessionToolView`` supplied by tool dispatch, and returns text or an
awaitable text result.

``_shell/`` owns local shell execution; the login-shell environment
snapshot lives in ``_internal/primitives/shell_env.py`` and the session warms it at
open.
``_web/`` owns web search (ddgs), fetch transport (httpx), and HTML extraction
(trafilatura); the web tool modules only see its normalized results.
``_toolset.py`` holds only the static ``PRIMARY_TOOLS`` / ``SUBAGENT_TOOLS``
roster; turn execution lives in ``loop/turn.py``.

This package root re-exports the layer's public surface (``Tool``,
``ToolMode``, tool lists, tool-name constants, and shared constants). Tool
functions and per-tool constants are imported from their own modules.

read / write / edit / multi_edit / shell / glob / grep / web_search /
web_fetch. ``read`` handles both files and non-recursive directory listings;
``web_search`` and ``web_fetch`` are read-only public-web tools.
Names, parameters, and output style follow OpenCode's core tool set.
"""

from ._base import MAX_OUTPUT_CHARS, SessionToolView, Tool, ToolMode, spill_file_path
from ._toolset import PRIMARY_TOOLS, SUBAGENT_TOOLS
from .controlled.ask_user import ASK_USER_TOOL, ASK_USER_TOOL_NAME
from .controlled.checklist import CHECKLIST_TOOL, CHECKLIST_TOOL_NAME
from .controlled.mcp_list import MCP_LIST_TOOL, MCP_LIST_TOOL_NAME
from .controlled.memory_search import MEMORY_SEARCH_TOOL, MEMORY_SEARCH_TOOL_NAME
from .controlled.memory_write import MEMORY_WRITE_TOOL, MEMORY_WRITE_TOOL_NAME
from .controlled.skill import SKILL_TOOL_NAME
from .controlled.subagent import SUBAGENT_TOOL, SUBAGENT_TOOL_NAME
from .controlled.tasks import TASKS_TOOL, TASKS_TOOL_NAME
from .uncontrolled.mcp_call import MCP_CALL_TOOL, MCP_CALL_TOOL_NAME
from .uncontrolled.shell import SHELL_TOOL_NAME

__all__ = [
    "ASK_USER_TOOL",
    "ASK_USER_TOOL_NAME",
    "CHECKLIST_TOOL",
    "CHECKLIST_TOOL_NAME",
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
    "TASKS_TOOL",
    "TASKS_TOOL_NAME",
    "SessionToolView",
    "Tool",
    "ToolMode",
    "spill_file_path",
]
