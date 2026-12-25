"""Agent profiles, built-in rosters, and workspace instruction loading."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..state.constants import DEFAULT_MAX_STEPS, SUBAGENT_MAX_STEPS
from ..state.types import DEFAULT_SUBAGENT_DESCRIPTIONS, ApprovalMode
from .prompt import (
    AGENTS_FILENAME,
    EXPLORE_SUBAGENT_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
)


@dataclass(frozen=True)
class AgentProfile:
    """One agent: its prompt template, limits, and approval mode.

    ``prompt_template`` is the initial text only; the session composes the
    final prompt (filling in skills) and stores it in ``Messages``. Frozen:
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
                "Autonomous implementation: permitted tools, shell commands, "
                "and external actions run automatically unless configured "
                "ask/deny shell rules apply."
            ),
        ),
        "confirm": AgentProfile(
            prompt_template=prompt_template,
            max_steps=max_steps,
            approval=ApprovalMode.CONFIRM,
            description=(
                "Implementation with confirmation: read-only tools, "
                "in-workspace file edits, and temp/cache files run "
                "automatically; shell commands and external actions ask "
                "before running (session allows and pre-approved external "
                "calls can skip later asks)."
            ),
        ),
        "plan": AgentProfile(
            prompt_template=prompt_template,
            max_steps=max_steps,
            approval=ApprovalMode.PLAN,
            description=(
                "Read-only exploration and planning: write/edit/multi_edit, "
                "shell, and MCP tools are unavailable; outside-workspace reads may ask."
            ),
        ),
    }


def default_subagent_profiles(
    prompt_template: str,
    max_steps: int,
) -> dict[str, AgentProfile]:
    """Build the built-in subagent roster from caller-supplied inputs."""
    return {
        name: AgentProfile(
            prompt_template=prompt_template,
            max_steps=max_steps,
            approval=ApprovalMode.PLAN,
            description=description,
        )
        for name, description in DEFAULT_SUBAGENT_DESCRIPTIONS.items()
    }


AGENTS_MAX_CHARS = 32_000

DEFAULT_AGENT_PROFILES: dict[str, AgentProfile] = default_agent_profiles(
    SYSTEM_PROMPT, DEFAULT_MAX_STEPS
)
DEFAULT_SUBAGENT_PROFILES: dict[str, AgentProfile] = default_subagent_profiles(
    EXPLORE_SUBAGENT_SYSTEM_PROMPT, SUBAGENT_MAX_STEPS
)


def load_project_instructions(workspace: Path) -> str:
    """Read ``AGENTS.md`` inside the workspace, bounded and failure-safe."""
    root = Path(workspace).expanduser().resolve()
    try:
        path = (root / AGENTS_FILENAME).resolve()
    except OSError:
        return ""
    if not path.is_relative_to(root) or not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""
    text = text.strip()
    if len(text) > AGENTS_MAX_CHARS:
        return (
            text[:AGENTS_MAX_CHARS].rstrip()
            + f"\n\n... (truncated at {AGENTS_MAX_CHARS} characters)"
        )
    return text
