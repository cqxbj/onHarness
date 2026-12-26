"""Shared tool-layer primitives: Tool metadata, path rules, and path guard."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from ...primitives.tasks import TaskRegistry
from ...state.checklist import ChecklistItemInternal
from ...state.constants import MAX_OUTPUT_CHARS
from ...state.types import ToolCapability

_SAFE_TOKEN_RE = re.compile(r"[^A-Za-z0-9_-]+")


ToolFunc = Callable[..., Awaitable[str]]


class ToolMode(str, Enum):
    """Execution mode for one tool call.

    A tool declares ``modes`` with its default first:
      * 1 entry -> fixed mode, no ``mode`` parameter exposed to the model;
      * 2+ entries -> model may pass ``mode`` to choose among them.
    """

    # Run in emitted order and wait for completion before the next call.
    SERIAL = "serial"
    # Run concurrently with adjacent parallel calls and wait for the batch.
    PARALLEL = "parallel"
    # Detach as a session background task and return its task id immediately.
    BACKGROUND = "background"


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
    apply_checklist: Callable[..., None]
    current_checklist: Callable[[], tuple[ChecklistItemInternal, ...]]
    ask_user: Callable[[dict[str, object]], Awaitable[object]]
    run_subagent: Callable[..., Awaitable[str]]
    session_id: str = ""
    mcp_manager: McpClientView | None = None
    memory_dir: Path | None = None
    # User-level skills dir: Path to include, or None to disable user skills
    # (project skills only).
    user_skills_dir: Path | None = None
    # Session-owned background task registry (None in child subagent sessions).
    tasks: TaskRegistry | None = None
    # Optional hook invoked when a tool claims/cancels a task by id so any
    # queued automatic completion notification can be discarded immediately.
    on_task_claimed: Callable[[str], None] | None = None
    # Dynamic reader for the session's shell sandbox toggle (defaults on).
    sandbox_enabled: Callable[[], bool] | None = None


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
    # True for tools implemented directly in Python with code-enforced
    # boundaries (``actions/tools/controlled/``). Defaults to False (fail-closed)
    # for uncontrolled tools such as ``shell`` and ``mcp_call``.
    controlled: bool = False
    # Risk class read by the permission decision engine (read / write / exec).
    capability: ToolCapability = ToolCapability.EXEC
    # True for tools gated by the session's web_search_enabled toggle.
    requires_web: bool = False
    # Model-facing output cap applied by tool dispatch.
    max_output_chars: int = MAX_OUTPUT_CHARS
    # Argument names that must be absolute paths (checked by validation & policy).
    path_args: tuple[str, ...] = ()
    # Allowed execution modes (first element is the default). A single entry
    # fixes the mode without exposing a ``mode`` argument; multiple entries let
    # the model pass ``mode`` and are validated centrally by tool dispatch.
    modes: tuple[ToolMode, ...] = (ToolMode.SERIAL,)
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
