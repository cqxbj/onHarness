"""Permission rule model, defaults, shell pattern compiler, and matcher.

Pure rule/domain definitions: no disk I/O, no decision engine. Values here are
shared by the decision engine (``permissions_decision.py``) and the store
(``permissions_store.py``).
"""

from __future__ import annotations

import fnmatch
import glob
import os
import re
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from pathlib import Path

from ..state.types import ToolPermission

# ===========================================================================
# Rule model
# ===========================================================================

# macOS (default APFS/HFS+) and Windows treat paths case-insensitively, while
# Linux and other POSIX filesystems compare names verbatim. Path rules must
# follow the host filesystem's case semantics so ``/tmp/foo`` and ``/tmp/FOO``
# stay distinct where they name different files.
_CASE_INSENSITIVE_PATHS = os.name == "nt" or sys.platform == "darwin"


def _fold_path_part(part: str) -> str:
    return part.casefold() if _CASE_INSENSITIVE_PATHS else part


def _path_key(path: Path) -> tuple[str, ...]:
    return tuple(_fold_path_part(part) for part in path.parts)


class ToolPathOp(str, Enum):
    READ = "read"
    WRITE = "write"
    EXEC = "exec"
    ANY = "any"


@dataclass(frozen=True, slots=True)
class PathCondition:
    """A rule matches path targets for the listed operation scope."""

    ops: ToolPathOp
    pattern: str
    # Resolved pattern parts cached when the condition is created; excluded
    # from equality/serialization because they derive from ``pattern``.
    _match_data: tuple[tuple[str, ...], bool] | None = field(
        init=False, default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        pattern = self.pattern
        is_tree = pattern.endswith("/**")
        prefix = pattern[:-2] if is_tree else pattern
        if not prefix:
            return
        if os.name == "nt" and not is_tree and pattern.casefold() == os.devnull.casefold():
            base = Path(os.devnull).resolve()
            parts = _path_key(base)
            object.__setattr__(self, "_match_data", (parts, False))
            return
        raw = Path(prefix).expanduser()
        if not raw.is_absolute():
            return
        base = raw.resolve()
        parts = _path_key(base)
        object.__setattr__(self, "_match_data", (parts, is_tree))

    def matches(self, ops: ToolPathOp, resolved: Path) -> bool:
        """Whether this condition applies to ``ops`` and matches ``resolved``."""
        if self.ops is not ToolPathOp.ANY and self.ops is not ops:
            return False
        match_data = self._match_data
        if match_data is None:
            return False
        base_parts, is_tree = match_data
        # Follow platform filesystem case semantics (macOS/Windows fold case,
        # case-sensitive POSIX systems compare segments verbatim).
        t_parts = _path_key(resolved)
        if is_tree:
            return len(t_parts) >= len(base_parts) and t_parts[: len(base_parts)] == base_parts
        return t_parts == base_parts


@dataclass(frozen=True, slots=True)
class ShellCondition:
    """A rule matches shell commands with a compiled regex."""

    pattern: str

    def matches(self, command: str | None) -> bool:
        if not command or not self.pattern:
            return False
        return re.search(self.pattern, command, re.IGNORECASE) is not None


@dataclass(frozen=True, slots=True)
class McpCondition:
    """A rule matches an MCP ``server/tool`` key."""

    pattern: str

    def matches(self, key: str) -> bool:
        if not self.pattern or not key:
            return False
        return fnmatch.fnmatchcase(key.casefold(), self.pattern.casefold())


RuleCondition = PathCondition | ShellCondition | McpCondition


@dataclass(frozen=True, slots=True)
class PermissionRule:
    """One rule used by both global policy and session allows."""

    rule_id: str
    result: ToolPermission
    condition: RuleCondition
    reason: str


@dataclass(frozen=True, slots=True)
class PermissionRuleSet:
    """An ordered set of permission rules (shared by global and session sides)."""

    rules: tuple[PermissionRule, ...] = ()


EMPTY_PERMISSION_RULE_SET = PermissionRuleSet()


def merge_permission_rule_sets(
    existing: PermissionRuleSet,
    added: PermissionRuleSet,
) -> PermissionRuleSet:
    """Combine two rule sets, preserving order and deduplicating exact rules."""
    return PermissionRuleSet(
        rules=tuple(dict.fromkeys((*existing.rules, *added.rules))),
    )


def build_global_rules(
    *,
    path_rules: Sequence[PermissionRule] = (),
    shell_rules: Sequence[PermissionRule] = (),
    mcp_auto_approved_servers: Sequence[str] = (),
) -> PermissionRuleSet:
    """Build the full global rule set (never filtered by the current request).

    MCP server ``auto_approve`` configuration is materialized as ordinary
    ``ALLOW`` rules matching ``server/*`` so MCP rules share the same shape and
    evaluation path as path and shell rules.
    """
    rules: list[PermissionRule] = [*path_rules, *shell_rules]
    seen_servers: set[str] = set()
    for server in mcp_auto_approved_servers:
        if not server or server in seen_servers:
            continue
        seen_servers.add(server)
        pattern = f"{glob.escape(server)}/*"
        rules.append(
            PermissionRule(
                rule_id="default.mcp_auto_approve",
                result=ToolPermission.ALLOW,
                condition=McpCondition(pattern=pattern),
                reason=f"auto-approved MCP server: {server}",
            )
        )
    return PermissionRuleSet(tuple(rules))


@dataclass(frozen=True, slots=True)
class ToolSessionAllow:
    """One exact tool's remembered session allow rules."""

    tool_name: str
    rules: PermissionRuleSet = EMPTY_PERMISSION_RULE_SET


@dataclass(frozen=True, slots=True)
class SessionAllows:
    """Session approvals grouped by the exact tool that requested them."""

    entries: tuple[ToolSessionAllow, ...] = ()

    def for_tool(self, tool_name: str) -> PermissionRuleSet:
        """Return only this tool's session allows (never another tool's)."""
        rules = EMPTY_PERMISSION_RULE_SET
        for entry in self.entries:
            if entry.tool_name == tool_name:
                rules = merge_permission_rule_sets(rules, entry.rules)
        return rules


EMPTY_SESSION_ALLOWS = SessionAllows()


def merge_tool_session_allow(
    existing: SessionAllows,
    added: ToolSessionAllow,
) -> SessionAllows:
    """Merge one tool's rules into the session allow map without cross-tool leaks."""
    for index, entry in enumerate(existing.entries):
        if entry.tool_name == added.tool_name:
            merged = merge_permission_rule_sets(entry.rules, added.rules)
            if merged == entry.rules:
                return existing
            entries = list(existing.entries)
            entries[index] = ToolSessionAllow(entry.tool_name, merged)
            return SessionAllows(tuple(entries))
    if added.rules == EMPTY_PERMISSION_RULE_SET:
        return existing
    return SessionAllows((*existing.entries, added))


def _is_broad_root_or_home_dir(resolved: Path) -> bool:
    """Return True if ``resolved`` is filesystem root, HOME, or a parent of HOME."""
    if resolved == resolved.parent:
        return True
    try:
        home_dir = Path.home().resolve()
    except RuntimeError:
        return False
    return resolved == home_dir or resolved in home_dir.parents


def _default_allow_paths() -> tuple[str, ...]:
    """Return built-in cross-platform exempt paths outside the workspace."""
    paths: list[str] = [os.devnull]
    if os.name == "posix":
        paths.extend(("/tmp/**", "/var/tmp/**"))

    tmp_dir = Path(tempfile.gettempdir()).resolve()
    # Never auto-allow filesystem root, home, or a parent of home if TMPDIR is misconfigured.
    if not _is_broad_root_or_home_dir(tmp_dir):
        paths.append(f"{tmp_dir.as_posix()}/**")

    return tuple(dict.fromkeys(paths))


def default_tool_permissions_config() -> dict[str, object]:
    """Return the initial ``permissions.json`` payload seeded for new users."""
    return {
        "shell": {
            "deny": [
                # Destructive disk & root deletes
                "mkfs*",
                "dd * of=/dev/*",
                "diskutil erase*",
                "rm -rf /",
                "rm -fr /",
                "rm -r /",
                "rm -rf ~",
                "rm -rf ~/",
                ":(){ :|:& };:",
            ],
            "confirm": [
                # Unix / shell
                "rm",
                "sudo",
                "doas",
                "chmod -R",
                "chmod --recursive",
                "chown -R",
                "chown --recursive",
                "curl * | sh",
                "curl * | bash",
                "curl * | zsh",
                "wget * | sh",
                "wget * | bash",
                "wget * | zsh",
                # Windows (cmd / PowerShell)
                "rmdir /s",
                "rd /s",
                "del /s",
                "Remove-Item * -Recurse*",
                "diskpart",
                "iwr * | iex",
                "irm * | iex",
                # Dev tools (all OSes)
                "git reset --hard",
                "git push * --force*",
                "git push * -f",
                "git clean * --force",
                "git clean * -f*",
                "npm publish",
                "cargo publish",
                "terraform destroy",
                "kubectl delete",
            ],
        }
    }


def default_policy_path_rules(
    *,
    read_only_roots: Sequence[Path] = (),
) -> tuple[PermissionRule, ...]:
    """Return built-in global policy path rules (commands live in ``permissions.json``)."""
    allow_any = tuple(
        PermissionRule(
            rule_id="default.exempt_outside",
            result=ToolPermission.ALLOW,
            condition=PathCondition(ops=ToolPathOp.ANY, pattern=pattern),
            reason="exempt outside path",
        )
        for pattern in _default_allow_paths()
    )
    allow_read = tuple(
        PermissionRule(
            rule_id="default.session_outputs",
            result=ToolPermission.ALLOW,
            condition=PathCondition(
                ops=ToolPathOp.READ,
                pattern=f"{Path(root).expanduser().resolve().as_posix()}/**",
            ),
            reason="session tool outputs directory",
        )
        for root in read_only_roots
    )
    return (*allow_any, *allow_read)


def default_tool_permissions_shell() -> dict[str, tuple[str, ...]]:
    """Return built-in default shell command rule lists."""
    raw_cmds = default_tool_permissions_config().get("shell")
    if not isinstance(raw_cmds, Mapping):
        return {action.value: () for action in _CONFIG_ACTIONS}
    return {
        action.value: tuple(str(x) for x in raw_cmds.get(action.value, ()))
        for action in _CONFIG_ACTIONS
    }


_CONFIG_ACTIONS = (
    ToolPermission.DENY,
    ToolPermission.CONFIRM,
)

_WILDCARD_SEP_OPS = frozenset({"|", "||", "&&", ";"})

_LEFT_PUNCT_BOUNDARY = r"(?<![^\s;|&('\"`])"

_RIGHT_BOUNDARY = r"(?=$|[\s;|&)'\"`])"


def _escape_wildcard_token(token: str) -> tuple[str, bool, bool]:
    """Convert one wildcard token (``*`` -> ``\\S*``, ``\\*`` -> literal ``*``)."""
    out: list[str] = []
    i = 0
    starts_wild = False
    ends_wild = False
    while i < len(token):
        if token[i] == "\\" and i + 1 < len(token) and token[i + 1] == "*":
            out.append(r"\*")
            ends_wild = False
            i += 2
        elif token[i] == "*":
            if i == 0:
                starts_wild = True
            out.append(r"\S*")
            ends_wild = True
            i += 1
        else:
            out.append(re.escape(token[i]))
            ends_wild = False
            i += 1
    return "".join(out), starts_wild, ends_wild


def _compile_wildcard_phrase(pattern: str) -> str:
    """Compile a human-readable ``deny`` / ``confirm`` wildcard pattern to regex.

    - Standalone ``*`` between tokens matches zero or more arguments on the same line.
    - Inline ``*`` inside a token matches zero or more non-whitespace chars (``\\S*``);
      use ``\\*`` for a literal ``*``.
    - Leading/trailing boundaries prevent accidental partial-word or subpath matches
      (e.g. ``rm`` ignores ``terraform``; ``rm -rf /`` ignores ``rm -rf /tmp/foo``).
    """
    raw_tokens = pattern.split()
    while raw_tokens and raw_tokens[0] == "*":
        raw_tokens.pop(0)
    while raw_tokens and raw_tokens[-1] == "*":
        raw_tokens.pop()
    if not raw_tokens:
        return ""

    tokens: list[str] = []
    for tok in raw_tokens:
        if tok == "*" and tokens and tokens[-1] == "*":
            continue
        tokens.append(tok)

    parts: list[str] = []
    prev_ends_wild = False
    for idx, tok in enumerate(tokens):
        if tok == "*":
            continue
        escaped, starts_wild, ends_wild = _escape_wildcard_token(tok)
        is_op = tok in _WILDCARD_SEP_OPS

        if idx == 0:
            if not is_op and not starts_wild:
                parts.append(
                    r"(?<!\w)" if (tok[0].isalnum() or tok[0] == "_") else _LEFT_PUNCT_BOUNDARY
                )
        else:
            prev = tokens[idx - 1]
            if prev == "*":
                prev_non_wild = tokens[idx - 2]
                if is_op:
                    if prev_non_wild not in _WILDCARD_SEP_OPS and not prev_ends_wild:
                        parts.append(
                            r"(?!\w)"
                            if (prev_non_wild[-1].isalnum() or prev_non_wild[-1] == "_")
                            else _RIGHT_BOUNDARY
                        )
                    parts.append(r"[^\n]*")
                elif prev_non_wild in _WILDCARD_SEP_OPS:
                    parts.append(r"(?:[^\n]*[ \t])?[ \t]*")
                else:
                    parts.append(r"(?:[ \t]+[^\n]*)?[ \t]+")
            elif is_op or prev in _WILDCARD_SEP_OPS:
                parts.append(r"[ \t]*")
            else:
                parts.append(r"[ \t]+")

        parts.append(escaped)
        prev_ends_wild = ends_wild

        if idx == len(tokens) - 1 and not is_op and not ends_wild:
            parts.append(_RIGHT_BOUNDARY)

    return "".join(parts)


def _compile_shell_rule(pattern: str) -> str:
    """Compile one ``permissions.json`` deny/confirm rule into a regex.

    Plain text is the default (never silently treated as regex): a
    case-insensitive wildcard phrase with word/token boundaries (standalone
    ``*`` = 0+ same-line args, inline ``*`` = ``\\S*``). Prefix with ``re:``
    to supply an explicit regular expression.
    """
    if pattern.startswith("re:"):
        return pattern[3:].strip()
    return _compile_wildcard_phrase(pattern)


def _compile_shell_section(
    section: Mapping[str, object],
    *,
    actions: tuple[ToolPermission, ...] = _CONFIG_ACTIONS,
    rule_id_prefix: str = "config",
    warnings: list[str] | None = None,
    raw_patterns: dict[str, list[str]] | None = None,
) -> tuple[PermissionRule, ...]:
    """Compile a shell-rules mapping into validated ``PermissionRule`` items."""
    shell_rules: list[PermissionRule] = []
    for action in actions:
        entries = section.get(action.value)
        if entries is None:
            continue
        if not isinstance(entries, (list, tuple)):
            if warnings is not None:
                warnings.append(f"permissions.json: 'shell.{action.value}' must be a list")
            continue
        for idx, item in enumerate(entries):
            loc = f"shell.{action.value}[{idx}]"
            if isinstance(item, str):
                raw_pat = item
            elif isinstance(item, Mapping) and isinstance(item.get("pattern"), str):
                raw_pat = item["pattern"]
            else:
                raw_pat = ""
            pattern = raw_pat.strip()
            if not pattern:
                if warnings is not None:
                    warnings.append(f"permissions.json: ignored invalid entry at {loc}")
                continue
            compiled = _compile_shell_rule(pattern)
            if not compiled:
                if warnings is not None:
                    warnings.append(f"permissions.json: ignored empty rule at {loc}")
                continue
            if compiled:
                try:
                    re.compile(compiled, re.IGNORECASE)
                except re.error as exc:
                    if warnings is not None:
                        warnings.append(f"permissions.json: ignored invalid regex at {loc}: {exc}")
                    continue
            if raw_patterns is not None:
                raw_patterns.setdefault(action.value, []).append(pattern)
            shell_rules.append(
                PermissionRule(
                    rule_id=f"{rule_id_prefix}.command_{action.value}",
                    result=action,
                    condition=ShellCondition(pattern=compiled),
                    reason=f"configured shell rule {action.value}: {pattern}",
                )
            )
    return tuple(shell_rules)


def validate_tool_shell_pattern(action: str, raw_pattern: object) -> str:
    """Validate and normalize one deny/confirm command rule string."""
    if action not in {perm.value for perm in _CONFIG_ACTIONS}:
        raise ValueError(f"unknown permission action '{action}'")
    if not isinstance(raw_pattern, str) or not raw_pattern.strip():
        raise ValueError(f"{action} rule must be a non-empty string")
    pattern = raw_pattern.strip()
    compiled = _compile_shell_rule(pattern)
    if not compiled:
        raise ValueError(f"invalid {action} rule '{pattern}'")
    try:
        re.compile(compiled, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"invalid regex in {action} rule '{pattern}': {exc}") from exc
    return pattern


def compile_tool_shell_rules(
    shell_rules: Mapping[str, Sequence[str]],
) -> tuple[PermissionRule, ...]:
    """Compile an in-memory shell-rules mapping without touching disk."""
    return _compile_shell_section(shell_rules)


@lru_cache(maxsize=1)
def default_tool_strict_shell_rules() -> tuple[PermissionRule, ...]:
    """Built-in ``deny`` / ``confirm`` command rules for missing config."""
    section = default_tool_permissions_config().get("shell")
    if not isinstance(section, Mapping):
        return ()
    return _compile_shell_section(
        section,
        actions=(ToolPermission.DENY, ToolPermission.CONFIRM),
        rule_id_prefix="default",
    )
