"""Permission rule storage, caching, and session-allow persistence codec.

Owns ``permissions.json`` I/O, the path/stat cache, the Engine-scoped
``PermissionStore``, and the SessionArchive codec for session-scoped allow
rules. Decision logic stays in ``permissions_decision.py``.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TypeVar

from ..primitives import persistence as _persistence
from ..primitives.persistence import write_json
from ..state.types import ApprovalMode, ToolCapability, ToolPermission
from .permissions_decision import (
    ToolPermissionDecision,
    ToolPermissionRequest,
    decide_tool_permission,
)
from .permissions_rules import (
    _CONFIG_ACTIONS,
    EMPTY_TOOL_PERMISSION_RULES,
    ToolMcpRule,
    ToolPathOp,
    ToolPathRule,
    ToolPermissionRuleSet,
    ToolShellRule,
    _compile_shell_section,
    _is_broad_root_or_home_dir,
    compile_tool_shell_rules,
    default_tool_permissions_config,
    default_tool_permissions_shell,
    default_tool_strict_shell_rules,
    merge_tool_permission_rules,
    validate_tool_shell_pattern,
)

# ===========================================================================
# Session-scoped allow rule persistence (inside SessionArchive)
# ===========================================================================


_SESSION_ALLOW_SECTIONS = frozenset({"paths", "shell", "mcp"})

_SESSION_PATH_RULE_FIELDS = frozenset({"rule_id", "action", "ops", "pattern", "reason"})

_SESSION_SHELL_OR_MCP_RULE_FIELDS = frozenset({"rule_id", "action", "pattern", "reason"})


def encode_session_allow_rules(
    rules: ToolPermissionRuleSet,
) -> dict[str, object]:
    """Encode session-scoped allow rules into an archive JSON mapping."""
    return {
        "paths": [
            {
                "rule_id": rule.rule_id,
                "action": rule.action.value,
                "ops": rule.ops.value,
                "pattern": rule.pattern,
                "reason": rule.reason,
            }
            for rule in rules.paths
        ],
        "shell": [
            {
                "rule_id": rule.rule_id,
                "action": rule.action.value,
                "pattern": rule.pattern,
                "reason": rule.reason,
            }
            for rule in rules.shell
        ],
        "mcp": [
            {
                "rule_id": rule.rule_id,
                "action": rule.action.value,
                "pattern": rule.pattern,
                "reason": rule.reason,
            }
            for rule in rules.mcp
        ],
    }


def _require_session_rule_mapping(
    value: object,
    location: str,
    allowed_fields: frozenset[str],
) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{location} must be an object")
    unknown_fields = sorted(set(value) - allowed_fields)
    if unknown_fields:
        unknown_text = ", ".join(unknown_fields)
        raise ValueError(f"{location} has unknown field(s): {unknown_text}")
    return value


def _require_session_rule_text(
    rule: Mapping[str, object],
    field_name: str,
    location: str,
) -> str:
    value = rule.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{location}.{field_name} must be a non-empty string")
    return value


def _decode_session_allow_action(
    rule: Mapping[str, object],
    location: str,
) -> ToolPermission:
    action = rule.get("action")
    if action != ToolPermission.ALLOW.value:
        raise ValueError(f"{location}.action must be 'allow'")
    return ToolPermission.ALLOW


def _decode_session_rule_common(
    value: object,
    location: str,
    allowed_fields: frozenset[str],
) -> tuple[Mapping[str, object], str, ToolPermission, str]:
    rule = _require_session_rule_mapping(value, location, allowed_fields)
    rule_id = _require_session_rule_text(rule, "rule_id", location)
    action = _decode_session_allow_action(rule, location)
    reason = _require_session_rule_text(rule, "reason", location)
    return rule, rule_id, action, reason


def _decode_session_path_rule(value: object, location: str) -> ToolPathRule:
    rule, rule_id, action, reason = _decode_session_rule_common(
        value, location, _SESSION_PATH_RULE_FIELDS
    )
    allowed_ops = ", ".join(op.value for op in ToolPathOp)
    raw_ops = rule.get("ops")
    if not isinstance(raw_ops, str):
        raise ValueError(f"{location}.ops must be one of: {allowed_ops}")
    try:
        ops = ToolPathOp(raw_ops)
    except ValueError as exc:
        raise ValueError(f"{location}.ops must be one of: {allowed_ops}") from exc
    pattern = _require_session_rule_text(rule, "pattern", location)
    if "\x00" in pattern:
        raise ValueError(f"{location}.pattern must not contain NUL bytes")
    is_tree_pattern = pattern.endswith("/**")
    base_text = pattern[:-2] if is_tree_pattern else pattern
    if not base_text:
        raise ValueError(f"{location}.pattern must be an absolute path")
    base_path = Path(base_text)
    if not base_path.is_absolute():
        raise ValueError(f"{location}.pattern must be an absolute path")
    try:
        resolved_base = base_path.expanduser().resolve()
    except (OSError, ValueError) as exc:
        raise ValueError(f"{location}.pattern is invalid: {exc}") from exc
    if _is_broad_root_or_home_dir(resolved_base):
        raise ValueError(
            f"{location}.pattern must not allow the filesystem root, home, or its parent"
        )
    return ToolPathRule(
        rule_id=rule_id,
        action=action,
        ops=ops,
        pattern=pattern,
        reason=reason,
    )


def _decode_session_shell_rule(value: object, location: str) -> ToolShellRule:
    rule, rule_id, action, reason = _decode_session_rule_common(
        value, location, _SESSION_SHELL_OR_MCP_RULE_FIELDS
    )
    pattern = _require_session_rule_text(rule, "pattern", location)
    try:
        re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"{location}.pattern must be a valid regex: {exc}") from exc
    return ToolShellRule(
        rule_id=rule_id,
        action=action,
        pattern=pattern,
        reason=reason,
    )


def _decode_session_mcp_rule(value: object, location: str) -> ToolMcpRule:
    rule, rule_id, action, reason = _decode_session_rule_common(
        value, location, _SESSION_SHELL_OR_MCP_RULE_FIELDS
    )
    pattern = _require_session_rule_text(rule, "pattern", location)
    server_name, separator, tool_name = pattern.partition("/")
    if not separator or not server_name.strip() or not tool_name.strip():
        raise ValueError(f"{location}.pattern must be a non-empty 'server/tool' string")
    if any(character in pattern for character in "*?[]"):
        raise ValueError(f"{location}.pattern must not contain wildcard characters")
    return ToolMcpRule(
        rule_id=rule_id,
        action=action,
        pattern=pattern,
        reason=reason,
    )


def _decode_session_allow_section(
    raw: Mapping[str, object],
    section_name: str,
    decode_rule: Callable[[object, str], _DecodedSessionRule],
) -> tuple[_DecodedSessionRule, ...]:
    if section_name not in raw:
        return ()
    section_values = raw[section_name]
    if not isinstance(section_values, (list, tuple)):
        raise ValueError(f"session_allows.{section_name} must be a list")
    return tuple(
        decode_rule(item, f"session_allows.{section_name}[{index}]")
        for index, item in enumerate(section_values)
    )


_DecodedSessionRule = TypeVar(
    "_DecodedSessionRule",
    ToolPathRule,
    ToolShellRule,
    ToolMcpRule,
)


def decode_session_allow_rules(raw: object) -> ToolPermissionRuleSet:
    """Validate and decode archived session-scoped allow rules."""
    if not isinstance(raw, Mapping):
        raise ValueError("session_allows must be an object")
    unknown_sections = sorted(set(raw) - _SESSION_ALLOW_SECTIONS)
    if unknown_sections:
        unknown_text = ", ".join(unknown_sections)
        raise ValueError(f"session_allows has unknown field(s): {unknown_text}")

    decoded_rules = ToolPermissionRuleSet(
        paths=_decode_session_allow_section(raw, "paths", _decode_session_path_rule),
        shell=_decode_session_allow_section(raw, "shell", _decode_session_shell_rule),
        mcp=_decode_session_allow_section(raw, "mcp", _decode_session_mcp_rule),
    )
    return merge_tool_permission_rules(
        EMPTY_TOOL_PERMISSION_RULES,
        decoded_rules,
    )


def permission_file_path(path: Path | None = None) -> Path:
    return _persistence.permissions_path() if path is None else path


# ===========================================================================
# Initialization and permissions.json I/O
# ===========================================================================


def ensure_tool_permissions_config(path: Path | None = None) -> bool:
    """Create a default ``permissions.json`` if missing; never overwrite existing."""
    path = permission_file_path(path)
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
            warnings.append(f"permissions.json: top-level value in {path} must be an object")
        return (), False

    section = raw.get("shell")
    if section is None:
        section = raw.get("commands")
    if section is None:
        if warnings is not None:
            warnings.append(f"permissions.json: missing 'shell' section in {path}")
        return (), False
    if not isinstance(section, Mapping):
        if warnings is not None:
            warnings.append("permissions.json: section 'shell' must be an object")
        return (), False

    return (
        _compile_shell_section(section, warnings=warnings, raw_patterns=raw_patterns),
        True,
    )


def read_tool_permissions_shell(
    path: Path | None = None,
) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
    """Return ``({"deny": ..., "confirm": ...}, warnings)``."""
    path = permission_file_path(path)
    raw_lists: dict[str, list[str]] = {a.value: [] for a in _CONFIG_ACTIONS}
    warnings: list[str] = []
    _parse_tool_permissions_file(path, warnings, raw_patterns=raw_lists)
    return (
        {key: tuple(values) for key, values in raw_lists.items()},
        tuple(warnings),
    )


def _normalize_shell_rules_mapping(
    shell_rules: Mapping[str, Sequence[str]],
) -> dict[str, list[str]]:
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
    return normalized


def save_tool_permissions_shell(
    shell_rules: Mapping[str, Sequence[str]],
    *,
    path: Path | None = None,
) -> dict[str, tuple[str, ...]]:
    """Validate and atomically write shell rules to ``permissions.json``."""
    path = permission_file_path(path)
    normalized = _normalize_shell_rules_mapping(shell_rules)

    write_json(
        path,
        {"shell": normalized},
        mode="merge",
        drop_keys=("_comment", "commands"),
    )
    _invalidate_permission_cache(path)
    return {key: tuple(values) for key, values in normalized.items()}


def reset_tool_permissions_shell(
    path: Path | None = None,
) -> dict[str, tuple[str, ...]]:
    """Reset ``permissions.json`` to built-in defaults."""
    path = permission_file_path(path)
    write_json(path, default_tool_permissions_config(), mode="replace")
    _invalidate_permission_cache(path)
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
    path = permission_file_path(path)
    rules, _ok = _parse_tool_permissions_file(path, warnings)
    _invalidate_permission_cache(path)
    return rules


# ===========================================================================
# Cache helpers / checked loading
# ===========================================================================


def file_signature(path: Path) -> tuple[int, int] | None:
    """Return a cheap change signature for a permissions file, or None."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def load_tool_permissions_rules(
    path: Path | None = None,
) -> tuple[tuple[ToolShellRule, ...], bool]:
    """Return ``(rules, loaded_ok)`` for cache-friendly loading."""
    return _parse_tool_permissions_file(permission_file_path(path))


