"""ToolManager: the tool layer's dispatcher, owned by one SessionRuntime."""

from __future__ import annotations

import asyncio
import inspect
import os
import re
import threading
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from ..policy.rules import PLAN_ALLOWED_CAPABILITIES
from ._base import MAX_OUTPUT_CHARS, Tool
from ._shell.environment import shell_environment
from ._shell.executor import LocalShellExecutor, ShellExecutor
from .ask_user import ASK_USER_TOOL, AskUserHandler
from .edit import EDIT_TOOL, WRITE_TOOL
from .glob import GLOB_TOOL
from .grep import GREP_TOOL
from .read import READ_TOOL
from .shell import SHELL_TOOL
from .skill import SKILL_TOOL
from .subagent import SubagentRunner
from .web_fetch import WEB_FETCH_TOOL
from .web_search import WEB_SEARCH_TOOL

if TYPE_CHECKING:
    from ..mcp import McpManager


_SAFE_CALL_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = text[: int(limit * 0.7)]
    tail = text[-int(limit * 0.3) :]
    removed = len(text) - limit
    return f"{head}\n... (output too long, {removed} chars omitted) ...\n{tail}"


def _spill_file_path(outputs_dir: Path, call_id: str | None) -> Path:
    """Build a safe, collision-free path under ``outputs_dir`` for one call."""
    token = _SAFE_CALL_ID_RE.sub("_", (call_id or "").strip()).strip("_")[:64]
    if not token:
        token = uuid4().hex[:12]
    candidate = outputs_dir / f"tool_{token}.txt"
    if candidate.exists():
        candidate = outputs_dir / f"tool_{token}_{uuid4().hex[:6]}.txt"
    return candidate


def _spill_and_truncate(
    text: str,
    limit: int,
    spill_path: Path | None,
) -> str:
    """Bound ``text`` to ``limit``; when oversized, spill full text to disk."""
    if len(text) <= limit:
        return text
    if spill_path is not None:
        try:
            spill_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                spill_path.parent.chmod(0o700)
            except OSError:
                pass
            fd = os.open(
                spill_path,
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                0o600,
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
        except OSError:
            return _truncate(text, limit)
        head = text[: int(limit * 0.7)]
        tail = text[-int(limit * 0.3) :]
        removed = len(text) - limit
        total_lines = len(text.splitlines())
        marker = (
            f"... (output too long: {removed} chars omitted; "
            f"full output saved to {spill_path} ({total_lines} lines) — "
            "use read tool with offset/limit to inspect) ..."
        )
        return f"{head}\n{marker}\n{tail}"
    return _truncate(text, limit)


def default_tools() -> list[Tool]:
    """Built-in tool set in prompt order, including the skill loader."""
    return [
        READ_TOOL,
        GLOB_TOOL,
        GREP_TOOL,
        WEB_SEARCH_TOOL,
        WEB_FETCH_TOOL,
        EDIT_TOOL,
        WRITE_TOOL,
        SHELL_TOOL,
        SKILL_TOOL,
        ASK_USER_TOOL,
    ]


# Tools that a session can hide at runtime (web search is opt-in per session).
# Kept as names so the runtime can disable them without importing tool modules.
WEB_TOOL_NAMES = frozenset({WEB_SEARCH_TOOL.name, WEB_FETCH_TOOL.name})


# Keys the manager injects according to each Tool's ``inject`` declaration.
# Model-supplied values are dropped so a hallucinated or injected argument
# cannot replace the session's backends.
_INJECTED_TOOL_KEYS = frozenset(
    {
        "workspace",
        "subagent_runner",
        "user_skills_dir",
        "shell_executor",
        "scan_cancel",
        "mcp_manager",
        "spill_path",
        "ask_user_handler",
    }
)


def _validate_tool_injections(tool: Tool) -> None:
    """Verify declared injection keys exist and match ``tool.func``'s signature."""
    unknown = set(tool.inject) - _INJECTED_TOOL_KEYS
    if unknown:
        names = ", ".join(sorted(unknown))
        raise ValueError(
            f"tool '{tool.name}' declares unknown inject keys: {names}"
        )
    if "scan_cancel" in tool.inject and inspect.iscoroutinefunction(tool.func):
        raise ValueError(
            f"async tool '{tool.name}' cannot declare 'scan_cancel'"
        )
    params = inspect.signature(tool.func).parameters
    accepts_kwargs = any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values()
    )
    if accepts_kwargs:
        return
    missing = [key for key in tool.inject if key not in params]
    if missing:
        names = ", ".join(missing)
        raise ValueError(
            f"tool '{tool.name}' func does not accept injected parameters: {names}"
        )


