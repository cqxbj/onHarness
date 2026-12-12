"""Built-in policy rules and path/command/MCP matching (single source of truth)."""

from __future__ import annotations

import fnmatch
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from pathlib import Path

from .. import config as core_config
from ..agent import ToolCapability, ToolPermission

# Plan mode permits read-only capabilities only (MCP stays excluded).
PLAN_ALLOWED_CAPABILITIES: frozenset[ToolCapability] = frozenset(
    {
        ToolCapability.READ_FS,
        ToolCapability.SKILL,
        ToolCapability.DELEGATE,
        ToolCapability.WEB,
    }
)


class PathOp(str, Enum):
    READ = "read"
    WRITE = "write"
    ANY = "any"


@dataclass(frozen=True, slots=True)
class PathPolicyRule:
    rule_id: str
    action: ToolPermission
    ops: PathOp
    pattern: str
    reason: str
    exclude: tuple[str, ...] = ()
    sandbox: bool = False  # True on DENY prefix rules -> exported to OS sandbox


@dataclass(frozen=True, slots=True)
class CommandPolicyRule:
    rule_id: str
    action: ToolPermission
    pattern: str
    reason: str


@dataclass(frozen=True, slots=True)
class McpPolicyRule:
    rule_id: str
    action: ToolPermission
    pattern: str
    reason: str


@dataclass(frozen=True, slots=True)
class PolicyRuleSet:
    paths: tuple[PathPolicyRule, ...] = ()
    commands: tuple[CommandPolicyRule, ...] = ()
    mcp: tuple[McpPolicyRule, ...] = ()


EMPTY_RULES = PolicyRuleSet()


# ===========================================================================
# Built-in baseline rules (Layer 4; universal defaults, all overridable by
# Layer 3 permissions.json)
# ===========================================================================

# DENY (read + write + OS sandbox): universal personal credential locations.
_DENY_PATHS = (
    "~/.ssh/**",
    "~/.aws/**",
    "~/.gnupg/**",
    "~/.kube/**",
    "~/.netrc",
    "~/.git-credentials",
    "~/.npmrc",
    "~/.pypirc",
    "~/.docker/config.json",
)

# DENY (file-editor write only): keep git metadata safe while shell git works.
_DENY_WRITE_PATHS = (
    "**/.git/**",
)

# CONFIRM (read + write): project-local secret files (templates excluded).
_CONFIRM_PATHS = (
    "**/.env",
    "**/.env.*",
)
_CONFIRM_PATH_EXCLUDES = (
    "**/.env.example",
    "**/.env.sample",
    "**/.env.template",
)

# ALLOW (read + write): outside-workspace temp dirs and /dev/null never ask.
_ALLOW_PATHS = (
    "/tmp/**",
    "/var/tmp/**",
    "/dev/null",
)

# DENY (shell command): purely destructive commands with no legitimate dev use.
_DENY_COMMANDS: tuple[tuple[str, str], ...] = (
    (
        r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",
        "fork bomb denied by default",
    ),
    (
        r"\bmkfs(?:\.\w+)?\b",
        "filesystem formatting denied by default",
    ),
    (
        r"\bdd\b[^\n]*\bof\s*=\s*/dev/",
        "raw block-device write denied by default",
    ),
    (
        r"\brm\b[^\n]*-[A-Za-z]*r[A-Za-z]*[^\n]*\s+(?:/(?:\s|$|\*)|~(?:/?(?:\s|$)))",
        "recursive delete of root or home directory denied by default",
    ),
)

# CONFIRM (shell command): risky commands that occasionally have valid uses.
_CONFIRM_COMMANDS: tuple[tuple[str, str], ...] = (
    (r"\brm\b", "delete files"),
    (r"\b(?:sudo|doas)\b", "privilege escalation"),
    (
        r"\bchmod\s+(?:-[A-Za-z]*R|--recursive)[^\n]*\s/\S*",
        "recursive chmod on absolute path",
    ),
    (
        r"\bchown\s+(?:-[A-Za-z]*R|--recursive)[^\n]*\s/\S*",
        "recursive chown on absolute path",
    ),
    (
        r"\bgit\s+push\b[^\n]*(?:--force(?:-with-lease)?\b|\s-[A-Za-z]*f[A-Za-z]*\b)",
        "git force push",
    ),
    (r"\bgit\s+reset\b[^\n]*--hard\b", "git hard reset"),
    (
        r"\bgit\s+clean\b[^\n]*(?:--force\b|\s-[A-Za-z]*f[A-Za-z]*\b)",
        "git clean untracked files",
    ),
    (
        r"\b(?:curl|wget)\b[^\n]*\|\s*(?:sh|bash|zsh)\b",
        "pipe remote script to shell",
    ),
)