_PERMISSION_LOCK = threading.RLock()
_PERMISSION_CACHE: dict[Path, tuple[tuple[int, int] | None, tuple[ToolShellRule, ...] | None]] = {}


def _invalidate_permission_cache(path: Path | None = None) -> None:
    target = permission_file_path(path)
    with _PERMISSION_LOCK:
        _PERMISSION_CACHE.pop(target, None)


def cached_shell_rules(
    path: Path | None = None,
) -> tuple[ToolShellRule, ...] | None:
    target = permission_file_path(path)
    with _PERMISSION_LOCK:
        signature = file_signature(target)
        cached = _PERMISSION_CACHE.get(target)
        if cached is not None and cached[0] == signature:
            return cached[1]
        if signature is None:
            loaded: tuple[ToolShellRule, ...] | None = None
        else:
            rules, loaded_ok = load_tool_permissions_rules(target)
            loaded = rules if loaded_ok else None
        _PERMISSION_CACHE[target] = (signature, loaded)
        return loaded


class PermissionStore:
    """Engine-scoped shell permission store (either disk-backed or pure in-memory)."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        initial_shell_rules: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._defaults = default_tool_permissions_shell()
        if path is None and initial_shell_rules is not None:
            normalized = _normalize_shell_rules_mapping(initial_shell_rules)
            raw = {key: tuple(values) for key, values in normalized.items()}
            self._memory_raw = raw
            self._memory_compiled = compile_tool_shell_rules(raw)
        else:
            self._memory_raw = dict(self._defaults)
            self._memory_compiled = compile_tool_shell_rules(self._memory_raw)

    @property
    def path(self) -> Path | None:
        return self._path

    def ensure_and_load(self) -> tuple[str, ...]:
        """Seed default ``permissions.json`` if missing and validate on startup."""
        if self._path is None:
            return ()
        warnings: list[str] = []
        try:
            ensure_tool_permissions_config(self._path)
        except OSError as exc:
            warnings.append(f"permissions.json: could not initialize {self._path}: {exc}")
        load_tool_permissions_config(self._path, warnings)
        return tuple(warnings)

    def shell_rules(self) -> tuple[ToolShellRule, ...]:
        """Return active compiled shell rules without mutating disk."""
        if self._path is None:
            with self._lock:
                return self._memory_compiled
        loaded = cached_shell_rules(self._path)
        return default_tool_strict_shell_rules() if loaded is None else loaded

    def read_shell(
        self,
    ) -> tuple[bool, bool, dict[str, tuple[str, ...]], dict[str, tuple[str, ...]], tuple[str, ...]]:
        """Return ``(exists, is_default, shell_rules, default_shell_rules, warnings)``."""
        defaults = self._defaults
        if self._path is None:
            with self._lock:
                return (
                    False,
                    self._memory_raw == defaults,
                    dict(self._memory_raw),
                    dict(defaults),
                    (),
                )
        raw_rules, warnings = read_tool_permissions_shell(self._path)
        exists = self._path.exists()
        is_default = (not exists) or (not warnings and raw_rules == defaults)
        return exists, is_default, raw_rules, dict(defaults), warnings

    def save_shell(self, shell_rules: Mapping[str, Sequence[str]]) -> dict[str, tuple[str, ...]]:
        """Validate and save shell rules (persisted in local mode, in-memory in ephemeral mode)."""
        if self._path is None:
            with self._lock:
                normalized = _normalize_shell_rules_mapping(shell_rules)
                raw = {key: tuple(values) for key, values in normalized.items()}
                self._memory_raw = raw
                self._memory_compiled = compile_tool_shell_rules(raw)
                return dict(raw)
        return save_tool_permissions_shell(shell_rules, path=self._path)

    def reset_shell(self) -> dict[str, tuple[str, ...]]:
        """Reset shell rules to built-in defaults."""
        if self._path is None:
            with self._lock:
                self._memory_raw = dict(self._defaults)
                self._memory_compiled = compile_tool_shell_rules(self._memory_raw)
                return dict(self._memory_raw)
        return reset_tool_permissions_shell(self._path)

    def reload(self) -> tuple[str, ...]:
        """Reload ``permissions.json`` from disk (no-op in ephemeral mode)."""
        if self._path is None:
            return ()
        warnings: list[str] = []
        load_tool_permissions_config(self._path, warnings)
        return tuple(warnings)

    def preview_shell(
        self,
        shell_command: str,
        *,
        shell_rules: Mapping[str, Sequence[str]] | None = None,
    ) -> dict[str, ToolPermissionDecision]:
        """Preview one shell command against draft rules or this store's active rules."""
        if shell_rules is not None:
            normalized = _normalize_shell_rules_mapping(shell_rules)
            rules = compile_tool_shell_rules(normalized)
        else:
            rules = self.shell_rules()
        request = ToolPermissionRequest(
            tool_name="shell",
            capability=ToolCapability.EXEC_SHELL,
            shell_command=shell_command,
        )
        return {
            mode.value: decide_tool_permission(
                request,
                approval=mode,
                shell_rules=rules,
            )
            for mode in (ApprovalMode.PLAN, ApprovalMode.CONFIRM, ApprovalMode.AUTO)
        }


def preview_shell_decisions(
    shell_command: str,
    shell_rules: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, ToolPermissionDecision]:
    """Evaluate one shell command across modes and return typed decisions."""
    rules = (
        compile_tool_shell_rules(shell_rules)
        if shell_rules is not None
        else cached_shell_rules()
    )
    effective_rules = default_tool_strict_shell_rules() if rules is None else rules
    request = ToolPermissionRequest(
        tool_name="shell",
        capability=ToolCapability.EXEC_SHELL,
        shell_command=shell_command,
    )
    return {
        mode.value: decide_tool_permission(
            request,
            approval=mode,
            shell_rules=effective_rules,
        )
        for mode in (ApprovalMode.PLAN, ApprovalMode.CONFIRM, ApprovalMode.AUTO)
    }
