"""Shared tool-layer primitives: Tool metadata, path rules, and path guard."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ..agent import ToolCapability
from ..config import MAX_OUTPUT_CHARS


class ToolSchedule(str, Enum):
    """Scheduling policy for calls in one assistant reply."""

    SERIAL = "serial"
    DEFERRED_BATCH = "deferred"
    # Read-only calls that may run concurrently with each other. They execute
    # in place (not deferred after serial tools) and their results are recorded
    # in the model's emitted order. Only side-effect-free tools should use it.
    PARALLEL = "parallel"


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, object]  # hand-written JSON Schema
    func: Callable[..., str | Awaitable[str]]
    # Capability class read by the policy engine and schema prefixing.
    capability: ToolCapability = ToolCapability.EXEC_SHELL
    # Model-facing output cap applied by ToolManager.execute.
    max_output_chars: int = MAX_OUTPUT_CHARS
    # Argument names that must be absolute paths (checked by validation & policy).
    path_args: tuple[str, ...] = ()
    # Runtime dependency parameter names injected by ToolManager.execute.
    inject: tuple[str, ...] = ()
    # Turn-loop scheduling policy for one assistant reply's tool calls.
    schedule: ToolSchedule = ToolSchedule.SERIAL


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
