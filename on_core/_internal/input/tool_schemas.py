"""Model-facing tool schemas derived directly from ``actions/tools``.

Each tool keeps its schema and execution handler together in
``actions/tools/*.py``. This module sits one layer above ``actions/`` and
projects those tool definitions into the static OpenAI-compatible ``tools``
payload sent to the model, keeping schemas stable across a session so the
provider's prompt-cache prefix stays intact.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from ..actions.tools import PRIMARY_TOOLS, SUBAGENT_TOOLS, Tool
from .messages import estimate_tokens


def build_tool_schemas(
    tools: Sequence[Tool] | Mapping[str, Tool],
) -> list[dict[str, object]]:
    """Convert a sequence or mapping of ``Tool`` objects to OpenAI schemas."""
    items = tools.values() if isinstance(tools, Mapping) else tools
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for tool in items
    ]


def estimate_tool_schema_tokens(
    schemas: Sequence[Mapping[str, object]],
) -> int:
    """Rough token footprint of static tool schemas for fallback estimation."""
    if not schemas:
        return 0
    payload = json.dumps(list(schemas), ensure_ascii=False, separators=(",", ":"))
    return estimate_tokens(payload)


PRIMARY_TOOL_SCHEMAS: tuple[dict[str, object], ...] = tuple(
    build_tool_schemas(PRIMARY_TOOLS)
)
SUBAGENT_TOOL_SCHEMAS: tuple[dict[str, object], ...] = tuple(
    build_tool_schemas(SUBAGENT_TOOLS)
)

PRIMARY_TOOL_SCHEMA_TOKENS: int = estimate_tool_schema_tokens(PRIMARY_TOOL_SCHEMAS)
SUBAGENT_TOOL_SCHEMA_TOKENS: int = estimate_tool_schema_tokens(SUBAGENT_TOOL_SCHEMAS)
