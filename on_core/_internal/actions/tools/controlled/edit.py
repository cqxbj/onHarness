"""edit and write tools, sharing the line-ending preservation helpers."""

from __future__ import annotations

import asyncio
import os

from ....state.types import ToolCapability
from .._base import Tool, absolute_path
from ._line_endings import detect_newline, normalize_newlines, restore_newlines

# ---- edit -----------------------------------------------------------------


def edit_file(
    path: str,
    oldString: str,
    newString: str,
    replaceAll: bool = False,
) -> str:
    """Exact string replacement; oldString must be unique unless replaceAll=True."""
    if not isinstance(replaceAll, bool):
        raise ValueError("replaceAll must be a boolean")
    if not isinstance(oldString, str):
        raise ValueError("oldString must be a string")
    if not isinstance(newString, str):
        raise ValueError("newString must be a string")

    # Match on LF regardless of the file's line endings or what the model sent;
    # untouched lines are restored to the file's original ending before writing.
    old = normalize_newlines(oldString)
    new = normalize_newlines(newString)
    if old == new:
        raise ValueError("No changes to apply: oldString and newString are identical.")
    if old == "":
        raise ValueError("oldString must not be empty. Use write to create or overwrite a file.")

    target = absolute_path(path)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {target}")
    raw = target.read_bytes()
    eol = detect_newline(raw)
    text = normalize_newlines(raw.decode("utf-8"))
    count = text.count(old)
    if count == 0:
        raise ValueError(
            f"Could not find oldString in {target}. "
            "It must match exactly, including whitespace and indentation."
        )
    if count > 1 and not replaceAll:
        raise ValueError(
            f"Found {count} matches for oldString, but expected exactly one. "
            "Add more surrounding context to make oldString unique, "
            "or set replaceAll=true to replace every occurrence."
        )

    replacements = count if replaceAll else 1
    updated = text.replace(old, new) if replaceAll else text.replace(old, new, 1)
    target.write_bytes(restore_newlines(updated, eol).encode("utf-8"))
    suffix = "" if replacements == 1 else "s"
    return f"Edited {target} ({replacements} replacement{suffix})"


async def run_edit(
    path: str,
    oldString: str,
    newString: str,
    replaceAll: bool = False,
) -> str:
    """Tool entry: run the synchronous edit in a worker thread."""
    return await asyncio.to_thread(edit_file, path, oldString, newString, replaceAll)


EDIT_TOOL = Tool(
    name="edit",
    description=(
        "Use for one targeted replacement in an existing file inside cwd "
        "(prefer multi_edit for several edits in the same file). `oldString` "
        "must be unique unless `replaceAll=true`; exclude line-number prefixes "
        "from read output. Prefer over shell sed/awk."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Absolute file path to edit",
            },
            "oldString": {
                "type": "string",
                "description": "Exact text to find and replace",
            },
            "newString": {
                "type": "string",
                "description": "Replacement text (must differ from oldString)",
            },
            "replaceAll": {
                "type": "boolean",
                "description": "Replace every match (default false; otherwise must be unique)",
            },
        },
        "required": ["path", "oldString", "newString"],
    },
    func=run_edit,
    controlled=True,
    capability=ToolCapability.WRITE,
    path_args=("path",),
)


# ---- write ----------------------------------------------------------------


def write_file(path: str, content: str) -> str:
    """Write a file (overwrite existing content, create parent directories)."""
    if not isinstance(content, str):
        raise ValueError("content must be a string")
    target = absolute_path(path)
    if target.is_dir():
        raise IsADirectoryError(f"{target} is a directory")
    existed = target.exists()
    if existed and target.is_file():
        # Read both ends: a prefix catches normal text files, and a suffix
        # catches long single-line files that only break near the end.
        try:
            with target.open("rb") as handle:
                head = handle.read(64 * 1024)
                size = handle.seek(0, os.SEEK_END)
                if size > 64 * 1024:
                    handle.seek(size - 64 * 1024)
                    tail = handle.read()
                else:
                    tail = b""
        except OSError:
            # Unreadable (for example, write-only): keep the model's content
            # as-is instead of failing a write that does not need old bytes.
            pass
        else:
            eol = detect_newline(head + tail)
            content = restore_newlines(normalize_newlines(content), eol)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content.encode("utf-8"))
    action = "Wrote" if existed else "Created"
    return f"{action} file successfully: {target}"


async def run_write(path: str, content: str) -> str:
    """Tool entry: run the synchronous write in a worker thread."""
    return await asyncio.to_thread(write_file, path, content)


WRITE_TOOL = Tool(
    name="write",
    description=(
        "Use to create a new file or intentionally replace an entire file "
        "inside cwd (creates parent dirs; prefer edit/multi_edit for partial "
        "changes). Prefer over shell echo/cat heredoc."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Absolute file path",
            },
            "content": {"type": "string", "description": "Full content to write"},
        },
        "required": ["path", "content"],
    },
    func=run_write,
    controlled=True,
    capability=ToolCapability.WRITE,
    path_args=("path",),
)
