"""Render the environment and policy block injected before model requests."""

from __future__ import annotations

import platform
from pathlib import Path

from ...agent import AgentProfile
from ...context import Context, format_context_capacity
from ...tools import TodoItem


def render_agent_status(
    *,
    workspace: Path,
    agent: AgentProfile,
    web_search_enabled: bool,
    todos: tuple[TodoItem, ...],
    context: Context,
) -> str:
    """Return one per-turn snapshot of session environment and state."""
    lines = [
        f"cwd: {workspace}",
        f"os: {platform.system()}",
        f"approval_mode: {agent.approval.value}",
        f"web_search: {'on' if web_search_enabled else 'off'}",
    ]
    if agent.description:
        lines.append(f"description: {agent.description}")
    if todos:
        completed = sum(1 for item in todos if item.status == "completed")
        lines.append(f"todos ({completed}/{len(todos)} completed):")
        lines.extend(
            f"{index}. [{item.status}] {item.content}"
            for index, item in enumerate(todos, start=1)
        )
    # Capture capacity once so the stored status remains fixed for this turn.
    lines.append(format_context_capacity(context))
    return "\n".join(lines)
