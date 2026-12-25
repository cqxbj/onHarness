"""Minimal permission model, shell wildcard matcher, and 5-step decision engine.

This is a cooperative guardrail for an educational harness — NOT an OS sandbox.
Shell rules match command text only (bypassable via scripts, quoting, or other
tools) and are meant to catch accidental destructive commands.

Modes (``ApprovalMode``):
- ``plan``:  read-only; ``write`` and ``exec`` are denied.
- ``edit``:  ``read``, in-workspace file writes, and project memories
             (``<workspace>/.on-harness/memories/``) run automatically;
             outside-workspace file writes, user memories, ``shell``,
             and ``mcp_call`` ask for confirmation.
- ``build``: allowed by default; ``permissions.json`` shell ``deny`` /
             ``confirm`` rules still apply.

Decision pipeline (``decide_permission``):
1. Feature gate  — ``requires_web`` tools denied when ``web_search_enabled`` is off.
2. Mode gate     — ``plan`` denies non-``read`` tools.
3. Shell rules   — ``deny`` blocks, ``confirm`` asks (never memorizable).
4. Session allow — exact in-memory ``(tool_name, target)`` grants skip asking.
5. Mode default  — consult the mode table above.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..state.types import ApprovalMode, ToolCapability, ToolPermission

CONFIG_ACTIONS: tuple[ToolPermission, ...] = (
    ToolPermission.DENY,
    ToolPermission.CONFIRM,
)

# ---------------------------------------------------------------------------
# Rules and decision types
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShellRule:
    """One compiled shell ``deny`` or ``confirm`` rule."""

    result: ToolPermission
    pattern: str
    compiled: re.Pattern[str]

    def matches(self, command: str) -> bool:
        return self.compiled.search(command) is not None


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    """Outcome returned by ``decide_permission``."""

    result: ToolPermission
    reason: str
    rule_id: str
    stage: str
    memorizable: bool = False


# ---------------------------------------------------------------------------
# Default shell rules (seeded into permissions.json on first run)
# ---------------------------------------------------------------------------


def default_permissions_config() -> dict[str, object]:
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


def default_shell_patterns() -> dict[str, tuple[str, ...]]:
    """Return built-in default shell rule pattern lists."""
    section = default_permissions_config().get("shell")
    if not isinstance(section, Mapping):
        return {action.value: () for action in CONFIG_ACTIONS}
    return {
        action.value: tuple(str(x) for x in section.get(action.value, ()))
        for action in CONFIG_ACTIONS
    }


# ---------------------------------------------------------------------------
# Wildcard phrase matcher (shell commands only)
# ---------------------------------------------------------------------------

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
    """Compile a shell wildcard phrase to a case-insensitive regex.

    - Standalone ``*`` matches zero or more arguments on the same line.
    - Inline ``*`` inside a token matches non-whitespace chars (``\\S*``);
      ``\\*`` matches a literal ``*``.
    - Word/punctuation boundaries prevent partial-word or subpath accidents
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


def validate_shell_pattern(action: str, raw_pattern: object) -> str:
    """Validate and normalize one ``deny`` / ``confirm`` wildcard rule."""
    if action not in {perm.value for perm in CONFIG_ACTIONS}:
        raise ValueError(f"unknown permission action '{action}'")
    if not isinstance(raw_pattern, str) or not raw_pattern.strip():
        raise ValueError(f"{action} rule must be a non-empty string")
    pattern = raw_pattern.strip()
    compiled = _compile_wildcard_phrase(pattern)
    if not compiled:
        raise ValueError(f"invalid {action} rule '{pattern}'")
    try:
        re.compile(compiled, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"invalid {action} rule '{pattern}': {exc}") from exc
    return pattern


def compile_shell_rules(
    shell_rules: Mapping[str, Sequence[str]],
    *,
    warnings: list[str] | None = None,
    raw_patterns: dict[str, list[str]] | None = None,
) -> tuple[ShellRule, ...]:
    """Compile a ``{"deny": [...], "confirm": [...]}`` mapping into ``ShellRule`` items."""
    rules: list[ShellRule] = []
    for action in CONFIG_ACTIONS:
        entries = shell_rules.get(action.value)
        if entries is None:
            continue
        if not isinstance(entries, (list, tuple)):
            if warnings is not None:
                warnings.append(f"permissions.json: 'shell.{action.value}' must be a list")
            continue
        for idx, item in enumerate(entries):
            loc = f"shell.{action.value}[{idx}]"
            if not isinstance(item, str) or not item.strip():
                if warnings is not None:
                    warnings.append(f"permissions.json: ignored invalid entry at {loc}")
                continue
            pattern = item.strip()
            regex = _compile_wildcard_phrase(pattern)
            if not regex:
                if warnings is not None:
                    warnings.append(f"permissions.json: ignored empty rule at {loc}")
                continue
            try:
                compiled = re.compile(regex, re.IGNORECASE)
            except re.error as exc:
                if warnings is not None:
                    warnings.append(f"permissions.json: ignored invalid rule at {loc}: {exc}")
                continue
            if raw_patterns is not None:
                raw_patterns.setdefault(action.value, []).append(pattern)
            rules.append(ShellRule(result=action, pattern=pattern, compiled=compiled))
    return tuple(rules)


