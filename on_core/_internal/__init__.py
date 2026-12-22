"""Internal facade: the boundaries that ``on_core/engine.py`` and
``on_core/session.py`` may call.

Everything outside this package should go through :mod:`on_core` (the only
supported frontend entry). Within ``on_core``, layer modules are exposed here
by stage so the call structure is visible in one place.
"""

from __future__ import annotations

from . import loop
from .actions import mcp
from .actions.tools import _host as host_tools
from .guards import permissions_decision, permissions_rules, permissions_store
from .guards.hooks import HookDispatcher, HookEventSpec
from .input import messages, tool_schemas
from .input.commands import CommandInternal
from .loop import session_store
from .loop.session_bridge import make_session_bridge
from .model import llm
from .model.llm import (
    drain_retired_clients,
    fetch_connection_usage,
    list_connection_models,
)
from .primitives import persistence
from .state import config, constants, memory, skills

__all__ = [
    "CommandInternal",
    "HookDispatcher",
    "HookEventSpec",
    "config",
    "constants",
    "drain_retired_clients",
    "fetch_connection_usage",
    "host_tools",
    "list_connection_models",
    "llm",
    "loop",
    "make_session_bridge",
    "mcp",
    "memory",
    "messages",
    "permissions_decision",
    "permissions_rules",
    "permissions_store",
    "persistence",
    "session_store",
    "skills",
    "tool_schemas",
]
