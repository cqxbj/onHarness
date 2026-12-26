"""Storage and stat-cache for ``permissions.json`` (shell rules only).

Owns file I/O, validation, and preview helpers. Decision logic and the
wildcard matcher live in ``permissions.py``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path

from ..actions.tools import Tool
from ..primitives import persistence as _persistence
from ..primitives.persistence import write_json
from ..state.types import ApprovalMode, ToolCapability
from .permissions import (
    CONFIG_ACTIONS,
    PermissionDecision,
    ShellRule,
    compile_shell_rules,
    decide_permission,
    default_permissions_config,
    default_shell_patterns,
    default_shell_rules,
    validate_shell_pattern,
)

# A lightweight placeholder tool descriptor used for shell rule preview.
_PREVIEW_SHELL_TOOL = Tool(
    name="shell",
    description="preview",
    parameters={},
    capability=ToolCapability.EXEC,
)


def permission_file_path(path: Path | None = None) -> Path:
    return _persistence.permissions_path() if path is None else path


def ensure_permissions_config(path: Path | None = None) -> bool:
    """Create a default ``permissions.json`` if missing; never overwrite existing."""
    target = permission_file_path(path)
    if target.exists():
        return False
    write_json(target, default_permissions_config(), mode="create")
    return True


def _parse_permissions_file(
    path: Path,
    warnings: list[str] | None = None,
    *,
    raw_patterns: dict[str, list[str]] | None = None,
) -> tuple[tuple[ShellRule, ...], bool]:
    """Read ``permissions.json`` and return ``(shell_rules, loaded_ok)``."""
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
            warnings.append(f"permissions.json: top-level value in {path} must be an object")
        return (), False

    section = raw.get("shell")
    if section is None:
        if warnings is not None:
            warnings.append(f"permissions.json: missing 'shell' section in {path}")
        return (), False
    if not isinstance(section, Mapping):
        if warnings is not None:
            warnings.append("permissions.json: section 'shell' must be an object")
        return (), False

    return (
        compile_shell_rules(section, warnings=warnings, raw_patterns=raw_patterns),
        True,
    )


def _normalize_shell_rules_mapping(
    shell_rules: Mapping[str, Sequence[str]],
) -> dict[str, list[str]]:
    if not isinstance(shell_rules, Mapping):
        raise ValueError("shell_rules must be a mapping")
    normalized: dict[str, list[str]] = {}
    for action in CONFIG_ACTIONS:
        entries = shell_rules.get(action.value, ())
        if entries is None:
            entries = ()
        if not isinstance(entries, (list, tuple)):
            raise ValueError(f"shell.{action.value} must be a list")
        deduped: list[str] = []
        seen: set[str] = set()
        for item in entries:
            pattern = validate_shell_pattern(action.value, item)
            if pattern not in seen:
                seen.add(pattern)
                deduped.append(pattern)
        normalized[action.value] = deduped
    return normalized


# ---------------------------------------------------------------------------
# Stat-keyed cache
# ---------------------------------------------------------------------------

_PERMISSION_LOCK = threading.RLock()
_PERMISSION_CACHE: dict[Path, tuple[tuple[int, int] | None, tuple[ShellRule, ...] | None]] = {}


def _file_signature(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _invalidate_cache(path: Path | None = None) -> None:
    target = permission_file_path(path)
    with _PERMISSION_LOCK:
        _PERMISSION_CACHE.pop(target, None)


def cached_shell_rules(path: Path | None = None) -> tuple[ShellRule, ...] | None:
    """Return cached compiled shell rules, or ``None`` when missing/invalid."""
    target = permission_file_path(path)
    with _PERMISSION_LOCK:
        signature = _file_signature(target)
        cached = _PERMISSION_CACHE.get(target)
        if cached is not None and cached[0] == signature:
            return cached[1]
        if signature is None:
            loaded: tuple[ShellRule, ...] | None = None
        else:
            rules, loaded_ok = _parse_permissions_file(target)
            loaded = rules if loaded_ok else None
        _PERMISSION_CACHE[target] = (signature, loaded)
        return loaded


def active_shell_rules(path: Path) -> tuple[ShellRule, ...]:
    """Return active compiled shell rules, falling back to built-in defaults."""
    loaded = cached_shell_rules(path)
    return default_shell_rules() if loaded is None else loaded


# ---------------------------------------------------------------------------
# Engine-facing operations
# ---------------------------------------------------------------------------


def ensure_and_load_permissions(path: Path) -> tuple[str, ...]:
    """Seed default ``permissions.json`` if missing and validate it on startup."""
    warnings: list[str] = []
    try:
        ensure_permissions_config(path)
    except OSError as exc:
        warnings.append(f"permissions.json: could not initialize {path}: {exc}")
    _parse_permissions_file(path, warnings)
    _invalidate_cache(path)
    return tuple(warnings)


def read_permissions_shell(
    path: Path,
) -> tuple[bool, bool, dict[str, tuple[str, ...]], dict[str, tuple[str, ...]], tuple[str, ...]]:
    """Return ``(exists, is_default, shell_rules, default_shell_rules, warnings)``."""
    defaults = default_shell_patterns()
    raw_lists: dict[str, list[str]] = {a.value: [] for a in CONFIG_ACTIONS}
    warnings: list[str] = []
    _parse_permissions_file(path, warnings, raw_patterns=raw_lists)
    raw_rules = {key: tuple(values) for key, values in raw_lists.items()}
    exists = path.exists()
    is_default = (not exists) or (not warnings and raw_rules == defaults)
    return exists, is_default, raw_rules, dict(defaults), tuple(warnings)


def save_permissions_shell(
    path: Path,
    shell_rules: Mapping[str, Sequence[str]],
) -> dict[str, tuple[str, ...]]:
    """Validate and atomically write shell rules to ``permissions.json``."""
    normalized = _normalize_shell_rules_mapping(shell_rules)
    write_json(path, {"shell": normalized}, mode="merge", drop_keys=("_comment", "commands"))
    _invalidate_cache(path)
    return {key: tuple(values) for key, values in normalized.items()}


def reset_permissions_shell(path: Path) -> dict[str, tuple[str, ...]]:
    """Reset ``permissions.json`` to built-in defaults."""
    write_json(path, default_permissions_config(), mode="replace")
    _invalidate_cache(path)
    return default_shell_patterns()


def reload_permissions_file(path: Path) -> tuple[str, ...]:
    """Re-read ``permissions.json``, refresh cache, and return parse warnings."""
    warnings: list[str] = []
    _parse_permissions_file(path, warnings)
    _invalidate_cache(path)
    return tuple(warnings)


def preview_shell_permissions(
    path: Path,
    shell_command: str,
    *,
    shell_rules: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, PermissionDecision]:
    """Preview one shell command across ``plan``, ``confirm``, and ``trust``."""
    if shell_rules is not None:
        normalized = _normalize_shell_rules_mapping(shell_rules)
        rules = compile_shell_rules(normalized)
    else:
        rules = active_shell_rules(path)
    args = {"command": shell_command}
    workspace = Path.cwd()
    return {
        mode.value: decide_permission(
            _PREVIEW_SHELL_TOOL,
            args,
            workspace=workspace,
            mode=mode,
            shell_rules=rules,
            workspace_is_resolved=True,
        )
        for mode in (ApprovalMode.PLAN, ApprovalMode.CONFIRM, ApprovalMode.TRUST)
    }
