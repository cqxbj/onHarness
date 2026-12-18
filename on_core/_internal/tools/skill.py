"""skill tool: list available skills and load one skill or bundled file."""

from __future__ import annotations

import asyncio

from ..agent import ToolCapability
from ..constants import READ_DEFAULT_LIMIT
from ..skills import discover_prompt_skills, load_skill, render_skill_index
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
    if name is None:
        skills = await asyncio.to_thread(
            discover_prompt_skills, view.workspace
        )
        return render_skill_index(skills) if skills else "No skills available."
    return await asyncio.to_thread(
        load_skill,
        name,
        view.workspace,
        file=file,
        offset=offset,
        limit=limit,
    )


SKILL_TOOL = Tool(
    name=SKILL_TOOL_NAME,
    description=(
        "Read-only. List available skills, load a skill's instructions and "
        "bundled-file structure, or read one bundled file. Call with no "
        "arguments (no `name`) to list currently available skills with their "
        "scope and description. Omit `file` to load the skill: returns its "
        "scope, base directory, a bounded structure listing of bundled "
        "files, and the first page of the SKILL.md instructions. Set "
        "`file` to a path relative to the skill's base directory to read "
        "that one file instead; the instructions and structure are not "
        "returned again. Long content is returned in pages; a truncated "
        "result ends with the offset to use next, and `offset`/`limit` "
        "control paging. `file` only reads text; to execute a bundled "
        "script, use the shell tool with an absolute path under the base "
        "directory."
    ),
    parameters={
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": (
                    "Exact skill name to load. Omit to list available skills."
                ),
            },
            "file": {
                "type": "string",
                "description": (
                    "Optional. Omit to load the skill itself (structure + "
                    "instructions). Set to a path relative to the skill base "
                    "directory, e.g. 'references/spec.md', to read that one "
                    "bundled file instead. The body and structure are not "
                    "repeated in file mode. Must not be absolute or leave the "
                    "skill directory. Reading does not execute scripts. Use "
                    "`offset` and `limit` to page through a long file."
                ),
            },
            "offset": {
                "type": "integer",
                "minimum": 1,
                "description": (
                    "With `file`: 1-based line to start from (default 1). "
                    "Use the value from a truncated result's continuation "
                    "notice. Ignored when `file` is omitted."
                ),
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "description": (
                    "With `file`: maximum lines per page "
                    f"(default {READ_DEFAULT_LIMIT}). Ignored when "
                    "`file` is omitted."
                ),
            },
        },
    },
    func=run_skill,
    needs_view=True,
    capability=ToolCapability.SKILL,
)