@lru_cache(maxsize=1)
def default_shell_rules() -> tuple[ShellRule, ...]:
    """Compiled built-in shell rules used when ``permissions.json`` is missing/invalid."""
    section = default_permissions_config().get("shell")
    if not isinstance(section, Mapping):
        return ()
    return compile_shell_rules(section)


# ---------------------------------------------------------------------------
# Path and session-allow helpers
# ---------------------------------------------------------------------------


def _resolve_path(raw: str) -> Path:
    return Path(raw).expanduser().resolve()


def _is_broad_root_or_home_dir(resolved: Path) -> bool:
    """Return True if ``resolved`` is filesystem root, HOME, or a parent of HOME."""
    if resolved == resolved.parent:
        return True
    try:
        home_dir = Path.home().resolve()
    except RuntimeError:
        return False
    return resolved == home_dir or resolved in home_dir.parents


def _tool_file_paths(tool, args: Mapping[str, object]) -> tuple[Path, ...]:
    """Extract resolved absolute path arguments declared on ``tool.path_args``."""
    resolved: list[Path] = []
    for arg_name in tool.path_args:
        raw = args.get(arg_name)
        if isinstance(raw, str) and raw and Path(raw).is_absolute():
            resolved.append(_resolve_path(raw))
    return tuple(resolved)


def _match_shell_rule(
    command: str,
    shell_rules: Sequence[ShellRule],
) -> ShellRule | None:
    """Return the strictest matching shell rule (``deny`` beats ``confirm``)."""
    confirm_hit: ShellRule | None = None
    for rule in shell_rules:
        if not rule.matches(command):
            continue
        if rule.result is ToolPermission.DENY:
            return rule
        if confirm_hit is None:
            confirm_hit = rule
    return confirm_hit


def session_allow_key(
    tool,
    args: Mapping[str, object],
    workspace: Path,
) -> tuple[str, str] | None:
    """Return the exact in-memory ``(tool_name, target)`` key, or ``None``.

    - File write tools (``write``/``edit``/``multi_edit``): exact non-directory
      file path only (never widens to a directory or another tool).
    - ``shell``: resolved workdir + exact trimmed command.
    - ``mcp_call``: exact ``server/tool``.
    - Everything else (e.g. ``memory_write``): not memorizable.
    """
    if tool.capability is ToolCapability.WRITE and tool.path_args:
        paths = _tool_file_paths(tool, args)
        if len(paths) != 1:
            return None
        target = paths[0]
        if target.is_dir() or _is_broad_root_or_home_dir(target):
            return None
        return (tool.name, target.as_posix())

    if tool.name == "shell":
        raw_cmd = args.get("command")
        if not isinstance(raw_cmd, str) or not raw_cmd.strip():
            return None
        raw_workdir = args.get("workdir")
        if isinstance(raw_workdir, str) and raw_workdir and Path(raw_workdir).is_absolute():
            workdir = _resolve_path(raw_workdir).as_posix()
        else:
            workdir = workspace.resolve().as_posix()
        return ("shell", f"{workdir}::{raw_cmd.strip()}")

    if tool.name == "mcp_call":
        server = args.get("server")
        mcp_tool = args.get("tool")
        if (
            isinstance(server, str)
            and server.strip()
            and isinstance(mcp_tool, str)
            and mcp_tool.strip()
        ):
            return ("mcp_call", f"{server.strip()}/{mcp_tool.strip()}")
        return None

    return None


# ---------------------------------------------------------------------------
# 5-step decision engine
# ---------------------------------------------------------------------------