_DEFAULT_COMMAND_RULES = (
    *(
        CommandPolicyRule(
            rule_id="default.shell_denied",
            action=ToolPermission.DENY,
            pattern=pattern,
            reason=reason,
        )
        for pattern, reason in _DENY_COMMANDS
    ),
    *(
        CommandPolicyRule(
            rule_id="default.shell_dangerous",
            action=ToolPermission.CONFIRM,
            pattern=pattern,
            reason=reason,
        )
        for pattern, reason in _CONFIRM_COMMANDS
    ),
)


def default_rules() -> PolicyRuleSet:
    """Return Layer 4 default rules (built dynamically for live HOME/config)."""
    deny_any = tuple(
        PathPolicyRule(
            rule_id="default.sensitive_path",
            action=ToolPermission.DENY,
            ops=PathOp.ANY,
            pattern=pattern,
            reason="sensitive credential path",
            sandbox=True,
        )
        for pattern in (*_DENY_PATHS, str(core_config.user_config_path()))
    )
    deny_write = tuple(
        PathPolicyRule(
            rule_id="default.protected_path",
            action=ToolPermission.DENY,
            ops=PathOp.WRITE,
            pattern=pattern,
            reason="protected path",
        )
        for pattern in _DENY_WRITE_PATHS
    )
    confirm_any = tuple(
        PathPolicyRule(
            rule_id="default.sensitive_file",
            action=ToolPermission.CONFIRM,
            ops=PathOp.ANY,
            pattern=pattern,
            exclude=_CONFIRM_PATH_EXCLUDES,
            reason="project environment secret file",
        )
        for pattern in _CONFIRM_PATHS
    )
    allow_any = tuple(
        PathPolicyRule(
            rule_id="default.exempt_outside",
            action=ToolPermission.ALLOW,
            ops=PathOp.ANY,
            pattern=pattern,
            reason="exempt outside path",
        )
        for pattern in _ALLOW_PATHS
    )
    return PolicyRuleSet(
        paths=(*deny_any, *deny_write, *confirm_any, *allow_any),
        commands=_DEFAULT_COMMAND_RULES,
    )


# ===========================================================================
# Pattern matching
# ===========================================================================


def _resolve_prefix(pattern: str) -> Path | None:
    """Resolve an absolute or ``~`` prefix rule, or return None for globs."""
    if not pattern.startswith(("/", "~")):
        return None
    prefix = pattern[:-3] if pattern.endswith("/**") else pattern
    if any(ch in prefix for ch in ("*", "?", "[")):
        return None
    return Path(prefix or "/").expanduser().resolve()


@lru_cache(maxsize=512)
def _match_segments(parts: tuple[str, ...], pats: tuple[str, ...]) -> bool:
    """Recursively match casefolded path segments with ``**`` support."""
    if not pats:
        return not parts
    if pats[0] == "**":
        return _match_segments(parts, pats[1:]) or (
            bool(parts) and _match_segments(parts[1:], pats)
        )
    return (
        bool(parts)
        and fnmatch.fnmatchcase(parts[0], pats[0])
        and _match_segments(parts[1:], pats[1:])
    )


def _glob_matches(path: Path, pattern: str) -> bool:
    """Case-insensitive glob with ``**`` and leading ``~`` expansion."""
    # Resolve HOME so patterns like "~/.ssh/*" or "~/work/*.env" match resolved
    # absolute paths even when HOME passes through a macOS symlink.
    if pattern == "~":
        expanded = str(Path.home().resolve())
    elif pattern.startswith("~/"):
        expanded = f"{Path.home().resolve()}/{pattern[2:]}"
    else:
        expanded = pattern
    parts = tuple(p.casefold() for p in path.parts if p != "/")
    pats = tuple(p.casefold() for p in expanded.strip("/").split("/") if p)
    if not pats:
        return False
    if _match_segments(parts, pats):
        return True
    return len(pats) >= 2 and pats[-1] == "**" and _match_segments(parts, pats[:-1])


