"""Shared leaf data contracts used across layers (pure stdlib).

Contains wire-level message TypedDicts and tool/approval enumerations so
``model``, ``actions``, ``input``, ``guards``, and ``loop`` can all depend
downward on ``state`` without cross-layer cycles.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal, NotRequired, TypedDict

# ---------------------------------------------------------------------------
# OpenAI chat-completions wire-level message shapes
# ---------------------------------------------------------------------------


class ToolCallFunction(TypedDict):
    name: str
    arguments: str


class ToolCall(TypedDict):
    id: str | None
    type: str
    function: ToolCallFunction


class SystemMessage(TypedDict):
    role: Literal["system"]
    content: str


class UserMessage(TypedDict):
    role: Literal["user"]
    content: str


class AssistantMessage(TypedDict):
    role: Literal["assistant"]
    content: str | None
    tool_calls: NotRequired[list[ToolCall]]
    reasoning_content: NotRequired[str]


class ToolMessage(TypedDict):
    role: Literal["tool"]
    tool_call_id: str | None
    content: str


ChatMessage = SystemMessage | UserMessage | AssistantMessage | ToolMessage

# ---------------------------------------------------------------------------
# Approval modes, tool capabilities, and subagent defaults
# ---------------------------------------------------------------------------


class ApprovalMode(str, Enum):
    PLAN = "plan"
    CONFIRM = "confirm"
    TRUST = "trust"


class ToolCapability(str, Enum):
    READ = "read"
    WRITE = "write"
    EXEC = "exec"


class ToolPermission(str, Enum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


DEFAULT_SUBAGENT_DESCRIPTIONS: dict[str, str] = {
    "explore": "Read-only codebase exploration, search, and analysis.",
}
