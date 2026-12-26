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
        "Read-only. Use for broad, self-contained read-only exploration that "
        "would clutter this context (use read/glob/grep directly for targeted "
        f"lookups). Agents: {_SUBAGENT_CHOICES}. Choose `mode`: 'parallel' "
        "(default — runs with adjacent parallel calls and waits for the report) "
        "or 'background' (returns a task id immediately; report returns "
        "automatically when finished, or check/cancel via `tasks`)."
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
                    "Full context and expected report; the subagent cannot see "
                    "this conversation"
                ),
            },
            "agent": {
                "type": "string",
                "enum": list(_SUBAGENT_NAMES),
                "default": _SUBAGENT_NAMES[0],
                "description": "Subagent profile to use",
            },
            "mode": {
                "type": "string",
                "enum": [item.value for item in _SUBAGENT_MODES],
                "default": ToolMode.PARALLEL.value,
                "description": (
                    "Execution mode: 'parallel' (default, wait with batch) or "
                    "'background' (non-blocking task, auto-reports on finish; "
                    "check/cancel via `tasks`)."
                ),
            },
        },
        "required": ["description", "prompt"],
    },
    func=run_subagent,
    needs_view=True,
    controlled=True,
    capability=ToolCapability.READ,
    modes=_SUBAGENT_MODES,
)
