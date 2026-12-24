"""Tool layer: tool definitions plus the static catalog that dispatches them.

Naming rule: a bare filename is one model-facing tool (read.py, glob.py,
grep.py, shell.py, skill.py, todo.py, ask_user.py, subagent.py,
web_search.py, web_fetch.py, multi_edit.py); an underscore filename or package
is machinery behind those tools (_base.py, _lines.py, _line_endings.py,
_toolset.py, _shell/, _web/). The self-contained browser capability (runtime,
``browser`` tool, and Browser Use session runtime) lives in its own package
``on_core/_internal_browser_use/`` instead of this directory. Each tool file
writes its complete ``Tool`` declaration (description, schema, path rule,
schedule, and implementation func) next to that implementation. Every tool
function receives model arguments plus, when needed, a keyword-only
``view: SessionToolView`` supplied by tool dispatch, and returns text or an
awaitable text result.

``_shell/`` owns local shell execution; the login-shell environment
snapshot lives in ``_internal/primitives/shell_env.py`` and the session warms it at
open.
``_web/`` owns web search (ddgs), fetch transport (httpx), and HTML extraction
(trafilatura); the web tool modules only see its normalized results.
``_toolset.py`` holds only the static ``PRIMARY_TOOLS`` / ``SUBAGENT_TOOLS``
roster; turn execution lives in ``session/turn.py``.

This package root re-exports the layer's public surface (Tool, ToolSchedule,
tool lists, the tool-name
constants, and shared constants). Tool functions and per-tool constants are
imported from their own modules.

read / write / edit / multi_edit / shell / glob / grep / web_search /
web_fetch. ``read`` handles both files and non-recursive directory listings;
``web_search`` and ``web_fetch`` are read-only public-web tools.
Names, parameters, and output style follow OpenCode's core tool set.
"""

from ._base import MAX_OUTPUT_CHARS, SessionToolView, Tool, ToolSchedule, spill_file_path
from ._toolset import PRIMARY_TOOLS, SUBAGENT_TOOLS
from .ask_user import ASK_USER_TOOL, ASK_USER_TOOL_NAME
from .mcp_call import MCP_CALL_TOOL, MCP_CALL_TOOL_NAME
from .mcp_list import MCP_LIST_TOOL, MCP_LIST_TOOL_NAME
from .memory_search import MEMORY_SEARCH_TOOL, MEMORY_SEARCH_TOOL_NAME
from .memory_write import MEMORY_WRITE_TOOL, MEMORY_WRITE_TOOL_NAME
from .shell import SHELL_TOOL_NAME
from .skill import SKILL_TOOL_NAME
from .subagent import SUBAGENT_TOOL, SUBAGENT_TOOL_NAME
from .todo import TODO_TOOL, TODO_TOOL_NAME

__all__ = [
    "ASK_USER_TOOL",
    "ASK_USER_TOOL_NAME",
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
    "TODO_TOOL",
    "TODO_TOOL_NAME",
    "SessionToolView",
    "Tool",
    "ToolSchedule",
    "spill_file_path",
]
