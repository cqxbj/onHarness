"""Run an isolated child session for one delegated subagent call."""

from __future__ import annotations

import asyncio

from ...callbacks import silent_ui
from ...constants import SUBAGENT_TIMEOUT_S
from ..contracts import SubagentParent
from ..persistence import new_session_archive


async def run_subagent_session(
    parent: SubagentParent,
    *,
    agent: str | None,
    prompt: str,
) -> str:
    """Run a child with a wall-clock cap and roll its usage into the parent."""
    profiles = parent.subagent_profiles
    if not profiles:
        raise ValueError("subagent runner is not available; cannot delegate")
    name = agent or next(iter(profiles))
    if name not in profiles:
        available = ", ".join(profiles)
        raise ValueError(f"unknown subagent '{name}'; available: {available}")

    child = parent.spawn_child(
        new_session_archive(parent.workspace, agent=name)
    )
    child.set_reasoning_effort(parent.reasoning_effort)
    child.set_web_search_enabled(parent.web_search_enabled)
    child.bind_ui_bridge(silent_ui())
    try:
        await child.open()
        # A hung child must not block the parent turn indefinitely.
        return await asyncio.wait_for(
            child.run_prompt(prompt), timeout=SUBAGENT_TIMEOUT_S
        )
    except asyncio.TimeoutError:
        partial = child.latest_assistant_text()
        if partial:
            return (
                f"Error: subagent '{name}' timed out after "
                f"{SUBAGENT_TIMEOUT_S}s and was cancelled. "
                f"Partial findings before timeout:\n\n{partial}"
            )
        return (
            f"Error: subagent '{name}' timed out after "
            f"{SUBAGENT_TIMEOUT_S}s and was cancelled. "
            "Try a narrower task or split it up."
        )
    finally:
        parent.add_cache_usage(*child.cache_usage_totals())
        # Child close owns temporary-output cleanup and never closes the shared
        # LLM client, even when opening or running the child fails.
        await child.close()
