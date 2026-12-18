"""Built-in session defaults: agent rosters and workspace instructions."""

from __future__ import annotations

from pathlib import Path

from ...agent import (
    AgentProfile,
    default_agent_profiles,
    default_subagent_profiles,
)
from ...constants import DEFAULT_MAX_STEPS, SUBAGENT_MAX_STEPS
from ...prompts import (
    AGENTS_FILENAME,
    EXPLORE_SUBAGENT_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
)

AGENTS_MAX_CHARS = 32_000

DEFAULT_AGENT_PROFILES: dict[str, AgentProfile] = default_agent_profiles(
    SYSTEM_PROMPT, DEFAULT_MAX_STEPS
)
DEFAULT_SUBAGENT_PROFILES: dict[str, AgentProfile] = (
    default_subagent_profiles(
        EXPLORE_SUBAGENT_SYSTEM_PROMPT, SUBAGENT_MAX_STEPS
    )
)


def load_project_instructions(workspace: Path) -> str:
    """Read the workspace AGENTS.md once; return empty text when unavailable.

    The file must resolve inside the workspace, so a symlink cannot pull in an
    outside tree. Unreadable or non-UTF-8 files are ignored rather than failing
    the session.
    """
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
    if not text.strip():
        return ""

    if len(text) > AGENTS_MAX_CHARS:
        # Bound prompt size; keep the beginning, where setup/commands live.
        return (
            text[:AGENTS_MAX_CHARS].rstrip()
            + f"\n\n... (truncated at {AGENTS_MAX_CHARS} characters)"
        )
    return text.strip()