def decide_permission(
    tool,
    args: Mapping[str, object],
    *,
    workspace: Path,
    mode: ApprovalMode,
    shell_rules: Sequence[ShellRule] = (),
    session_allows: frozenset[tuple[str, str]] | set[tuple[str, str]] = frozenset(),
    web_search_enabled: bool = True,
    workspace_is_resolved: bool = False,
    memory_scope: str | None = None,
) -> PermissionDecision:
    """Evaluate one tool call through the 5-step permission pipeline."""
    # Step 1: feature gate (web tools require web_search_enabled).
    if tool.requires_web and not web_search_enabled:
        return PermissionDecision(
            ToolPermission.DENY,
            f"tool '{tool.name}' is disabled for this session",
            "feature.web_disabled",
            stage="feature_gate",
            memorizable=False,
        )

    # Step 2: mode gate (plan is strictly read-only).
    if mode is ApprovalMode.PLAN and tool.capability is not ToolCapability.READ:
        return PermissionDecision(
            ToolPermission.DENY,
            (
                f"tool '{tool.name}' is not available in plan mode. "
                "Switch to edit or build to make changes."
            ),
            "mode.plan_readonly",
            stage="mode_gate",
            memorizable=False,
        )

    # Step 3: shell rules (deny blocks, confirm always asks and is not memorizable).
    if tool.name == "shell":
        raw_cmd = args.get("command")
        if not isinstance(raw_cmd, str) or not raw_cmd.strip():
            return PermissionDecision(
                ToolPermission.CONFIRM,
                "shell command is missing",
                "default.shell_missing_command",
                stage="mode_default",
                memorizable=False,
            )
        hit = _match_shell_rule(raw_cmd, shell_rules)
        if hit is not None:
            action = hit.result
            return PermissionDecision(
                action,
                f"configured shell rule {action.value}: {hit.pattern}",
                f"shell.{action.value}",
                stage="rule",
                memorizable=False,
            )

    # Fail-closed if a file write tool lacks a valid absolute path.
    file_paths: tuple[Path, ...] = ()
    if tool.capability is ToolCapability.WRITE and tool.path_args:
        file_paths = _tool_file_paths(tool, args)
        if not file_paths:
            return PermissionDecision(
                ToolPermission.CONFIRM,
                "target path is missing or invalid",
                "default.missing_target",
                stage="mode_default",
                memorizable=False,
            )

    # Step 4: in-memory session allow for exact (tool_name, target).
    allow_key = session_allow_key(tool, args, workspace)
    if allow_key is not None and allow_key in session_allows:
        return PermissionDecision(
            ToolPermission.ALLOW,
            "allowed for this session",
            "session.allow",
            stage="session_allow",
            memorizable=False,
        )

    # Step 5: mode default table.
    if tool.capability is ToolCapability.READ:
        return PermissionDecision(
            ToolPermission.ALLOW,
            "read-only tool",
            "default.read",
            stage="mode_default",
            memorizable=False,
        )

    if mode is ApprovalMode.BUILD:
        return PermissionDecision(
            ToolPermission.ALLOW,
            "allowed in build mode",
            "mode.build_allow",
            stage="mode_default",
            memorizable=False,
        )

    # Remaining mode is EDIT.
    if tool.capability is ToolCapability.WRITE and file_paths:
        workspace_root = workspace if workspace_is_resolved else workspace.resolve()
        if all(path.is_relative_to(workspace_root) for path in file_paths):
            return PermissionDecision(
                ToolPermission.ALLOW,
                "file target inside the workspace",
                "default.inside_workspace",
                stage="mode_default",
                memorizable=False,
            )
        return PermissionDecision(
            ToolPermission.CONFIRM,
            "file target outside the workspace",
            "default.outside_workspace",
            stage="mode_default",
            memorizable=allow_key is not None,
        )

    if tool.capability is ToolCapability.WRITE:
        # Project-scoped memories live under <workspace>/.on-harness/memories/.
        if memory_scope == "project":
            return PermissionDecision(
                ToolPermission.ALLOW,
                "project memory inside the workspace",
                "default.project_memory",
                stage="mode_default",
                memorizable=False,
            )
        # User-wide or unknown-scope memories ask every time in edit mode.
        return PermissionDecision(
            ToolPermission.CONFIRM,
            "changing user-wide memories requires confirmation",
            "default.memory_write",
            stage="mode_default",
            memorizable=False,
        )

    # EXEC tools (shell / mcp_call) always ask in edit mode.
    if tool.name == "shell":
        return PermissionDecision(
            ToolPermission.CONFIRM,
            "shell command requires confirmation",
            "default.shell",
            stage="mode_default",
            memorizable=allow_key is not None,
        )
    return PermissionDecision(
        ToolPermission.CONFIRM,
        "external MCP tool call",
        "default.mcp_call",
        stage="mode_default",
        memorizable=allow_key is not None,
    )
