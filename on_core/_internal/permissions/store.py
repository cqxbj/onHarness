"""``permissions.json`` persistence: read, write, reset, and stat cache."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from .. import persistence as _persistence
from ..persistence import write_json
from .rules import (
    _CONFIG_ACTIONS,
    ToolShellRule,
    _compile_shell_section,
    default_tool_permissions_config,
    default_tool_permissions_shell,
    validate_tool_shell_pattern,
)


def _tool_permissions_path(path: Path | None) -> Path:
    return _persistence.permissions_path() if path is None else path


# ===========================================================================
# Initialization and permissions.json I/O
# ===========================================================================

def ensure_tool_permissions_config(path: Path | None = None) -> bool:
    """Create a default ``permissions.json`` if missing; never overwrite existing."""
    path = _tool_permissions_path(path)
    if path.exists():
        return False
    write_json(path, default_tool_permissions_config(), mode="create")
    return True

def _parse_tool_permissions_file(
    path: Path,
    warnings: list[str] | None = None,
    *,
    raw_patterns: dict[str, list[str]] | None = None,
) -> tuple[tuple[ToolShellRule, ...], bool]:
    """Read ``permissions.json`` and return ``(shell_rules, file_loaded_ok)``."""
    if not path.exists():
        return (), False
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        if warnings is not None:
            warnings.append(f"permissions.json: could not load {path}: {exc}")
        return (), False
    if not isinstance(raw, Mapping):
        if warnings is not None:
            warnings.append(
                f"permissions.json: top-level value in {path} must be an object"
            )
        return (), False

    section = raw.get("shell")
    if section is None:
        section = raw.get("commands")
    if section is None:
        return (), True
    if not isinstance(section, Mapping):
        if warnings is not None:
            warnings.append("permissions.json: section 'shell' must be an object")
        return (), True

    return (
        _compile_shell_section(
            section, warnings=warnings, raw_patterns=raw_patterns
        ),
        True,
    )

def read_tool_permissions_shell(
    path: Path | None = None,
) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
    """Return ``({"deny": ..., "confirm": ...}, warnings)``."""
    path = _tool_permissions_path(path)
    raw_lists: dict[str, list[str]] = {a.value: [] for a in _CONFIG_ACTIONS}
    warnings: list[str] = []
    _parse_tool_permissions_file(path, warnings, raw_patterns=raw_lists)
    return (
        {key: tuple(values) for key, values in raw_lists.items()},
        tuple(warnings),
    )

def save_tool_permissions_shell(
    shell_rules: Mapping[str, Sequence[str]],
    *,
    path: Path | None = None,
) -> dict[str, tuple[str, ...]]:
    """Validate and atomically write shell rules to ``permissions.json``."""
    path = _tool_permissions_path(path)
    if not isinstance(shell_rules, Mapping):
        raise ValueError("shell_rules must be a mapping")
    normalized: dict[str, list[str]] = {}
    for action in _CONFIG_ACTIONS:
        entries = shell_rules.get(action.value, ())
        if entries is None:
            entries = ()
        if not isinstance(entries, (list, tuple)):
            raise ValueError(f"shell.{action.value} must be a list")
        deduped: list[str] = []
        seen: set[str] = set()
        for item in entries:
            pattern = validate_tool_shell_pattern(action.value, item)
            if pattern not in seen:
                seen.add(pattern)
                deduped.append(pattern)
        normalized[action.value] = deduped

    write_json(
        path,
        {"shell": normalized},
        mode="merge",
        drop_keys=("_comment", "commands"),
    )
    _TOOL_PERMISSIONS_CACHE.pop(path, None)
    return {key: tuple(values) for key, values in normalized.items()}

def reset_tool_permissions_shell(
    path: Path | None = None,
) -> dict[str, tuple[str, ...]]:
    """Reset ``permissions.json`` to built-in defaults."""
    path = _tool_permissions_path(path)
    write_json(path, default_tool_permissions_config(), mode="replace")
    _TOOL_PERMISSIONS_CACHE.pop(path, None)
    return default_tool_permissions_shell()

def load_tool_permissions_config(
    path: Path | None = None,
    warnings: list[str] | None = None,
) -> tuple[ToolShellRule, ...]:
    """Load command rules from ``permissions.json``.

    Only the ``shell`` section (``deny`` / ``confirm``) is read, with the
    legacy ``commands`` key accepted as a fallback; file paths and MCP
    approvals are governed by code defaults and ``mcp.json``. Missing files
    silently return ``()``; malformed entries are skipped.
    """
    path = _tool_permissions_path(path)
    rules, _ok = _parse_tool_permissions_file(path, warnings)
    return rules


# ===========================================================================
# Stat-cached loading
# ===========================================================================

_TOOL_PERMISSIONS_CACHE: dict[
    Path, tuple[tuple[int, int] | None, tuple[ToolShellRule, ...] | None]
] = {}

def load_tool_permissions_cached(
    path: Path | None = None,
) -> tuple[ToolShellRule, ...] | None:
    """Load ``permissions.json`` with stat caching; None when missing or unreadable."""
    path = _tool_permissions_path(path)
    try:
        st = path.stat()
        sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    cached = _TOOL_PERMISSIONS_CACHE.get(path)
    if cached is not None and cached[0] == sig:
        return cached[1]
    if sig is None:
        loaded: tuple[ToolShellRule, ...] | None = None
    else:
        rules, ok = _parse_tool_permissions_file(path)
        loaded = rules if ok else None
    _TOOL_PERMISSIONS_CACHE[path] = (sig, loaded)
    return loaded

def reload_tool_permissions_config(
    path: Path | None = None,
    warnings: list[str] | None = None,
) -> tuple[ToolShellRule, ...]:
    """Read ``permissions.json`` and invalidate its cached compiled rules."""
    path = _tool_permissions_path(path)
    rules = load_tool_permissions_config(path, warnings)
    _TOOL_PERMISSIONS_CACHE.pop(path, None)
    return rules
