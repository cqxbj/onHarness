"""shell tool: argument validation and model-facing result formatting.

The process itself is owned by the injected executor (see ..shell.executor).
"""

from __future__ import annotations

from pathlib import Path

from ..agent import ToolCapability
from ._base import Tool, absolute_path
from ._shell.executor import LocalShellExecutor, ShellExecutor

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


async def run_shell(
    command: str,
    workdir: str | None = None,
    timeout: int = SHELL_TIMEOUT_MS,
    workspace: Path | None = None,
    shell_executor: ShellExecutor | None = None,
    spill_path: Path | None = None,
) -> str:
    """Run a shell command; timeout is in milliseconds (bounded).

    Argument validation and result formatting stay here; process execution is
    owned by the injected executor.
    """
    if not isinstance(command, str):
        raise ValueError("command must be a string")
    if workdir is None:
        if workspace is None:
            raise ValueError("workdir is required when workspace is not provided")
        cwd = Path(workspace).resolve()
    else:
        cwd = absolute_path(workdir)
    if not cwd.is_dir():
        raise NotADirectoryError(f"Working directory does not exist: {cwd}")
    timeout_seconds = _shell_timeout_seconds(timeout)
    executor = (
        shell_executor if shell_executor is not None else LocalShellExecutor()
    )

    # Executors return an unformatted ShellResult so timeout/exit-code/output
    # formatting keeps one model-facing contract.
    result = await executor.run(
        command, cwd, timeout_seconds, spill_path=spill_path
    )
    if result.timed_out:
        message = f"Error: command timed out after {int(timeout_seconds * 1000)} ms"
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


SHELL_TOOL_NAME = "shell"

SHELL_TOOL = Tool(
    name=SHELL_TOOL_NAME,
    description=(
        "Run a shell command and return its output in the local shell. "
        "Use absolute paths. Prefer dedicated tools; use shell only for "
        "operations that truly need it, such as tests, builds, git, or package "
        "managers. workdir sets the working directory (optional, defaults to "
        "the workspace; do not use cd); "
        f"timeout is in milliseconds (default {SHELL_TIMEOUT_MS}, max {SHELL_TIMEOUT_MAX_MS})."
    ),
    parameters={
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "Command to execute. Use absolute paths for files you "
                    "create, modify, or delete."
                ),
            },
            "workdir": {
                "type": "string",
                "description": (
                    "Absolute working directory (optional; defaults to the workspace)"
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
    capability=ToolCapability.EXEC_SHELL,
    path_args=("workdir",),
    inject=("workspace", "shell_executor", "spill_path"),
)
