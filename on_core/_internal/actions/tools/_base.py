"""Shared tool-layer primitives: Tool metadata, path rules, and path guard."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from ...state.constants import MAX_OUTPUT_CHARS
from ...state.todo import TodoInternal
from ...state.types import ToolCapability

_SAFE_TOKEN_RE = re.compile(r"[^A-Za-z0-9_-]+")


ToolFunc = Callable[..., str | Awaitable[str]]


class ToolSchedule(str, Enum):
    """Scheduling policy for calls in one assistant reply."""

    SERIAL = "serial"
    DEFERRED_BATCH = "deferred"
    # Read-only calls that may run concurrently with each other. They execute
    # in place (not deferred after serial tools) and their results are recorded
    # in the model's emitted order. Only side-effect-free tools should use it.
    PARALLEL = "parallel"


class McpClientView(Protocol):
    """Minimal MCP manager interface exposed to model tools."""

    def list_tools(
        self,
        *,
        server: str | None = None,
        tool: str | None = None,
        query: str | None = None,
    ) -> str: ...

    async def call_tool(
        self,
        server: str,
        tool: str,
        arguments: dict[str, object],
    ) -> str: ...


class MemoryStoreView(Protocol):
    """Minimal memory manager interface exposed to model tools."""

    def search(
        self,
        query: str = "",
        *,
        project: str | Path | None = None,
        scope: str | None = None,
    ) -> tuple[object, ...]: ...

    def create_agent(
        self,
        session_id: str,
        project: str | Path,
        spec: Mapping[str, object],
    ) -> tuple[object, bool]: ...

    def update_agent(
        self,
        memory_id: str,
        spec: Mapping[str, object],
        project: str | Path,
    ) -> object: ...

    def delete_agent(
        self,
        memory_id: str,
        project: str | Path,
    ) -> object: ...


@dataclass(frozen=True)
class SessionToolView:
    """Narrow, immutable session values available to tool functions."""

    workspace: Path
    outputs_dir: Path
    apply_todos: Callable[..., None]
    current_todos: Callable[[], tuple[TodoInternal, ...]]
    ask_user: Callable[[dict[str, object]], Awaitable[object]]
    run_subagent: Callable[..., Awaitable[str]]
    session_id: str = ""
    mcp_manager: McpClientView | None = None
    memory: MemoryStoreView | None = None
    # User-level skills dir: Path for persisted/custom dir, None to disable
    # user skills (project skills only), or unset sentinel for default dir.
    user_skills_dir: Path | None = None
    use_default_user_skills: bool = True


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, object]  # hand-written JSON Schema
    # Bound implementation invoked by tool dispatch with model args only.
    # Every built-in tool declares its complete func here.
    func: ToolFunc | None = None
    # True when func takes a keyword-only ``view: SessionToolView`` parameter.
    needs_view: bool = False
    # Capability class read by the permission decision engine.
    capability: ToolCapability = ToolCapability.EXEC_SHELL
    # Model-facing output cap applied by tool dispatch.
    max_output_chars: int = MAX_OUTPUT_CHARS
    # Argument names that must be absolute paths (checked by validation & policy).
    path_args: tuple[str, ...] = ()
    # Turn-loop scheduling policy for one assistant reply's tool calls.
    schedule: ToolSchedule = ToolSchedule.SERIAL
    # Whether child subagent sessions receive this tool automatically.
    allow_in_subagent: bool = False
    # Extra permission flags used by host-provided tools.
    requires_web: bool = False
    require_confirmation: bool = True
    capability_for_args: Callable[[Mapping[str, object]], ToolCapability] | None = None
    # Optional host-tool validator called after generic schema checks and
    # before hooks/authorization; returns an error message or None.
    validate_args: Callable[[Mapping[str, object]], str | None] | None = None
    # Optional host-owned availability predicate checked when building a new
    # session's toolset (started sessions keep their existing snapshot).
    available: Callable[[], bool] | None = None
    # Optional host-owned per-turn model status line for <agent status>.
    status: Callable[[str], str | None] | None = None


def spill_file_path(outputs_dir: Path, token: str | None = None) -> Path:
    """Build a safe, collision-free spill path under ``outputs_dir``."""
    safe = _SAFE_TOKEN_RE.sub("_", (token or "").strip()).strip("_")[:64]
    if not safe:
        safe = uuid4().hex[:12]
    candidate = outputs_dir / f"tool_{safe}.txt"
    if candidate.exists():
        candidate = outputs_dir / f"tool_{safe}_{uuid4().hex[:6]}.txt"
    return candidate


def absolute_path(path: str) -> Path:
    """Return an absolute path; tools never join paths against a root.

    The session's pre_tool_use path policy validates declared path arguments
    as-is before the tool runs. A relative value here means that step did not
    run, so fail loudly instead of resolving against the process working
    directory.
    """
    if not isinstance(path, str):
        raise ValueError("path must be a string")
    target = Path(path)
    if not target.is_absolute():
        raise ValueError("tool path must be absolute")
    return target
