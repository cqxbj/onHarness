"""Tool policy engine: mode gate, then one rule table per tool kind.

Flow for every tool call:
  1. ``build_policy_request`` extracts the relevant target (path, command, or MCP).
  2. ``evaluate_policy`` checks mode gates (web off / plan read-only).
  3. Otherwise, each tool kind follows its own simple rule:
     - file tools (read/glob/grep/edit/write): workspace & /tmp allow, outside confirms
     - ``shell``: ``DENY > CONFIRM`` from ``permissions.json``; ``auto`` allows the
       rest, ``build`` checks ``ALLOW`` rules else confirms
     - ``mcp_call``: ``auto`` allows directly; ``build`` checks ``mcp.json``
       ``auto_approve`` else confirms
     - other built-in tools: ``ALLOW``
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ..agent import ApprovalMode, ToolCapability, ToolPermission
from ..tools._base import Tool
from .rules import (
    EMPTY_RULES,
    PLAN_ALLOWED_CAPABILITIES,
    CommandPolicyRule,
    McpPolicyRule,
    PathOp,
    PathPolicyRule,
    PolicyRuleSet,
    default_rules,
    default_strict_command_rules,
    match_path_rule,
)

# Rules that must NEVER be bypassed or memorized by SessionAllows.
_NON_MEMORIZABLE_RULES = frozenset(
    {
        "default.shell_missing_command",
        "config.command_confirm",
        "default.command_confirm",
    }
)

# Strictness order used to pick the winning decision: DENY > CONFIRM > ALLOW.
_STRICTNESS = {
    ToolPermission.ALLOW: 0,
    ToolPermission.CONFIRM: 1,
    ToolPermission.DENY: 2,
}


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    """Resolved path facts for one target (no policy conclusions)."""

    arg_name: str
    raw: str
    resolved: Path
    outside_workspace: bool


@dataclass(frozen=True, slots=True)
class PolicyRequest:
    """Read-only normalized view of one tool call."""

    tool_name: str
    capability: ToolCapability
    targets: tuple[ResolvedTarget, ...] = ()
    shell_command: str | None = None
    mcp_server: str | None = None
    mcp_tool: str | None = None


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    """Structured outcome returned by ``evaluate_policy``."""

    action: ToolPermission
    reason: str
    rule_id: str


# ===========================================================================
# 1. Normalize tool call (read-only)
# ===========================================================================


def build_policy_request(
    tool: Tool,
    args: Mapping[str, object],
    workspace: Path,
) -> PolicyRequest:
    """Resolve path targets and extract shell/MCP fields without mutating args."""
    workspace_root = workspace.resolve()

    def resolve(arg_name: str, raw: str) -> ResolvedTarget:
        resolved = Path(raw).expanduser().resolve()
        return ResolvedTarget(
            arg_name=arg_name,
            raw=raw,
            resolved=resolved,
            outside_workspace=not resolved.is_relative_to(workspace_root),
        )

    targets: list[ResolvedTarget] = []
    if tool.capability in (
        ToolCapability.READ_FS,
        ToolCapability.WRITE_FS,
        ToolCapability.EXEC_SHELL,
    ):
        targets = [
            resolve(arg_name, raw)
            for arg_name in tool.path_args
            if isinstance(raw := args.get(arg_name), str)
            and raw
            and Path(raw).is_absolute()
        ]

    shell_command: str | None = None
    if tool.capability is ToolCapability.EXEC_SHELL and isinstance(
        raw_cmd := args.get("command"), str
    ):
        shell_command = raw_cmd

    mcp_server: str | None = None
    mcp_tool: str | None = None
    if tool.capability is ToolCapability.MCP_CALL:
        if isinstance(raw_s := args.get("server"), str) and raw_s.strip():
            mcp_server = raw_s.strip()
        if isinstance(raw_t := args.get("tool"), str) and raw_t.strip():
            mcp_tool = raw_t.strip()

    return PolicyRequest(
        tool_name=tool.name,
        capability=tool.capability,
        targets=tuple(targets),
        shell_command=shell_command,
        mcp_server=mcp_server,
        mcp_tool=mcp_tool,
    )


# ===========================================================================
# 2. Evaluate policy (mode gate -> one rule per tool kind)
# ===========================================================================


def _check_path(
    target: ResolvedTarget,
    capability: ToolCapability,
    session_allows: PolicyRuleSet,
    default: PolicyRuleSet,
) -> PolicyDecision:
    for rule in default.paths:
        if match_path_rule(rule, capability, target.resolved):
            return PolicyDecision(rule.action, rule.reason, rule.rule_id)
    if not target.outside_workspace:
        return PolicyDecision(
            ToolPermission.ALLOW,
            "target inside the workspace",
            "default.inside_workspace",
        )
    for rule in session_allows.paths:
        if rule.action is ToolPermission.ALLOW and match_path_rule(
            rule, capability, target.resolved
        ):
            return PolicyDecision(rule.action, rule.reason, rule.rule_id)
    return PolicyDecision(
        ToolPermission.CONFIRM,
        "target outside the workspace",
        "default.outside_workspace",
    )


_SAFE_REDIRECTS = ("2>&1", "2>/dev/null")


def _split_simple_shell(command: str) -> list[list[str]] | None:
    """Split a single-line shell command into token segments, or None if unsafe.

    Fail-closed: returns None on newlines, unclosed quotes, command substitution
    (``$(`` or backticks outside single quotes), subshells ``( )``, heredocs
    ``<<``, background ``&``, or file redirections other than ``2>&1`` and
    ``2>/dev/null``. Splits on unquoted ``&&``, ``||``, ``|``, and ``;``.
    """
    if "\n" in command or "\r" in command:
        return None

    segments: list[list[str]] = []
    tokens: list[str] = []
    buf: list[str] = []
    in_token = False
    quote: str | None = None
    i = 0
    n = len(command)

    def flush_token() -> None:
        nonlocal in_token
        if in_token:
            tokens.append("".join(buf))
            buf.clear()
            in_token = False

    def flush_segment() -> bool:
        flush_token()
        if not tokens:
            return False
        segments.append(list(tokens))
        tokens.clear()
        return True

    while i < n:
        ch = command[i]
        if quote == "'":
            if ch == "'":
                quote = None
            else:
                buf.append(ch)
            i += 1
            continue

        if quote == '"':
            if ch == '"':
                quote = None
                i += 1
            elif ch == "\\" and i + 1 < n and command[i + 1] in ('"', "\\", "$", "`"):
                buf.append(command[i + 1])
                i += 2
            elif ch == "`" or (ch == "$" and i + 1 < n and command[i + 1] == "("):
                return None
            else:
                buf.append(ch)
                i += 1
            continue

        if ch.isspace():
            flush_token()
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            in_token = True
            i += 1
            continue
        if ch == "\\":
            if i + 1 >= n:
                return None
            buf.append(command[i + 1])
            in_token = True
            i += 2
            continue
        if ch == "`" or (ch == "$" and i + 1 < n and command[i + 1] == "("):
            return None
        if ch in ("(", ")"):
            return None

        if not in_token:
            matched_safe = False
            for safe in _SAFE_REDIRECTS:
                end = i + len(safe)
                if command.startswith(safe, i) and (
                    end == n
                    or command[end].isspace()
                    or command[end] in (";", "|", "&")
                ):
                    i = end
                    matched_safe = True
                    break
            if matched_safe:
                continue

        if ch in (">", "<"):
            return None

        if ch == ";":
            if not flush_segment():
                return None
            i += 1
            continue
        if ch == "|":
            if not flush_segment():
                return None
            i += 2 if i + 1 < n and command[i + 1] == "|" else 1
            continue
        if ch == "&":
            if i + 1 < n and command[i + 1] == "&":
                if not flush_segment():
                    return None
                i += 2
                continue
            return None

        buf.append(ch)
        in_token = True
        i += 1

    if quote is not None or not flush_segment():
        return None
    return segments


def _matches_command_tokens(
    tokens: list[str], pattern: tuple[str, ...]
) -> bool:
    if pattern[-1] == "*":
        head = pattern[:-1]
        return len(tokens) >= len(head) and all(
            fnmatch.fnmatchcase(tok.lower(), pat)
            for tok, pat in zip(tokens, head)
        )
    return len(tokens) == len(pattern) and all(
        fnmatch.fnmatchcase(tok.lower(), pat)
        for tok, pat in zip(tokens, pattern)
    )


def _check_command(
    command: str | None,
    session_allows: PolicyRuleSet,
    command_rules: tuple[CommandPolicyRule, ...],
    *,
    approval: ApprovalMode = ApprovalMode.BUILD,
) -> PolicyDecision:
    if command is None or not command.strip():
        return PolicyDecision(
            ToolPermission.CONFIRM,
            "shell command is missing",
            "default.shell_missing_command",
        )

    # 1. Global DENY > CONFIRM on the full raw command (never bypassed).
    strict_hits = [
        rule
        for rule in command_rules
        if rule.action is not ToolPermission.ALLOW
        and rule.pattern
        and re.search(rule.pattern, command, re.IGNORECASE) is not None
    ]
    if strict_hits:
        winner = max(strict_hits, key=lambda r: _STRICTNESS[r.action])
        return PolicyDecision(winner.action, winner.reason, winner.rule_id)

    # Auto mode allows any shell command not matched by deny/confirm rules.
    if approval is ApprovalMode.AUTO:
        return PolicyDecision(
            ToolPermission.ALLOW,
            "allowed in auto mode",
            "mode.auto_allow",
        )

    # 2. Explicit regex ALLOW rules on the full raw command.
    for rule in command_rules:
        if (
            rule.action is ToolPermission.ALLOW
            and rule.pattern
            and re.search(rule.pattern, command, re.IGNORECASE) is not None
        ):
            return PolicyDecision(rule.action, rule.reason, rule.rule_id)

    # 3. Plain prefix ALLOW rules: every segment of a safe command must match.
    prefix_allows = [
        rule
        for rule in command_rules
        if rule.action is ToolPermission.ALLOW and rule.prefix
    ]
    if prefix_allows:
        segments = _split_simple_shell(command)
        if segments is not None:
            matched = [
                next(
                    (
                        r
                        for r in prefix_allows
                        if _matches_command_tokens(seg, r.prefix)
                    ),
                    None,
                )
                for seg in segments
            ]
            if all(hit is not None for hit in matched):
                first = matched[0]
                assert first is not None
                return PolicyDecision(first.action, first.reason, first.rule_id)

    # 4. Session exact-command allow memory.
    for rule in session_allows.commands:
        if (
            rule.action is ToolPermission.ALLOW
            and rule.pattern
            and re.search(rule.pattern, command, re.IGNORECASE) is not None
        ):
            return PolicyDecision(rule.action, rule.reason, rule.rule_id)

    return PolicyDecision(
        ToolPermission.CONFIRM,
        "shell command requires confirmation",
        "default.shell",
    )


def _check_mcp(
    request: PolicyRequest,
    session_allows: PolicyRuleSet,
    mcp_auto_approve: Callable[[str], bool] | None,
    *,
    approval: ApprovalMode = ApprovalMode.BUILD,
) -> PolicyDecision:
    if approval is ApprovalMode.AUTO:
        return PolicyDecision(
            ToolPermission.ALLOW,
            "allowed in auto mode",
            "mode.auto_allow",
        )
    server = request.mcp_server or ""
    tool_name = request.mcp_tool or ""
    if server and mcp_auto_approve is not None and mcp_auto_approve(server):
        return PolicyDecision(
            ToolPermission.ALLOW,
            "auto-approved MCP server",
            "default.mcp_auto_approve",
        )
    mcp_key = f"{server}/{tool_name}".casefold()
    for rule in session_allows.mcp:
        if rule.action is ToolPermission.ALLOW and fnmatch.fnmatchcase(
            mcp_key, rule.pattern.casefold()
        ):
            return PolicyDecision(rule.action, rule.reason, rule.rule_id)
    return PolicyDecision(
        ToolPermission.CONFIRM,
        "external MCP tool call",
        "default.mcp_call",
    )


def evaluate_policy(
    request: PolicyRequest,
    *,
    approval: ApprovalMode,
    web_search_enabled: bool = True,
    session_allows: PolicyRuleSet = EMPTY_RULES,
    command_rules: tuple[CommandPolicyRule, ...] = (),
    default_ruleset: PolicyRuleSet | None = None,
    mcp_auto_approve: Callable[[str], bool] | None = None,
) -> PolicyDecision:
    """Evaluate one tool call and return the resulting decision."""
    if not web_search_enabled and request.capability is ToolCapability.WEB:
        return PolicyDecision(
            ToolPermission.DENY,
            f"tool '{request.tool_name}' is disabled for this session",
            "mode.web_disabled",
        )
    if (
        approval is ApprovalMode.PLAN
        and request.capability not in PLAN_ALLOWED_CAPABILITIES
    ):
        return PolicyDecision(
            ToolPermission.DENY,
            (
                f"tool '{request.tool_name}' is not available in plan "
                "mode. Switch to build or auto to make changes."
            ),
            "mode.plan_readonly",
        )

    default = default_ruleset if default_ruleset is not None else default_rules()

    if request.capability is ToolCapability.MCP_CALL:
        return _check_mcp(
            request,
            session_allows,
            mcp_auto_approve,
            approval=approval,
        )
    if request.capability is ToolCapability.EXEC_SHELL:
        decisions = [
            _check_command(
                request.shell_command,
                session_allows,
                command_rules,
                approval=approval,
            ),
            *(
                _check_path(target, request.capability, session_allows, default)
                for target in request.targets
            ),
        ]
        return max(decisions, key=lambda d: _STRICTNESS[d.action])
    if request.targets:
        decisions = [
            _check_path(target, request.capability, session_allows, default)
            for target in request.targets
        ]
        return max(decisions, key=lambda d: _STRICTNESS[d.action])
    return PolicyDecision(
        ToolPermission.ALLOW, "allowed by default", "default.allow"
    )


def preview_command_policy(
    command: str,
    command_rules: tuple[CommandPolicyRule, ...] | None = (),
) -> dict[str, dict[str, str]]:
    """Evaluate one shell command across ``plan``, ``build``, and ``auto``.

    Pass ``command_rules=None`` when ``permissions.json`` is unavailable:
    ``plan`` / ``build`` confirm everything with ``()``, while ``auto``
    falls back to ``default_strict_command_rules()`` to match live sessions.
    """
    request = PolicyRequest(
        tool_name="shell",
        capability=ToolCapability.EXEC_SHELL,
        shell_command=command,
    )
    outcomes: dict[str, dict[str, str]] = {}
    for mode in (ApprovalMode.PLAN, ApprovalMode.BUILD, ApprovalMode.AUTO):
        rules = (
            default_strict_command_rules()
            if command_rules is None and mode is ApprovalMode.AUTO
            else (command_rules or ())
        )
        dec = evaluate_policy(
            request,
            approval=mode,
            command_rules=rules,
        )
        outcomes[mode.value] = {
            "action": dec.action.value,
            "reason": dec.reason,
            "rule_id": dec.rule_id,
        }
    return outcomes


def merge_rule_sets(
    existing: PolicyRuleSet,
    added: PolicyRuleSet,
) -> PolicyRuleSet:
    """Combine two rule sets while preserving order and removing duplicates."""
    return PolicyRuleSet(
        paths=tuple(dict.fromkeys((*existing.paths, *added.paths))),
        commands=tuple(dict.fromkeys((*existing.commands, *added.commands))),
        mcp=tuple(dict.fromkeys((*existing.mcp, *added.mcp))),
    )


def _path_allow_rules(
    request: PolicyRequest,
    default: PolicyRuleSet,
) -> tuple[PathPolicyRule, ...]:
    path_rules: list[PathPolicyRule] = []
    home_root = Path.home().resolve()
    ops = (
        PathOp.READ
        if request.capability is ToolCapability.READ_FS
        else PathOp.WRITE
        if request.capability is ToolCapability.WRITE_FS
        else PathOp.ANY
    )
    for target in request.targets:
        t_dec = _check_path(target, request.capability, EMPTY_RULES, default)
        if t_dec.action is not ToolPermission.CONFIRM:
            continue
        resolved = target.resolved
        # Never allow memorizing filesystem root (/) or user HOME (~).
        if resolved == resolved.parent or resolved == home_root:
            continue
        is_dir_target = resolved.is_dir() or (
            request.tool_name in ("glob", "grep") and not resolved.is_file()
        )
        pattern = (
            f"{resolved.as_posix()}/**" if is_dir_target else resolved.as_posix()
        )
        path_rules.append(
            PathPolicyRule(
                rule_id="session.allow_path",
                action=ToolPermission.ALLOW,
                ops=ops,
                pattern=pattern,
                reason=f"allowed {pattern} for this session",
            )
        )
    return tuple(path_rules)


def derive_session_allow_rules(
    request: PolicyRequest,
    decision: PolicyDecision,
    *,
    approval: ApprovalMode = ApprovalMode.BUILD,
    command_rules: tuple[CommandPolicyRule, ...] = (),
    default_ruleset: PolicyRuleSet | None = None,
) -> PolicyRuleSet:
    """Derive exact, conservative session-scoped ALLOW rules for a CONFIRM call.

    Principle: remember only what was requested — exact file paths for files
    (never widening to a parent directory), target directories for directory
    calls (forbidding filesystem root and HOME), and exact ``server/tool`` for
    MCP. High-risk shell commands and sensitive files are never memorized.
    """
    if (
        decision.action is not ToolPermission.CONFIRM
        or decision.rule_id in _NON_MEMORIZABLE_RULES
    ):
        return EMPTY_RULES

    default = default_ruleset if default_ruleset is not None else default_rules()

    if request.capability is ToolCapability.EXEC_SHELL:
        cmd_dec = _check_command(
            request.shell_command, EMPTY_RULES, command_rules, approval=approval
        )
        if cmd_dec.rule_id in _NON_MEMORIZABLE_RULES:
            return EMPTY_RULES
        cmd_rules: tuple[CommandPolicyRule, ...] = ()
        if (
            cmd_dec.action is ToolPermission.CONFIRM
            and request.shell_command
            and request.shell_command.strip()
        ):
            exact = request.shell_command.strip()
            cmd_rules = (
                CommandPolicyRule(
                    rule_id="session.allow_shell",
                    action=ToolPermission.ALLOW,
                    pattern=rf"\A\s*{re.escape(exact)}\s*\Z",
                    reason="allowed exact shell command for this session",
                ),
            )
        path_rules = _path_allow_rules(request, default)
        if not cmd_rules and not path_rules:
            return EMPTY_RULES
        return PolicyRuleSet(paths=path_rules, commands=cmd_rules)

    if (
        request.capability is ToolCapability.MCP_CALL
        and request.mcp_server
        and request.mcp_tool
    ):
        pattern = f"{request.mcp_server}/{request.mcp_tool}"
        return PolicyRuleSet(
            mcp=(
                McpPolicyRule(
                    rule_id="session.allow_mcp",
                    action=ToolPermission.ALLOW,
                    pattern=pattern,
                    reason=f"allowed {pattern} for this session",
                ),
            )
        )

    path_rules = _path_allow_rules(request, default)
    if not path_rules:
        return EMPTY_RULES
    return PolicyRuleSet(paths=path_rules)
