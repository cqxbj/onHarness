"""Built-in policy rules and path/command/MCP matching (single source of truth)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from pathlib import Path

from ..agent import ToolCapability, ToolPermission
from ..atomic_io import atomic_write_bytes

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


@dataclass(frozen=True, slots=True)
class CommandPolicyRule:
    rule_id: str
    action: ToolPermission
    pattern: str
    reason: str
    prefix: tuple[str, ...] = ()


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
# Built-in baseline rules
# ===========================================================================

# ALLOW (read + write): outside-workspace temp dirs and /dev/null never ask.
_ALLOW_PATHS = (
    "/tmp/**",
    "/var/tmp/**",
    "/dev/null",
)


def default_permissions_config() -> dict[str, object]:
    """Return the initial ``permissions.json`` payload seeded for new users."""
    return {
        "commands": {
            "deny": [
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
                "rm",
                "sudo",
                "doas",
                "chmod -R",
                "chmod --recursive",
                "chown -R",
                "chown --recursive",
                "git reset --hard",
                "git push * --force*",
                "git push * -f",
                "git clean * --force",
                "git clean * -f*",
                "npm publish",
                "cargo publish",
                "terraform destroy",
                "kubectl delete",
                "curl * | sh",
                "curl * | bash",
                "curl * | zsh",
                "wget * | sh",
                "wget * | bash",
                "wget * | zsh",
            ],
            "allow": [
                "pwd",
                "ls *",
                "git status *",
                "git diff *",
                "pytest *",
            ],
        }
    }


def ensure_permissions_config(path: Path) -> bool:
    """Create a default ``permissions.json`` if missing; never overwrite existing."""
    if path.exists():
        return False
    raw = (
        json.dumps(default_permissions_config(), ensure_ascii=False, indent=2)
        + "\n"
    ).encode("utf-8")
    atomic_write_bytes(path, raw)
    return True


def default_rules(
    *,
    read_only_roots: Sequence[Path] = (),
) -> PolicyRuleSet:
    """Return built-in default path rules (commands live in ``permissions.json``)."""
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
    allow_read = tuple(
        PathPolicyRule(
            rule_id="default.session_outputs",
            action=ToolPermission.ALLOW,
            ops=PathOp.READ,
            pattern=f"{Path(root).expanduser().resolve().as_posix()}/**",
            reason="session tool outputs directory",
        )
        for root in read_only_roots
    )
    return PolicyRuleSet(paths=(*allow_any, *allow_read))


# ===========================================================================
# Path matching (exact paths and directory subtrees)
# ===========================================================================

# Capability -> matching PathOp values (shell syntax is not parsed -> ANY only).
_CAPABILITY_OPS: dict[ToolCapability, tuple[PathOp, ...]] = {
    ToolCapability.READ_FS: (PathOp.READ, PathOp.ANY),
    ToolCapability.WRITE_FS: (PathOp.WRITE, PathOp.ANY),
    ToolCapability.EXEC_SHELL: (PathOp.ANY,),
}


def match_path_rule(
    rule: PathPolicyRule,
    capability: ToolCapability,
    resolved: Path,
) -> bool:
    """Whether ``rule`` applies to ``capability`` and matches ``resolved``."""
    if rule.ops not in _CAPABILITY_OPS.get(capability, ()):
        return False
    pattern = rule.pattern
    if not pattern.startswith(("/", "~")):
        return False
    is_tree = pattern.endswith("/**")
    prefix = pattern[:-3] if is_tree else pattern
    base = Path(prefix or "/").expanduser().resolve()
    # Case-insensitive comparison on resolved paths (handles macOS symlinks).
    t_parts = tuple(p.casefold() for p in resolved.parts)
    b_parts = tuple(p.casefold() for p in base.parts)
    if is_tree:
        return len(t_parts) >= len(b_parts) and t_parts[: len(b_parts)] == b_parts
    return t_parts == b_parts


# ===========================================================================
# External config loader (permissions.json -> command rules)
# ===========================================================================

_CONFIG_ACTIONS = (
    ToolPermission.DENY,
    ToolPermission.CONFIRM,
    ToolPermission.ALLOW,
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
                    r"(?<!\w)"
                    if (tok[0].isalnum() or tok[0] == "_")
                    else _LEFT_PUNCT_BOUNDARY
                )
        else:
            prev = tokens[idx - 1]
            if prev == "*":
                prev_non_wild = tokens[idx - 2]
                if is_op:
                    if prev_non_wild not in _WILDCARD_SEP_OPS and not prev_ends_wild:
                        parts.append(
                            r"(?!\w)"
                            if (
                                prev_non_wild[-1].isalnum()
                                or prev_non_wild[-1] == "_"
                            )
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


def _compile_command_rule(
    pattern: str, action: ToolPermission
) -> tuple[str, tuple[str, ...]]:
    """Compile a ``permissions.json`` command rule into ``(regex, tokens)``.

    Plain text is the default (never silently treated as regex):
    - ``allow``: token pattern tuple matched per shell segment in ``engine.py``
      (exact match without ``*``; trailing `` *`` allows zero or more args;
      bare ``"*"`` is rejected).
    - ``deny`` / ``confirm``: case-insensitive wildcard phrase with word/token
      boundaries (standalone ``*`` = 0+ same-line args, inline ``*`` = ``\\S*``).
    Prefix with ``re:`` to supply an explicit regular expression.
    """
    if pattern.startswith("re:"):
        return pattern[3:].strip(), ()
    if action is ToolPermission.ALLOW:
        tokens = tuple(tok.lower() for tok in pattern.split())
        if not tokens or all(tok == "*" for tok in tokens):
            return "", ()
        return "", tokens
    return _compile_wildcard_phrase(pattern), ()


def _compile_command_section(
    section: Mapping[str, object],
    *,
    actions: tuple[ToolPermission, ...] = _CONFIG_ACTIONS,
    rule_id_prefix: str = "config",
    warnings: list[str] | None = None,
    raw_patterns: dict[str, list[str]] | None = None,
) -> tuple[CommandPolicyRule, ...]:
    """Compile a ``commands`` mapping into validated ``CommandPolicyRule`` items."""
    commands: list[CommandPolicyRule] = []
    for action in actions:
        entries = section.get(action.value)
        if entries is None:
            continue
        if not isinstance(entries, (list, tuple)):
            if warnings is not None:
                warnings.append(
                    f"permissions.json: 'commands.{action.value}' must be a list"
                )
            continue
        for idx, item in enumerate(entries):
            loc = f"commands.{action.value}[{idx}]"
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
            compiled, prefix = _compile_command_rule(pattern, action)
            if not compiled and not prefix:
                if warnings is not None:
                    warnings.append(f"permissions.json: ignored empty rule at {loc}")
                continue
            if compiled:
                try:
                    re.compile(compiled, re.IGNORECASE)
                except re.error as exc:
                    if warnings is not None:
                        warnings.append(
                            f"permissions.json: ignored invalid regex at {loc}: {exc}"
                        )
                    continue
            if raw_patterns is not None:
                raw_patterns.setdefault(action.value, []).append(pattern)
            commands.append(
                CommandPolicyRule(
                    rule_id=f"{rule_id_prefix}.command_{action.value}",
                    action=action,
                    pattern=compiled,
                    reason=f"configured command {action.value}: {pattern}",
                    prefix=prefix,
                )
            )
    return tuple(commands)


@lru_cache(maxsize=1)
def default_strict_command_rules() -> tuple[CommandPolicyRule, ...]:
    """Built-in ``deny`` / ``confirm`` command rules for missing config."""
    section = default_permissions_config().get("commands")
    if not isinstance(section, Mapping):
        return ()
    return _compile_command_section(
        section,
        actions=(ToolPermission.DENY, ToolPermission.CONFIRM),
        rule_id_prefix="default",
    )


def _parse_permissions_file(
    path: Path,
    warnings: list[str] | None = None,
    *,
    raw_patterns: dict[str, list[str]] | None = None,
) -> tuple[tuple[CommandPolicyRule, ...], bool]:
    """Read ``permissions.json`` and return ``(command_rules, file_loaded_ok)``."""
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

    section = raw.get("commands")
    if section is None:
        return (), True
    if not isinstance(section, Mapping):
        if warnings is not None:
            warnings.append("permissions.json: section 'commands' must be an object")
        return (), True

    return (
        _compile_command_section(
            section, warnings=warnings, raw_patterns=raw_patterns
        ),
        True,
    )


def validate_command_pattern(action: str, raw_pattern: object) -> str:
    """Validate and normalize one command rule string, or raise ``ValueError``."""
    try:
        perm = ToolPermission(action)
    except ValueError as exc:
        raise ValueError(f"unknown permission action '{action}'") from exc
    if not isinstance(raw_pattern, str) or not raw_pattern.strip():
        raise ValueError(f"{action} rule must be a non-empty string")
    pattern = raw_pattern.strip()
    compiled, prefix = _compile_command_rule(pattern, perm)
    if not compiled and not prefix:
        raise ValueError(f"invalid {action} rule '{pattern}'")
    if compiled:
        try:
            re.compile(compiled, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"invalid regex in {action} rule '{pattern}': {exc}") from exc
    return pattern


def compile_command_mapping(
    commands: Mapping[str, Sequence[str]],
) -> tuple[CommandPolicyRule, ...]:
    """Compile an in-memory ``commands`` mapping without touching disk."""
    return _compile_command_section(commands)


def read_permissions_commands(
    path: Path,
) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
    """Return ``({"deny": ..., "confirm": ..., "allow": ...}, warnings)``."""
    raw_lists: dict[str, list[str]] = {a.value: [] for a in _CONFIG_ACTIONS}
    warnings: list[str] = []
    _parse_permissions_file(path, warnings, raw_patterns=raw_lists)
    return (
        {key: tuple(values) for key, values in raw_lists.items()},
        tuple(warnings),
    )


def save_permissions_commands(
    path: Path,
    commands: Mapping[str, Sequence[str]],
) -> dict[str, tuple[str, ...]]:
    """Validate and atomically write ``commands`` to ``permissions.json``."""
    if not isinstance(commands, Mapping):
        raise ValueError("commands must be a mapping")
    normalized: dict[str, list[str]] = {}
    for action in _CONFIG_ACTIONS:
        entries = commands.get(action.value, ())
        if entries is None:
            entries = ()
        if not isinstance(entries, (list, tuple)):
            raise ValueError(f"commands.{action.value} must be a list")
        deduped: list[str] = []
        seen: set[str] = set()
        for item in entries:
            pattern = validate_command_pattern(action.value, item)
            if pattern not in seen:
                seen.add(pattern)
                deduped.append(pattern)
        normalized[action.value] = deduped

    payload: dict[str, object] = {}
    try:
        existing: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        existing = None
    if isinstance(existing, Mapping):
        payload.update(existing)
    payload.pop("_comment", None)
    payload["commands"] = normalized

    raw_bytes = (
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    atomic_write_bytes(path, raw_bytes)
    _PERMISSIONS_CACHE.pop(path, None)
    return {key: tuple(values) for key, values in normalized.items()}


def default_permissions_commands() -> dict[str, tuple[str, ...]]:
    """Return built-in default shell command rule lists."""
    raw_cmds = default_permissions_config().get("commands")
    if not isinstance(raw_cmds, Mapping):
        return {action.value: () for action in _CONFIG_ACTIONS}
    return {
        action.value: tuple(str(x) for x in raw_cmds.get(action.value, ()))
        for action in _CONFIG_ACTIONS
    }


def reset_permissions_commands(path: Path) -> dict[str, tuple[str, ...]]:
    """Reset ``permissions.json`` to built-in defaults."""
    payload = default_permissions_config()
    raw_bytes = (
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    atomic_write_bytes(path, raw_bytes)
    _PERMISSIONS_CACHE.pop(path, None)
    return default_permissions_commands()


def load_permissions_config(
    path: Path,
    warnings: list[str] | None = None,
) -> tuple[CommandPolicyRule, ...]:
    """Load command rules from ``permissions.json``.

    Only the ``commands`` section (``deny`` / ``confirm`` / ``allow``) is read;
    file paths and MCP approvals are governed by code defaults and ``mcp.json``.
    Missing files silently return ``()``; malformed entries are skipped.
    """
    rules, _ok = _parse_permissions_file(path, warnings)
    return rules


_PERMISSIONS_CACHE: dict[
    Path, tuple[tuple[int, int] | None, tuple[CommandPolicyRule, ...] | None]
] = {}


def load_permissions_cached(path: Path) -> tuple[CommandPolicyRule, ...] | None:
    """Load ``permissions.json`` with stat caching; None when missing or unreadable."""
    try:
        st = path.stat()
        sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    cached = _PERMISSIONS_CACHE.get(path)
    if cached is not None and cached[0] == sig:
        return cached[1]
    if sig is None:
        loaded: tuple[CommandPolicyRule, ...] | None = None
    else:
        rules, ok = _parse_permissions_file(path)
        loaded = rules if ok else None
    _PERMISSIONS_CACHE[path] = (sig, loaded)
    return loaded