def _pattern_matches(pattern: str, raw: Path, resolved: Path) -> bool:
    base = _resolve_prefix(pattern)
    if base is not None:
        # Case-insensitive subtree check on resolved paths (handles macOS symlinks).
        t_parts = tuple(p.casefold() for p in resolved.parts)
        b_parts = tuple(p.casefold() for p in base.parts)
        return len(t_parts) >= len(b_parts) and t_parts[: len(b_parts)] == b_parts
    return _glob_matches(raw, pattern) or _glob_matches(resolved, pattern)


# Capability -> matching PathOp values (shell syntax is not parsed -> ANY only).
_CAPABILITY_OPS: dict[ToolCapability, tuple[PathOp, ...]] = {
    ToolCapability.READ_FS: (PathOp.READ, PathOp.ANY),
    ToolCapability.WRITE_FS: (PathOp.WRITE, PathOp.ANY),
    ToolCapability.EXEC_SHELL: (PathOp.ANY,),
}


def match_path_rule(
    rule: PathPolicyRule,
    capability: ToolCapability,
    raw: Path,
    resolved: Path,
) -> bool:
    """Whether ``rule`` applies to ``capability`` and matches ``raw``/``resolved``."""
    if rule.ops not in _CAPABILITY_OPS.get(capability, ()):
        return False
    if not _pattern_matches(rule.pattern, raw, resolved):
        return False
    return not any(_pattern_matches(ex, raw, resolved) for ex in rule.exclude)


# ===========================================================================
# Shared consumers (OS sandbox & @file mentions)
# ===========================================================================


def _first_layer_denied(
    path: Path,
    resolved: Path,
    capability: ToolCapability,
    layers: tuple[PolicyRuleSet, ...],
) -> bool:
    """Whether the first matching layer for ``capability`` denies ``path``."""
    for ruleset in layers:
        hits = [
            rule
            for rule in ruleset.paths
            if match_path_rule(rule, capability, path, resolved)
        ]
        if hits:
            return any(rule.action is ToolPermission.DENY for rule in hits)
    return False


def is_protected_path(
    path: Path,
    overrides: PolicyRuleSet = EMPTY_RULES,
    default: PolicyRuleSet | None = None,
) -> bool:
    """Whether ``path`` is denied for read or write under active policy layers.

    Used by ``@file`` mention validation and workspace completion so protected
    metadata (e.g. ``.git``) and configured ``paths.deny`` entries stay excluded
    while honoring Layer 3 overrides.
    """
    base = default if default is not None else default_rules()
    layers = (overrides, base)
    resolved = path.expanduser().resolve()
    return _first_layer_denied(
        path, resolved, ToolCapability.READ_FS, layers
    ) or _first_layer_denied(
        path, resolved, ToolCapability.WRITE_FS, layers
    )


def sandbox_denied_paths(
    default: PolicyRuleSet | None = None,
    overrides: PolicyRuleSet | None = None,
) -> tuple[Path, ...]:
    """Derive resolved absolute paths the OS sandbox must deny."""
    base_rules = default if default is not None else default_rules()
    override_paths = overrides.paths if overrides is not None else ()
    denied: list[Path] = []

    for rule in base_rules.paths:
        if rule.action is not ToolPermission.DENY or not rule.sandbox:
            continue
        target = _resolve_prefix(rule.pattern)
        if target is None:
            continue
        # Drop if Layer 3 explicitly relaxed this path with a non-DENY rule.
        if any(
            ov.action is not ToolPermission.DENY
            and match_path_rule(ov, ToolCapability.EXEC_SHELL, target, target)
            for ov in override_paths
        ):
            continue
        if target not in denied:
            denied.append(target)

    for rule in override_paths:
        if rule.action is not ToolPermission.DENY or rule.ops is not PathOp.ANY:
            continue
        target = _resolve_prefix(rule.pattern)
        if target is not None and target not in denied:
            denied.append(target)

    return tuple(denied)


# ===========================================================================
# External config loader (permissions.json -> Layer 3 PolicyRuleSet)
# ===========================================================================

_CONFIG_ACTIONS = (
    ToolPermission.DENY,
    ToolPermission.CONFIRM,
    ToolPermission.ALLOW,
)


