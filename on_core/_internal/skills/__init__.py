"""Skill discovery, parsing, and prompt indexing."""

from .discovery import (
    SKILL_FILENAME,
    SKILL_SCOPE_PROJECT,
    SKILL_SCOPE_USER,
    SKILL_STRUCTURE_MAX_ENTRIES,
    SkillInfo,
    SkillMeta,
    SkillStructure,
    discover_prompt_skills,
    skill_body_from_markdown,
    skill_roots,
    skill_structure,
)
from .loader import load_skill
from .prompt import (
    SKILL_DESCRIPTION_MAX_CHARS,
    SKILL_INDEX_MAX_CHARS,
    render_skill_index,
)

__all__ = [
    "SKILL_DESCRIPTION_MAX_CHARS",
    "SKILL_FILENAME",
    "SKILL_INDEX_MAX_CHARS",
    "SKILL_SCOPE_PROJECT",
    "SKILL_SCOPE_USER",
    "SKILL_STRUCTURE_MAX_ENTRIES",
    "SkillInfo",
    "SkillMeta",
    "SkillStructure",
    "discover_prompt_skills",
    "load_skill",
    "render_skill_index",
    "skill_body_from_markdown",
    "skill_roots",
    "skill_structure",
]
