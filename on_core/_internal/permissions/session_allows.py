"""Session-scoped allow rules: archive encoding, decoding, and validation."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TypeVar

from ..agent import ToolPermission
from .rules import (
    EMPTY_TOOL_PERMISSION_RULES,
    ToolMcpRule,
    ToolPathOp,
    ToolPathRule,
    ToolPermissionRuleSet,
    ToolShellRule,
    merge_tool_permission_rules,
)

# ===========================================================================
# Session-scoped allow rule persistence (inside SessionArchive)
# ===========================================================================

_SESSION_ALLOW_SECTIONS = frozenset({"paths", "shell", "mcp"})

_SESSION_PATH_RULE_FIELDS = frozenset(
    {"rule_id", "action", "ops", "pattern", "reason"}
)

_SESSION_SHELL_OR_MCP_RULE_FIELDS = frozenset(
    {"rule_id", "action", "pattern", "reason"}
)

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

def _decode_session_path_rule(value: object, location: str) -> ToolPathRule:
    rule = _require_session_rule_mapping(
        value, location, _SESSION_PATH_RULE_FIELDS
    )
    rule_id = _require_session_rule_text(rule, "rule_id", location)
    action = _decode_session_allow_action(rule, location)
    reason = _require_session_rule_text(rule, "reason", location)
    raw_ops = rule.get("ops")
    if not isinstance(raw_ops, str):
        raise ValueError(f"{location}.ops must be one of: read, write, any")
    try:
        ops = ToolPathOp(raw_ops)
    except ValueError as exc:
        raise ValueError(
            f"{location}.ops must be one of: read, write, any"
        ) from exc
    pattern = _require_session_rule_text(rule, "pattern", location)
    if "\x00" in pattern:
        raise ValueError(f"{location}.pattern must not contain NUL bytes")
    is_tree_pattern = pattern.endswith("/**")
    base_text = pattern[:-3] if is_tree_pattern else pattern
    base_path = Path(base_text)
    if not base_path.is_absolute():
        raise ValueError(f"{location}.pattern must be an absolute path")
    try:
        resolved_base = base_path.expanduser().resolve()
        home_directory = Path.home().resolve()
    except (OSError, ValueError) as exc:
        raise ValueError(f"{location}.pattern is invalid: {exc}") from exc
    if resolved_base == resolved_base.parent:
        raise ValueError(
            f"{location}.pattern must not allow the filesystem root"
        )
    if resolved_base == home_directory:
        raise ValueError(
            f"{location}.pattern must not allow the home directory"
        )
    return ToolPathRule(
        rule_id=rule_id,
        action=action,
        ops=ops,
        pattern=pattern,
        reason=reason,
    )

def _decode_session_shell_rule(value: object, location: str) -> ToolShellRule:
    rule = _require_session_rule_mapping(
        value, location, _SESSION_SHELL_OR_MCP_RULE_FIELDS
    )
    rule_id = _require_session_rule_text(rule, "rule_id", location)
    action = _decode_session_allow_action(rule, location)
    reason = _require_session_rule_text(rule, "reason", location)
    pattern = _require_session_rule_text(rule, "pattern", location)
    try:
        re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(
            f"{location}.pattern must be a valid regex: {exc}"
        ) from exc
    return ToolShellRule(
        rule_id=rule_id,
        action=action,
        pattern=pattern,
        reason=reason,
    )

def _decode_session_mcp_rule(value: object, location: str) -> ToolMcpRule:
    rule = _require_session_rule_mapping(
        value, location, _SESSION_SHELL_OR_MCP_RULE_FIELDS
    )
    rule_id = _require_session_rule_text(rule, "rule_id", location)
    action = _decode_session_allow_action(rule, location)
    reason = _require_session_rule_text(rule, "reason", location)
    pattern = _require_session_rule_text(rule, "pattern", location)
    server_name, separator, tool_name = pattern.partition("/")
    if not separator or not server_name.strip() or not tool_name.strip():
        raise ValueError(
            f"{location}.pattern must be a non-empty 'server/tool' string"
        )
    if any(character in pattern for character in "*?[]"):
        raise ValueError(
            f"{location}.pattern must not contain wildcard characters"
        )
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
        paths=_decode_session_allow_section(
            raw, "paths", _decode_session_path_rule
        ),
        shell=_decode_session_allow_section(
            raw, "shell", _decode_session_shell_rule
        ),
        mcp=_decode_session_allow_section(
            raw, "mcp", _decode_session_mcp_rule
        ),
    )
    return merge_tool_permission_rules(
        EMPTY_TOOL_PERMISSION_RULES,
        decoded_rules,
    )
