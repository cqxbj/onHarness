"""skill tool: list available skills and load one skill or bundled file."""

from __future__ import annotations

import asyncio

from ...state import skills as _skills
from ...state.constants import READ_DEFAULT_LIMIT
from ...state.types import ToolCapability
from ._base import SessionToolView, Tool

SKILL_TOOL_NAME = "skill"


def _validate_skill_args(
    name: object,
    file: object,
    offset: object,
    limit: object,
) -> None:
    if name is None and file is not None:
        raise ValueError("file requires a skill name")
    if name is not None and not isinstance(name, str):
        raise ValueError("name must be a string")
    if file is not None and not isinstance(file, str):
        raise ValueError("file must be a string")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 1:
        raise ValueError("offset must be an integer >= 1")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be an integer >= 1")


async def run_skill(
    name: str | None = None,
    file: str | None = None,
    offset: int = 1,
    limit: int = READ_DEFAULT_LIMIT,
    *,
    view: SessionToolView,
) -> str:
    """List skills or load one skill body/bundled file for the workspace."""
    _validate_skill_args(name, file, offset, limit)
    user_dir: object = (
        _skills.DEFAULT_USER_SKILLS_DIR
        if view.use_default_user_skills
        else view.user_skills_dir
    )
    if name is None:
        rendered = await asyncio.to_thread(
            _skills.render_index,
            view.workspace,
            directory=user_dir,
        )
        return rendered or "No skills available."
    return await asyncio.to_thread(
        _skills.load_skill,
        name,
        view.workspace,
        file=file,
        offset=offset,
        limit=limit,
        directory=user_dir,
    )


SKILL_TOOL = Tool(
    name=SKILL_TOOL_NAME,
    description=(
        "Read-only. List skills (omit `name`), load a skill's instructions + "
        "bounded bundled-file structure (name, omit `file`), or read one "
        "bundled file (`name` + `file` relative to its base dir; instructions "
        "and structure are not repeated). Long content is paged via "
        "`offset`/`limit`; a truncated result gives the next offset. `file` "
        "only reads text—run scripts with shell using an absolute path under "
        "the base dir."
    ),
    parameters={
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Exact skill name; omit to list.",
            },
            "file": {
                "type": "string",
                "description": (
                    "Optional bundled file path relative to skill base dir "
                    "(e.g. 'references/spec.md'); omit to load the skill "
                    "itself. Must not be absolute or leave the skill dir; "
                    "does not execute scripts."
                ),
            },
            "offset": {
                "type": "integer",
                "minimum": 1,
                "description": (
                    "With `file`: 1-based start line (default 1), or the "
                    "continuation offset. Ignored without `file`."
                ),
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "description": (
                    f"With `file`: max lines per page (default {READ_DEFAULT_LIMIT})."
                ),
            },
        },
    },
    func=run_skill,
    needs_view=True,
    capability=ToolCapability.SKILL,
    allow_in_subagent=True,
)
