"""subagent tool: validate a delegation request and return a session request."""

from __future__ import annotations

from ....state.types import DEFAULT_SUBAGENT_DESCRIPTIONS, ToolCapability
from .._base import SessionToolView, Tool, ToolMode

# Owned by the tool layer; other modules import this instead of defining a copy.
SUBAGENT_TOOL_NAME = "subagent"
_SUBAGENT_MODES = (ToolMode.PARALLEL, ToolMode.BACKGROUND)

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
    mode: str = ToolMode.PARALLEL.value,
    *,
    view: SessionToolView,
) -> str:
    """Validate and delegate one isolated child session (parallel or background)."""
    agent_name, task = _delegated_prompt(description, prompt, agent)
    if not isinstance(mode, str) or mode not in _SUBAGENT_MODES:
        choices = ", ".join(item.value for item in _SUBAGENT_MODES)
        raise ValueError(f"mode must be one of: {choices}")
    return await view.run_subagent(
        agent=agent_name,
        description=description.strip(),
        prompt=task,
        background=(mode == ToolMode.BACKGROUND),
    )


SUBAGENT_TOOL = Tool(
    name=SUBAGENT_TOOL_NAME,
    description=(
        "Delegate broad, self-contained read-only exploration (use "
        f"read/glob/grep for targeted lookups). Agents: {_SUBAGENT_CHOICES}."
    ),
    parameters={
        "type": "object",
        "properties": {
            "description": {
                "type": "string",
                "minLength": 1,
                "description": "Short label (3-5 words).",
            },
            "prompt": {
                "type": "string",
                "minLength": 1,
                "description": "Self-contained context and expected report.",
            },
            "agent": {
                "type": "string",
                "enum": list(_SUBAGENT_NAMES),
                "default": _SUBAGENT_NAMES[0],
            },
            "mode": {
                "type": "string",
                "enum": [item.value for item in _SUBAGENT_MODES],
                "default": ToolMode.PARALLEL.value,
                "description": (
                    "'parallel' (default, wait) or 'background' (task id; auto-reports)."
                ),
            },
        },
        "required": ["description", "prompt"],
    },
    func=run_subagent,
    needs_view=True,
    capability=ToolCapability.READ,
    modes=_SUBAGENT_MODES,
)
