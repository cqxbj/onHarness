"""Engine-scoped shared resources handed to one session at creation."""

from __future__ import annotations

from dataclasses import dataclass, replace

from ..actions.mcp import McpManager
from ..guards.hooks import HookDispatcher
from ..primitives.persistence import DataPaths
from ..state.config import ConfigStore, ConnectionInternal

__all__ = ["SessionEnvironment", "SessionOverrides"]


@dataclass(frozen=True, slots=True)
class SessionEnvironment:
    """Read-only references to the Engine-scoped resources a session may use.

    Frozen means the session cannot replace fields; the referenced managers
    themselves are still the Engine's shared live objects. Engine owns their
    creation, persistence, reload, and shutdown; a session must never close or
    mutate their lifecycle.
    """

    # Data directory layout selected by the Engine (default or custom
    # ``data_dir``). Sessions derive their own outputs, permissions, memory,
    # and user-skills paths from it.
    paths: DataPaths

    # Shared live config source and subscription. Engine settings changes are
    # delivered to running sessions so they can apply at a safe boundary.
    config_store: ConfigStore

    # App-global hook registry. Sessions only emit; Engine registers handlers.
    hooks: HookDispatcher

    # Shared live MCP runtime (connections and lifecycle). Main sessions get
    # the Engine instance; child (subagent) sessions get None via
    # ``for_child()`` and expose no MCP tools.
    mcp_manager: McpManager | None = None

    def for_child(self) -> SessionEnvironment:
        """Derive the child-session environment: share paths/config/hooks,
        but withhold the MCP runtime from subagents."""
        return replace(self, mcp_manager=None)


@dataclass(frozen=True, slots=True)
class SessionOverrides:
    """Initial selection overrides for one newly created session.

    Values only affect this creation (and, for an ephemeral connection, this
    session's lifetime); they are not shared Engine resources.
    """

    ephemeral_connection: ConnectionInternal | None = None
    model: str | None = None
    context_window: int | None = None
