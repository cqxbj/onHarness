"""multi_edit tool: ordered, all-or-nothing edits to one existing file."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

from ...state.types import ToolCapability
from ._base import Tool, absolute_path
from ._line_endings import detect_newline, normalize_newlines, restore_newlines

_ALLOWED_EDIT_KEYS = frozenset({"oldString", "newString", "replaceAll"})


def _parse_edits(edits: object) -> list[tuple[str, str, bool]]:
    """Validate the edit list shape and normalize each pair to LF."""
    if not isinstance(edits, list):
        raise ValueError("edits must be an array")
    if not edits:
        raise ValueError("edits must contain at least one edit")
    parsed: list[tuple[str, str, bool]] = []
    for index, raw in enumerate(edits):
        label = f"edits[{index}]"
        if not isinstance(raw, Mapping):
            raise ValueError(f"{label} must be an object")
        unknown = sorted(str(key) for key in raw if key not in _ALLOWED_EDIT_KEYS)
        if unknown:
            raise ValueError(f"{label} has unknown field(s): {', '.join(unknown)}")
        old = raw.get("oldString")
        new = raw.get("newString")
        replace_all = raw.get("replaceAll", False)
        if not isinstance(old, str):
            raise ValueError(f"{label}.oldString must be a string")
        if not isinstance(new, str):
            raise ValueError(f"{label}.newString must be a string")
        if not isinstance(replace_all, bool):
            raise ValueError(f"{label}.replaceAll must be a boolean")
        old = normalize_newlines(old)
        new = normalize_newlines(new)
        if old == new:
            raise ValueError(
                f"{label}: No changes to apply: oldString and newString are identical."
            )
        if old == "":
            raise ValueError(
                f"{label}.oldString must not be empty. Use write to create or overwrite a file."
            )
        parsed.append((old, new, replace_all))
    return parsed


def multi_edit_file(path: str, edits: list[dict[str, object]]) -> str:
    """Apply ordered exact replacements atomically; oldString unique unless replaceAll."""
    parsed = _parse_edits(edits)

    target = absolute_path(path)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {target}")
    raw = target.read_bytes()
    eol = detect_newline(raw)
    text = normalize_newlines(raw.decode("utf-8"))

    replacements = 0
    for index, (old, new, replace_all) in enumerate(parsed):
        label = f"edits[{index}]"
        count = text.count(old)
        if count == 0:
            raise ValueError(
                f"{label}: Could not find oldString in {target}. "
                "It must match exactly, including whitespace and indentation."
            )
        if count > 1 and not replace_all:
            raise ValueError(
                f"{label}: Found {count} matches for oldString, but expected exactly one. "
                "Add more surrounding context to make oldString unique, "
                "or set replaceAll=true to replace every occurrence."
            )
        if replace_all:
            text = text.replace(old, new)
            replacements += count
        else:
            text = text.replace(old, new, 1)
            replacements += 1

    target.write_bytes(restore_newlines(text, eol).encode("utf-8"))
    edits_label = "edit" if len(parsed) == 1 else "edits"
    replacements_label = "replacement" if replacements == 1 else "replacements"
    return f"Edited {target} ({len(parsed)} {edits_label}, {replacements} {replacements_label})"


async def run_multi_edit(path: str, edits: list[dict[str, object]]) -> str:
    """Tool entry: run the synchronous multi-edit in a worker thread."""
    return await asyncio.to_thread(multi_edit_file, path, edits)


MULTI_EDIT_TOOL = Tool(
    name="multi_edit",
    description=(
        "Apply multiple exact replacements to one existing file atomically. "
        "Edits run in order against the evolving text; any validation failure "
        "writes nothing. Each `oldString` must be unique unless `replaceAll=true`; "
        "exclude read line-number prefixes. Prefer over repeated edit calls."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Absolute file path to edit",
            },
            "edits": {
                "type": "array",
                "description": "Ordered edits; all-or-nothing",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "oldString": {
                            "type": "string",
                            "description": "Exact text to find",
                        },
                        "newString": {
                            "type": "string",
                            "description": "Replacement text (must differ)",
                        },
                        "replaceAll": {
                            "type": "boolean",
                            "description": (
                                "Replace every match (default false; must be unique otherwise)"
                            ),
                        },
                    },
                    "required": ["oldString", "newString"],
                },
            },
        },
        "required": ["path", "edits"],
    },
    func=run_multi_edit,
    capability=ToolCapability.WRITE_FILE,
    path_args=("path",),
    allow_in_subagent=True,
)
