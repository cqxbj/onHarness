"""subagent tool: validate a delegation request and return a session request."""

from __future__ import annotations

from ..agent import DEFAULT_SUBAGENT_DESCRIPTIONS, ToolCapability
from ..constants import SUBAGENT_MAX_PARALLEL
from ._base import SessionToolView, Tool, ToolSchedule

# Owned by the tool layer; other modules import this instead of defining a copy.
SUBAGENT_TOOL_NAME = "subagent"

_SUBAGENT_NAMES = tuple(DEFAULT_SUBAGENT_DESCRIPTIONS)
_SUBAGENT_CHOICES = "; ".join(
    f"{name}: {description.rstrip('.')}"
    for name, description in DEFAULT_SUBAGENT_DESCRIPTIONS.items()
)


def _delegated_prompt(
    description: object,
    prompt: object,
    agent: object,
) -> tuple[str | None, str]:
    if not isinstance(description, str):
        raise ValueError("description must be a string")
    if not isinstance(prompt, str):
        raise ValueError("prompt must be a string")
    if agent is not None and not isinstance(agent, str):
        raise ValueError("agent must be a string")
    if not description.strip():
        raise ValueError("description must not be empty")
    if not prompt.strip():
        raise ValueError("prompt must not be empty")
    return (
        agent or None,
        f"Delegated task: {description}\n\n{prompt}",
    )


async def run_subagent(
    description: str,
    prompt: str,
    agent: str | None = None,
    *,
    view: SessionToolView,
) -> str:
    """Validate and delegate one isolated child session."""
    agent_name, task = _delegated_prompt(description, prompt, agent)
    return await view.run_subagent(agent=agent_name, prompt=task)


SUBAGENT_TOOL = Tool(
    name=SUBAGENT_TOOL_NAME,
    description=(
        "Read-only. Delegate a focused, self-contained task to an independent subagent. "
        "For independent tasks, emit multiple subagent calls in one response; "
        f"up to {SUBAGENT_MAX_PARALLEL} can run concurrently. "
        "Do not mix subagent calls with ordinary tool calls in one response. "
        f"Available agents: {_SUBAGENT_CHOICES}. "
        "The final report is returned as the tool result."
    ),
    parameters={
        "type": "object",
        "properties": {
            "description": {
                "type": "string",
                "minLength": 1,
                "description": "Short task label (3-5 words)",
            },
            "prompt": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "Complete task context and expected report; the subagent "
                    "cannot see the parent conversation"
                ),
            },
            "agent": {
                "type": "string",
                "enum": list(_SUBAGENT_NAMES),
                "default": _SUBAGENT_NAMES[0],
                "description": "Subagent profile to use",
            },
        },
        "required": ["description", "prompt"],
    },
    func=run_subagent,
    needs_view=True,
    capability=ToolCapability.DELEGATE,
    schedule=ToolSchedule.DEFERRED_BATCH,
)
