"""Four-layer tool policy engine.

Flow for every tool call:
  1. ``build_policy_request`` resolves all path targets once (never mutates args).
  2. ``evaluate_policy`` checks Layer 1 (ModeGate: web off / plan read-only).
  3. Otherwise, each dimension (MCP / every path target / shell command) runs
     through Layer 2 (Session) -> Layer 3 (Config) -> Layer 4 (Default).
     The first matching layer wins; inside one layer, DENY > CONFIRM > ALLOW.
  4. The strictest decision across all dimensions is returned.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeVar

from ..agent import ApprovalMode, ToolCapability, ToolPermission
from ..tools._base import Tool
from .rules import (
    EMPTY_RULES,
    PLAN_ALLOWED_CAPABILITIES,
    PolicyRuleSet,
    default_rules,
    match_path_rule,
)

# Scan shell command text for absolute (/) and home (~) paths.
_ABS_PATH_RE = re.compile(
    r"""(?<![\w:/.~])(?:~[^\s'"|;&<>]*|/[^\s'"|;&<>]+)"""
)

# Strictness order used to pick the winning decision: DENY > CONFIRM > ALLOW.
_STRICTNESS = {
    ToolPermission.ALLOW: 0,
    ToolPermission.CONFIRM: 1,
    ToolPermission.DENY: 2,
}


class _PolicyRule(Protocol):
    @property
    def action(self) -> ToolPermission: ...
    @property
    def reason(self) -> str: ...
    @property
    def rule_id(self) -> str: ...


_RuleT = TypeVar("_RuleT", bound=_PolicyRule)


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

    targets: list[ResolvedTarget] = [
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
        targets.extend(
            resolve("command", found) for found in _ABS_PATH_RE.findall(raw_cmd)
        )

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
# 2. Evaluate policy (Layer 1 -> Layers 2/3/4 per dimension -> strictest)
# ===========================================================================


def _first_layer_decision(
    layers: tuple[PolicyRuleSet, ...],
    select: Callable[[PolicyRuleSet], Sequence[_RuleT]],
    predicate: Callable[[_RuleT], bool],
) -> PolicyDecision | None:
    """Stop at the first matching layer; inside one layer, DENY > CONFIRM > ALLOW."""
    for ruleset in layers:
        hits = [rule for rule in select(ruleset) if predicate(rule)]
        if hits:
            winner = max(hits, key=lambda r: _STRICTNESS[r.action])
            return PolicyDecision(winner.action, winner.reason, winner.rule_id)
    return None


def _check_path(
    target: ResolvedTarget,
    capability: ToolCapability,
    layers: tuple[PolicyRuleSet, ...],
) -> PolicyDecision:
    raw_path = Path(target.raw)
    hit = _first_layer_decision(
        layers,
        lambda rs: rs.paths,
        lambda rule: match_path_rule(rule, capability, raw_path, target.resolved),
    )
    if hit is not None:
        return hit
    if target.outside_workspace:
        if target.arg_name == "command":
            return PolicyDecision(
                ToolPermission.CONFIRM,
                "shell target outside the workspace",
                "default.shell_outside",
            )
        return PolicyDecision(
            ToolPermission.CONFIRM,
            "target outside the workspace",
            "default.outside_workspace",
        )
    return PolicyDecision(
        ToolPermission.ALLOW,
        "target inside the workspace",
        "default.inside_workspace",
    )


def _check_command(
    command: str | None,
    layers: tuple[PolicyRuleSet, ...],
) -> PolicyDecision:
    if command is None or not command.strip():
        return PolicyDecision(
            ToolPermission.CONFIRM,
            "shell command is missing",
            "default.shell_missing_command",
        )
    hit = _first_layer_decision(
        layers,
        lambda rs: rs.commands,
        lambda rule: re.search(rule.pattern, command, re.IGNORECASE) is not None,
    )
    if hit is not None:
        return hit
    return PolicyDecision(ToolPermission.ALLOW, "shell command", "default.shell")


def _check_mcp(
    request: PolicyRequest,
    layers: tuple[PolicyRuleSet, ...],
    mcp_auto_approve: Callable[[str], bool] | None,
) -> PolicyDecision:
    server = request.mcp_server or ""
    tool_name = request.mcp_tool or ""
    mcp_key = f"{server}/{tool_name}".casefold()
    hit = _first_layer_decision(
        layers,
        lambda rs: rs.mcp,
        lambda rule: fnmatch.fnmatchcase(mcp_key, rule.pattern.casefold()),
    )
    if hit is not None:
        return hit
    if server and mcp_auto_approve is not None and mcp_auto_approve(server):
        return PolicyDecision(
            ToolPermission.ALLOW,
            "auto-approved MCP server",
            "default.mcp_auto_approve",
        )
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
    rule_overrides: PolicyRuleSet = EMPTY_RULES,
    default_ruleset: PolicyRuleSet | None = None,
    mcp_auto_approve: Callable[[str], bool] | None = None,
) -> PolicyDecision:
    """Evaluate one tool call and return the single strictest decision."""
    # Layer 1 (ModeGate): session mode switches always apply first.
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
                "mode. Switch to build to make changes."
            ),
            "mode.plan_readonly",
        )

    # Layers 2 -> 3 -> 4: evaluate each dimension independently, then take strictest.
    # Why: one call (especially shell) can combine multiple targets and risks at
    # once; short-circuiting on a single ALLOW would let one safe piece whitelist
    # the rest (e.g. `cp /tmp/a /etc/b` or `rm -rf /opt/foo` with allowed path).
    default = default_ruleset if default_ruleset is not None else default_rules()
    layers = (session_allows, rule_overrides, default)
    decisions: list[PolicyDecision] = []

    if request.capability is ToolCapability.MCP_CALL:
        decisions.append(_check_mcp(request, layers, mcp_auto_approve))
    for target in request.targets:
        decisions.append(_check_path(target, request.capability, layers))
    if request.capability is ToolCapability.EXEC_SHELL:
        decisions.append(_check_command(request.shell_command, layers))

    return max(
        decisions,
        key=lambda d: _STRICTNESS[d.action],
        default=PolicyDecision(
            ToolPermission.ALLOW, "allowed by default", "default.allow"
        ),
    )
