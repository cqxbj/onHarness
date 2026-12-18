"""shell tool: runs a command and formats its model-facing output.

The tool owns argument validation, execution through the tool layer's local
executor, output truncation/reporting, and formatting. Workspace and spill
paths are bound into the per-session tool function.
"""

from __future__ import annotations

from ..agent import ToolCapability
from ._base import SessionToolView, Tool, absolute_path, spill_file_path
from ._shell.executor import ShellResult, run_local_shell

SHELL_TIMEOUT_MS = 120_000
SHELL_TIMEOUT_MAX_MS = 600_000
# Shell pages its own result so its single truncation marker fits under the
# shared model-facing budget (MAX_OUTPUT_CHARS = 60k): 40k + 18k + marker <
# 60k, so the dispatcher's generic truncation never cuts a shell result again.
SHELL_HEAD_CHARS = 40_000
SHELL_TAIL_CHARS = 18_000


def _shell_timeout_seconds(timeout: object) -> float:
    """Normalize a model-supplied timeout (ms) to bounded seconds.

    The JSON schema is advisory only, so clamp at runtime: missing, zero,
    negative, boolean, or non-integer values fall back to the default; anything
    above the cap is bounded. There is no unlimited option.
    """
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        timeout = SHELL_TIMEOUT_MS
    return min(timeout, SHELL_TIMEOUT_MAX_MS) / 1000


def format_shell_result(result: ShellResult, timeout_ms: int) -> str:
    """Format an executor's raw ``ShellResult`` into the model-facing text."""
    if result.timed_out:
        message = f"Error: command timed out after {timeout_ms} ms"
        partial = result.output.rstrip()
        if result.spill_path is not None:
            cap_note = " (truncated at spill cap)" if result.spill_capped else ""
            message += (
                f"\n... (partial output saved to {result.spill_path} "
                f"({result.spill_lines} lines){cap_note} — "
                "use read tool with offset/limit to inspect) ..."
            )
        return f"{message}\n{partial}" if partial else message
    output = result.output.rstrip()
    if result.truncated:
        # One honest marker: the executor counted the bytes it had to drop,
        # and head+tail+marker stays under MAX_OUTPUT_CHARS so the dispatcher
        # cap never truncates this a second time.
        if result.spill_path is not None:
            cap_note = " (truncated at spill cap)" if result.spill_capped else ""
            marker = (
                f"... (output truncated: {result.omitted_bytes} bytes omitted; "
                f"full output saved to {result.spill_path} "
                f"({result.spill_lines} lines){cap_note} — "
                "use read tool with offset/limit to inspect) ..."
            )
        else:
            marker = (
                f"... (output truncated: {result.omitted_bytes} bytes omitted; "
                f"head and tail kept) ..."
            )
        # rstrip() can shrink a whitespace-heavy tail below head+tail; slicing
        # then would overlap and duplicate text. Keep it whole in that case.
        if len(output) > SHELL_HEAD_CHARS + SHELL_TAIL_CHARS:
            output = (
                f"{output[:SHELL_HEAD_CHARS]}\n{marker}\n"
                f"{output[-SHELL_TAIL_CHARS:]}"
            )
        else:
            output = f"{output}\n{marker}"
    if result.exit_code not in (None, 0):
        output += f"\n(exit code {result.exit_code})"
    return output or "(no output)"


def _validate_shell_args(command: object, workdir: object) -> None:
    if not isinstance(command, str):
        raise ValueError("command must be a string")
    if workdir is not None:
        absolute_path(workdir)


async def run_shell(
    command: str,
    workdir: str | None = None,
    timeout: int = SHELL_TIMEOUT_MS,
    *,
    view: SessionToolView,
) -> str:
    """Run one shell command in the session workspace."""
    _validate_shell_args(command, workdir)
    cwd = absolute_path(workdir) if workdir is not None else view.workspace
    if not cwd.is_dir():
        raise NotADirectoryError(f"Working directory does not exist: {cwd}")
    timeout_seconds = _shell_timeout_seconds(timeout)
    spill_path = spill_file_path(view.outputs_dir)
    result = await run_local_shell(
        command, cwd, timeout_seconds, spill_path=spill_path
    )
    return format_shell_result(result, int(timeout_seconds * 1000))


SHELL_TOOL_NAME = "shell"

SHELL_TOOL = Tool(
    name=SHELL_TOOL_NAME,
    description=(
        "Run a shell command and return its output in the local shell. "
        "Use absolute paths. Prefer dedicated tools; use shell only for "
        "operations that truly need it, such as tests, builds, git, or package "
        "managers. workdir sets the working directory (optional, defaults to "
        "the workspace); prefer passing workdir instead of starting commands "
        "with cd. "
        f"timeout is in milliseconds (default {SHELL_TIMEOUT_MS}, "
        f"max {SHELL_TIMEOUT_MAX_MS})."
    ),
    parameters={
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "Command to execute. Prefer setting the working directory "
                    "with workdir instead of starting with 'cd'. Use absolute "
                    "paths for files you create, modify, or delete."
                ),
            },
            "workdir": {
                "type": "string",
                "description": (
                    "Absolute working directory (optional; defaults to the "
                    "workspace). Preferred over using cd in command."
                ),
            },
            "timeout": {
                "type": "integer",
                "minimum": 1,
                "maximum": SHELL_TIMEOUT_MAX_MS,
                "description": (
                    "Timeout in milliseconds "
                    f"(default {SHELL_TIMEOUT_MS}, max {SHELL_TIMEOUT_MAX_MS})"
                ),
            },
        },
        "required": ["command"],
    },
    func=run_shell,
    needs_view=True,
    capability=ToolCapability.EXEC_SHELL,
    path_args=("workdir",),
)
