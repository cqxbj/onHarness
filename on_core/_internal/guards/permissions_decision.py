"""Pure permission decision engine: normalize a tool call and decide ALLOW/CONFIRM/DENY.

No permission-file I/O, caching, or ambient state: callers pass the effective
``PermissionRuleSet`` (global rules + current tool's session allows),
approval mode, and web toggle explicitly.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ..state.types import ApprovalMode, ToolCapability, ToolPermission
from .permissions_rules import (
    EMPTY_PERMISSION_RULE_SET,
    McpCondition,
    PathCondition,
    PermissionRule,
    PermissionRuleSet,
    RuleCondition,
    ShellCondition,
    ToolPathOp,
    ToolSessionAllow,
    _is_broad_root_or_home_dir,
)

# ===========================================================================
# Request / decision contracts
# ===========================================================================


PLAN_ALLOWED_TOOL_CAPABILITIES: frozenset[ToolCapability] = frozenset(
    {
        ToolCapability.READ_FILE,
        ToolCapability.READ_TREE,
        ToolCapability.SKILL,
        ToolCapability.DELEGATE,
        ToolCapability.WEB,
        ToolCapability.ASK_USER,
        ToolCapability.TODO,
        ToolCapability.MEMORY_READ,
        ToolCapability.HOST_READ,
    }
)

_PATH_CAPABILITIES = frozenset(
    {
        ToolCapability.READ_FILE,
        ToolCapability.READ_TREE,
        ToolCapability.WRITE_FILE,
    }
)


@dataclass(frozen=True, slots=True)
class PermissionPath:
    """Resolved path argument facts for one permission check."""

    arg_name: str
    raw: str
    resolved: Path
    outside_workspace: bool
    is_dir: bool = False


# Backwards-compatible alias for older imports in tests/tools.
ToolResolvedTarget = PermissionPath


@dataclass(frozen=True, slots=True)
class ToolPermissionRequest:
    """Read-only normalized view of one tool call."""

    tool_name: str
    capability: ToolCapability
    paths: tuple[PermissionPath, ...] = ()
    shell_command: str | None = None
    mcp_server: str | None = None
    mcp_tool: str | None = None
    requires_web: bool = False
    require_confirmation: bool = True


@dataclass(frozen=True, slots=True)
class ToolPermissionDecision:
    """Structured outcome returned by ``decide_tool_permission``.

    ``stage`` names the decision branch: stable labels such as ``mode_gate``,
    ``rule``, ``session_allow``, ``auto_allow``, ``unmatched``,
    ``missing_command`` or ``default_allow``. ``memorizable`` is true only when
    every CONFIRM obligation came from a default (not a global rule) and can be
    remembered by ``allow_session``.
    """

    result: ToolPermission
    reason: str
    rule_id: str
    stage: str
    memorizable: bool = False


# Strictness order used to pick the winning decision: DENY > CONFIRM > ALLOW.
_STRICTNESS = {
    ToolPermission.ALLOW: 0,
    ToolPermission.CONFIRM: 1,
    ToolPermission.DENY: 2,
}

_STAGE_MODE_GATE = "mode_gate"
_STAGE_RULE = "rule"
_STAGE_SESSION_ALLOW = "session_allow"
_STAGE_AUTO_ALLOW = "auto_allow"
_STAGE_UNMATCHED = "unmatched"
_STAGE_MISSING_COMMAND = "missing_command"
_STAGE_DEFAULT_ALLOW = "default_allow"


def _auto_allow_decision() -> ToolPermissionDecision:
    return ToolPermissionDecision(
        ToolPermission.ALLOW,
        "allowed in auto mode",
        "mode.auto_allow",
        stage=_STAGE_AUTO_ALLOW,
        memorizable=False,
    )


@dataclass(frozen=True, slots=True)
class _PathObligation:
    ops: ToolPathOp
    path: PermissionPath


@dataclass(frozen=True, slots=True)
class _ShellObligation:
    command: str


@dataclass(frozen=True, slots=True)
class _McpObligation:
    key: str


_Obligation = _PathObligation | _ShellObligation | _McpObligation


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
    resolver = tool.capability_for_args
    if resolver is not None:
        try:
            capability = resolver(args)
        except Exception:  # noqa: BLE001 - resolver failure falls back safely
            capability = tool.capability

    def resolve(arg_name: str, raw: str) -> PermissionPath:
        resolved = Path(raw).expanduser().resolve()
        return PermissionPath(
            arg_name=arg_name,
            raw=raw,
            resolved=resolved,
            outside_workspace=not resolved.is_relative_to(workspace_root),
            is_dir=resolved.is_dir(),
        )

    paths: list[PermissionPath] = []
    if capability in (
        ToolCapability.READ_FILE,
        ToolCapability.READ_TREE,
        ToolCapability.WRITE_FILE,
        ToolCapability.SHELL,
    ):
        paths = [
            resolve(arg_name, raw)
            for arg_name in tool.path_args
            if isinstance(raw := args.get(arg_name), str)
            and raw
            and Path(raw).is_absolute()
        ]

    shell_command: str | None = None
    if capability is ToolCapability.SHELL and isinstance(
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
        paths=tuple(paths),
        shell_command=shell_command,
        mcp_server=mcp_server,
        mcp_tool=mcp_tool,
        requires_web=bool(tool.requires_web),
        require_confirmation=bool(tool.require_confirmation),
    )


def _condition_matches(condition: RuleCondition, obligation: _Obligation) -> bool:
    if isinstance(condition, PathCondition) and isinstance(obligation, _PathObligation):
        return condition.matches(obligation.ops, obligation.path.resolved)
    if isinstance(condition, ShellCondition) and isinstance(obligation, _ShellObligation):
        return condition.matches(obligation.command)
    if isinstance(condition, McpCondition) and isinstance(obligation, _McpObligation):
        return condition.matches(obligation.key)
    return False


def _decision_from_rule(rule: PermissionRule) -> ToolPermissionDecision:
    stage = (
        _STAGE_SESSION_ALLOW
        if rule.rule_id.startswith("session.allow")
        else _STAGE_RULE
    )
    return ToolPermissionDecision(
        result=rule.result,
        reason=rule.reason,
        rule_id=rule.rule_id,
        stage=stage,
        memorizable=False,
    )


def _default_obligation_decision(
    obligation: _Obligation,
    approval: ApprovalMode,
) -> ToolPermissionDecision:
    if isinstance(obligation, _PathObligation):
        if not obligation.path.outside_workspace:
            return ToolPermissionDecision(
                ToolPermission.ALLOW,
                "target inside the workspace",
                "default.inside_workspace",
                stage=_STAGE_DEFAULT_ALLOW,
                memorizable=False,
            )
        if approval is ApprovalMode.AUTO:
            return _auto_allow_decision()
        return ToolPermissionDecision(
            ToolPermission.CONFIRM,
            "target outside the workspace",
            "default.outside_workspace",
            stage=_STAGE_UNMATCHED,
            memorizable=True,
        )
    if isinstance(obligation, _ShellObligation):
        if approval is ApprovalMode.AUTO:
            return _auto_allow_decision()
        return ToolPermissionDecision(
            ToolPermission.CONFIRM,
            "shell command requires confirmation",
            "default.shell",
            stage=_STAGE_UNMATCHED,
            memorizable=True,
        )
    if approval is ApprovalMode.AUTO:
        return _auto_allow_decision()
    return ToolPermissionDecision(
        ToolPermission.CONFIRM,
        "external MCP tool call",
        "default.mcp_call",
        stage=_STAGE_UNMATCHED,
        memorizable=True,
    )


def _evaluate_obligation(
    obligation: _Obligation,
    rules: PermissionRuleSet,
    approval: ApprovalMode,
) -> ToolPermissionDecision:
    hits = [
        rule for rule in rules.rules if _condition_matches(rule.condition, obligation)
    ]
    if hits:
        winner = max(hits, key=lambda rule: _STRICTNESS[rule.result])
        return _decision_from_rule(winner)
    return _default_obligation_decision(obligation, approval)


def _request_obligations(request: ToolPermissionRequest) -> tuple[_Obligation, ...]:
    capability = request.capability
    obligations: list[_Obligation] = []
    if capability in (ToolCapability.READ_FILE, ToolCapability.READ_TREE):
        obligations.extend(
            _PathObligation(ToolPathOp.READ, path) for path in request.paths
        )
    elif capability is ToolCapability.WRITE_FILE:
        obligations.extend(
            _PathObligation(ToolPathOp.WRITE, path) for path in request.paths
        )
    elif capability is ToolCapability.SHELL:
        if request.shell_command is not None:
            obligations.append(_ShellObligation(request.shell_command))
        obligations.extend(
            _PathObligation(ToolPathOp.EXEC, path) for path in request.paths
        )
    elif capability is ToolCapability.MCP_CALL:
        obligations.append(
            _McpObligation(
                f"{request.mcp_server or ''}/{request.mcp_tool or ''}"
            )
        )
    return tuple(obligations)


def _aggregate_obligation_decisions(
    decisions: list[ToolPermissionDecision],
) -> ToolPermissionDecision:
    winner = max(decisions, key=lambda decision: _STRICTNESS[decision.result])
    if winner.result is not ToolPermission.CONFIRM:
        return ToolPermissionDecision(
            winner.result,
            winner.reason,
            winner.rule_id,
            stage=winner.stage,
            memorizable=False,
        )
    confirm_decisions = [
        decision for decision in decisions if decision.result is ToolPermission.CONFIRM
    ]
    memorizable = bool(confirm_decisions) and all(
        decision.memorizable for decision in confirm_decisions
    )
    return ToolPermissionDecision(
        winner.result,
        winner.reason,
        winner.rule_id,
        stage=winner.stage,
        memorizable=memorizable,
    )


def _evaluate_obligations(
    request: ToolPermissionRequest,
    rules: PermissionRuleSet,
    approval: ApprovalMode,
) -> list[tuple[_Obligation, ToolPermissionDecision]]:
    return [
        (obligation, _evaluate_obligation(obligation, rules, approval))
        for obligation in _request_obligations(request)
    ]


def _default_action_decision(
    request: ToolPermissionRequest,
    approval: ApprovalMode,
) -> ToolPermissionDecision:
    capability = request.capability
    if capability is ToolCapability.MEMORY_WRITE:
        if approval is ApprovalMode.AUTO:
            return _auto_allow_decision()
        return ToolPermissionDecision(
            ToolPermission.CONFIRM,
            "changing long-term memories requires confirmation",
            "default.memory_write",
            stage=_STAGE_UNMATCHED,
            memorizable=False,
        )
    if capability is ToolCapability.HOST_ACTION:
        if approval is ApprovalMode.AUTO:
            return _auto_allow_decision()
        if not request.require_confirmation:
            return ToolPermissionDecision(
                ToolPermission.ALLOW,
                "host tool does not require confirmation",
                "default.host_action",
                stage=_STAGE_DEFAULT_ALLOW,
                memorizable=False,
            )
        return ToolPermissionDecision(
            ToolPermission.CONFIRM,
            f"host tool '{request.tool_name}' requires confirmation",
            "default.host_action",
            stage=_STAGE_UNMATCHED,
            memorizable=False,
        )
    return ToolPermissionDecision(
        ToolPermission.ALLOW,
        "allowed by default",
        "default.allow",
        stage=_STAGE_DEFAULT_ALLOW,
        memorizable=False,
    )


def decide_tool_permission(
    request: ToolPermissionRequest,
    *,
    approval: ApprovalMode,
    rules: PermissionRuleSet = EMPTY_PERMISSION_RULE_SET,
    web_search_enabled: bool = True,
) -> ToolPermissionDecision:
    """Evaluate one normalized request against its effective rule set."""
    capability = request.capability
    if not web_search_enabled and (
        capability is ToolCapability.WEB or request.requires_web
    ):
        return ToolPermissionDecision(
            ToolPermission.DENY,
            f"tool '{request.tool_name}' is disabled for this session",
            "mode.web_disabled",
            stage=_STAGE_MODE_GATE,
            memorizable=False,
        )
    if approval is ApprovalMode.PLAN and capability not in PLAN_ALLOWED_TOOL_CAPABILITIES:
        return ToolPermissionDecision(
            ToolPermission.DENY,
            (
                f"tool '{request.tool_name}' is not available in plan "
                "mode. Switch to confirm or auto to make changes."
            ),
            "mode.plan_readonly",
            stage=_STAGE_MODE_GATE,
            memorizable=False,
        )

    if capability is ToolCapability.SHELL and (
        request.shell_command is None or not request.shell_command.strip()
    ):
        return ToolPermissionDecision(
            ToolPermission.CONFIRM,
            "shell command is missing",
            "default.shell_missing_command",
            stage=_STAGE_MISSING_COMMAND,
            memorizable=False,
        )
    if capability in _PATH_CAPABILITIES and not request.paths:
        return ToolPermissionDecision(
            ToolPermission.CONFIRM,
            "target path is missing or invalid",
            "default.missing_target",
            stage=_STAGE_UNMATCHED,
            memorizable=False,
        )

    obligations = _request_obligations(request)
    if not obligations:
        return _default_action_decision(request, approval)
    return _aggregate_obligation_decisions(
        [
            _evaluate_obligation(obligation, rules, approval)
            for obligation in obligations
        ]
    )


def _session_rule_for_obligation(
    request: ToolPermissionRequest,
    obligation: _Obligation,
) -> PermissionRule | None:
    capability = request.capability
    if isinstance(obligation, _PathObligation):
        path = obligation.path
        resolved = path.resolved
        if _is_broad_root_or_home_dir(resolved):
            return None
        if capability is ToolCapability.READ_FILE:
            if path.is_dir:
                return None
            pattern = resolved.as_posix()
        elif capability is ToolCapability.READ_TREE:
            pattern = (
                f"{resolved.as_posix()}/**" if path.is_dir else resolved.as_posix()
            )
        elif capability is ToolCapability.WRITE_FILE:
            if path.is_dir:
                return None
            pattern = resolved.as_posix()
        elif capability is ToolCapability.SHELL:
            if not path.is_dir:
                return None
            pattern = f"{resolved.as_posix()}/**"
        else:
            return None
        return PermissionRule(
            rule_id="session.allow_path",
            result=ToolPermission.ALLOW,
            condition=PathCondition(ops=obligation.ops, pattern=pattern),
            reason=f"allowed {pattern} for this session",
        )
    if isinstance(obligation, _ShellObligation):
        if capability is not ToolCapability.SHELL:
            return None
        command = request.shell_command
        if command is None or not command.strip():
            return None
        exact = command.strip()
        return PermissionRule(
            rule_id="session.allow_shell",
            result=ToolPermission.ALLOW,
            condition=ShellCondition(
                pattern=rf"\A\s*{re.escape(exact)}\s*\Z"
            ),
            reason="allowed exact shell command for this session",
        )
    if capability is not ToolCapability.MCP_CALL:
        return None
    if not request.mcp_server or not request.mcp_tool:
        return None
    pattern = f"{request.mcp_server}/{request.mcp_tool}"
    return PermissionRule(
        rule_id="session.allow_mcp",
        result=ToolPermission.ALLOW,
        condition=McpCondition(pattern=pattern),
        reason=f"allowed {pattern} for this session",
    )


def derive_tool_session_allow(
    request: ToolPermissionRequest,
    decision: ToolPermissionDecision,
    *,
    approval: ApprovalMode = ApprovalMode.CONFIRM,
    rules: PermissionRuleSet = EMPTY_PERMISSION_RULE_SET,
) -> ToolSessionAllow | None:
    """Derive exact session allows for the tool that requested confirmation.

    Only memorizable default-confirmed obligations are remembered. Directory
    trees are generated only for ``READ_TREE`` and ``SHELL`` workdir; file-only
    tools pointing at a directory never create a session allow.
    """
    if decision.result is not ToolPermission.CONFIRM or not decision.memorizable:
        return None
    derived: list[PermissionRule] = []
    for obligation, obligation_decision in _evaluate_obligations(
        request, rules, approval
    ):
        if obligation_decision.result is not ToolPermission.CONFIRM:
            continue
        rule = _session_rule_for_obligation(request, obligation)
        if rule is not None:
            derived.append(rule)
    unique = tuple(dict.fromkeys(derived))
    if not unique:
        return None
    return ToolSessionAllow(
        tool_name=request.tool_name,
        rules=PermissionRuleSet(rules=unique),
    )
