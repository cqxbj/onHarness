"""Pure permission decision engine: normalize a tool call and decide ALLOW/CONFIRM/DENY.

No permission-file I/O, caching, or ambient state: callers pass the rule sets,
shell rules, and approval mode explicitly.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ..state.types import ApprovalMode, ToolCapability, ToolPermission
from .permissions_rules import (
    EMPTY_TOOL_PERMISSION_RULES,
    ToolMcpRule,
    ToolPathOp,
    ToolPathRule,
    ToolPermissionRuleSet,
    ToolShellRule,
    _is_broad_root_or_home_dir,
    default_tool_path_rules,
    match_tool_path_rule,
)

# ===========================================================================
# Request / decision contracts
# ===========================================================================


PLAN_ALLOWED_TOOL_CAPABILITIES: frozenset[ToolCapability] = frozenset(
    {
        ToolCapability.READ_FS,
        ToolCapability.SKILL,
        ToolCapability.DELEGATE,
        ToolCapability.WEB,
        ToolCapability.ASK_USER,
        ToolCapability.TODO,
        ToolCapability.MEMORY_READ,
        ToolCapability.HOST_READ,
    }
)


@dataclass(frozen=True, slots=True)
class ToolResolvedTarget:
    """Resolved path facts for one target (no policy conclusions)."""

    arg_name: str
    raw: str
    resolved: Path
    outside_workspace: bool


@dataclass(frozen=True, slots=True)
class ToolPermissionRequest:
    """Read-only normalized view of one tool call."""

    tool_name: str
    capability: ToolCapability
    targets: tuple[ToolResolvedTarget, ...] = ()
    shell_command: str | None = None
    mcp_server: str | None = None
    mcp_tool: str | None = None
    requires_web: bool = False
    require_confirmation: bool = True


@dataclass(frozen=True, slots=True)
class ToolPermissionDecision:
    """Structured outcome returned by ``decide_tool_permission``.

    ``stage`` names the decision branch (stable value such as ``"rule"`` or
    ``"session_allow"``); ``rule_id`` remains an opaque identifier for display
    and debugging.
    """

    action: ToolPermission
    reason: str
    rule_id: str
    stage: str


_NON_MEMORIZABLE_RULES = frozenset(
    {
        "default.shell_missing_command",
        "config.command_confirm",
        "default.command_confirm",
        "default.memory_write",
        "default.host_action",
    }
)

# Strictness order used to pick the winning decision: DENY > CONFIRM > ALLOW.
_STRICTNESS = {
    ToolPermission.ALLOW: 0,
    ToolPermission.CONFIRM: 1,
    ToolPermission.DENY: 2,
}

# Stable decision-branch labels exposed in preview results. UIs map these to
# policy stages without parsing rule_id strings.
_STAGE_MODE_GATE = "mode_gate"
_STAGE_RULE = "rule"
_STAGE_SESSION_ALLOW = "session_allow"
_STAGE_AUTO_ALLOW = "auto_allow"
_STAGE_UNMATCHED = "unmatched"
_STAGE_MISSING_COMMAND = "missing_command"
_STAGE_DEFAULT_ALLOW = "default_allow"


_AUTO_ALLOW_DECISION = ToolPermissionDecision(
    ToolPermission.ALLOW,
    "allowed in auto mode",
    "mode.auto_allow",
    stage=_STAGE_AUTO_ALLOW,
)


def build_tool_permission_request(
    tool,
    args: Mapping[str, object],
    workspace: Path,
    *,
    workspace_is_resolved: bool = False,
) -> ToolPermissionRequest:
    """Resolve path targets and extract shell/MCP fields without mutating args."""
    workspace_root = workspace if workspace_is_resolved else workspace.resolve()
    capability = tool.capability
    resolver = getattr(tool, "capability_for_args", None)
    if resolver is not None:
        try:
            capability = resolver(args)
        except Exception:  # noqa: BLE001 - resolver failure falls back safely
            capability = tool.capability

    def resolve(arg_name: str, raw: str) -> ToolResolvedTarget:
        resolved = Path(raw).expanduser().resolve()
        return ToolResolvedTarget(
            arg_name=arg_name,
            raw=raw,
            resolved=resolved,
            outside_workspace=not resolved.is_relative_to(workspace_root),
        )

    targets: list[ToolResolvedTarget] = []
    if capability in (
        ToolCapability.READ_FS,
        ToolCapability.WRITE_FS,
        ToolCapability.EXEC_SHELL,
    ):
        targets = [
            resolve(arg_name, raw)
            for arg_name in tool.path_args
            if isinstance(raw := args.get(arg_name), str) and raw and Path(raw).is_absolute()
        ]

    shell_command: str | None = None
    if capability is ToolCapability.EXEC_SHELL and isinstance(
        raw_cmd := args.get("command"), str
    ):
        shell_command = raw_cmd

    mcp_server: str | None = None
    mcp_tool: str | None = None
    if capability is ToolCapability.MCP_CALL:
        if isinstance(raw_s := args.get("server"), str) and raw_s.strip():
            mcp_server = raw_s.strip()
        if isinstance(raw_t := args.get("tool"), str) and raw_t.strip():
            mcp_tool = raw_t.strip()

    return ToolPermissionRequest(
        tool_name=tool.name,
        capability=capability,
        targets=tuple(targets),
        shell_command=shell_command,
        mcp_server=mcp_server,
        mcp_tool=mcp_tool,
        requires_web=bool(getattr(tool, "requires_web", False)),
        require_confirmation=bool(getattr(tool, "require_confirmation", True)),
    )


def _check_tool_path(
    target: ToolResolvedTarget,
    capability: ToolCapability,
    session_allows: ToolPermissionRuleSet,
    default: ToolPermissionRuleSet,
    approval: ApprovalMode = ApprovalMode.CONFIRM,
) -> ToolPermissionDecision:
    for rule in default.paths:
        if match_tool_path_rule(rule, capability, target.resolved):
            return ToolPermissionDecision(
                rule.action,
                rule.reason,
                rule.rule_id,
                stage=_STAGE_RULE,
            )
    if not target.outside_workspace:
        return ToolPermissionDecision(
            ToolPermission.ALLOW,
            "target inside the workspace",
            "default.inside_workspace",
            stage=_STAGE_DEFAULT_ALLOW,
        )
    if approval is ApprovalMode.AUTO:
        return _AUTO_ALLOW_DECISION
    for rule in session_allows.paths:
        if rule.action is ToolPermission.ALLOW and match_tool_path_rule(
            rule, capability, target.resolved
        ):
            return ToolPermissionDecision(
                rule.action,
                rule.reason,
                rule.rule_id,
                stage=_STAGE_SESSION_ALLOW,
            )
    return ToolPermissionDecision(
        ToolPermission.CONFIRM,
        "target outside the workspace",
        "default.outside_workspace",
        stage=_STAGE_UNMATCHED,
    )


def _check_tool_shell(
    command: str | None,
    session_allows: ToolPermissionRuleSet,
    shell_rules: tuple[ToolShellRule, ...],
    *,
    approval: ApprovalMode = ApprovalMode.CONFIRM,
) -> ToolPermissionDecision:
    if command is None or not command.strip():
        return ToolPermissionDecision(
            ToolPermission.CONFIRM,
            "shell command is missing",
            "default.shell_missing_command",
            stage=_STAGE_MISSING_COMMAND,
        )

    # 1. Global DENY > CONFIRM on the full raw command (never bypassed).
    strict_hits = [
        rule
        for rule in shell_rules
        if rule.action is not ToolPermission.ALLOW
        and rule.pattern
        and re.search(rule.pattern, command, re.IGNORECASE) is not None
    ]
    if strict_hits:
        winner = max(strict_hits, key=lambda r: _STRICTNESS[r.action])
        return ToolPermissionDecision(
            winner.action,
            winner.reason,
            winner.rule_id,
            stage=_STAGE_RULE,
        )

    # Auto mode allows any shell command not matched by deny/confirm rules.
    if approval is ApprovalMode.AUTO:
        return _AUTO_ALLOW_DECISION

    # 2. Confirm mode: only an explicit session allow bypasses confirmation.
    # Configured allow rules are intentionally ignored here.
    for rule in session_allows.shell:
        if (
            rule.action is ToolPermission.ALLOW
            and rule.pattern
            and re.search(rule.pattern, command, re.IGNORECASE) is not None
        ):
            return ToolPermissionDecision(
                rule.action,
                rule.reason,
                rule.rule_id,
                stage=_STAGE_SESSION_ALLOW,
            )

    return ToolPermissionDecision(
        ToolPermission.CONFIRM,
        "shell command requires confirmation",
        "default.shell",
        stage=_STAGE_UNMATCHED,
    )


def _check_tool_mcp(
    request: ToolPermissionRequest,
    session_allows: ToolPermissionRuleSet,
    mcp_auto_approved: bool,
    *,
    approval: ApprovalMode = ApprovalMode.CONFIRM,
) -> ToolPermissionDecision:
    if approval is ApprovalMode.AUTO:
        return _AUTO_ALLOW_DECISION
    server = request.mcp_server or ""
    tool_name = request.mcp_tool or ""
    if server and mcp_auto_approved:
        return ToolPermissionDecision(
            ToolPermission.ALLOW,
            "auto-approved MCP server",
            "default.mcp_auto_approve",
            stage=_STAGE_RULE,
        )
    mcp_key = f"{server}/{tool_name}".casefold()
    for rule in session_allows.mcp:
        if rule.action is ToolPermission.ALLOW and fnmatch.fnmatchcase(
            mcp_key, rule.pattern.casefold()
        ):
            return ToolPermissionDecision(
                rule.action,
                rule.reason,
                rule.rule_id,
                stage=_STAGE_SESSION_ALLOW,
            )
    return ToolPermissionDecision(
        ToolPermission.CONFIRM,
        "external MCP tool call",
        "default.mcp_call",
        stage=_STAGE_UNMATCHED,
    )


def _decide_mcp_call(
    request: ToolPermissionRequest,
    *,
    approval: ApprovalMode,
    session_allows: ToolPermissionRuleSet,
    default: ToolPermissionRuleSet,
    mcp_auto_approved: bool,
) -> ToolPermissionDecision:
    return _check_tool_mcp(
        request,
        session_allows,
        mcp_auto_approved,
        approval=approval,
    )


def _decide_memory_write(
    request: ToolPermissionRequest,
    *,
    approval: ApprovalMode,
    session_allows: ToolPermissionRuleSet,
    default: ToolPermissionRuleSet,
    mcp_auto_approved: bool,
) -> ToolPermissionDecision:
    if approval is ApprovalMode.AUTO:
        return _AUTO_ALLOW_DECISION
    return ToolPermissionDecision(
        ToolPermission.CONFIRM,
        "changing long-term memories requires confirmation",
        "default.memory_write",
        stage=_STAGE_UNMATCHED,
    )


def _decide_exec_shell(
    request: ToolPermissionRequest,
    *,
    approval: ApprovalMode,
    session_allows: ToolPermissionRuleSet,
    default: ToolPermissionRuleSet,
    shell_rules: tuple[ToolShellRule, ...],
) -> ToolPermissionDecision:
    decisions = [
        _check_tool_shell(
            request.shell_command,
            session_allows,
            shell_rules,
            approval=approval,
        ),
        *(
            _check_tool_path(
                target,
                request.capability,
                session_allows,
                default,
                approval,
            )
            for target in request.targets
        ),
    ]
    return max(decisions, key=lambda d: _STRICTNESS[d.action])


def _decide_host_action(
    request: ToolPermissionRequest,
    *,
    approval: ApprovalMode,
    session_allows: ToolPermissionRuleSet,
    default: ToolPermissionRuleSet,
    mcp_auto_approved: bool,
) -> ToolPermissionDecision:
    if approval is ApprovalMode.AUTO or not request.require_confirmation:
        return _AUTO_ALLOW_DECISION
    return ToolPermissionDecision(
        ToolPermission.CONFIRM,
        f"host tool '{request.tool_name}' requires confirmation",
        "default.host_action",
        stage=_STAGE_UNMATCHED,
    )


_CAPABILITY_DECIDERS = {
    ToolCapability.MCP_CALL: _decide_mcp_call,
    ToolCapability.MEMORY_WRITE: _decide_memory_write,
    ToolCapability.HOST_ACTION: _decide_host_action,
}


def decide_tool_permission(
    request: ToolPermissionRequest,
    *,
    approval: ApprovalMode,
    web_search_enabled: bool = True,
    session_allows: ToolPermissionRuleSet = EMPTY_TOOL_PERMISSION_RULES,
    shell_rules: tuple[ToolShellRule, ...] = (),
    default_tool_path_ruleset: ToolPermissionRuleSet | None = None,
    mcp_auto_approved: bool = False,
) -> ToolPermissionDecision:
    """Evaluate one tool call and return the resulting decision."""
    if not web_search_enabled and (
        request.capability is ToolCapability.WEB or request.requires_web
    ):
        return ToolPermissionDecision(
            ToolPermission.DENY,
            f"tool '{request.tool_name}' is disabled for this session",
            "mode.web_disabled",
            stage=_STAGE_MODE_GATE,
        )
    if approval is ApprovalMode.PLAN and request.capability not in PLAN_ALLOWED_TOOL_CAPABILITIES:
        return ToolPermissionDecision(
            ToolPermission.DENY,
            (
                f"tool '{request.tool_name}' is not available in plan "
                "mode. Switch to confirm or auto to make changes."
            ),
            "mode.plan_readonly",
            stage=_STAGE_MODE_GATE,
        )

    default = (
        default_tool_path_ruleset
        if default_tool_path_ruleset is not None
        else default_tool_path_rules()
    )

    capability_decider = _CAPABILITY_DECIDERS.get(request.capability)
    if capability_decider is not None:
        return capability_decider(
            request,
            approval=approval,
            session_allows=session_allows,
            default=default,
            mcp_auto_approved=mcp_auto_approved,
        )
    if request.capability is ToolCapability.EXEC_SHELL:
        return _decide_exec_shell(
            request,
            approval=approval,
            session_allows=session_allows,
            default=default,
            shell_rules=shell_rules,
        )
    if request.targets:
        decisions = [
            _check_tool_path(target, request.capability, session_allows, default, approval)
            for target in request.targets
        ]
        return max(decisions, key=lambda d: _STRICTNESS[d.action])
    return ToolPermissionDecision(
        ToolPermission.ALLOW,
        "allowed by default",
        "default.allow",
        stage=_STAGE_DEFAULT_ALLOW,
    )


def _tool_path_allow_rules(
    request: ToolPermissionRequest,
    default: ToolPermissionRuleSet,
) -> tuple[ToolPathRule, ...]:
    path_rules: list[ToolPathRule] = []
    if request.capability is ToolCapability.READ_FS:
        ops = ToolPathOp.READ
    elif request.capability is ToolCapability.WRITE_FS:
        ops = ToolPathOp.WRITE
    elif request.capability is ToolCapability.EXEC_SHELL:
        ops = ToolPathOp.EXEC
    else:
        ops = ToolPathOp.ANY
    for target in request.targets:
        t_dec = _check_tool_path(target, request.capability, EMPTY_TOOL_PERMISSION_RULES, default)
        if t_dec.action is not ToolPermission.CONFIRM:
            continue
        resolved = target.resolved
        # Never allow memorizing filesystem root, user HOME, or a parent of HOME.
        if _is_broad_root_or_home_dir(resolved):
            continue
        is_dir_target = resolved.is_dir() or (
            request.tool_name in ("glob", "grep") and not resolved.is_file()
        )
        pattern = f"{resolved.as_posix()}/**" if is_dir_target else resolved.as_posix()
        path_rules.append(
            ToolPathRule(
                rule_id="session.allow_path",
                action=ToolPermission.ALLOW,
                ops=ops,
                pattern=pattern,
                reason=f"allowed {pattern} for this session",
            )
        )
    return tuple(path_rules)


def derive_tool_session_allow_rules(
    request: ToolPermissionRequest,
    decision: ToolPermissionDecision,
    *,
    approval: ApprovalMode = ApprovalMode.CONFIRM,
    shell_rules: tuple[ToolShellRule, ...] = (),
    default_tool_path_ruleset: ToolPermissionRuleSet | None = None,
) -> ToolPermissionRuleSet:
    """Derive exact, conservative session-scoped ALLOW rules for a CONFIRM call.

    Principle: remember only what was requested — exact file paths for files
    (never widening to a parent directory), target directories for directory
    calls (forbidding filesystem root and HOME), and exact ``server/tool`` for
    MCP. High-risk shell commands and sensitive files are never memorized.
    """
    if decision.action is not ToolPermission.CONFIRM or decision.rule_id in _NON_MEMORIZABLE_RULES:
        return EMPTY_TOOL_PERMISSION_RULES

    default = (
        default_tool_path_ruleset
        if default_tool_path_ruleset is not None
        else default_tool_path_rules()
    )

    if request.capability is ToolCapability.EXEC_SHELL:
        cmd_dec = _check_tool_shell(
            request.shell_command, EMPTY_TOOL_PERMISSION_RULES, shell_rules, approval=approval
        )
        if cmd_dec.rule_id in _NON_MEMORIZABLE_RULES:
            return EMPTY_TOOL_PERMISSION_RULES
        cmd_rules: tuple[ToolShellRule, ...] = ()
        if (
            cmd_dec.action is ToolPermission.CONFIRM
            and request.shell_command
            and request.shell_command.strip()
        ):
            exact = request.shell_command.strip()
            cmd_rules = (
                ToolShellRule(
                    rule_id="session.allow_shell",
                    action=ToolPermission.ALLOW,
                    pattern=rf"\A\s*{re.escape(exact)}\s*\Z",
                    reason="allowed exact shell command for this session",
                ),
            )
        path_rules = _tool_path_allow_rules(request, default)
        if not cmd_rules and not path_rules:
            return EMPTY_TOOL_PERMISSION_RULES
        return ToolPermissionRuleSet(paths=path_rules, shell=cmd_rules)

    if request.capability is ToolCapability.MCP_CALL and request.mcp_server and request.mcp_tool:
        pattern = f"{request.mcp_server}/{request.mcp_tool}"
        return ToolPermissionRuleSet(
            mcp=(
                ToolMcpRule(
                    rule_id="session.allow_mcp",
                    action=ToolPermission.ALLOW,
                    pattern=pattern,
                    reason=f"allowed {pattern} for this session",
                ),
            )
        )

    path_rules = _tool_path_allow_rules(request, default)
    if not path_rules:
        return EMPTY_TOOL_PERMISSION_RULES
    return ToolPermissionRuleSet(paths=path_rules)
