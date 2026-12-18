"""Narrow session Protocols consumed by turn, tool, authorization, and subagent modules.

``SessionOrchestrator`` structurally implements these contracts. Keeping them here
lets lower session modules depend on capabilities instead of importing the
runtime class, eliminating reverse imports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Protocol

from ..agent import AgentProfile, ApprovalMode
from ..callbacks import UIBridge
from ..permissions import ToolPermissionRuleSet
from ..tools import SessionToolView, TodoItem
from .persistence import SessionArchive


class AuthorizationSession(Protocol):
    """Session state needed to authorize one tool call."""

    workspace: Path
    approval_mode: ApprovalMode
    web_search_enabled: bool
    session_allows: ToolPermissionRuleSet
    default_tool_path_ruleset: ToolPermissionRuleSet
    on_session_allow: Callable[[ToolPermissionRuleSet], None] | None

    def is_mcp_server_auto_approved(self, server: str) -> bool: ...


class ToolCallSession(AuthorizationSession, Protocol):
    """Session state needed by the tool-call execution pipeline."""

    session_id: str
    outputs_dir: Path

    def tool_view(self) -> SessionToolView: ...


class TurnSession(ToolCallSession, Protocol):
    """Session state needed by one turn loop iteration."""

    todos: tuple[TodoItem, ...]


class SubagentChild(Protocol):
    """Child-session surface driven by the subagent runner."""

    def set_reasoning_effort(self, effort: str) -> None: ...

    def set_web_search_enabled(self, enabled: bool) -> None: ...

    def bind_ui_bridge(self, ui: UIBridge) -> None: ...

    async def open(self) -> None: ...

    async def run_prompt(self, text: str) -> str: ...

    def latest_assistant_text(self, limit: int = 2_000) -> str: ...

    def cache_usage_totals(self) -> tuple[int, int]: ...

    async def close(self) -> None: ...


class SubagentParent(Protocol):
    """Primary-session surface needed to spawn and account for a child."""

    workspace: Path
    subagent_profiles: Mapping[str, AgentProfile]
    reasoning_effort: str
    web_search_enabled: bool

    def spawn_child(self, archive: SessionArchive) -> SubagentChild: ...

    def add_cache_usage(
        self, cached_tokens: int, cache_prompt_tokens: int
    ) -> None: ...
