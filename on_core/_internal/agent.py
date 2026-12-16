"""Agent profile: approval modes, tool capabilities, profile data, and roster factories.

This module is a dependency-free leaf: it imports nothing from prompts or
config. Callers inject the prompt text and step limit into the factories.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ApprovalMode(str, Enum):
    AUTO = "auto"
    CONFIRM = "confirm"
    PLAN = "plan"


class ToolCapability(str, Enum):
    READ_FS = "read_fs"
    WRITE_FS = "write_fs"
    EXEC_SHELL = "exec_shell"
    SKILL = "skill"
    DELEGATE = "delegate"
    WEB = "web"
    ASK_USER = "ask_user"
    MCP_READ = "mcp_read"
    MCP_CALL = "mcp_call"


class ToolPermission(str, Enum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


@dataclass(frozen=True)
class AgentProfile:
    """One agent: its prompt template, limits, and approval mode.

    ``prompt_template`` is the initial text only; the session composes the
    final prompt (filling in skills) and stores it in the context. Frozen:
    changing a field means building a new profile, never editing a shared one.
    """

    prompt_template: str
    max_steps: int
    approval: ApprovalMode = ApprovalMode.CONFIRM
    description: str = ""


def default_agent_profiles(
    prompt_template: str,
    max_steps: int,
) -> dict[str, AgentProfile]:
    """Build the built-in auto/confirm/plan roster from caller-supplied inputs."""
    return {
        "auto": AgentProfile(
            prompt_template=prompt_template,
            max_steps=max_steps,
            approval=ApprovalMode.AUTO,
            description=(
                "Shell commands (except deny/confirm rules), MCP calls, and "
                "outside-workspace targets run automatically."
            ),
        ),
        "confirm": AgentProfile(
            prompt_template=prompt_template,
            max_steps=max_steps,
            approval=ApprovalMode.CONFIRM,
            description=(
                "In-workspace tools run; shell commands, MCP calls, and "
                "outside-workspace targets require confirmation."
            ),
        ),
        "plan": AgentProfile(
            prompt_template=prompt_template,
            max_steps=max_steps,
            approval=ApprovalMode.PLAN,
            description="Read-only tools run; outside-workspace targets ask.",
        ),
    }


def default_subagent_profiles(
    prompt_template: str,
    max_steps: int,
) -> dict[str, AgentProfile]:
    """Build the built-in subagent roster from caller-supplied inputs."""
    return {
        "explore": AgentProfile(
            prompt_template=prompt_template,
            max_steps=max_steps,
            approval=ApprovalMode.PLAN,
            description="Read-only codebase exploration, search, and analysis.",
        ),
    }
