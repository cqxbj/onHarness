"""Run an isolated child session for one delegated subagent call."""

from __future__ import annotations

import asyncio

from ..state.constants import SUBAGENT_TIMEOUT_S
from .session_bridge import silent_bridge
from .session_models import new_session_archive

_LABEL_LIMIT = 80


def _short_label(description: str, prompt: str, fallback: str = "subagent") -> str:
    lines = (description.strip() or prompt.strip()).splitlines()
    single = " ".join((lines[0] if lines else fallback).split())
    return single if len(single) <= _LABEL_LIMIT else single[: _LABEL_LIMIT - 1] + "…"


def _prepare_child(parent, name: str):
    """Synchronously spawn and snapshot an isolated child session."""
    child = parent.spawn_child(new_session_archive(parent.workspace, agent=name))
    child.set_reasoning_effort(parent.reasoning_effort)
    child.set_web_search_enabled(parent.web_search_enabled)
    child.bind_bridge(silent_bridge(child.session_id))
    return child


async def _run_child(
    parent,
    child,
    *,
    name: str,
    prompt: str,
    raise_on_timeout: bool,
) -> str:
    try:
        await child.start()
        # A hung child must not block the parent turn or leak a task indefinitely.
        return await asyncio.wait_for(child.run_prompt(prompt), timeout=SUBAGENT_TIMEOUT_S)
    except TimeoutError as exc:
        partial = child.latest_assistant_text()
        if partial:
            message = (
                f"Error: subagent '{name}' timed out after "
                f"{SUBAGENT_TIMEOUT_S}s and was cancelled. "
                f"Partial findings before timeout:\n\n{partial}"
            )
        else:
            message = (
                f"Error: subagent '{name}' timed out after "
                f"{SUBAGENT_TIMEOUT_S}s and was cancelled. "
                "Try a narrower task or split it up."
            )
        if raise_on_timeout:
            raise TimeoutError(message) from exc
        return message
    finally:
        parent.add_cache_usage(*child.cache_usage_totals())
        # Child close owns temporary-output cleanup and never closes the shared
        # LLM client, even when opening or running the child fails.
        await child.close()


async def run_subagent_session(
    parent,
    *,
    agent: str | None,
    prompt: str,
    description: str = "",
    background: bool = False,
) -> str:
    """Run a child inline (default) or detach it as a session background task."""
    profiles = parent.subagent_profiles
    if not profiles:
        raise ValueError("subagent runner is not available; cannot delegate")
    name = agent or next(iter(profiles))
    if name not in profiles:
        available = ", ".join(profiles)
        raise ValueError(f"unknown subagent '{name}'; available: {available}")

    if not background:
        child = _prepare_child(parent, name)
        return await _run_child(
            parent,
            child,
            name=name,
            prompt=prompt,
            raise_on_timeout=False,
        )

    registry = parent.tasks
    if registry is None:
        raise ValueError("background tasks are not available in this session")
    if not registry.can_start():
        raise RuntimeError(
            f"background task limit reached ({registry.max_running} running); "
            "wait for a task to finish or cancel one with manage_tasks(id=..., cancel=true)"
        )
    label = _short_label(description, prompt)
    child = _prepare_child(parent, name)

    async def _runner() -> str:
        return await _run_child(
            parent,
            child,
            name=name,
            prompt=prompt,
            raise_on_timeout=True,
        )

    try:
        task = registry.start(
            kind="subagent",
            label=label,
            runner=_runner,
            cleanup=child.close,
        )
    except BaseException:
        await child.close()
        raise
    return (
        f"Started background task {task.id} (subagent/{name}): {label}\n"
        f'It will report automatically when finished; use manage_tasks(id="{task.id}") '
        f'to check or manage_tasks(id="{task.id}", cancel=true) to cancel.'
    )
