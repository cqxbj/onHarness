"""memory_search tool: read-only lookup of visible long-term memories."""

from __future__ import annotations

from ....state import memory as _memory
from ....state.constants import MEMORY_SEARCH_MAX_RESULTS
from ....state.memory import format_memory_entry
from ....state.types import ToolCapability
from .._base import SessionToolView, Tool, ToolMode

MEMORY_SEARCH_TOOL_NAME = "memory_search"


async def memory_search(
    query: str | None = None,
    scope: str | None = None,
    *,
    view: SessionToolView,
) -> str:
    """Search or list memories visible to this session."""
    memory_dir = view.memory_dir
    if memory_dir is None:
        return "Error: memory is not available in this session."
    if query is not None and not isinstance(query, str):
        raise ValueError("query must be a string")
    if scope is not None and not isinstance(scope, str):
        raise ValueError("scope must be 'user' or 'project'")
    cleaned = (query or "").strip()
    entries = _memory.search(memory_dir, cleaned, project=view.workspace, scope=scope)
    if not entries:
        if cleaned:
            return f"No memories found matching {cleaned!r}."
        return "No memories stored yet."
    if cleaned:
        header = f"Memories matching {cleaned!r} (up to {MEMORY_SEARCH_MAX_RESULTS} results):"
    else:
        header = (
            "Memories (pinned and recently updated first, "
            f"up to {MEMORY_SEARCH_MAX_RESULTS} results):"
        )
    return "\n".join(
        [
            header,
            *(format_memory_entry(entry, bullet=True) for entry in entries),
        ]
    )


MEMORY_SEARCH_TOOL = Tool(
    name=MEMORY_SEARCH_TOOL_NAME,
    description=(
        "Search live memories (startup block is a snapshot); omit `query` to "
        "list recent/pinned. Call before update/delete to get `id`."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Case-insensitive text filter.",
            },
            "scope": {
                "type": "string",
                "enum": ["user", "project"],
                "description": "Optional scope filter.",
            },
        },
    },
    func=memory_search,
    needs_view=True,
    capability=ToolCapability.READ,
    modes=(ToolMode.PARALLEL,),
)