def _iter_section_entries(
    raw: Mapping[str, object],
    section_name: str,
    label: str,
    warnings: list[str] | None,
):
    """Yield ``(action, loc, pattern, reason, item)`` for valid section entries."""
    section = raw.get(section_name)
    if section is None:
        return
    if not isinstance(section, Mapping):
        if warnings is not None:
            warnings.append(f"permissions.json: section '{section_name}' must be an object")
        return
    for action in _CONFIG_ACTIONS:
        entries = section.get(action.value)
        if entries is None:
            continue
        if not isinstance(entries, list):
            if warnings is not None:
                warnings.append(
                    f"permissions.json: '{section_name}.{action.value}' must be a list"
                )
            continue
        for idx, item in enumerate(entries):
            loc = f"{section_name}.{action.value}[{idx}]"
            if isinstance(item, str):
                raw_pat, raw_reason = item, None
            elif isinstance(item, Mapping):
                raw_pat, raw_reason = item.get("pattern"), item.get("reason")
            else:
                raw_pat, raw_reason = None, None
            if not isinstance(raw_pat, str) or not raw_pat.strip():
                if warnings is not None:
                    warnings.append(f"permissions.json: ignored invalid entry at {loc}")
                continue
            pattern = raw_pat.strip()
            reason = (
                raw_reason.strip()
                if isinstance(raw_reason, str) and raw_reason.strip()
                else f"configured {label} {action.value}: {pattern}"
            )
            yield action, loc, pattern, reason, item


def load_permissions_config(
    path: Path,
    warnings: list[str] | None = None,
) -> PolicyRuleSet:
    """Load Layer 3 override rules from ``permissions.json``.

    Missing files silently return ``EMPTY_RULES``. Unreadable or malformed files
    and invalid entries are skipped so startup never crashes, and details are
    appended to ``warnings`` when supplied.
    """
    if not path.exists():
        return EMPTY_RULES
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        if warnings is not None:
            warnings.append(f"permissions.json: could not load {path}: {exc}")
        return EMPTY_RULES
    if not isinstance(raw, Mapping):
        if warnings is not None:
            warnings.append(
                f"permissions.json: top-level value in {path} must be an object"
            )
        return EMPTY_RULES

    paths: list[PathPolicyRule] = []
    for action, loc, pattern, reason, item in _iter_section_entries(
        raw, "paths", "path", warnings
    ):
        ops = PathOp.ANY
        exclude: tuple[str, ...] = ()
        if isinstance(item, Mapping):
            raw_ops = item.get("ops", "any")
            try:
                ops = PathOp(raw_ops.lower()) if isinstance(raw_ops, str) else PathOp("")
            except ValueError:
                if warnings is not None:
                    warnings.append(
                        f"permissions.json: ignored {loc} with invalid ops {raw_ops!r}"
                    )
                continue
            raw_ex = item.get("exclude", ())
            if raw_ex != ():
                if isinstance(raw_ex, list):
                    exclude = tuple(
                        s.strip() for s in raw_ex if isinstance(s, str) and s.strip()
                    )
                elif warnings is not None:
                    warnings.append(
                        f"permissions.json: ignored non-list exclude at {loc}"
                    )
        paths.append(
            PathPolicyRule(
                rule_id=f"config.path_{action.value}",
                action=action,
                ops=ops,
                pattern=pattern,
                reason=reason,
                exclude=exclude,
            )
        )

    commands: list[CommandPolicyRule] = []
    for action, loc, pattern, reason, _item in _iter_section_entries(
        raw, "commands", "command", warnings
    ):
        try:
            re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            if warnings is not None:
                warnings.append(
                    f"permissions.json: ignored invalid regex at {loc}: {exc}"
                )
            continue
        commands.append(
            CommandPolicyRule(
                rule_id=f"config.command_{action.value}",
                action=action,
                pattern=pattern,
                reason=reason,
            )
        )

    mcp = tuple(
        McpPolicyRule(
            rule_id=f"config.mcp_{action.value}",
            action=action,
            pattern=pattern,
            reason=reason,
        )
        for action, _loc, pattern, reason, _item in _iter_section_entries(
            raw, "mcp", "MCP", warnings
        )
    )

    return PolicyRuleSet(paths=tuple(paths), commands=tuple(commands), mcp=mcp)
