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


ToolFunc = Callable[..., Awaitable[str]]


class ToolSchedule(str, Enum):
    """Scheduling policy for calls in one assistant reply."""

    # Side-effectful or interactive tools run in emitted order, one at a time.
    SERIAL = "serial"
    # Deferred until after ordinary tools, then run in bounded parallel batches.
    DEFERRED_BATCH = "deferred"
    # Side-effect-free read-only calls that may run concurrently with each
    # other. They execute in place (not deferred after serial tools) and their
    # results are recorded in the model's emitted order. Only read-only tools
    # should use it; writes, shell, and stateful tools stay SERIAL so the
    # model's emitted order remains a real ordering guarantee.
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
    memory_dir: Path | None = None
    # User-level skills dir: Path to include, or None to disable user skills
    # (project skills only).
    user_skills_dir: Path | None = None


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
    # Risk class read by the permission decision engine (read / write / exec).
    capability: ToolCapability = ToolCapability.EXEC
    # True for tools gated by the session's web_search_enabled toggle.
    requires_web: bool = False
    # Model-facing output cap applied by tool dispatch.
    max_output_chars: int = MAX_OUTPUT_CHARS
    # Argument names that must be absolute paths (checked by validation & policy).
    path_args: tuple[str, ...] = ()
    # Turn-loop scheduling policy for one assistant reply's tool calls.
    schedule: ToolSchedule = ToolSchedule.SERIAL
    # Optional boolean argument name that opts a SERIAL call into parallel
    # scheduling for this reply (e.g. shell `parallel=true`). Only independent
    # calls should set it; results still follow the model's emitted order.
    parallel_arg: str | None = None
    # Whether child subagent sessions receive this tool automatically.
    allow_in_subagent: bool = False
    # Optional extra validator called after generic schema checks and before
    # hooks/authorization; returns an error message or None.
    validate_args: Callable[[Mapping[str, object]], str | None] | None = None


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
