"""Permission rule model, defaults, shell pattern compiler, and matcher.

Pure rule/domain definitions: no disk I/O, no decision engine. Values here are
shared by the decision engine (``permissions_decision.py``) and the store
(``permissions_store.py``).
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from pathlib import Path

from ..state.types import ToolCapability, ToolPermission

# ===========================================================================
# Rule model
# ===========================================================================


class ToolPathOp(str, Enum):
    READ = "read"
    WRITE = "write"
    EXEC = "exec"
    ANY = "any"


@dataclass(frozen=True, slots=True)
class ToolPathRule:
    rule_id: str
    action: ToolPermission
    ops: ToolPathOp
    pattern: str
    reason: str
    # Resolved pattern parts cached when the rule is created; excluded from
    # equality/serialization because they are derived from ``pattern``.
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
            parts = tuple(p.casefold() for p in base.parts)
            object.__setattr__(self, "_match_data", (parts, False))
            return
        raw = Path(prefix).expanduser()
        if not raw.is_absolute():
            return
        base = raw.resolve()
        parts = tuple(p.casefold() for p in base.parts)
        object.__setattr__(self, "_match_data", (parts, is_tree))


@dataclass(frozen=True, slots=True)
class ToolShellRule:
    rule_id: str
    action: ToolPermission
    pattern: str
    reason: str


@dataclass(frozen=True, slots=True)
class ToolMcpRule:
    rule_id: str
    action: ToolPermission
    pattern: str
    reason: str


@dataclass(frozen=True, slots=True)
class ToolPermissionRuleSet:
    paths: tuple[ToolPathRule, ...] = ()
    shell: tuple[ToolShellRule, ...] = ()
    mcp: tuple[ToolMcpRule, ...] = ()


EMPTY_TOOL_PERMISSION_RULES = ToolPermissionRuleSet()


def merge_tool_permission_rules(
    existing: ToolPermissionRuleSet,
    added: ToolPermissionRuleSet,
) -> ToolPermissionRuleSet:
    """Combine two tool permission rule sets, preserving order and deduplicating."""
    return ToolPermissionRuleSet(
        paths=tuple(dict.fromkeys((*existing.paths, *added.paths))),
        shell=tuple(dict.fromkeys((*existing.shell, *added.shell))),
        mcp=tuple(dict.fromkeys((*existing.mcp, *added.mcp))),
    )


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


def default_tool_path_rules(
    *,
    read_only_roots: Sequence[Path] = (),
) -> ToolPermissionRuleSet:
    """Return built-in default path rules (commands live in ``permissions.json``)."""
    allow_any = tuple(
        ToolPathRule(
            rule_id="default.exempt_outside",
            action=ToolPermission.ALLOW,
            ops=ToolPathOp.ANY,
            pattern=pattern,
            reason="exempt outside path",
        )
        for pattern in _default_allow_paths()
    )
    allow_read = tuple(
        ToolPathRule(
            rule_id="default.session_outputs",
            action=ToolPermission.ALLOW,
            ops=ToolPathOp.READ,
            pattern=f"{Path(root).expanduser().resolve().as_posix()}/**",
            reason="session tool outputs directory",
        )
        for root in read_only_roots
    )
    return ToolPermissionRuleSet(paths=(*allow_any, *allow_read))


def default_tool_permissions_shell() -> dict[str, tuple[str, ...]]:
    """Return built-in default shell command rule lists."""
    raw_cmds = default_tool_permissions_config().get("shell")
    if not isinstance(raw_cmds, Mapping):
        return {action.value: () for action in _CONFIG_ACTIONS}
    return {
        action.value: tuple(str(x) for x in raw_cmds.get(action.value, ()))
        for action in _CONFIG_ACTIONS
    }


_CAPABILITY_OPS: dict[ToolCapability, tuple[ToolPathOp, ...]] = {
    ToolCapability.READ_FS: (ToolPathOp.READ, ToolPathOp.ANY),
    ToolCapability.WRITE_FS: (ToolPathOp.WRITE, ToolPathOp.ANY),
    ToolCapability.EXEC_SHELL: (ToolPathOp.EXEC, ToolPathOp.ANY),
}


def match_tool_path_rule(
    rule: ToolPathRule,
    capability: ToolCapability,
    resolved: Path,
) -> bool:
    """Whether ``rule`` applies to ``capability`` and matches ``resolved``."""
    if rule.ops not in _CAPABILITY_OPS.get(capability, ()):
        return False
    match_data = rule._match_data
    if match_data is None:
        return False
    base_parts, is_tree = match_data
    # Case-insensitive comparison on resolved paths (handles macOS symlinks).
    t_parts = tuple(p.casefold() for p in resolved.parts)
    if is_tree:
        return len(t_parts) >= len(base_parts) and t_parts[: len(base_parts)] == base_parts
    return t_parts == base_parts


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
) -> tuple[ToolShellRule, ...]:
    """Compile a shell-rules mapping into validated ``ToolShellRule`` items."""
    shell_rules: list[ToolShellRule] = []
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
                ToolShellRule(
                    rule_id=f"{rule_id_prefix}.command_{action.value}",
                    action=action,
                    pattern=compiled,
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
) -> tuple[ToolShellRule, ...]:
    """Compile an in-memory shell-rules mapping without touching disk."""
    return _compile_shell_section(shell_rules)


@lru_cache(maxsize=1)
def default_tool_strict_shell_rules() -> tuple[ToolShellRule, ...]:
    """Built-in ``deny`` / ``confirm`` command rules for missing config."""
    section = default_tool_permissions_config().get("shell")
    if not isinstance(section, Mapping):
        return ()
    return _compile_shell_section(
        section,
        actions=(ToolPermission.DENY, ToolPermission.CONFIRM),
        rule_id_prefix="default",
    )
