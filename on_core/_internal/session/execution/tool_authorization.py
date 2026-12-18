"""Session-side tool authorization: apply policy decisions and UI confirmation."""

from __future__ import annotations

from collections.abc import Mapping

from ...agent import ToolPermission
from ...callbacks import UIBridge
from ...permissions import (
    EMPTY_TOOL_PERMISSION_RULES,
    build_tool_permission_request,
    decide_tool_permission,
    default_tool_strict_shell_rules,
    derive_tool_session_allow_rules,
    load_tool_permissions_cached,
)
from ...tools import Tool
from ..contracts import AuthorizationSession


async def authorize_tool_call(
    tool: Tool,
    name: str,
    tool_args: Mapping[str, object],
    *,
    session: AuthorizationSession,
    ui_bridge: UIBridge,
) -> str | None:
    """Evaluate permission and ask for confirmation; return denial text or None."""
    # 1. Collect the session's permission context.
    approval = session.approval_mode
    default_ruleset = session.default_tool_path_ruleset
    shell_rules = load_tool_permissions_cached()
    if shell_rules is None:
        shell_rules = default_tool_strict_shell_rules()
    request = build_tool_permission_request(
        tool,
        tool_args,
        session.workspace,
        workspace_is_resolved=True,
    )
    mcp_auto_approved = bool(
        request.mcp_server
        and session.is_mcp_server_auto_approved(request.mcp_server)
    )

    # 2. Evaluate the permission decision.
    decision = decide_tool_permission(
        request,
        approval=approval,
        web_search_enabled=session.web_search_enabled,
        session_allows=session.session_allows,
        shell_rules=shell_rules,
        default_tool_path_ruleset=default_ruleset,
        mcp_auto_approved=mcp_auto_approved,
    )

    # 3. DENY: return an error text to the model.
    if decision.action is ToolPermission.DENY:
        if decision.rule_id.startswith("mode."):
            return f"Error: {decision.reason}"
        return f"Error: tool '{tool.name}' denied: {decision.reason}"

    # 4. ALLOW: run without asking the user.
    if decision.action is ToolPermission.ALLOW:
        return None

    # 5. CONFIRM: ask the user; optionally remember a session allow.
    try:
        user_choice = await ui_bridge.on_confirm(name, dict(tool_args))
    except Exception as exc:
        return f"Error: {type(exc).__name__}: {exc}"
    if user_choice is True or user_choice == "allow_once":
        return None
    if user_choice != "allow_session":
        return (
            "The user declined this tool call. "
            "Consider another approach or ask the user."
        )

    added = derive_tool_session_allow_rules(
        request,
        decision,
        approval=approval,
        shell_rules=shell_rules,
        default_tool_path_ruleset=default_ruleset,
    )
    if (
        added != EMPTY_TOOL_PERMISSION_RULES
        and session.on_session_allow is not None
    ):
        session.on_session_allow(added)
    return None
