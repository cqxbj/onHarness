"""Permission rule storage, caching, and session-allow persistence codec.

Owns ``permissions.json`` I/O, the path/stat cache, the Engine-scoped
``PermissionStore``, and the SessionArchive codec for session-scoped allow
rules. Decision logic stays in ``permissions_decision.py``.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path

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
    EMPTY_PERMISSION_RULE_SET,
    EMPTY_SESSION_ALLOWS,
    McpCondition,
    PathCondition,
    PermissionRule,
    PermissionRuleSet,
    SessionAllows,
    ShellCondition,
    ToolPathOp,
    ToolSessionAllow,
    _compile_shell_section,
    _is_broad_root_or_home_dir,
    compile_tool_shell_rules,
    default_tool_permissions_config,
    default_tool_permissions_shell,
    default_tool_strict_shell_rules,
    validate_tool_shell_pattern,
)

# ===========================================================================
# Session-scoped allow rule persistence (inside SessionArchive)
# ===========================================================================


_SESSION_ALLOW_SECTIONS = frozenset({"paths", "shell", "mcp"})
_SESSION_ENTRY_FIELDS = frozenset({"tool", "rules"})
_SESSION_RULE_FIELDS = frozenset({"rule_id", "result", "condition", "reason"})
_SESSION_PATH_RULE_FIELDS = frozenset({"rule_id", "action", "ops", "pattern", "reason"})
_SESSION_SHELL_OR_MCP_RULE_FIELDS = frozenset({"rule_id", "action", "pattern", "reason"})


def _validate_session_tool_name(value: object, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{location}.tool must be a non-empty string")
    if value != value.strip() or any(ch.isspace() for ch in value) or "\x00" in value:
        raise ValueError(f"{location}.tool must be an exact tool name without whitespace")
    return value


def _validate_path_pattern(pattern: str, location: str) -> None:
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


def _validate_session_path_scope(
    ops: ToolPathOp,
    pattern: str,
    location: str,
) -> None:
    _validate_path_pattern(pattern, location)
    if pattern.endswith("/**") and ops not in (ToolPathOp.READ, ToolPathOp.EXEC):
        raise ValueError(
            f"{location}.pattern directory tree requires ops='read' or 'exec'"
        )


def _validate_shell_pattern(pattern: str, location: str) -> None:
    if not pattern:
        raise ValueError(f"{location}.pattern must be a non-empty string")
    try:
        re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"{location}.pattern must be a valid regex: {exc}") from exc


def _validate_mcp_pattern(pattern: str, location: str) -> None:
    if not pattern:
        raise ValueError(f"{location}.pattern must be a non-empty string")
    server_name, separator, mcp_tool = pattern.partition("/")
    if not separator or not server_name.strip() or not mcp_tool.strip():
        raise ValueError(f"{location}.pattern must be a non-empty 'server/tool' string")
    if any(character in pattern for character in "*?[]"):
        raise ValueError(f"{location}.pattern must not contain wildcard characters")


def _encode_condition(condition: object, location: str) -> dict[str, object]:
    if isinstance(condition, PathCondition):
        _validate_session_path_scope(condition.ops, condition.pattern, location)
        return {
            "type": "path",
            "ops": condition.ops.value,
            "pattern": condition.pattern,
        }
    if isinstance(condition, ShellCondition):
        _validate_shell_pattern(condition.pattern, location)
        return {"type": "shell", "pattern": condition.pattern}
    if isinstance(condition, McpCondition):
        _validate_mcp_pattern(condition.pattern, location)
        return {"type": "mcp", "pattern": condition.pattern}
    raise ValueError(f"{location}.condition has unsupported type {type(condition).__name__}")


def _encode_session_rule(rule: PermissionRule, location: str) -> dict[str, object]:
    if not isinstance(rule, PermissionRule):
        raise ValueError(f"{location} must be a PermissionRule")
    if rule.result is not ToolPermission.ALLOW:
        raise ValueError(f"{location}.result must be 'allow'")
    return {
        "rule_id": rule.rule_id,
        "result": rule.result.value,
        "condition": _encode_condition(rule.condition, location),
        "reason": rule.reason,
    }


def encode_session_allows(allows: SessionAllows) -> list[dict[str, object]]:
    """Encode tool-scoped session allows into an archive JSON list."""
    encoded: list[dict[str, object]] = []
    seen_tools: set[str] = set()
    for entry in allows.entries:
        tool_name = _validate_session_tool_name(entry.tool_name, "session_allows")
        if tool_name in seen_tools:
            raise ValueError(f"session_allows has duplicate tool '{tool_name}'")
        seen_tools.add(tool_name)
        if entry.rules == EMPTY_PERMISSION_RULE_SET:
            continue
        rules = [
            _encode_session_rule(rule, f"session_allows[{tool_name}].rules[{index}]")
            for index, rule in enumerate(entry.rules.rules)
        ]
        encoded.append({"tool": tool_name, "rules": rules})
    return encoded


def _require_mapping(
    value: object,
    location: str,
    allowed_fields: frozenset[str] | None = None,
    required_fields: frozenset[str] = frozenset(),
) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{location} must be an object")
    if allowed_fields is not None:
        unknown_fields = sorted(set(value) - allowed_fields)
        if unknown_fields:
            unknown_text = ", ".join(unknown_fields)
            raise ValueError(f"{location} has unknown field(s): {unknown_text}")
    for field_name in sorted(required_fields):
        if field_name not in value:
            raise ValueError(f"{location}.{field_name} is required")
    return value


def _require_text(rule: Mapping[str, object], field_name: str, location: str) -> str:
    value = rule.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{location}.{field_name} must be a non-empty string")
    return value


def _decode_condition(
    value: object,
    location: str,
) -> PathCondition | ShellCondition | McpCondition:
    condition = _require_mapping(value, location)
    kind = condition.get("type")
    if kind == "path":
        _require_mapping(
            condition,
            location,
            frozenset({"type", "ops", "pattern"}),
            frozenset({"ops", "pattern"}),
        )
        allowed_ops = ", ".join(op.value for op in ToolPathOp)
        raw_ops = condition.get("ops")
        if not isinstance(raw_ops, str):
            raise ValueError(f"{location}.ops must be one of: {allowed_ops}")
        try:
            ops = ToolPathOp(raw_ops)
        except ValueError as exc:
            raise ValueError(f"{location}.ops must be one of: {allowed_ops}") from exc
        pattern = _require_text(condition, "pattern", location)
        _validate_session_path_scope(ops, pattern, location)
        return PathCondition(ops=ops, pattern=pattern)
    if kind == "shell":
        _require_mapping(
            condition,
            location,
            frozenset({"type", "pattern"}),
            frozenset({"pattern"}),
        )
        pattern = _require_text(condition, "pattern", location)
        _validate_shell_pattern(pattern, location)
        return ShellCondition(pattern=pattern)
    if kind == "mcp":
        _require_mapping(
            condition,
            location,
            frozenset({"type", "pattern"}),
            frozenset({"pattern"}),
        )
        pattern = _require_text(condition, "pattern", location)
        _validate_mcp_pattern(pattern, location)
        return McpCondition(pattern=pattern)
    raise ValueError(f"{location}.type must be one of: path, shell, mcp")


def _decode_session_rule(value: object, location: str) -> PermissionRule:
    rule = _require_mapping(
        value,
        location,
        _SESSION_RULE_FIELDS,
        _SESSION_RULE_FIELDS,
    )
    rule_id = _require_text(rule, "rule_id", location)
    raw_result = rule.get("result")
    if raw_result != ToolPermission.ALLOW.value:
        raise ValueError(f"{location}.result must be 'allow'")
    condition = _decode_condition(rule.get("condition"), f"{location}.condition")
    reason = _require_text(rule, "reason", location)
    return PermissionRule(
        rule_id=rule_id,
        result=ToolPermission.ALLOW,
        condition=condition,
        reason=reason,
    )


def _decode_session_entry(value: object, location: str) -> ToolSessionAllow:
    entry = _require_mapping(value, location, _SESSION_ENTRY_FIELDS, frozenset({"tool"}))
    tool_name = _validate_session_tool_name(entry["tool"], location)
    raw_rules = entry.get("rules", [])
    if not isinstance(raw_rules, (list, tuple)):
        raise ValueError(f"{location}.rules must be a list")
    rules = tuple(
        _decode_session_rule(item, f"{location}.rules[{index}]")
        for index, item in enumerate(raw_rules)
    )
    return ToolSessionAllow(tool_name, PermissionRuleSet(tuple(dict.fromkeys(rules))))


def _validate_legacy_rule(
    value: object,
    location: str,
    *,
    kind: str,
) -> None:
    fields = (
        _SESSION_PATH_RULE_FIELDS
        if kind == "paths"
        else _SESSION_SHELL_OR_MCP_RULE_FIELDS
    )
    rule = _require_mapping(value, location, fields)
    _require_text(rule, "rule_id", location)
    if rule.get("action") != ToolPermission.ALLOW.value:
        raise ValueError(f"{location}.action must be 'allow'")
    reason = _require_text(rule, "reason", location)
    del reason
    pattern = _require_text(rule, "pattern", location)
    if kind == "paths":
        allowed_ops = ", ".join(op.value for op in ToolPathOp)
        raw_ops = rule.get("ops")
        if not isinstance(raw_ops, str):
            raise ValueError(f"{location}.ops must be one of: {allowed_ops}")
        try:
            ToolPathOp(raw_ops)
        except ValueError as exc:
            raise ValueError(f"{location}.ops must be one of: {allowed_ops}") from exc
        _validate_path_pattern(pattern, location)
    elif kind == "shell":
        _validate_shell_pattern(pattern, location)
    else:
        _validate_mcp_pattern(pattern, location)


def _validate_legacy_sections(
    raw: Mapping[str, object],
    location: str,
    *,
    allow_tool: bool = False,
) -> None:
    allowed = _SESSION_ALLOW_SECTIONS | ({"tool"} if allow_tool else set())
    unknown_sections = sorted(set(raw) - allowed)
    if unknown_sections:
        unknown_text = ", ".join(unknown_sections)
        raise ValueError(f"{location} has unknown field(s): {unknown_text}")
    for section in ("paths", "shell", "mcp"):
        if section not in raw:
            continue
        values = raw[section]
        if not isinstance(values, (list, tuple)):
            raise ValueError(f"{location}.{section} must be a list")
        for index, item in enumerate(values):
            _validate_legacy_rule(item, f"{location}.{section}[{index}]", kind=section)


def _decode_legacy_session_allows(raw: Mapping[str, object]) -> None:
    """Validate old flat/intermediate session_allows shapes, then discard them."""
    if _SESSION_ALLOW_SECTIONS & set(raw):
        _validate_legacy_sections(raw, "session_allows")
        return
    if "tool" in raw:
        _validate_session_tool_name(raw.get("tool"), "session_allows[0]")
        _validate_legacy_sections(raw, "session_allows[0]", allow_tool=True)
        return
    _validate_legacy_sections(raw, "session_allows")


def _is_legacy_entry_list(raw: list[object]) -> bool:
    if not raw:
        return False
    return all(
        isinstance(item, Mapping) and "rules" not in item and "tool" in item
        for item in raw
    )


def decode_session_allows(raw: object) -> SessionAllows:
    """Decode tool-scoped session allows; legacy shapes are validated then dropped."""
    if isinstance(raw, Mapping):
        _decode_legacy_session_allows(raw)
        return EMPTY_SESSION_ALLOWS
    if not isinstance(raw, list):
        raise ValueError("session_allows must be a list")
    if _is_legacy_entry_list(raw):
        for index, item in enumerate(raw):
            assert isinstance(item, Mapping)
            _validate_session_tool_name(item.get("tool"), f"session_allows[{index}]")
            _validate_legacy_sections(
                item, f"session_allows[{index}]", allow_tool=True
            )
        return EMPTY_SESSION_ALLOWS
    entries: list[ToolSessionAllow] = []
    seen_tools: set[str] = set()
    for index, value in enumerate(raw):
        entry = _decode_session_entry(value, f"session_allows[{index}]")
        if entry.tool_name in seen_tools:
            raise ValueError(
                f"session_allows[{index}].tool duplicates tool '{entry.tool_name}'"
            )
        seen_tools.add(entry.tool_name)
        entries.append(entry)
    return SessionAllows(tuple(entries))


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
) -> tuple[tuple[PermissionRule, ...], bool]:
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
) -> tuple[PermissionRule, ...]:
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
) -> tuple[tuple[PermissionRule, ...], bool]:
    """Return ``(rules, loaded_ok)`` for cache-friendly loading."""
    return _parse_tool_permissions_file(permission_file_path(path))


_PERMISSION_LOCK = threading.RLock()
_PERMISSION_CACHE: dict[Path, tuple[tuple[int, int] | None, tuple[PermissionRule, ...] | None]] = {}


def _invalidate_permission_cache(path: Path | None = None) -> None:
    target = permission_file_path(path)
    with _PERMISSION_LOCK:
        _PERMISSION_CACHE.pop(target, None)


def cached_shell_rules(
    path: Path | None = None,
) -> tuple[PermissionRule, ...] | None:
    target = permission_file_path(path)
    with _PERMISSION_LOCK:
        signature = file_signature(target)
        cached = _PERMISSION_CACHE.get(target)
        if cached is not None and cached[0] == signature:
            return cached[1]
        if signature is None:
            loaded: tuple[PermissionRule, ...] | None = None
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

    def shell_rules(self) -> tuple[PermissionRule, ...]:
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
            capability=ToolCapability.SHELL,
            shell_command=shell_command,
        )
        effective = PermissionRuleSet(rules=rules)
        return {
            mode.value: decide_tool_permission(
                request,
                approval=mode,
                rules=effective,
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
        capability=ToolCapability.SHELL,
        shell_command=shell_command,
    )
    effective = PermissionRuleSet(rules=effective_rules)
    return {
        mode.value: decide_tool_permission(
            request,
            approval=mode,
            rules=effective,
        )
        for mode in (ApprovalMode.PLAN, ApprovalMode.CONFIRM, ApprovalMode.AUTO)
    }