class ToolManager:
    """Holds the tool set and shared per-session execution collaborators.

    Build schemas, execute by name, normalize errors, and inject the per-session
    runtime dependencies (workspace for skill discovery, subagent runner,
    skills root, shell executor) into otherwise stateless tools.
    """

    def __init__(
        self,
        workspace: Path,
        tools: list[Tool] | None = None,
        *,
        subagent_runner: SubagentRunner | None = None,
        user_skills_dir: Path | None = None,
        shell_executor: ShellExecutor | None = None,
        mcp_manager: McpManager | None = None,
        outputs_dir: Path | None = None,
    ):
        self.workspace = workspace.resolve()
        # Bound to the owning session; it reads live config/effort when called.
        self._subagent_runner = subagent_runner
        # Supplied by the owning session; the tool layer never reads config.
        self._user_skills_dir = user_skills_dir
        self._mcp_manager = mcp_manager
        self._ask_user_handler: AskUserHandler | None = None
        self._outputs_dir = (
            outputs_dir.expanduser().resolve() if outputs_dir is not None else None
        )
        self._shell_executor: ShellExecutor = (
            shell_executor if shell_executor is not None else LocalShellExecutor()
        )
        selected = tools or default_tools()
        self._tools = {tool.name: tool for tool in selected}
        for tool in self._tools.values():
            _validate_tool_injections(tool)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def mcp_auto_approve(self, server: str) -> bool:
        """Whether MCP ``server`` is configured to skip confirm-mode confirmation."""
        return (
            self._mcp_manager is not None
            and self._mcp_manager.is_auto_approved(server)
        )

    async def warm_shell_environment(self) -> None:
        """Read the login-shell environment once, before the first command.

        Packaged apps inherit launchd's minimal environment, so this is where
        the user's PATH is recovered. The snapshot is process-wide and cached,
        and a failed probe falls back to the inherited environment. The session
        calls this at start so the first shell command does not pay the cost;
        later sessions and subagents reuse the snapshot.
        """
        await shell_environment()

    def set_subagent_runner(self, runner: SubagentRunner) -> None:
        """Bind the parent session's delegation callback after construction.

        The runner is a runtime method, so it cannot be supplied before the
        runtime exists; the factory wires it once the runtime is built.
        """
        self._subagent_runner = runner

    def set_ask_user_handler(self, handler: AskUserHandler | None) -> None:
        """Bind the interactive question callback for the ask_user tool.

        ``None`` means no interactive UI: ask_user immediately returns its
        default answer with ``timed_out=true`` instead of hanging.
        """
        self._ask_user_handler = handler

    def schemas(self) -> list[dict[str, object]]:
        """Return the tools parameter for the LLM.

        Plan-allowed read-only tools get a "Read-only." description prefix so
        the model can tell which tools plan mode allows from the schemas alone;
        ``PLAN_ALLOWED_CAPABILITIES`` stays the single source of truth.
        """
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": (
                        f"Read-only. {tool.description}"
                        if tool.capability in PLAN_ALLOWED_CAPABILITIES
                        else tool.description
                    ),
                    "parameters": tool.parameters,
                },
            }
            for tool in self._tools.values()
        ]

    async def execute(
        self,
        name: str,
        args: dict[str, object],
        *,
        call_id: str | None = None,
    ) -> str:
        """Execute a tool; any exception becomes Error text so the model can recover.

        The session's pre_tool_use path policy validates declared path
        arguments as absolute before this method runs. Standalone callers
        must pass absolute paths themselves.
        """
        tool = self._tools.get(name)
        if tool is None:
            return f"Error: unknown tool {name}"
        kwargs = {
            key: value
            for key, value in args.items()
            if key not in _INJECTED_TOOL_KEYS
        }
        spill_path = (
            _spill_file_path(self._outputs_dir, call_id)
            if self._outputs_dir is not None
            else None
        )
        dependencies: dict[str, object] = {
            "workspace": self.workspace,
            "user_skills_dir": self._user_skills_dir,
            "shell_executor": self._shell_executor,
            "subagent_runner": self._subagent_runner,
            "mcp_manager": self._mcp_manager,
            "spill_path": spill_path,
            "ask_user_handler": self._ask_user_handler,
        }
        for key in tool.inject:
            if key == "scan_cancel":
                continue
            value = dependencies.get(key)
            if value is not None:
                kwargs[key] = value
        try:
            if inspect.iscoroutinefunction(tool.func):
                result = await tool.func(**kwargs)
            else:
                # Blocking file tools must not block the event loop. A Stop
                # cancels this await but cannot interrupt the running worker;
                # scan_cancel is the cooperative flag the scan loops poll, so
                # set it on cancellation to release the thread within a chunk.
                cancel = (
                    threading.Event()
                    if "scan_cancel" in tool.inject
                    else None
                )
                if cancel is not None:
                    kwargs["scan_cancel"] = cancel
                try:
                    result = await asyncio.to_thread(tool.func, **kwargs)
                except asyncio.CancelledError:
                    if cancel is not None:
                        cancel.set()
                    raise
        except Exception as exc:
            # Do not raise: that would abort the turn. Feed the error back as text.
            return f"Error: {type(exc).__name__}: {exc}"
        # Bound output so it cannot flood the following context. Tools may
        # declare a larger cap; shell already truncated/spilled itself when its
        # byte retention window overflowed.
        return _spill_and_truncate(
            str(result), tool.max_output_chars, spill_path
        )
